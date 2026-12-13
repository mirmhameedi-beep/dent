"""Gate 2.2.5 — snapshot verification and CAS publication (disposable PostgreSQL)."""
from __future__ import annotations

import threading
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import replace

import psycopg
import pytest
from psycopg.rows import dict_row

from persistence.contracts import StrikeRequest
from persistence.object_storage import (
    build_dentsnp1_metadata,
    snapshot_object_key,
)
from persistence.object_storage_memory import InMemoryObjectStorage
from persistence.pinned_capture import export_dentsnp1_from_capture
from persistence.snapshot_publish import (
    PublishStatus,
    SnapshotArtifactError,
    SnapshotByteIntegrityError,
    SnapshotIdentityMismatchError,
    SnapshotObjectMissingError,
    SnapshotSameSeqConflictError,
    SnapshotStorageTransientError,
    publish_verified_snapshot,
    verify_and_publish_snapshot,
    verify_stored_snapshot,
)
from persistence.tests.conftest import face_ray
from physics.constants import SNAPSHOT_FORMAT_VERSION
from physics.state import SNAPSHOT_HEADER_STRUCT, StoneState
from physics.tests.test_dentsnp1_golden_equivalence import (
    build_completed,
    build_concentrated,
    build_distributed,
    build_near_topology,
)


def _req(stone_id, principal) -> StrikeRequest:
    o, d = face_ray()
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
        assert r.outcome_kind == "accepted"


def _store_capture(storage: InMemoryObjectStorage, cap) -> str:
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


def _pointer(dsn: str, stone_id: uuid.UUID) -> dict:
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        return conn.execute(
            """
            SELECT last_snapshot_id, last_snapshot_seq,
                   last_verified_physical_fingerprint,
                   last_verified_at_seq, last_verified_at_state_version,
                   snapshot_schedule_baseline_seq,
                   snapshot_schedule_baseline_life_spent,
                   event_chain_digest, seq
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


# ---------------------------------------------------------------------------
# Verification — valid artifacts
# ---------------------------------------------------------------------------


def test_verify_valid_genesis(service, stone_id, asset):
    storage = InMemoryObjectStorage()
    cap = service.capture_pinned_state(stone_id, target_seq=0, use_fast_core=False)
    key = _store_capture(storage, cap)
    verified = verify_stored_snapshot(
        dsn=service.dsn,
        storage=storage,
        object_key=key,
        asset=asset,
        expected_stone_id=stone_id,
        expected_seq=0,
        use_fast_core=False,
    )
    assert verified.seq == 0
    assert verified.physical_fingerprint == cap.physical_fingerprint
    assert verified.event_chain_digest == cap.event_chain_digest_at_p


def test_verify_valid_ordinary(service, stone_id, principal, asset):
    _accept_n(service, stone_id, principal, 3)
    storage = InMemoryObjectStorage()
    cap = service.capture_pinned_state(stone_id, use_fast_core=False)
    key = _store_capture(storage, cap)
    verified = verify_stored_snapshot(
        dsn=service.dsn,
        storage=storage,
        object_key=key,
        asset=asset,
        expected_stone_id=stone_id,
        expected_seq=3,
        use_fast_core=False,
    )
    assert verified.seq == 3 and not verified.completed


@pytest.mark.parametrize(
    "builder",
    [build_concentrated, build_distributed, build_near_topology],
    ids=["concentrated", "distributed", "near_topology"],
)
def test_verify_physics_fixture_via_export(asset, builder):
    """Stage-1 fixtures verify as DENTSNP1 bytes against from_snapshot invariants."""
    st = builder(asset, use_fast_core=False)
    blob = st.export_snapshot()
    restored = StoneState.from_snapshot(
        blob, asset.hardness_q8, verify_invariants=True, use_fast_core=False
    )
    assert restored.physical_fingerprint() == st.physical_fingerprint()
    assert restored.state_version == st.state_version


def test_verify_completed_snapshot(asset):
    st = build_completed(asset, use_fast_core=False)
    assert st.completed
    blob = st.export_snapshot()
    restored = StoneState.from_snapshot(
        blob, asset.hardness_q8, verify_invariants=True, use_fast_core=False
    )
    assert restored.completed and restored.mass_dfix == 0


# ---------------------------------------------------------------------------
# Verification — invalid artifacts / identity
# ---------------------------------------------------------------------------


def test_verify_missing_object(service, stone_id, asset):
    storage = InMemoryObjectStorage()
    key = snapshot_object_key(stone_id, seq=0, state_version=0)
    with pytest.raises(SnapshotObjectMissingError):
        verify_stored_snapshot(
            dsn=service.dsn,
            storage=storage,
            object_key=key,
            asset=asset,
            expected_stone_id=stone_id,
            expected_seq=0,
            use_fast_core=False,
        )


def test_verify_storage_transient(service, stone_id, asset):
    storage = InMemoryObjectStorage()
    cap = service.capture_pinned_state(stone_id, target_seq=0, use_fast_core=False)
    key = _store_capture(storage, cap)
    from persistence.object_storage import ObjectStorageFailureError

    storage.force_failure(ObjectStorageFailureError("down"))
    with pytest.raises(SnapshotStorageTransientError):
        verify_stored_snapshot(
            dsn=service.dsn,
            storage=storage,
            object_key=key,
            asset=asset,
            expected_stone_id=stone_id,
            expected_seq=0,
            use_fast_core=False,
        )


def test_verify_corrupt_bytes(service, stone_id, asset):
    storage = InMemoryObjectStorage()
    cap = service.capture_pinned_state(stone_id, target_seq=0, use_fast_core=False)
    key = _store_capture(storage, cap)
    got = storage.get(key)
    tampered = bytes(b ^ 1 for b in got.payload)
    storage._corrupt_payload_for_tests(key, tampered)
    with pytest.raises(SnapshotByteIntegrityError):
        verify_stored_snapshot(
            dsn=service.dsn,
            storage=storage,
            object_key=key,
            asset=asset,
            expected_stone_id=stone_id,
            expected_seq=0,
            use_fast_core=False,
        )


def test_verify_wrong_magic(service, stone_id, asset):
    storage = InMemoryObjectStorage()
    cap = service.capture_pinned_state(stone_id, target_seq=0, use_fast_core=False)
    payload = export_dentsnp1_from_capture(cap)
    bad = _mutate_header(payload, magic=b"BADMAGIC")
    key = snapshot_object_key(stone_id, seq=0, state_version=0)
    # Bypass content_sha256 agreement by building metadata from bad bytes.
    meta = build_dentsnp1_metadata(
        stone_id=stone_id, seq=0, state_version=0, payload=bad
    )
    storage.put_if_absent(key, bad, meta)
    with pytest.raises(SnapshotArtifactError):
        verify_stored_snapshot(
            dsn=service.dsn,
            storage=storage,
            object_key=key,
            asset=asset,
            expected_stone_id=stone_id,
            expected_seq=0,
            use_fast_core=False,
        )


def test_verify_wrong_version(service, stone_id, asset):
    storage = InMemoryObjectStorage()
    cap = service.capture_pinned_state(stone_id, target_seq=0, use_fast_core=False)
    payload = export_dentsnp1_from_capture(cap)
    bad = _mutate_header(payload, version=SNAPSHOT_FORMAT_VERSION + 9)
    key = snapshot_object_key(stone_id, seq=0, state_version=0)
    meta = build_dentsnp1_metadata(
        stone_id=stone_id, seq=0, state_version=0, payload=bad
    )
    storage.put_if_absent(key, bad, meta)
    with pytest.raises(SnapshotArtifactError):
        verify_stored_snapshot(
            dsn=service.dsn,
            storage=storage,
            object_key=key,
            asset=asset,
            expected_stone_id=stone_id,
            expected_seq=0,
            use_fast_core=False,
        )


def test_verify_truncated_artifact(service, stone_id, asset):
    storage = InMemoryObjectStorage()
    cap = service.capture_pinned_state(stone_id, target_seq=0, use_fast_core=False)
    payload = export_dentsnp1_from_capture(cap)[:40]
    key = snapshot_object_key(stone_id, seq=0, state_version=0)
    meta = build_dentsnp1_metadata(
        stone_id=stone_id, seq=0, state_version=0, payload=payload
    )
    storage.put_if_absent(key, payload, meta)
    with pytest.raises(SnapshotArtifactError):
        verify_stored_snapshot(
            dsn=service.dsn,
            storage=storage,
            object_key=key,
            asset=asset,
            expected_stone_id=stone_id,
            expected_seq=0,
            use_fast_core=False,
        )


def test_verify_payload_checksum_failure(service, stone_id, asset):
    storage = InMemoryObjectStorage()
    cap = service.capture_pinned_state(stone_id, target_seq=0, use_fast_core=False)
    payload = export_dentsnp1_from_capture(cap)
    bad = _mutate_header(payload, payload_sha256=b"\x00" * 32)
    key = snapshot_object_key(stone_id, seq=0, state_version=0)
    meta = build_dentsnp1_metadata(
        stone_id=stone_id, seq=0, state_version=0, payload=bad
    )
    storage.put_if_absent(key, bad, meta)
    with pytest.raises(SnapshotArtifactError):
        verify_stored_snapshot(
            dsn=service.dsn,
            storage=storage,
            object_key=key,
            asset=asset,
            expected_stone_id=stone_id,
            expected_seq=0,
            use_fast_core=False,
        )


def test_verify_wrong_stone_identity(service, stone_id, asset):
    storage = InMemoryObjectStorage()
    cap = service.capture_pinned_state(stone_id, target_seq=0, use_fast_core=False)
    key = _store_capture(storage, cap)
    other = uuid.uuid4()
    with pytest.raises((SnapshotByteIntegrityError, SnapshotIdentityMismatchError)):
        verify_stored_snapshot(
            dsn=service.dsn,
            storage=storage,
            object_key=key,
            asset=asset,
            expected_stone_id=other,
            expected_seq=0,
            use_fast_core=False,
        )


def test_verify_wrong_sequence(service, stone_id, principal, asset):
    _accept_n(service, stone_id, principal, 2)
    storage = InMemoryObjectStorage()
    cap = service.capture_pinned_state(stone_id, target_seq=2, use_fast_core=False)
    key = _store_capture(storage, cap)
    with pytest.raises((SnapshotByteIntegrityError, SnapshotIdentityMismatchError)):
        verify_stored_snapshot(
            dsn=service.dsn,
            storage=storage,
            object_key=key,
            asset=asset,
            expected_stone_id=stone_id,
            expected_seq=1,
            use_fast_core=False,
        )


def test_verify_invalid_completed_flag(service, stone_id, asset):
    storage = InMemoryObjectStorage()
    cap = service.capture_pinned_state(stone_id, target_seq=0, use_fast_core=False)
    payload = export_dentsnp1_from_capture(cap)
    bad = _mutate_header(payload, completed_u8=2)
    key = snapshot_object_key(stone_id, seq=0, state_version=0)
    meta = build_dentsnp1_metadata(
        stone_id=stone_id, seq=0, state_version=0, payload=bad
    )
    storage.put_if_absent(key, bad, meta)
    with pytest.raises(SnapshotArtifactError):
        verify_stored_snapshot(
            dsn=service.dsn,
            storage=storage,
            object_key=key,
            asset=asset,
            expected_stone_id=stone_id,
            expected_seq=0,
            use_fast_core=False,
        )


def test_verify_engine_mismatch(service, stone_id, asset):
    storage = InMemoryObjectStorage()
    cap = service.capture_pinned_state(stone_id, target_seq=0, use_fast_core=False)
    key = _store_capture(storage, cap)
    with pytest.raises(SnapshotIdentityMismatchError):
        verify_stored_snapshot(
            dsn=service.dsn,
            storage=storage,
            object_key=key,
            asset=asset,
            expected_stone_id=stone_id,
            expected_seq=0,
            expected_engine_version="not-the-engine",
            use_fast_core=False,
        )


# ---------------------------------------------------------------------------
# Historical correctness
# ---------------------------------------------------------------------------


def test_verify_historical_while_tip_advanced(service, stone_id, principal, asset, clean_db):
    _accept_n(service, stone_id, principal, 5)
    storage = InMemoryObjectStorage()
    cap = service.capture_pinned_state(stone_id, target_seq=2, use_fast_core=False)
    key = _store_capture(storage, cap)
    tip = _pointer(clean_db, stone_id)
    assert tip["seq"] == 5
    assert tip["event_chain_digest"] != cap.event_chain_digest_at_p

    verified = verify_stored_snapshot(
        dsn=service.dsn,
        storage=storage,
        object_key=key,
        asset=asset,
        expected_stone_id=stone_id,
        expected_seq=2,
        use_fast_core=False,
    )
    assert verified.event_chain_digest == cap.event_chain_digest_at_p
    assert verified.event_chain_digest != tip["event_chain_digest"]
    # Shared cache still at tip — reconstruction must not install historical state.
    mem = service.cache.get(stone_id)
    assert mem is not None and mem.state_version == 5


# ---------------------------------------------------------------------------
# CAS publication
# ---------------------------------------------------------------------------


def test_publish_success_and_idempotent(service, stone_id, principal, asset, clean_db):
    _accept_n(service, stone_id, principal, 2)
    storage = InMemoryObjectStorage()
    cap = service.capture_pinned_state(stone_id, use_fast_core=False)
    key = _store_capture(storage, cap)
    before = _pointer(clean_db, stone_id)
    assert before["last_snapshot_id"] is None

    r1 = verify_and_publish_snapshot(
        dsn=service.dsn,
        storage=storage,
        object_key=key,
        asset=asset,
        expected_stone_id=stone_id,
        expected_seq=2,
        use_fast_core=False,
    )
    assert r1.status == PublishStatus.PUBLISHED
    mid = _pointer(clean_db, stone_id)
    assert mid["last_snapshot_seq"] == 2
    assert mid["last_verified_at_seq"] == mid["last_verified_at_state_version"] == 2
    assert mid["last_verified_physical_fingerprint"] == r1.physical_fingerprint
    assert mid["snapshot_schedule_baseline_seq"] == 2

    r2 = verify_and_publish_snapshot(
        dsn=service.dsn,
        storage=storage,
        object_key=key,
        asset=asset,
        expected_stone_id=stone_id,
        expected_seq=2,
        use_fast_core=False,
    )
    assert r2.status == PublishStatus.IDEMPOTENT
    assert r2.snapshot_id == r1.snapshot_id
    after = _pointer(clean_db, stone_id)
    assert after["last_snapshot_seq"] == 2


def test_publish_same_seq_conflict(service, stone_id, principal, asset, clean_db):
    _accept_n(service, stone_id, principal, 1)
    storage = InMemoryObjectStorage()
    cap = service.capture_pinned_state(stone_id, use_fast_core=False)
    key = _store_capture(storage, cap)
    verify_and_publish_snapshot(
        dsn=service.dsn,
        storage=storage,
        object_key=key,
        asset=asset,
        expected_stone_id=stone_id,
        expected_seq=1,
        use_fast_core=False,
    )
    # Forge a different verified candidate claiming same seq (bypass storage).
    candidate = verify_stored_snapshot(
        dsn=service.dsn,
        storage=storage,
        object_key=key,
        asset=asset,
        expected_stone_id=stone_id,
        expected_seq=1,
        use_fast_core=False,
    )
    forged = replace(
        candidate,
        content_sha256="0" * 64,
        physical_fingerprint="1" * 64,
    )
    with psycopg.connect(clean_db) as conn:
        with pytest.raises(SnapshotSameSeqConflictError):
            publish_verified_snapshot(conn, forged)
        conn.rollback()
    assert _pointer(clean_db, stone_id)["last_snapshot_seq"] == 1


def test_older_candidate_superseded(service, stone_id, principal, asset, clean_db):
    _accept_n(service, stone_id, principal, 4)
    storage = InMemoryObjectStorage()
    older = service.capture_pinned_state(stone_id, target_seq=2, use_fast_core=False)
    newer = service.capture_pinned_state(stone_id, target_seq=4, use_fast_core=False)
    k_old = _store_capture(storage, older)
    k_new = _store_capture(storage, newer)

    verify_and_publish_snapshot(
        dsn=service.dsn,
        storage=storage,
        object_key=k_new,
        asset=asset,
        expected_stone_id=stone_id,
        expected_seq=4,
        use_fast_core=False,
    )
    result = verify_and_publish_snapshot(
        dsn=service.dsn,
        storage=storage,
        object_key=k_old,
        asset=asset,
        expected_stone_id=stone_id,
        expected_seq=2,
        use_fast_core=False,
    )
    assert result.status == PublishStatus.SUPERSEDED
    assert result.superseded_by_seq == 4
    assert _pointer(clean_db, stone_id)["last_snapshot_seq"] == 4


def test_newer_after_older_advances(service, stone_id, principal, asset, clean_db):
    _accept_n(service, stone_id, principal, 4)
    storage = InMemoryObjectStorage()
    older = service.capture_pinned_state(stone_id, target_seq=2, use_fast_core=False)
    newer = service.capture_pinned_state(stone_id, target_seq=4, use_fast_core=False)
    k_old = _store_capture(storage, older)
    k_new = _store_capture(storage, newer)
    verify_and_publish_snapshot(
        dsn=service.dsn,
        storage=storage,
        object_key=k_old,
        asset=asset,
        expected_stone_id=stone_id,
        expected_seq=2,
        use_fast_core=False,
    )
    r = verify_and_publish_snapshot(
        dsn=service.dsn,
        storage=storage,
        object_key=k_new,
        asset=asset,
        expected_stone_id=stone_id,
        expected_seq=4,
        use_fast_core=False,
    )
    assert r.status == PublishStatus.PUBLISHED
    assert _pointer(clean_db, stone_id)["last_snapshot_seq"] == 4


def test_concurrent_out_of_order_publish(service, stone_id, principal, asset, clean_db):
    _accept_n(service, stone_id, principal, 5)
    storage = InMemoryObjectStorage()
    c2 = service.capture_pinned_state(stone_id, target_seq=2, use_fast_core=False)
    c5 = service.capture_pinned_state(stone_id, target_seq=5, use_fast_core=False)
    k2 = _store_capture(storage, c2)
    k5 = _store_capture(storage, c5)
    v2 = verify_stored_snapshot(
        dsn=service.dsn,
        storage=storage,
        object_key=k2,
        asset=asset,
        expected_stone_id=stone_id,
        expected_seq=2,
        use_fast_core=False,
    )
    v5 = verify_stored_snapshot(
        dsn=service.dsn,
        storage=storage,
        object_key=k5,
        asset=asset,
        expected_stone_id=stone_id,
        expected_seq=5,
        use_fast_core=False,
    )
    barrier = threading.Barrier(2)
    outcomes: list[PublishStatus] = []

    def pub(candidate):
        barrier.wait(timeout=10)
        with psycopg.connect(clean_db) as conn:
            r = publish_verified_snapshot(conn, candidate)
            conn.commit()
            outcomes.append(r.status)

    with ThreadPoolExecutor(max_workers=2) as pool:
        futs = [pool.submit(pub, v5), pool.submit(pub, v2)]
        for f in as_completed(futs):
            f.result(timeout=60)

    ptr = _pointer(clean_db, stone_id)
    assert ptr["last_snapshot_seq"] == 5
    assert PublishStatus.PUBLISHED in outcomes
    # Older may publish first then be advanced over, or return SUPERSEDED —
    # either way the durable pointer must not remain at 2.
    with psycopg.connect(clean_db, row_factory=dict_row) as conn:
        snap = conn.execute(
            "SELECT seq FROM stone_snapshots WHERE snapshot_id=%s",
            (ptr["last_snapshot_id"],),
        ).fetchone()
    assert snap["seq"] == 5


def test_concurrent_same_seq_identical(service, stone_id, principal, asset, clean_db):
    _accept_n(service, stone_id, principal, 1)
    storage = InMemoryObjectStorage()
    cap = service.capture_pinned_state(stone_id, use_fast_core=False)
    key = _store_capture(storage, cap)
    candidate = verify_stored_snapshot(
        dsn=service.dsn,
        storage=storage,
        object_key=key,
        asset=asset,
        expected_stone_id=stone_id,
        expected_seq=1,
        use_fast_core=False,
    )
    barrier = threading.Barrier(4)
    results = []

    def worker():
        barrier.wait(timeout=10)
        with psycopg.connect(clean_db) as conn:
            r = publish_verified_snapshot(conn, candidate)
            conn.commit()
            results.append(r)

    with ThreadPoolExecutor(max_workers=4) as pool:
        futs = [pool.submit(worker) for _ in range(4)]
        for f in futs:
            f.result(timeout=60)
    assert sum(1 for r in results if r.status == PublishStatus.PUBLISHED) == 1
    assert sum(1 for r in results if r.status == PublishStatus.IDEMPOTENT) == 3
    assert len({r.snapshot_id for r in results}) == 1


def test_concurrent_conflicting_same_seq_exactly_one_wins(service, stone_id, principal, asset, clean_db):
    """Two different artifacts racing for the same sequence: one is published, the other refused."""
    _accept_n(service, stone_id, principal, 1)
    storage = InMemoryObjectStorage()
    cap = service.capture_pinned_state(stone_id, use_fast_core=False)
    key = _store_capture(storage, cap)
    real = verify_stored_snapshot(
        dsn=service.dsn,
        storage=storage,
        object_key=key,
        asset=asset,
        expected_stone_id=stone_id,
        expected_seq=1,
        use_fast_core=False,
    )
    variants = [
        replace(real, content_sha256="a" * 64, physical_fingerprint="b" * 64),
        replace(real, content_sha256="c" * 64, physical_fingerprint="d" * 64),
    ]
    barrier = threading.Barrier(6)
    outcomes: list[tuple[int, str]] = []  # (variant index, "PUBLISHED" | "IDEMPOTENT" | "CONFLICT")

    def worker(i: int):
        barrier.wait(timeout=10)
        with psycopg.connect(clean_db) as conn:
            try:
                r = publish_verified_snapshot(conn, variants[i % 2])
                conn.commit()
                outcomes.append((i % 2, r.status.name))
            except SnapshotSameSeqConflictError:
                conn.rollback()
                outcomes.append((i % 2, "CONFLICT"))

    with ThreadPoolExecutor(max_workers=6) as pool:
        for f in [pool.submit(worker, i) for i in range(6)]:
            f.result(timeout=60)

    assert len(outcomes) == 6
    published = [o for o in outcomes if o[1] == "PUBLISHED"]
    assert len(published) == 1  # never two writers for one sequence
    winner = published[0][0]
    for variant, status in outcomes:
        # the winning artifact's repeats are idempotent; the other artifact is always refused
        assert status in (("PUBLISHED", "IDEMPOTENT") if variant == winner else ("CONFLICT",))
    pointer = _pointer(clean_db, stone_id)
    assert pointer["last_snapshot_seq"] == 1
    assert pointer["last_verified_physical_fingerprint"] == variants[winner].physical_fingerprint


def test_failed_verification_leaves_pointer_unchanged(
    service, stone_id, principal, asset, clean_db
):
    _accept_n(service, stone_id, principal, 1)
    before = _pointer(clean_db, stone_id)
    storage = InMemoryObjectStorage()
    key = snapshot_object_key(stone_id, seq=1, state_version=1)
    with pytest.raises(SnapshotObjectMissingError):
        verify_and_publish_snapshot(
            dsn=service.dsn,
            storage=storage,
            object_key=key,
            asset=asset,
            expected_stone_id=stone_id,
            expected_seq=1,
            use_fast_core=False,
        )
    after = _pointer(clean_db, stone_id)
    assert after["last_snapshot_id"] == before["last_snapshot_id"]
    assert after["last_snapshot_seq"] == before["last_snapshot_seq"]
    assert after["last_verified_at_seq"] == before["last_verified_at_seq"]


def test_db_failure_no_partial_pointer(service, stone_id, principal, asset, clean_db):
    _accept_n(service, stone_id, principal, 1)
    storage = InMemoryObjectStorage()
    cap = service.capture_pinned_state(stone_id, use_fast_core=False)
    key = _store_capture(storage, cap)
    candidate = verify_stored_snapshot(
        dsn=service.dsn,
        storage=storage,
        object_key=key,
        asset=asset,
        expected_stone_id=stone_id,
        expected_seq=1,
        use_fast_core=False,
    )
    with psycopg.connect(clean_db) as conn:
        publish_verified_snapshot(conn, candidate)
        conn.rollback()
    ptr = _pointer(clean_db, stone_id)
    assert ptr["last_snapshot_id"] is None
    assert ptr["last_snapshot_seq"] is None


def test_last_verified_fields_consistent(service, stone_id, principal, asset, clean_db):
    _accept_n(service, stone_id, principal, 3)
    storage = InMemoryObjectStorage()
    for seq in (1, 3):
        cap = service.capture_pinned_state(stone_id, target_seq=seq, use_fast_core=False)
        key = _store_capture(storage, cap)
        verify_and_publish_snapshot(
            dsn=service.dsn,
            storage=storage,
            object_key=key,
            asset=asset,
            expected_stone_id=stone_id,
            expected_seq=seq,
            use_fast_core=False,
        )
        ptr = _pointer(clean_db, stone_id)
        assert ptr["last_snapshot_seq"] == seq
        assert ptr["last_verified_at_seq"] == ptr["last_verified_at_state_version"]
        assert ptr["last_verified_at_seq"] >= seq
        assert ptr["last_verified_physical_fingerprint"]
        assert len(ptr["last_verified_physical_fingerprint"]) == 64
