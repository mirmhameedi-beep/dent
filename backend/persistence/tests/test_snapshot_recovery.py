"""Gate 2.2.6 — snapshot recovery and fallback (disposable PostgreSQL)."""
from __future__ import annotations

import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

import psycopg
import pytest
from psycopg.rows import dict_row

from persistence.contracts import StrikeRequest
from persistence.object_storage import (
    ObjectStorage,
    ObjectStorageFailureError,
    build_dentsnp1_metadata,
    snapshot_object_key,
)
from persistence.object_storage_memory import InMemoryObjectStorage
from persistence.pinned_capture import export_dentsnp1_from_capture
from persistence.snapshot_publish import (
    verify_and_publish_snapshot,
)
from persistence.reconstruction import reconstruct_to_seq
from persistence.snapshot_recovery import (
    RecoveryOutcome,
    RecoverySource,
    recover_stone_state,
)
from persistence.tests.conftest import cell_center_fix, face_ray, miss_ray
from physics.constants import GRID_L, L0_LIFETIME, SNAPSHOT_FORMAT_VERSION
from physics.state import SNAPSHOT_HEADER_STRUCT
from physics.tests.test_dentsnp1_golden_equivalence import build_completed


def _req(stone_id, principal, *, miss: bool = False) -> StrikeRequest:
    o, d = miss_ray() if miss else face_ray()
    return StrikeRequest(
        stone_id=stone_id,
        client_strike_uuid=uuid.uuid4(),
        origin_fix=o,
        dir_fix=d,
        tool_class="chisel",
    )


def _accept_n(service, stone_id, principal, n: int) -> None:
    for _ in range(n):
        r = service.process_strike(principal, _req(stone_id, principal))
        assert r.outcome_kind == "accepted", r


def _reject_n(service, stone_id, principal, n: int) -> None:
    for _ in range(n):
        r = service.process_strike(principal, _req(stone_id, principal, miss=True))
        assert r.outcome_kind in {
            "miss",
            "topology_reject",
            "insufficient_local_capacity",
        }, r


def _store_capture(storage: ObjectStorage, cap) -> str:
    payload = export_dentsnp1_from_capture(cap)
    key = snapshot_object_key(cap.stone_id, seq=cap.seq, state_version=cap.state_version)
    meta = build_dentsnp1_metadata(
        stone_id=cap.stone_id,
        seq=cap.seq,
        state_version=cap.state_version,
        payload=payload,
    )
    storage.put_if_absent(key, payload, meta)
    return key


def _publish_at(service, storage, asset, stone_id, seq: int):
    cap = service.capture_pinned_state(stone_id, target_seq=seq, use_fast_core=False)
    key = _store_capture(storage, cap)
    result = verify_and_publish_snapshot(
        dsn=service.dsn,
        storage=storage,
        object_key=key,
        asset=asset,
        expected_stone_id=stone_id,
        expected_seq=seq,
        use_fast_core=False,
    )
    return key, result


def _pointer(dsn: str, stone_id: uuid.UUID) -> dict:
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        return conn.execute(
            """
            SELECT last_snapshot_id, last_snapshot_seq,
                   last_verified_physical_fingerprint,
                   last_verified_at_seq, last_verified_at_state_version,
                   snapshot_schedule_baseline_seq,
                   event_chain_digest, seq, state_version,
                   life_spent, "L0", mass_dfix, occupied_count, iso_count,
                   consumed_ordinary_dfix, terminal_disposal_dfix, completed,
                   quarantined
            FROM stones WHERE stone_id=%s
            """,
            (stone_id,),
        ).fetchone()


def _mutate_header(blob: bytes, **fields) -> bytes:
    values = list(SNAPSHOT_HEADER_STRUCT.unpack_from(blob, 0))
    names = [
        "magic",
        "version",
        "L",
        "dfix",
        "state_version",
        "L0",
        "M0_dfix",
        "q_base",
        "remainder",
        "life_spent",
        "action_count",
        "consumed_ordinary",
        "terminal_disposal",
        "mass_dfix",
        "occupied_count",
        "iso_count",
        "completed_u8",
        "compressed_len",
        "fp_bytes",
        "payload_sha256",
    ]
    idx = {n: i for i, n in enumerate(names)}
    for k, v in fields.items():
        values[idx[k]] = v
    hdr = SNAPSHOT_HEADER_STRUCT.pack(*values)
    return hdr + blob[SNAPSHOT_HEADER_STRUCT.size :]


def _clear_cache(service) -> None:
    service.cache._states.clear()
    service.cache._quarantined.clear()


def _recover(service, storage, asset, stone_id, **kwargs):
    return recover_stone_state(
        dsn=service.dsn,
        storage=storage,
        asset=asset,
        stone_id=stone_id,
        cache=service.cache,
        use_fast_core=False,
        **kwargs,
    )


# ---------------------------------------------------------------------------
# Basic recovery
# ---------------------------------------------------------------------------


def test_genesis_no_snapshots(service, stone_id, asset):
    storage = InMemoryObjectStorage()
    _clear_cache(service)
    result = _recover(service, storage, asset, stone_id)
    assert result.success
    assert result.outcome == RecoveryOutcome.SUCCESS_GENESIS
    assert result.recovery_source == RecoverySource.GENESIS
    assert result.recovered_seq == 0
    assert result.events_replayed == 0
    assert result.fallback_required is False
    assert service.cache.get(stone_id) is not None
    assert service.cache.get(stone_id).state_version == 0


def test_recovery_from_genesis_snapshot(service, stone_id, asset):
    storage = InMemoryObjectStorage()
    _publish_at(service, storage, asset, stone_id, 0)
    _clear_cache(service)
    result = _recover(service, storage, asset, stone_id)
    assert result.success
    assert result.outcome == RecoveryOutcome.SUCCESS_SNAPSHOT
    assert result.snapshot_seq == 0
    assert result.events_replayed == 0
    assert result.recovered_seq == 0


def test_recovery_from_ordinary_snapshot(service, stone_id, principal, asset):
    _accept_n(service, stone_id, principal, 3)
    storage = InMemoryObjectStorage()
    _publish_at(service, storage, asset, stone_id, 3)
    tip = _pointer(service.dsn, stone_id)
    _clear_cache(service)
    result = _recover(service, storage, asset, stone_id)
    assert result.success
    assert result.outcome == RecoveryOutcome.SUCCESS_SNAPSHOT
    assert result.snapshot_seq == 3
    assert result.events_replayed == 0
    assert result.recovered_seq == 3
    assert result.event_chain_digest == tip["event_chain_digest"]
    assert result.mass_dfix == tip["mass_dfix"]
    assert result.occupied_count == tip["occupied_count"]
    assert result.iso_count == tip["iso_count"]
    assert result.physical_fingerprint is not None


def test_recovery_snapshot_with_event_tail(service, stone_id, principal, asset):
    _accept_n(service, stone_id, principal, 2)
    storage = InMemoryObjectStorage()
    _publish_at(service, storage, asset, stone_id, 2)
    _accept_n(service, stone_id, principal, 3)
    tip = _pointer(service.dsn, stone_id)
    assert tip["seq"] == 5
    assert tip["last_snapshot_seq"] == 2
    _clear_cache(service)
    result = _recover(service, storage, asset, stone_id)
    assert result.success
    assert result.snapshot_seq == 2
    assert result.events_replayed == 3
    assert result.recovered_seq == 5
    assert result.event_chain_digest == tip["event_chain_digest"]
    assert result.life_spent == tip["life_spent"]
    assert result.physical_fingerprint is not None
    mem = service.cache.get(stone_id)
    assert mem is not None and mem.state_version == 5


def test_recovery_mixed_accepted_rejected(service, stone_id, principal, asset):
    _accept_n(service, stone_id, principal, 2)
    storage = InMemoryObjectStorage()
    _publish_at(service, storage, asset, stone_id, 2)
    _reject_n(service, stone_id, principal, 3)
    _accept_n(service, stone_id, principal, 2)
    tip = _pointer(service.dsn, stone_id)
    assert tip["seq"] == 4
    _clear_cache(service)
    result = _recover(service, storage, asset, stone_id)
    assert result.success
    assert result.events_replayed == 2
    assert result.recovered_seq == 4
    assert result.event_chain_digest == tip["event_chain_digest"]


def test_recovery_completed_stone(service, stone_id, asset, clean_db):
    """Fixture-only: completed DENTSNP1 bytes round-trip, and a live tip flag matches PostgreSQL.

    This does not carve. The online strike-path carve is
    ``test_slow_drill_completed_tip_recovery`` (marked slow).
    """
    from physics.state import StoneState

    completed = build_completed(asset, use_fast_core=False)
    assert completed.completed is True
    blob = completed.export_snapshot()
    restored = StoneState.from_snapshot(
        blob, asset.hardness_q8, verify_invariants=True, use_fast_core=False
    )
    assert restored.completed is True

    # Live tip recovery preserves the durable completed flag (genesis here).
    storage = InMemoryObjectStorage()
    tip = _pointer(clean_db, stone_id)
    _clear_cache(service)
    result = _recover(service, storage, asset, stone_id)
    assert result.success
    assert result.completed == bool(tip["completed"])
    assert service.cache.get(stone_id).completed == bool(tip["completed"])


def test_streamed_replay_matches_short_tip(service, stone_id, principal, asset, monkeypatch):
    """Server-side replay matches a short tip. The completed drill depends on this path."""
    import persistence.reconstruction as reconstruction

    monkeypatch.setattr(reconstruction, "_STREAM_REPLAY_AFTER", 0)
    _accept_n(service, stone_id, principal, 3)
    storage = InMemoryObjectStorage()
    _publish_at(service, storage, asset, stone_id, 2)
    _accept_n(service, stone_id, principal, 1)
    tip = _pointer(service.dsn, stone_id)
    assert int(tip["seq"]) == 4
    _clear_cache(service)
    result = _recover(service, storage, asset, stone_id)
    assert result.success
    assert result.recovered_seq == int(tip["seq"])
    assert result.events_replayed == 2
    with psycopg.connect(service.dsn, row_factory=dict_row) as conn:
        recon = reconstruct_to_seq(
            conn,
            stone_id=stone_id,
            asset=asset,
            target_seq=int(tip["seq"]),
            compute_tip_fingerprint=True,
        )
    assert result.event_chain_digest == tip["event_chain_digest"]
    assert result.physical_fingerprint == recon.tip_physical_fingerprint
    assert result.completed == bool(tip["completed"]) == recon.state.completed


def _completion_rays():
    """Rays that can keep hitting a shrinking stone. face_ray is first."""
    rays = [face_ray()]
    seen = {rays[0]}
    offsets = (
        (0, 0, 160_000),
        (0, 0, -160_000),
        (0, 160_000, 0),
        (0, -160_000, 0),
        (160_000, 0, 0),
        (-160_000, 0, 0),
    )
    for i in range(8, GRID_L - 8, 10):
        for j in range(8, GRID_L - 8, 10):
            for k in range(8, GRID_L - 8, 10):
                target = cell_center_fix(i, j, k)
                for dx, dy, dz in offsets:
                    origin = (target[0] + dx, target[1] + dy, target[2] + dz)
                    direction = (
                        target[0] - origin[0],
                        target[1] - origin[1],
                        target[2] - origin[2],
                    )
                    ray = (origin, direction)
                    if ray not in seen:
                        seen.add(ray)
                        rays.append(ray)
    return rays


def _drill_req(stone_id, origin, direction) -> StrikeRequest:
    return StrikeRequest(
        stone_id=stone_id,
        client_strike_uuid=uuid.uuid4(),
        origin_fix=origin,
        dir_fix=direction,
        tool_class="drill",
    )


def _next_accepting_drill_ray(state, rays, start: int):
    """Next ray evaluate_strike accepts. Does not persist a rejection."""
    n = len(rays)
    for step in range(1, n):
        i = (start + step) % n
        origin, direction = rays[i]
        prop = state.evaluate_strike(origin, direction, 1000)
        if prop.ok:
            return i, origin, direction
    return None


def _carve_drill_until_completed(service, stone_id, principal) -> dict:
    """Accepted drill strikes through stone_service until stones.completed.

    L0 is 1_000_000_000 and drill k is 1000, so this is 1_000_000 commits when
    every strike is accepted. Rejections do not spend life. The same ray is
    reused until it misses or is rejected, then another ray is chosen in memory.
    """
    rays = _completion_rays()
    cursor = 0
    origin, direction = rays[0]
    accepted = 0
    retargets = 0
    started = time.perf_counter()
    strike_cap = L0_LIFETIME // 1000
    last = None
    while accepted < strike_cap:
        state = service.cache.get(stone_id)
        assert state is not None and state.completed is False
        last = service.process_strike(
            principal, _drill_req(stone_id, origin, direction)
        )
        if last.outcome_kind == "accepted":
            assert last.k_req == 1000
            assert last.k_eff > 0
            accepted += 1
            if last.reason == "terminal_disposal":
                break
            if accepted % 5000 == 0:
                now = service.cache.get(stone_id)
                print(
                    "completed-tip carve "
                    f"accepted={accepted} life={now.life_spent} "
                    f"retargets={retargets} "
                    f"elapsed_s={time.perf_counter() - started:.1f}",
                    flush=True,
                )
            continue
        retargets += 1
        if retargets > 100_000:
            tip = _pointer(service.dsn, stone_id)
            raise AssertionError(
                "drill retarget budget exhausted "
                f"accepted={accepted} life={tip['life_spent']} "
                f"mass={tip['mass_dfix']} last={last.outcome_kind}/{last.reason}"
            )
        state = service.cache.get(stone_id)
        assert state is not None
        found = _next_accepting_drill_ray(state, rays, cursor)
        if found is None:
            tip = _pointer(service.dsn, stone_id)
            raise AssertionError(
                "no accepting drill ray "
                f"accepted={accepted} life={tip['life_spent']} "
                f"mass={tip['mass_dfix']} occupied={tip['occupied_count']} "
                f"iso={tip['iso_count']} last={last.outcome_kind}/{last.reason}"
            )
        cursor, origin, direction = found
        if retargets <= 5 or retargets % 100 == 0:
            print(
                "completed-tip retarget "
                f"n={retargets} accepted={accepted} "
                f"from={last.outcome_kind}/{last.reason}",
                flush=True,
            )
    tip = _pointer(service.dsn, stone_id)
    assert tip["completed"] is True, (
        f"stones.completed is false after {accepted} accepted drill strikes "
        f"(life={tip['life_spent']} last={None if last is None else last.reason})"
    )
    assert int(tip["life_spent"]) == int(tip["L0"])
    assert int(tip["seq"]) == accepted
    print(
        "completed-tip carve done "
        f"accepted={accepted} retargets={retargets} seq={tip['seq']} "
        f"elapsed_s={time.perf_counter() - started:.1f}",
        flush=True,
    )
    return tip


@pytest.mark.slow
@pytest.mark.completed_tip
def test_slow_drill_completed_tip_recovery(service, stone_id, principal, asset):
    """Carve with the drill until stones.completed, publish, recover, match reconstruct.

    Marked slow and completed_tip. Default addopts deselect slow tests.
    The weekly 60-minute backend-slow job also deselects completed_tip: this
    is 1_000_000 committed k=1000 strikes plus two full replays. That
    exclusion is not a pass.

    Not a production cutover. Not Railway. Not the concurrent 15 ms chase.
    """
    from persistence.contracts import PHYSICS_ENGINE_VERSION

    _carve_drill_until_completed(service, stone_id, principal)
    tip = _pointer(service.dsn, stone_id)
    assert tip["completed"] is True
    seq = int(tip["seq"])
    storage = InMemoryObjectStorage()
    _publish_at(service, storage, asset, stone_id, seq)
    published = _pointer(service.dsn, stone_id)
    assert published["completed"] is True
    assert int(published["last_snapshot_seq"]) == seq
    assert int(published["seq"]) == seq
    _clear_cache(service)
    assert service.cache.get(stone_id) is None
    result = _recover(service, storage, asset, stone_id)
    with psycopg.connect(service.dsn, row_factory=dict_row) as conn:
        recon = reconstruct_to_seq(
            conn,
            stone_id=stone_id,
            asset=asset,
            target_seq=seq,
            expected_engine_version=PHYSICS_ENGINE_VERSION,
            compute_tip_fingerprint=True,
        )
    after = _pointer(service.dsn, stone_id)
    cache_state = service.cache.get(stone_id)
    assert result.success
    assert result.outcome == RecoveryOutcome.SUCCESS_SNAPSHOT
    assert result.snapshot_seq == seq
    assert result.events_replayed == 0
    assert result.recovered_seq == seq == int(after["seq"])
    assert result.completed is True
    assert after["completed"] is True
    assert recon.state.completed is True
    assert cache_state is not None and cache_state.completed is True
    assert result.event_chain_digest == after["event_chain_digest"]
    assert result.event_chain_digest == recon.tip_event_chain_digest
    assert result.physical_fingerprint == recon.tip_physical_fingerprint
    assert cache_state.physical_fingerprint() == recon.tip_physical_fingerprint
    assert result.life_spent == int(after["life_spent"]) == recon.state.life_spent
    assert int(after["life_spent"]) == int(after["L0"])
    assert result.mass_dfix == int(after["mass_dfix"]) == recon.state.mass_dfix
    assert result.occupied_count == int(after["occupied_count"]) == recon.state.occupied_count
    assert result.iso_count == int(after["iso_count"]) == recon.state.iso_count
    assert result.consumed_ordinary == int(after["consumed_ordinary_dfix"])
    assert result.terminal_disposal == int(after["terminal_disposal_dfix"])
    assert result.terminal_disposal == recon.state.terminal_disposal
    assert after["quarantined"] is False
    assert after["last_snapshot_seq"] == seq


# ---------------------------------------------------------------------------
# Fallback
# ---------------------------------------------------------------------------


def test_latest_invalid_older_valid(service, stone_id, principal, asset):
    _accept_n(service, stone_id, principal, 4)
    storage = InMemoryObjectStorage()
    _publish_at(service, storage, asset, stone_id, 2)
    k_new, _ = _publish_at(service, storage, asset, stone_id, 4)
    # Corrupt newest object permanently.
    bad = _mutate_header(storage.get(k_new).payload, version=SNAPSHOT_FORMAT_VERSION + 9)
    storage._corrupt_payload_for_tests(k_new, bad)
    _clear_cache(service)
    result = _recover(service, storage, asset, stone_id)
    assert result.success
    assert result.outcome == RecoveryOutcome.SUCCESS_FALLBACK_SNAPSHOT
    assert result.snapshot_seq == 2
    assert result.fallback_required is True
    assert result.recovered_seq == 4
    assert any(
        a.seq == 4 and a.permanent_failure for a in result.attempts
    )


def test_latest_missing_older_valid(service, stone_id, principal, asset):
    _accept_n(service, stone_id, principal, 4)
    storage = InMemoryObjectStorage()
    _publish_at(service, storage, asset, stone_id, 2)
    k_new, _ = _publish_at(service, storage, asset, stone_id, 4)
    storage._delete_for_tests(k_new)
    _clear_cache(service)
    result = _recover(service, storage, asset, stone_id)
    assert result.success
    assert result.outcome == RecoveryOutcome.SUCCESS_FALLBACK_SNAPSHOT
    assert result.snapshot_seq == 2
    assert any(
        a.outcome == RecoveryOutcome.SNAPSHOT_OBJECT_MISSING for a in result.attempts
    )


def test_latest_byte_integrity_older_valid(service, stone_id, principal, asset):
    _accept_n(service, stone_id, principal, 3)
    storage = InMemoryObjectStorage()
    _publish_at(service, storage, asset, stone_id, 1)
    k_new, _ = _publish_at(service, storage, asset, stone_id, 3)
    raw = storage.get(k_new).payload
    storage._corrupt_payload_for_tests(k_new, raw[:-1] + bytes([(raw[-1] + 1) % 256]))
    _clear_cache(service)
    result = _recover(service, storage, asset, stone_id)
    assert result.success
    assert result.snapshot_seq == 1
    assert any(
        a.outcome == RecoveryOutcome.SNAPSHOT_BYTE_INTEGRITY_FAILURE
        for a in result.attempts
    )


def test_multiple_invalid_then_valid(service, stone_id, principal, asset):
    _accept_n(service, stone_id, principal, 5)
    storage = InMemoryObjectStorage()
    _publish_at(service, storage, asset, stone_id, 1)
    k2, _ = _publish_at(service, storage, asset, stone_id, 3)
    k3, _ = _publish_at(service, storage, asset, stone_id, 5)
    storage._delete_for_tests(k3)
    bad = _mutate_header(storage.get(k2).payload, magic=b"BADSNP1")
    storage._corrupt_payload_for_tests(k2, bad)
    _clear_cache(service)
    result = _recover(service, storage, asset, stone_id)
    assert result.success
    assert result.snapshot_seq == 1
    assert result.events_replayed == 4
    assert result.fallback_required is True


def test_all_snapshots_unusable_genesis_succeeds(service, stone_id, principal, asset):
    _accept_n(service, stone_id, principal, 3)
    storage = InMemoryObjectStorage()
    k1, _ = _publish_at(service, storage, asset, stone_id, 1)
    k2, _ = _publish_at(service, storage, asset, stone_id, 3)
    storage._delete_for_tests(k1)
    storage._delete_for_tests(k2)
    tip = _pointer(service.dsn, stone_id)
    _clear_cache(service)
    result = _recover(service, storage, asset, stone_id)
    assert result.success
    assert result.outcome == RecoveryOutcome.SUCCESS_GENESIS
    assert result.recovery_source == RecoverySource.GENESIS
    assert result.fallback_required is True
    assert result.recovered_seq == tip["seq"]
    assert result.event_chain_digest == tip["event_chain_digest"]
    assert _pointer(service.dsn, stone_id)["quarantined"] is False


def test_transient_storage_not_permanent(service, stone_id, principal, asset):
    _accept_n(service, stone_id, principal, 2)
    storage = InMemoryObjectStorage()
    _publish_at(service, storage, asset, stone_id, 2)
    storage.force_failure(ObjectStorageFailureError("temporary outage"))
    _clear_cache(service)
    # First candidate fails transiently; genesis still succeeds.
    result = _recover(service, storage, asset, stone_id)
    assert result.success
    assert result.outcome == RecoveryOutcome.SUCCESS_GENESIS
    assert any(
        a.outcome == RecoveryOutcome.TRANSIENT_STORAGE_FAILURE
        and not a.permanent_failure
        for a in result.attempts
    )
    assert result.transient_failures


def test_all_paths_fail_cache_unchanged(service, stone_id, principal, asset, clean_db):
    _accept_n(service, stone_id, principal, 2)
    storage = InMemoryObjectStorage()
    k, _ = _publish_at(service, storage, asset, stone_id, 2)
    storage._delete_for_tests(k)
    # Break authoritative history so genesis also fails.
    with psycopg.connect(clean_db) as conn:
        conn.execute(
            "UPDATE strike_events SET event_chain_digest = %s WHERE stone_id=%s AND seq=1",
            ("0" * 64, stone_id),
        )
        conn.commit()
    sentinel = service.cache.get(stone_id)
    assert sentinel is not None
    before_sv = sentinel.state_version
    result = _recover(service, storage, asset, stone_id)
    assert not result.success
    assert result.outcome == RecoveryOutcome.AUTHORITATIVE_EVENT_CHAIN_FAILURE
    assert result.cache_installed is False
    # Cache either unchanged or quarantined — never an unverified install.
    mem = service.cache.get(stone_id)
    if mem is not None:
        assert mem.state_version == before_sv
    assert result.cache_installed is False


# ---------------------------------------------------------------------------
# Historical / accounting correctness
# ---------------------------------------------------------------------------


def test_tip_significantly_ahead(service, stone_id, principal, asset):
    _accept_n(service, stone_id, principal, 2)
    storage = InMemoryObjectStorage()
    _publish_at(service, storage, asset, stone_id, 2)
    _accept_n(service, stone_id, principal, 8)
    tip = _pointer(service.dsn, stone_id)
    _clear_cache(service)
    result = _recover(service, storage, asset, stone_id)
    assert result.success
    assert result.events_replayed == 8
    assert result.recovered_seq == tip["seq"]
    assert result.event_chain_digest == tip["event_chain_digest"]
    assert result.consumed_ordinary == tip["consumed_ordinary_dfix"]
    assert result.terminal_disposal == tip["terminal_disposal_dfix"]
    assert result.mass_dfix == tip["mass_dfix"]
    assert result.occupied_count == tip["occupied_count"]
    assert result.iso_count == tip["iso_count"]


def test_wrong_identity_rejected(service, stone_id, principal, asset):
    _accept_n(service, stone_id, principal, 2)
    storage = InMemoryObjectStorage()
    key, _ = _publish_at(service, storage, asset, stone_id, 2)
    # Corrupt registry identity so verify fails permanently; older/genesis path.
    with psycopg.connect(service.dsn) as conn:
        conn.execute(
            "UPDATE stone_snapshots SET asset_binary_sha256 = %s WHERE object_key=%s",
            ("a" * 64, key),
        )
        conn.commit()
    _clear_cache(service)
    result = _recover(service, storage, asset, stone_id)
    # Registry mismatch → candidate rejected; genesis should still restore.
    assert result.success
    assert result.outcome == RecoveryOutcome.SUCCESS_GENESIS
    assert any(
        a.outcome
        in {
            RecoveryOutcome.SNAPSHOT_IDENTITY_MISMATCH,
            RecoveryOutcome.HISTORICAL_METADATA_MISMATCH,
            RecoveryOutcome.SNAPSHOT_SEMANTIC_FAILURE,
        }
        for a in result.attempts
    )


def test_snapshot_metadata_not_substituted_for_tip(
    service, stone_id, principal, asset
):
    _accept_n(service, stone_id, principal, 2)
    storage = InMemoryObjectStorage()
    _publish_at(service, storage, asset, stone_id, 2)
    _accept_n(service, stone_id, principal, 3)
    tip = _pointer(service.dsn, stone_id)
    _clear_cache(service)
    result = _recover(service, storage, asset, stone_id)
    assert result.success
    assert result.snapshot_seq == 2
    assert result.recovered_seq == tip["seq"] == 5
    assert result.event_chain_digest == tip["event_chain_digest"]
    assert result.life_spent == tip["life_spent"]


# ---------------------------------------------------------------------------
# Cache / concurrency
# ---------------------------------------------------------------------------


def test_cache_unchanged_on_failure(service, stone_id, principal, asset, clean_db):
    _accept_n(service, stone_id, principal, 1)
    storage = InMemoryObjectStorage()
    k, _ = _publish_at(service, storage, asset, stone_id, 1)
    storage._delete_for_tests(k)
    with psycopg.connect(clean_db) as conn:
        conn.execute("DELETE FROM strike_events WHERE stone_id=%s", (stone_id,))
        conn.commit()
    before = service.cache.get(stone_id)
    assert before is not None
    before_fp = before.physical_fingerprint()
    result = _recover(service, storage, asset, stone_id)
    assert not result.success
    mem = service.cache.get(stone_id)
    if mem is not None:
        assert mem.physical_fingerprint() == before_fp


def test_concurrent_strike_extends_before_install(
    service, stone_id, principal, asset
):
    _accept_n(service, stone_id, principal, 2)
    storage = InMemoryObjectStorage()
    _publish_at(service, storage, asset, stone_id, 2)
    _clear_cache(service)

    barrier = threading.Event()

    def hook():
        barrier.set()
        # Accept one more strike while recovery is at install boundary.
        r = service.process_strike(principal, _req(stone_id, principal))
        assert r.outcome_kind == "accepted"

    result = _recover(service, storage, asset, stone_id, pre_install_hook=hook)
    assert barrier.is_set()
    tip = _pointer(service.dsn, stone_id)
    assert result.success
    assert result.recovered_seq == tip["seq"]
    assert service.cache.get(stone_id).state_version == tip["seq"]


def test_concurrent_recovery_no_cache_regression(
    service, stone_id, principal, asset
):
    _accept_n(service, stone_id, principal, 3)
    storage = InMemoryObjectStorage()
    _publish_at(service, storage, asset, stone_id, 3)
    _clear_cache(service)

    results = []

    def worker():
        results.append(_recover(service, storage, asset, stone_id))

    with ThreadPoolExecutor(max_workers=2) as pool:
        futs = [pool.submit(worker) for _ in range(2)]
        for f in futs:
            f.result()
    assert all(r.success for r in results)
    mem = service.cache.get(stone_id)
    assert mem is not None and mem.state_version == 3


def test_no_transition_lock_during_expensive_work(
    service, stone_id, principal, asset
):
    """Ensure recover does not hold transition_lock across storage get."""
    _accept_n(service, stone_id, principal, 2)
    storage = InMemoryObjectStorage()
    _publish_at(service, storage, asset, stone_id, 2)
    _clear_cache(service)

    held_during_get = []

    orig_get = storage.get

    def wrapped_get(key: str):
        lock = service.cache.transition_lock(stone_id)
        held_during_get.append(lock._is_owned())  # type: ignore[attr-defined]
        return orig_get(key)

    storage.get = wrapped_get  # type: ignore[method-assign]
    result = _recover(service, storage, asset, stone_id)
    assert result.success
    assert held_during_get
    assert all(v is False for v in held_during_get)


def test_install_for_update_precedes_transition_lock(
    service, stone_id, principal, asset, monkeypatch
):
    """Install path records stones FOR UPDATE before transition_lock acquisition."""
    _accept_n(service, stone_id, principal, 1)
    storage = InMemoryObjectStorage()
    _publish_at(service, storage, asset, stone_id, 1)
    _clear_cache(service)

    order: list[str] = []
    real_connect = psycopg.connect
    real_tl = service.cache.transition_lock

    def _is_stones_for_update(query) -> bool:
        text = query if isinstance(query, str) else str(query)
        compact = " ".join(text.split()).upper()
        return "FROM STONES" in compact and "FOR UPDATE" in compact

    class _TrackingCursor:
        def __init__(self, cur):
            self._cur = cur

        def execute(self, query, params=None, **kwargs):
            if _is_stones_for_update(query):
                order.append("for_update")
            if params is None:
                return self._cur.execute(query, **kwargs)
            return self._cur.execute(query, params, **kwargs)

        def __getattr__(self, name):
            return getattr(self._cur, name)

        def __enter__(self):
            self._cur.__enter__()
            return self

        def __exit__(self, *exc):
            return self._cur.__exit__(*exc)

    class _TrackingConnection:
        def __init__(self, conn):
            self._conn = conn

        def cursor(self, *args, **kwargs):
            return _TrackingCursor(self._conn.cursor(*args, **kwargs))

        def execute(self, query, params=None, **kwargs):
            if _is_stones_for_update(query):
                order.append("for_update")
            if params is None:
                return self._conn.execute(query, **kwargs)
            return self._conn.execute(query, params, **kwargs)

        def __getattr__(self, name):
            return getattr(self._conn, name)

        def __enter__(self):
            self._conn.__enter__()
            return self

        def __exit__(self, *exc):
            return self._conn.__exit__(*exc)

    def tracking_connect(*args, **kwargs):
        return _TrackingConnection(real_connect(*args, **kwargs))

    def tracking_transition_lock(sid):
        order.append("transition_lock")
        return real_tl(sid)

    monkeypatch.setattr(psycopg, "connect", tracking_connect)
    # snapshot_recovery imported connect as a module attribute via `import psycopg`
    import persistence.snapshot_recovery as recovery_mod

    monkeypatch.setattr(recovery_mod.psycopg, "connect", tracking_connect)
    service.cache.transition_lock = tracking_transition_lock  # type: ignore

    result = _recover(service, storage, asset, stone_id)
    assert result.success
    assert "for_update" in order
    assert "transition_lock" in order
    assert order.index("for_update") < order.index("transition_lock")


def test_unpublished_storage_object_not_a_candidate(
    service, stone_id, principal, asset
):
    """Object present only in storage (no stone_snapshots row) is never a base."""
    _accept_n(service, stone_id, principal, 2)
    storage = InMemoryObjectStorage()
    cap = service.capture_pinned_state(stone_id, target_seq=2, use_fast_core=False)
    orphan_key = _store_capture(storage, cap)

    ptr = _pointer(service.dsn, stone_id)
    assert ptr["last_snapshot_id"] is None
    assert ptr["last_snapshot_seq"] is None
    with psycopg.connect(service.dsn, row_factory=dict_row) as conn:
        n = conn.execute(
            "SELECT count(*) AS n FROM stone_snapshots WHERE stone_id=%s",
            (stone_id,),
        ).fetchone()["n"]
    assert int(n) == 0

    gets: list[str] = []
    orig_get = storage.get

    def wrapped_get(key: str):
        gets.append(key)
        return orig_get(key)

    storage.get = wrapped_get  # type: ignore[method-assign]
    before_cache = service.cache.get(stone_id)
    assert before_cache is not None
    _clear_cache(service)

    result = _recover(service, storage, asset, stone_id)
    assert result.success
    assert result.outcome == RecoveryOutcome.SUCCESS_GENESIS
    assert result.recovery_source == RecoverySource.GENESIS
    assert result.snapshot_seq is None
    assert result.snapshot_id is None
    assert orphan_key not in gets
    assert gets == []
    assert not any(a.object_key == orphan_key for a in result.attempts)

    after = _pointer(service.dsn, stone_id)
    assert after["last_snapshot_id"] is None
    assert after["last_snapshot_seq"] is None
    with psycopg.connect(service.dsn, row_factory=dict_row) as conn:
        n2 = conn.execute(
            "SELECT count(*) AS n FROM stone_snapshots WHERE stone_id=%s",
            (stone_id,),
        ).fetchone()["n"]
    assert int(n2) == 0


def test_pointer_inconsistency_fails_closed(
    service, stone_id, principal, asset
):
    """Broken last_snapshot_* vs registry fails closed; no genesis concealment."""
    _accept_n(service, stone_id, principal, 2)
    storage = InMemoryObjectStorage()
    _publish_at(service, storage, asset, stone_id, 2)
    before = _pointer(service.dsn, stone_id)
    assert before["last_snapshot_id"] is not None
    assert before["last_snapshot_seq"] == 2

    # Break pointer/registry agreement without violating last_snapshot FK:
    # keep last_snapshot_id pointing at the real row, but lie about seq.
    with psycopg.connect(service.dsn) as conn:
        conn.execute(
            "UPDATE stones SET last_snapshot_seq = %s WHERE stone_id = %s",
            (1, stone_id),
        )
        conn.commit()

    sentinel = service.cache.get(stone_id)
    assert sentinel is not None
    before_fp = sentinel.physical_fingerprint()
    before_sv = sentinel.state_version

    result = _recover(service, storage, asset, stone_id)
    assert not result.success
    assert result.outcome == RecoveryOutcome.POINTER_INCONSISTENCY
    assert result.cache_installed is False
    assert result.recovery_source is None
    assert result.attempts == ()

    mem = service.cache.get(stone_id)
    assert mem is not None
    assert mem.state_version == before_sv
    assert mem.physical_fingerprint() == before_fp

    after = _pointer(service.dsn, stone_id)
    assert after["last_snapshot_id"] == before["last_snapshot_id"]
    assert after["last_snapshot_seq"] == 1
    with psycopg.connect(service.dsn, row_factory=dict_row) as conn:
        rows = conn.execute(
            "SELECT snapshot_id, seq FROM stone_snapshots WHERE stone_id=%s",
            (stone_id,),
        ).fetchall()
    assert len(rows) == 1
    assert int(rows[0]["seq"]) == 2
    assert rows[0]["snapshot_id"] == before["last_snapshot_id"]


def test_cache_anti_regression_blocks_older_recovered_state(
    service, stone_id, principal, asset
):
    """Newer process-local cache entry is not overwritten by a matching tip recover."""
    _accept_n(service, stone_id, principal, 2)
    storage = InMemoryObjectStorage()
    _publish_at(service, storage, asset, stone_id, 2)

    class _NewerCacheState:
        state_version = 99

    service.cache.set(stone_id, _NewerCacheState())  # type: ignore[arg-type]
    assert service.cache.get(stone_id).state_version == 99

    result = _recover(service, storage, asset, stone_id)
    assert not result.success
    assert result.outcome == RecoveryOutcome.CACHE_REGRESSION_BLOCKED
    assert result.cache_installed is False
    assert service.cache.get(stone_id).state_version == 99
    ptr = _pointer(service.dsn, stone_id)
    assert ptr["last_snapshot_seq"] == 2


# ---------------------------------------------------------------------------
# Snapshot pointer vs fingerprint watermark
# ---------------------------------------------------------------------------


def test_recovery_preserves_snapshot_pointer(service, stone_id, principal, asset):
    _accept_n(service, stone_id, principal, 3)
    storage = InMemoryObjectStorage()
    _publish_at(service, storage, asset, stone_id, 2)
    before = _pointer(service.dsn, stone_id)
    _accept_n(service, stone_id, principal, 2)
    _clear_cache(service)
    result = _recover(service, storage, asset, stone_id)
    assert result.success
    after = _pointer(service.dsn, stone_id)
    assert after["last_snapshot_id"] == before["last_snapshot_id"]
    assert after["last_snapshot_seq"] == before["last_snapshot_seq"] == 2
    assert after["seq"] == 5


def test_recovery_advances_watermark_when_behind(
    service, stone_id, principal, asset
):
    _accept_n(service, stone_id, principal, 2)
    storage = InMemoryObjectStorage()
    _publish_at(service, storage, asset, stone_id, 2)
    _accept_n(service, stone_id, principal, 3)
    before = _pointer(service.dsn, stone_id)
    assert before["last_verified_at_seq"] == 2
    assert before["last_snapshot_seq"] == 2
    _clear_cache(service)
    result = _recover(service, storage, asset, stone_id)
    assert result.success
    assert result.watermark_advanced is True
    after = _pointer(service.dsn, stone_id)
    assert after["last_verified_at_seq"] == after["seq"] == 5
    assert after["last_verified_at_state_version"] == 5
    assert after["last_verified_physical_fingerprint"] == result.physical_fingerprint
    assert after["last_snapshot_seq"] == 2


def test_recovery_does_not_regress_watermark(service, stone_id, principal, asset):
    _accept_n(service, stone_id, principal, 4)
    storage = InMemoryObjectStorage()
    _publish_at(service, storage, asset, stone_id, 4)
    # Artificially set watermark ahead of snapshot pointer (allowed distinction).
    tip = _pointer(service.dsn, stone_id)
    with psycopg.connect(service.dsn) as conn:
        conn.execute(
            """
            UPDATE stones SET
              last_verified_at_seq = %s,
              last_verified_at_state_version = %s,
              last_verified_physical_fingerprint = %s
            WHERE stone_id = %s
            """,
            (4, 4, tip["last_verified_physical_fingerprint"], stone_id),
        )
        conn.commit()
    _clear_cache(service)
    result = _recover(service, storage, asset, stone_id)
    assert result.success
    assert result.watermark_advanced is False
    after = _pointer(service.dsn, stone_id)
    assert after["last_verified_at_seq"] == 4
    assert after["last_snapshot_seq"] == 4


def test_recovery_does_not_manufacture_snapshot_row(
    service, stone_id, principal, asset
):
    _accept_n(service, stone_id, principal, 3)
    storage = InMemoryObjectStorage()
    _publish_at(service, storage, asset, stone_id, 1)
    _clear_cache(service)
    result = _recover(service, storage, asset, stone_id)
    assert result.success
    assert result.recovered_seq == 3
    with psycopg.connect(service.dsn, row_factory=dict_row) as conn:
        rows = conn.execute(
            "SELECT seq FROM stone_snapshots WHERE stone_id=%s ORDER BY seq",
            (stone_id,),
        ).fetchall()
    assert [int(r["seq"]) for r in rows] == [1]
    ptr = _pointer(service.dsn, stone_id)
    assert ptr["last_snapshot_seq"] == 1
    assert ptr["last_verified_at_seq"] == 3


def test_pointer_and_watermark_remain_distinct(
    service, stone_id, principal, asset
):
    _accept_n(service, stone_id, principal, 2)
    storage = InMemoryObjectStorage()
    _publish_at(service, storage, asset, stone_id, 2)
    _accept_n(service, stone_id, principal, 4)
    _clear_cache(service)
    result = _recover(service, storage, asset, stone_id)
    assert result.success
    ptr = _pointer(service.dsn, stone_id)
    assert ptr["last_snapshot_seq"] == 2
    assert ptr["last_verified_at_seq"] == 6
    assert ptr["last_snapshot_seq"] != ptr["last_verified_at_seq"]
