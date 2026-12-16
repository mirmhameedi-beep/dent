"""Gate 2.2.8 — fault injection across snapshot pipeline boundaries."""
from __future__ import annotations

import threading
import uuid
from concurrent.futures import ThreadPoolExecutor

import psycopg
import pytest
from psycopg.rows import dict_row

from persistence.contracts import StrikeRequest
from persistence.object_storage import (
    ObjectStorageFailureError,
    build_dentsnp1_metadata,
    snapshot_object_key,
)
from persistence.object_storage_memory import InMemoryObjectStorage
from persistence.snapshot_publish import (
    PublishStatus,
    publish_verified_snapshot,
    verify_and_publish_snapshot,
    verify_stored_snapshot,
)
from persistence.snapshot_recovery import (
    RecoveryOutcome,
    RecoveryProcessInterrupt,
    recover_stone_state,
)
from persistence.snapshot_retention import (
    CleanupStatus,
    authorize_snapshot_cleanup,
    cleanup_snapshot,
    execute_authorized_object_delete,
    reconcile_cleanup_intent,
)
from persistence.tests.conftest import face_ray, miss_ray
from persistence.tests.test_snapshot_recovery import (
    _accept_n,
    _clear_cache,
    _pointer,
    _publish_at,
    _store_capture,
)
from persistence.tests.test_snapshot_retention import _register_snapshot


def _req(stone_id, principal, *, miss: bool = False) -> StrikeRequest:
    o, d = miss_ray() if miss else face_ray()
    return StrikeRequest(
        stone_id=stone_id,
        client_strike_uuid=uuid.uuid4(),
        origin_fix=o,
        dir_fix=d,
        tool_class="chisel",
    )


# ---------------------------------------------------------------------------
# A. Strike durability cross-checks (reuse hooks; classify failure kinds)
# ---------------------------------------------------------------------------


def test_uncommitted_strike_absent_from_history(service, principal, stone_id, clean_db):
    """Failure class: database transaction failure — rolled back, not corruption."""
    service.fail_before_commit = True
    with pytest.raises(RuntimeError, match="injected_fail_before_commit"):
        service.process_strike(principal, _req(stone_id, principal))
    service.fail_before_commit = False
    tip = _pointer(clean_db, stone_id)
    assert tip["seq"] == 0
    with psycopg.connect(clean_db) as conn:
        n = conn.execute(
            "SELECT count(*)::int FROM strike_events WHERE stone_id=%s",
            (stone_id,),
        ).fetchone()[0]
    assert n == 0
    assert service.cache.get(stone_id) is None or service.cache.get(stone_id).state_version == 0


def test_committed_strike_survives_cache_loss(service, principal, stone_id, asset, clean_db):
    """Failure class: recoverable process interruption after durable commit."""
    r = service.process_strike(principal, _req(stone_id, principal))
    assert r.outcome_kind == "accepted"
    _clear_cache(service)
    storage = InMemoryObjectStorage()
    result = recover_stone_state(
        dsn=clean_db,
        storage=storage,
        asset=asset,
        stone_id=stone_id,
        cache=service.cache,
        use_fast_core=False,
    )
    assert result.success
    tip = _pointer(clean_db, stone_id)
    assert tip["seq"] == 1
    assert service.cache.get(stone_id).state_version == 1


def test_lost_commit_ack_idempotent_retry(service, principal, stone_id, clean_db):
    """Failure class: recoverable process interruption — COMMIT durable, ack lost."""
    cuid = uuid.uuid4()
    o, d = face_ray()
    req = StrikeRequest(
        stone_id=stone_id,
        client_strike_uuid=cuid,
        origin_fix=o,
        dir_fix=d,
        tool_class="chisel",
    )
    service.lose_commit_ack = True
    with pytest.raises(RuntimeError, match="injected_lost_commit_ack"):
        service.process_strike(principal, req)
    service.lose_commit_ack = False
    tip = _pointer(clean_db, stone_id)
    assert tip["seq"] == 1
    r2 = service.process_strike(principal, req)
    assert r2.idempotent_replay
    tip2 = _pointer(clean_db, stone_id)
    assert tip2["seq"] == 1


# ---------------------------------------------------------------------------
# B/C. Object creation + verification/CAS pipeline
# ---------------------------------------------------------------------------


def test_object_create_lost_ack_then_verify_publish(
    service, stone_id, principal, asset, clean_db
):
    """Successful put + lost ack; identical retry; unverified object not published."""
    _accept_n(service, stone_id, principal, 2)
    storage = InMemoryObjectStorage()
    cap = service.capture_pinned_state(stone_id, target_seq=2, use_fast_core=False)
    key = snapshot_object_key(cap.stone_id, seq=cap.seq, state_version=cap.state_version)
    payload = __import__(
        "persistence.pinned_capture", fromlist=["export_dentsnp1_from_capture"]
    ).export_dentsnp1_from_capture(cap)
    meta = build_dentsnp1_metadata(
        stone_id=cap.stone_id,
        seq=cap.seq,
        state_version=cap.state_version,
        payload=payload,
    )
    ref1 = storage.put_if_absent(key, payload, meta)
    assert ref1.created is True
    # Lost acknowledgement: do not publish. Identical retry must be safe.
    ref2 = storage.put_if_absent(key, payload, meta)
    assert ref2.created is False
    before = _pointer(clean_db, stone_id)
    assert before["last_snapshot_seq"] is None
    # Unverified object must not be a publication pointer.
    result = verify_and_publish_snapshot(
        dsn=clean_db,
        storage=storage,
        object_key=key,
        asset=asset,
        expected_stone_id=stone_id,
        expected_seq=2,
        use_fast_core=False,
    )
    assert result.status == PublishStatus.PUBLISHED
    after = _pointer(clean_db, stone_id)
    assert after["last_snapshot_seq"] == 2


def test_cas_abort_after_lock_leaves_pointer_unchanged(
    service, stone_id, principal, asset, clean_db
):
    """Failure class: database transaction failure during CAS — no pointer advance."""
    _accept_n(service, stone_id, principal, 1)
    storage = InMemoryObjectStorage()
    # Capture + store without publish first.
    cap = service.capture_pinned_state(stone_id, target_seq=1, use_fast_core=False)
    key = _store_capture(storage, cap)
    candidate = verify_stored_snapshot(
        dsn=clean_db,
        storage=storage,
        object_key=key,
        asset=asset,
        expected_stone_id=stone_id,
        expected_seq=1,
        use_fast_core=False,
    )
    before = _pointer(clean_db, stone_id)
    assert before["last_snapshot_seq"] is None

    def boom():
        raise RuntimeError("injected_cas_abort")

    with psycopg.connect(clean_db) as conn:
        with pytest.raises(RuntimeError, match="injected_cas_abort"):
            publish_verified_snapshot(
                conn, candidate, after_stone_lock_hook=boom
            )
        conn.rollback()

    mid = _pointer(clean_db, stone_id)
    assert mid["last_snapshot_seq"] is None
    assert mid["last_snapshot_id"] is None

    with psycopg.connect(clean_db) as conn:
        pub = publish_verified_snapshot(conn, candidate)
        conn.commit()
    assert pub.status == PublishStatus.PUBLISHED
    assert _pointer(clean_db, stone_id)["last_snapshot_seq"] == 1


def test_failed_semantic_verify_never_publishes(
    service, stone_id, principal, asset, clean_db
):
    """Failure class: permanent snapshot artifact failure — pointer untouched."""
    _accept_n(service, stone_id, principal, 1)
    storage = InMemoryObjectStorage()
    cap = service.capture_pinned_state(stone_id, target_seq=1, use_fast_core=False)
    key = _store_capture(storage, cap)
    storage._corrupt_payload_for_tests(key, b"x" * 64)
    before = _pointer(clean_db, stone_id)
    with pytest.raises(Exception):
        verify_and_publish_snapshot(
            dsn=clean_db,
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
    assert after["quarantined"] is False


# ---------------------------------------------------------------------------
# D. Recovery interruption
# ---------------------------------------------------------------------------


def test_recovery_interrupt_during_get_then_retry(
    service, stone_id, principal, asset, clean_db
):
    """Failure class: transient storage / process interrupt — cache unchanged, retry ok."""
    _accept_n(service, stone_id, principal, 3)
    storage = InMemoryObjectStorage()
    _publish_at(service, storage, asset, stone_id, 3)
    _clear_cache(service)
    key = snapshot_object_key(stone_id, seq=3, state_version=3)
    hits = {"n": 0}

    def before_get(k: str) -> None:
        if k == key:
            hits["n"] += 1
            if hits["n"] == 1:
                raise ObjectStorageFailureError("injected_transient_get")

    storage.before_get = before_get
    first = recover_stone_state(
        dsn=clean_db,
        storage=storage,
        asset=asset,
        stone_id=stone_id,
        cache=service.cache,
        use_fast_core=False,
    )
    # May succeed via genesis or fail closed depending on transient-only path;
    # cache must not hold unverified partial state from the failed get.
    if not first.success:
        assert service.cache.get(stone_id) is None
    storage.before_get = None
    _clear_cache(service)
    second = recover_stone_state(
        dsn=clean_db,
        storage=storage,
        asset=asset,
        stone_id=stone_id,
        cache=service.cache,
        use_fast_core=False,
    )
    assert second.success
    tip = _pointer(clean_db, stone_id)
    assert service.cache.get(stone_id).state_version == tip["seq"]
    assert tip["quarantined"] is False


def test_recovery_interrupt_mid_replay_then_retry(
    service, stone_id, principal, asset, clean_db
):
    """Process interrupt mid-replay aborts; second recovery reconstructs tip."""
    _accept_n(service, stone_id, principal, 2)
    storage = InMemoryObjectStorage()
    _publish_at(service, storage, asset, stone_id, 2)
    _accept_n(service, stone_id, principal, 3)
    tip = _pointer(clean_db, stone_id)
    assert tip["seq"] == 5
    _clear_cache(service)

    def boom():
        raise RecoveryProcessInterrupt("injected_mid_replay_interrupt")

    with pytest.raises(RecoveryProcessInterrupt):
        recover_stone_state(
            dsn=clean_db,
            storage=storage,
            asset=asset,
            stone_id=stone_id,
            cache=service.cache,
            use_fast_core=False,
            mid_replay_hook=boom,
        )
    assert service.cache.get(stone_id) is None

    result = recover_stone_state(
        dsn=clean_db,
        storage=storage,
        asset=asset,
        stone_id=stone_id,
        cache=service.cache,
        use_fast_core=False,
    )
    assert result.success
    assert result.recovered_seq == 5
    assert result.event_chain_digest == tip["event_chain_digest"]
    assert tip["quarantined"] is False


def test_recovery_interrupt_before_install_then_retry(
    service, stone_id, principal, asset, clean_db
):
    """Interrupt after private reconstruct; no cache install; retry succeeds."""
    _accept_n(service, stone_id, principal, 2)
    storage = InMemoryObjectStorage()
    _publish_at(service, storage, asset, stone_id, 2)
    tip = _pointer(clean_db, stone_id)
    _clear_cache(service)

    def boom():
        raise RuntimeError("injected_before_install_interrupt")

    with pytest.raises(RuntimeError, match="injected_before_install_interrupt"):
        recover_stone_state(
            dsn=clean_db,
            storage=storage,
            asset=asset,
            stone_id=stone_id,
            cache=service.cache,
            use_fast_core=False,
            after_private_reconstruct_hook=boom,
        )
    assert service.cache.get(stone_id) is None

    result = recover_stone_state(
        dsn=clean_db,
        storage=storage,
        asset=asset,
        stone_id=stone_id,
        cache=service.cache,
        use_fast_core=False,
    )
    assert result.success
    assert result.recovered_seq == tip["seq"]
    assert result.event_chain_digest == tip["event_chain_digest"]


def test_bad_snapshot_does_not_quarantine(
    service, stone_id, principal, asset, clean_db
):
    """Failure class: permanent artifact failure — stone not quarantined."""
    _accept_n(service, stone_id, principal, 2)
    storage = InMemoryObjectStorage()
    _publish_at(service, storage, asset, stone_id, 1)
    _publish_at(service, storage, asset, stone_id, 2)
    key2 = snapshot_object_key(stone_id, seq=2, state_version=2)
    storage._corrupt_payload_for_tests(key2, b"corrupt-artifact-" + b"0" * 48)
    _clear_cache(service)
    result = recover_stone_state(
        dsn=clean_db,
        storage=storage,
        asset=asset,
        stone_id=stone_id,
        cache=service.cache,
        use_fast_core=False,
    )
    assert result.success
    assert result.fallback_required or result.snapshot_seq == 1
    assert _pointer(clean_db, stone_id)["quarantined"] is False
    assert any(
        a.outcome
        in {
            RecoveryOutcome.SNAPSHOT_BYTE_INTEGRITY_FAILURE,
            RecoveryOutcome.SNAPSHOT_SEMANTIC_FAILURE,
            RecoveryOutcome.SNAPSHOT_OBJECT_MISSING,
        }
        for a in result.attempts
        if a.seq == 2
    )


# ---------------------------------------------------------------------------
# E. Cleanup interruption per durable state
# ---------------------------------------------------------------------------


def _seed_victim(service, stone_id, clean_db, storage):
    ids = []
    for i in range(1, 13):
        ids.append(
            _register_snapshot(
                clean_db,
                stone_id=stone_id,
                seq=i,
                life_spent=i,
                storage=storage,
                set_pointer=(i == 12),
            )
        )
    return ids[0], ids


def test_cleanup_interrupt_after_authorized_reconciles(
    service, stone_id, clean_db
):
    storage = InMemoryObjectStorage()
    victim, _ = _seed_victim(service, stone_id, clean_db, storage)
    before = _pointer(clean_db, stone_id)
    with psycopg.connect(clean_db) as conn:
        auth = authorize_snapshot_cleanup(
            conn, stone_id=stone_id, snapshot_id=victim
        )
    assert auth.status == CleanupStatus.AUTHORIZED
    # Process exit after authorize — resume delete, then complete.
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
    after = _pointer(clean_db, stone_id)
    assert after["last_snapshot_id"] == before["last_snapshot_id"]
    assert after["last_snapshot_seq"] == before["last_snapshot_seq"]
    assert after["last_verified_physical_fingerprint"] == before[
        "last_verified_physical_fingerprint"
    ]
    assert after["quarantined"] is False


def test_cleanup_interrupt_object_gone_intent_still_authorized(
    service, stone_id, clean_db
):
    """Deletion succeeded but intent not advanced — reconcile idempotently."""
    storage = InMemoryObjectStorage()
    victim, _ = _seed_victim(service, stone_id, clean_db, storage)
    before = _pointer(clean_db, stone_id)
    with psycopg.connect(clean_db) as conn:
        authorize_snapshot_cleanup(conn, stone_id=stone_id, snapshot_id=victim)
    key = snapshot_object_key(stone_id, seq=1, state_version=1)
    storage._delete_for_tests(key)
    # Intent still authorized; object already absent.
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
    after = _pointer(clean_db, stone_id)
    assert after["last_snapshot_seq"] == before["last_snapshot_seq"]
    with psycopg.connect(clean_db, row_factory=dict_row) as conn:
        row = conn.execute(
            "SELECT object_key, object_purged_at FROM stone_snapshots WHERE snapshot_id=%s",
            (victim,),
        ).fetchone()
        intent = conn.execute(
            "SELECT status FROM snapshot_cleanup_intents WHERE snapshot_id=%s",
            (victim,),
        ).fetchone()
    assert row["object_key"] is None
    assert row["object_purged_at"] is not None
    assert intent["status"] == "completed"


def test_cleanup_interrupt_after_object_deleted_reconciles(
    service, stone_id, clean_db
):
    storage = InMemoryObjectStorage()
    victim, _ = _seed_victim(service, stone_id, clean_db, storage)
    before = _pointer(clean_db, stone_id)
    with psycopg.connect(clean_db) as conn:
        authorize_snapshot_cleanup(conn, stone_id=stone_id, snapshot_id=victim)
    deleted = execute_authorized_object_delete(
        dsn=clean_db, lifecycle=storage, snapshot_id=victim
    )
    assert deleted.status == CleanupStatus.OBJECT_DELETED
    done = reconcile_cleanup_intent(
        dsn=clean_db, lifecycle=storage, snapshot_id=victim
    )
    assert done.status == CleanupStatus.COMPLETED
    after = _pointer(clean_db, stone_id)
    assert after["last_snapshot_id"] == before["last_snapshot_id"]
    assert after["last_verified_at_seq"] == before["last_verified_at_seq"]
    assert after["quarantined"] is False


# ---------------------------------------------------------------------------
# F. Multi-connection stress: strikes + recovery + cleanup
# ---------------------------------------------------------------------------


def test_concurrent_strikes_recovery_and_cleanup(
    service, stone_id, principal, asset, clean_db
):
    """Independent connections: strikes, recovery, cleanup of eligible old snap."""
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
    before = _pointer(clean_db, stone_id)
    barrier = threading.Barrier(4)
    strike_seqs: list[int] = []
    errors: list[BaseException] = []

    def strike_worker():
        try:
            barrier.wait(timeout=30)
            r = service.process_strike(principal, _req(stone_id, principal))
            assert r.outcome_kind == "accepted"
            strike_seqs.append(int(r.event_seq))
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    def recovery_worker():
        try:
            barrier.wait(timeout=30)
            local_cache = service.cache
            recover_stone_state(
                dsn=clean_db,
                storage=storage,
                asset=asset,
                stone_id=stone_id,
                cache=local_cache,
                use_fast_core=False,
            )
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    def cleanup_worker():
        try:
            barrier.wait(timeout=30)
            cleanup_snapshot(
                dsn=clean_db,
                lifecycle=storage,
                stone_id=stone_id,
                snapshot_id=victim,
            )
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    with ThreadPoolExecutor(max_workers=4) as pool:
        futs = [
            pool.submit(strike_worker),
            pool.submit(strike_worker),
            pool.submit(recovery_worker),
            pool.submit(cleanup_worker),
        ]
        for f in futs:
            f.result(timeout=180)

    assert not errors
    assert len(strike_seqs) == 2
    assert len(set(strike_seqs)) == 2
    tip = _pointer(clean_db, stone_id)
    assert tip["seq"] == before["seq"] + 2
    assert tip["last_snapshot_seq"] == 12
    assert tip["last_snapshot_seq"] >= before["last_snapshot_seq"]
    # Watermark must not regress.
    assert (tip["last_verified_at_seq"] or 0) >= (before["last_verified_at_seq"] or 0)
    with psycopg.connect(clean_db, row_factory=dict_row) as conn:
        intent = conn.execute(
            "SELECT status FROM snapshot_cleanup_intents WHERE snapshot_id=%s",
            (victim,),
        ).fetchone()
        latest = conn.execute(
            "SELECT object_key FROM stone_snapshots WHERE snapshot_id=%s",
            (tip["last_snapshot_id"],),
        ).fetchone()
    assert intent["status"] == "completed"
    assert latest["object_key"] is not None
    assert tip["quarantined"] is False
