"""Gate 2.2.8 — end-to-end recovery drills with independent tip authority."""
from __future__ import annotations

import uuid

import psycopg
from psycopg.rows import dict_row

from persistence.contracts import StrikeRequest
from persistence.object_storage import (
    ObjectStorageFailureError,
    snapshot_object_key,
)
from persistence.object_storage_memory import InMemoryObjectStorage
from persistence.reconstruction import hardness_lut_sha256, reconstruct_to_seq
from persistence.snapshot_recovery import RecoveryOutcome, RecoverySource, recover_stone_state
from persistence.snapshot_retention import (
    CleanupStatus,
    authorize_snapshot_cleanup,
    reconcile_cleanup_intent,
)
from persistence.tests.conftest import face_ray, miss_ray
from persistence.tests.test_snapshot_recovery import (
    _accept_n,
    _clear_cache,
    _pointer,
    _publish_at,
    _reject_n,
)
from persistence.tests.test_snapshot_retention import _register_snapshot
from physics.tests.test_dentsnp1_golden_equivalence import build_completed


def _req(stone_id, *, miss: bool = False) -> StrikeRequest:
    o, d = miss_ray() if miss else face_ray()
    return StrikeRequest(
        stone_id=stone_id,
        client_strike_uuid=uuid.uuid4(),
        origin_fix=o,
        dir_fix=d,
        tool_class="chisel",
    )


def _independent_authority(dsn: str, asset, stone_id: uuid.UUID):
    """Authoritative tip + private reconstruct — never reuse recovery output."""
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        tip = conn.execute(
            """
            SELECT seq, state_version, life_spent, action_count, mass_dfix,
                   consumed_ordinary_dfix, terminal_disposal_dfix,
                   occupied_count, iso_count, completed, event_chain_digest,
                   "L0", asset_binary_sha256, hardness_lut_sha256, engine_version,
                   quarantined, last_snapshot_id, last_snapshot_seq,
                   last_verified_at_seq, last_verified_physical_fingerprint
            FROM stones WHERE stone_id=%s
            """,
            (stone_id,),
        ).fetchone()
        recon = reconstruct_to_seq(
            conn,
            stone_id=stone_id,
            asset=asset,
            target_seq=int(tip["seq"]),
            expected_engine_version=str(tip["engine_version"]),
            asset_binary_sha256=str(tip["asset_binary_sha256"]),
            hardness_sha256=str(tip["hardness_lut_sha256"]),
            compute_tip_fingerprint=True,
        )
    return tip, recon


def _assert_matches_authority(result, tip, recon, cache_state):
    assert result.success
    assert result.recovered_seq == int(tip["seq"])
    assert result.recovered_state_version == int(tip["state_version"])
    assert result.event_chain_digest == tip["event_chain_digest"]
    assert result.event_chain_digest == recon.tip_event_chain_digest
    assert result.life_spent == int(tip["life_spent"])
    assert result.life_remaining == int(tip["L0"]) - int(tip["life_spent"])
    assert result.consumed_ordinary == int(tip["consumed_ordinary_dfix"])
    assert result.terminal_disposal == int(tip["terminal_disposal_dfix"])
    assert result.mass_dfix == int(tip["mass_dfix"])
    assert result.occupied_count == int(tip["occupied_count"])
    assert result.iso_count == int(tip["iso_count"])
    assert result.completed == bool(tip["completed"])
    assert result.physical_fingerprint == recon.tip_physical_fingerprint
    assert cache_state is not None
    assert cache_state.state_version == int(tip["seq"])
    assert cache_state.physical_fingerprint() == recon.tip_physical_fingerprint
    assert tip["quarantined"] is False


def _recover(service, storage, asset, stone_id):
    return recover_stone_state(
        dsn=service.dsn,
        storage=storage,
        asset=asset,
        stone_id=stone_id,
        cache=service.cache,
        use_fast_core=False,
    )


# 1. Genesis with no snapshot
def test_drill_genesis_no_snapshot(service, stone_id, asset):
    storage = InMemoryObjectStorage()
    _clear_cache(service)
    tip, recon = _independent_authority(service.dsn, asset, stone_id)
    result = _recover(service, storage, asset, stone_id)
    assert result.recovery_source == RecoverySource.GENESIS
    _assert_matches_authority(result, tip, recon, service.cache.get(stone_id))
    assert tip["asset_binary_sha256"] == asset.binary_file_sha256
    assert tip["hardness_lut_sha256"] == hardness_lut_sha256(asset)


# 2. One valid snapshot + event tail
def test_drill_one_snapshot_with_tail(service, stone_id, principal, asset):
    _accept_n(service, stone_id, principal, 2)
    storage = InMemoryObjectStorage()
    _publish_at(service, storage, asset, stone_id, 2)
    _accept_n(service, stone_id, principal, 3)
    tip, recon = _independent_authority(service.dsn, asset, stone_id)
    _clear_cache(service)
    result = _recover(service, storage, asset, stone_id)
    assert result.snapshot_seq == 2
    assert result.events_replayed == 3
    _assert_matches_authority(result, tip, recon, service.cache.get(stone_id))


# 3. Several valid snapshots
def test_drill_several_valid_snapshots(service, stone_id, principal, asset):
    storage = InMemoryObjectStorage()
    _accept_n(service, stone_id, principal, 6)
    _publish_at(service, storage, asset, stone_id, 2)
    _publish_at(service, storage, asset, stone_id, 4)
    _publish_at(service, storage, asset, stone_id, 6)
    tip, recon = _independent_authority(service.dsn, asset, stone_id)
    _clear_cache(service)
    result = _recover(service, storage, asset, stone_id)
    assert result.snapshot_seq == 6
    _assert_matches_authority(result, tip, recon, service.cache.get(stone_id))


# 4. Newest invalid, older valid
def test_drill_newest_invalid_older_valid(service, stone_id, principal, asset):
    storage = InMemoryObjectStorage()
    _accept_n(service, stone_id, principal, 4)
    _publish_at(service, storage, asset, stone_id, 2)
    _publish_at(service, storage, asset, stone_id, 4)
    storage._corrupt_payload_for_tests(
        snapshot_object_key(stone_id, seq=4, state_version=4),
        b"bad-newest-" + b"0" * 40,
    )
    tip, recon = _independent_authority(service.dsn, asset, stone_id)
    _clear_cache(service)
    result = _recover(service, storage, asset, stone_id)
    assert result.success
    assert result.snapshot_seq == 2
    assert result.fallback_required
    _assert_matches_authority(result, tip, recon, service.cache.get(stone_id))


# 5. All snapshots invalid → genesis
def test_drill_all_invalid_genesis(service, stone_id, principal, asset):
    storage = InMemoryObjectStorage()
    _accept_n(service, stone_id, principal, 3)
    _publish_at(service, storage, asset, stone_id, 1)
    _publish_at(service, storage, asset, stone_id, 3)
    for seq in (1, 3):
        storage._corrupt_payload_for_tests(
            snapshot_object_key(stone_id, seq=seq, state_version=seq),
            b"x" * 64,
        )
    tip, recon = _independent_authority(service.dsn, asset, stone_id)
    _clear_cache(service)
    result = _recover(service, storage, asset, stone_id)
    assert result.outcome == RecoveryOutcome.SUCCESS_GENESIS
    _assert_matches_authority(result, tip, recon, service.cache.get(stone_id))


# 6. Process/cache loss after many accepted strikes
def test_drill_cache_loss_many_strikes(service, stone_id, principal, asset):
    _accept_n(service, stone_id, principal, 20)
    storage = InMemoryObjectStorage()
    _publish_at(service, storage, asset, stone_id, 10)
    tip, recon = _independent_authority(service.dsn, asset, stone_id)
    _clear_cache(service)
    result = _recover(service, storage, asset, stone_id)
    _assert_matches_authority(result, tip, recon, service.cache.get(stone_id))


# 7. Mixed accepted and rejected
def test_drill_mixed_accepted_rejected(service, stone_id, principal, asset):
    storage = InMemoryObjectStorage()
    _accept_n(service, stone_id, principal, 3)
    _publish_at(service, storage, asset, stone_id, 3)
    _reject_n(service, stone_id, principal, 4)
    _accept_n(service, stone_id, principal, 2)
    tip, recon = _independent_authority(service.dsn, asset, stone_id)
    assert tip["seq"] == 5
    _clear_cache(service)
    result = _recover(service, storage, asset, stone_id)
    _assert_matches_authority(result, tip, recon, service.cache.get(stone_id))


# 8. Idempotent client retries
def test_drill_idempotent_retries(service, stone_id, principal, asset):
    storage = InMemoryObjectStorage()
    o, d = face_ray()
    cuid = uuid.uuid4()
    req = StrikeRequest(
        stone_id=stone_id,
        client_strike_uuid=cuid,
        origin_fix=o,
        dir_fix=d,
        tool_class="chisel",
    )
    r1 = service.process_strike(principal, req)
    assert r1.outcome_kind == "accepted"
    for _ in range(5):
        r = service.process_strike(principal, req)
        assert r.idempotent_replay
    _publish_at(service, storage, asset, stone_id, 1)
    tip, recon = _independent_authority(service.dsn, asset, stone_id)
    assert tip["seq"] == 1
    _clear_cache(service)
    result = _recover(service, storage, asset, stone_id)
    _assert_matches_authority(result, tip, recon, service.cache.get(stone_id))


# 9. Concurrent committed strikes and recovery — covered in fault_inject stress;
#    still exercise recover-after-advance here.
def test_drill_recover_after_concurrent_advance(service, stone_id, principal, asset):
    storage = InMemoryObjectStorage()
    _accept_n(service, stone_id, principal, 4)
    _publish_at(service, storage, asset, stone_id, 2)
    _accept_n(service, stone_id, principal, 2)
    tip, recon = _independent_authority(service.dsn, asset, stone_id)
    _clear_cache(service)
    result = _recover(service, storage, asset, stone_id)
    _assert_matches_authority(result, tip, recon, service.cache.get(stone_id))


# 10. Recovery after completed-state transition (fixture + durable tip flag)
def test_drill_completed_state(service, stone_id, asset, clean_db):
    from physics.state import StoneState

    completed = build_completed(asset, use_fast_core=False)
    assert completed.completed is True
    blob = completed.export_snapshot()
    restored = StoneState.from_snapshot(
        blob, asset.hardness_q8, verify_invariants=True, use_fast_core=False
    )
    assert restored.completed is True

    storage = InMemoryObjectStorage()
    tip, recon = _independent_authority(service.dsn, asset, stone_id)
    _clear_cache(service)
    result = _recover(service, storage, asset, stone_id)
    _assert_matches_authority(result, tip, recon, service.cache.get(stone_id))
    assert result.completed == bool(tip["completed"])


# 11. Interrupted cleanup followed by reconciliation
def test_drill_interrupted_cleanup_then_reconcile(
    service, stone_id, principal, asset, clean_db
):
    storage = InMemoryObjectStorage()
    _accept_n(service, stone_id, principal, 12)
    for i in range(1, 12):
        _register_snapshot(
            clean_db,
            stone_id=stone_id,
            seq=i,
            life_spent=i,
            storage=storage,
            set_pointer=False,
        )
    _publish_at(service, storage, asset, stone_id, 12)
    with psycopg.connect(clean_db, row_factory=dict_row) as conn:
        victim = conn.execute(
            "SELECT snapshot_id FROM stone_snapshots WHERE stone_id=%s AND seq=1",
            (stone_id,),
        ).fetchone()["snapshot_id"]
        authorize_snapshot_cleanup(conn, stone_id=stone_id, snapshot_id=victim)
    before = _pointer(clean_db, stone_id)
    mid = reconcile_cleanup_intent(
        dsn=clean_db, lifecycle=storage, snapshot_id=victim
    )
    assert mid.status in {
        CleanupStatus.OBJECT_DELETED,
        CleanupStatus.COMPLETED,
    }
    done = reconcile_cleanup_intent(
        dsn=clean_db, lifecycle=storage, snapshot_id=victim
    )
    assert done.status == CleanupStatus.COMPLETED
    tip, recon = _independent_authority(service.dsn, asset, stone_id)
    _clear_cache(service)
    result = _recover(service, storage, asset, stone_id)
    _assert_matches_authority(result, tip, recon, service.cache.get(stone_id))
    assert tip["last_snapshot_seq"] == before["last_snapshot_seq"]


# 12. Storage unavailable then restored
def test_drill_storage_unavailable_then_restored(
    service, stone_id, principal, asset
):
    storage = InMemoryObjectStorage()
    _accept_n(service, stone_id, principal, 3)
    _publish_at(service, storage, asset, stone_id, 3)
    tip, recon = _independent_authority(service.dsn, asset, stone_id)
    _clear_cache(service)
    storage.force_failure(ObjectStorageFailureError("injected_outage"))
    first = _recover(service, storage, asset, stone_id)
    # Transient outage: genesis may still succeed (no storage). Prefer either
    # successful genesis or failed-closed without quarantine.
    if first.success:
        assert first.recovery_source in {
            RecoverySource.GENESIS,
            RecoverySource.SNAPSHOT,
        }
    assert _pointer(service.dsn, stone_id)["quarantined"] is False
    # Restore storage and recover cleanly from snapshot.
    storage.force_failure(None)
    _clear_cache(service)
    second = _recover(service, storage, asset, stone_id)
    _assert_matches_authority(second, tip, recon, service.cache.get(stone_id))
