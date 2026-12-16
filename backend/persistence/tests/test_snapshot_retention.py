"""Gate 2.2.7 — snapshot retention planning and cleanup (disposable PostgreSQL)."""
from __future__ import annotations

import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

import psycopg
import pytest
from psycopg.rows import dict_row

from persistence.object_storage import (
    ObjectStorageFailureError,
    build_dentsnp1_metadata,
    snapshot_object_key,
)
from persistence.object_storage_memory import InMemoryObjectStorage
from persistence.snapshot_publish import (
    PublishStatus,
    publish_verified_snapshot,
    verify_stored_snapshot,
)
from persistence.snapshot_recovery import RecoveryOutcome, recover_stone_state
from persistence.snapshot_retention import (
    ARCHIVAL_LIFE_UNIT,
    OPERATIONAL_LIMIT,
    CleanupConflictError,
    CleanupProtectedError,
    CleanupStatus,
    CleanupTransientError,
    RetentionAnomalyError,
    RetentionRole,
    authorize_snapshot_cleanup,
    cleanup_snapshot,
    complete_snapshot_cleanup,
    execute_authorized_object_delete,
    plan_snapshot_retention,
    reconcile_cleanup_intent,
)
from persistence.tests.conftest import face_ray
from persistence.contracts import StrikeRequest


def _req(stone_id, principal) -> StrikeRequest:
    o, d = face_ray()
    return StrikeRequest(
        stone_id=stone_id,
        client_strike_uuid=uuid.uuid4(),
        origin_fix=o,
        dir_fix=d,
        tool_class="chisel",
    )


def _sha(n: int) -> str:
    return f"{n:064x}"[-64:]


def _register_snapshot(
    dsn: str,
    *,
    stone_id: uuid.UUID,
    seq: int,
    life_spent: int,
    storage: InMemoryObjectStorage | None = None,
    set_pointer: bool = False,
) -> uuid.UUID:
    """Insert a published registry row (+ optional stored object) for retention tests."""
    sid = uuid.uuid4()
    key = snapshot_object_key(stone_id, seq=seq, state_version=seq)
    payload = b"DENTSNP1-RETENTION-FIXTURE-" + str(seq).encode() + b"-" + sid.bytes
    meta = build_dentsnp1_metadata(
        stone_id=stone_id, seq=seq, state_version=seq, payload=payload
    )
    if storage is not None:
        storage.put_if_absent(key, payload, meta)
    with psycopg.connect(dsn) as conn:
        conn.execute(
            """
            INSERT INTO stone_snapshots (
              snapshot_id, stone_id, seq, state_version,
              life_spent, action_count, mass_dfix, engine_version,
              asset_binary_sha256, hardness_lut_sha256,
              event_chain_digest, physical_fingerprint,
              payload, payload_sha256, object_key, content_type
            ) VALUES (
              %s,%s,%s,%s,
              %s,%s,%s,%s,
              %s,%s,
              %s,%s,
              NULL,%s,%s,%s
            )
            """,
            (
                sid,
                stone_id,
                seq,
                seq,
                life_spent,
                seq,
                1,
                "stage1-physics-core",
                _sha(1),
                _sha(2),
                _sha(3 + seq),
                _sha(4 + seq),
                meta.content_sha256,
                key,
                meta.content_type,
            ),
        )
        if set_pointer:
            conn.execute(
                """
                UPDATE stones SET
                  last_snapshot_id = %s,
                  last_snapshot_seq = %s
                WHERE stone_id = %s
                """,
                (sid, seq, stone_id),
            )
        conn.commit()
    return sid


def _pointer(dsn: str, stone_id: uuid.UUID) -> dict:
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        return conn.execute(
            """
            SELECT last_snapshot_id, last_snapshot_seq,
                   last_verified_at_seq, last_verified_physical_fingerprint,
                   quarantined, seq
            FROM stones WHERE stone_id=%s
            """,
            (stone_id,),
        ).fetchone()


# ---------------------------------------------------------------------------
# Retention planner — founder policy
# ---------------------------------------------------------------------------


def test_retain_latest_ten_by_sequence(service, stone_id, clean_db):
    for i in range(1, 15):
        _register_snapshot(
            clean_db,
            stone_id=stone_id,
            seq=i,
            life_spent=i * 10,
            set_pointer=(i == 14),
        )
    with psycopg.connect(clean_db) as conn:
        plan = plan_snapshot_retention(conn, stone_id=stone_id)
    assert not plan.cleanup_blocked
    assert len(plan.operational) == OPERATIONAL_LIMIT
    assert [d.seq for d in plan.operational] == list(range(14, 4, -1))
    assert {c.seq for c in plan.cleanup_candidates} == {1, 2, 3, 4}


def test_archival_first_at_or_above_each_million(service, stone_id, clean_db):
    # seq1 life 500k; seq2 1.0M; seq3 1.5M; seq4 2.0M; seq5 2.1M
    specs = [
        (1, 500_000),
        (2, 1_000_000),
        (3, 1_500_000),
        (4, 2_000_000),
        (5, 2_100_000),
    ]
    ids = {}
    for seq, life in specs:
        ids[seq] = _register_snapshot(
            clean_db,
            stone_id=stone_id,
            seq=seq,
            life_spent=life,
            set_pointer=(seq == 5),
        )
    with psycopg.connect(clean_db) as conn:
        plan = plan_snapshot_retention(conn, stone_id=stone_id)
    arch = {d.snapshot_id: d for d in plan.archival}
    assert ids[2] in arch
    assert arch[ids[2]].archival_milestones == (1_000_000,)
    assert ids[4] in arch
    assert set(arch[ids[4]].archival_milestones) == {2_000_000}
    assert ids[1] not in arch
    assert ids[3] not in arch  # not the first >= 1M


def test_one_snapshot_multiple_milestones(service, stone_id, clean_db):
    # Jump from 0 published progress to 3.5M in one snapshot.
    sid = _register_snapshot(
        clean_db, stone_id=stone_id, seq=1, life_spent=3_500_000, set_pointer=True
    )
    with psycopg.connect(clean_db) as conn:
        plan = plan_snapshot_retention(conn, stone_id=stone_id)
    assert len(plan.archival) == 1
    assert plan.archival[0].snapshot_id == sid
    assert plan.archival[0].archival_milestones == (
        1_000_000,
        2_000_000,
        3_000_000,
    )


def test_operational_archival_overlap_retained_once(service, stone_id, clean_db):
    for seq, life in [(1, 100), (2, 1_000_000), (3, 1_000_100)]:
        _register_snapshot(
            clean_db,
            stone_id=stone_id,
            seq=seq,
            life_spent=life,
            set_pointer=(seq == 3),
        )
    with psycopg.connect(clean_db) as conn:
        plan = plan_snapshot_retention(conn, stone_id=stone_id)
    both = plan.both_roles
    assert len(both) == 1
    assert both[0].seq == 2
    assert RetentionRole.OPERATIONAL in both[0].roles
    assert RetentionRole.ARCHIVAL in both[0].roles
    retained_ids = [d.snapshot_id for d in plan.retained]
    assert len(retained_ids) == len(set(retained_ids))


def test_absolute_life_not_tip_delta(service, stone_id, clean_db):
    # Tip life is high, but snapshot life_spent values define milestones.
    with psycopg.connect(clean_db) as conn:
        conn.execute(
            "UPDATE stones SET life_spent = %s WHERE stone_id=%s",
            (9_000_000, stone_id),
        )
        conn.commit()
    _register_snapshot(
        clean_db, stone_id=stone_id, seq=1, life_spent=10, set_pointer=True
    )
    with psycopg.connect(clean_db) as conn:
        plan = plan_snapshot_retention(conn, stone_id=stone_id)
    assert plan.archival == ()
    assert plan.cleanup_candidates == ()


def test_no_milestone_no_invented_archival(service, stone_id, clean_db):
    for i in range(1, 4):
        _register_snapshot(
            clean_db,
            stone_id=stone_id,
            seq=i,
            life_spent=100 * i,
            set_pointer=(i == 3),
        )
    with psycopg.connect(clean_db) as conn:
        plan = plan_snapshot_retention(conn, stone_id=stone_id)
    assert plan.archival == ()


def test_fewer_than_ten_and_none(service, stone_id, clean_db):
    with psycopg.connect(clean_db) as conn:
        empty = plan_snapshot_retention(conn, stone_id=stone_id)
    assert empty.operational == ()
    assert empty.cleanup_candidates == ()
    assert empty.authoritative_latest is None

    _register_snapshot(
        clean_db, stone_id=stone_id, seq=1, life_spent=1, set_pointer=True
    )
    with psycopg.connect(clean_db) as conn:
        plan = plan_snapshot_retention(conn, stone_id=stone_id)
    assert len(plan.operational) == 1
    assert plan.cleanup_candidates == ()


def test_deterministic_repeated_planning(service, stone_id, clean_db):
    for i in range(1, 12):
        _register_snapshot(
            clean_db,
            stone_id=stone_id,
            seq=i,
            life_spent=i * ARCHIVAL_LIFE_UNIT // 2,
            set_pointer=(i == 11),
        )
    with psycopg.connect(clean_db) as conn:
        a = plan_snapshot_retention(conn, stone_id=stone_id)
        b = plan_snapshot_retention(conn, stone_id=stone_id)
    assert a == b


def test_life_spent_anomaly_blocks_cleanup(service, stone_id, clean_db):
    _register_snapshot(
        clean_db, stone_id=stone_id, seq=1, life_spent=2_000_000, set_pointer=False
    )
    _register_snapshot(
        clean_db, stone_id=stone_id, seq=2, life_spent=1_000_000, set_pointer=True
    )
    with psycopg.connect(clean_db) as conn:
        plan = plan_snapshot_retention(conn, stone_id=stone_id)
    assert plan.cleanup_blocked
    assert plan.cleanup_candidates == ()
    assert any("life_spent decreased" in a for a in plan.anomalies)


def test_authoritative_latest_always_retained(service, stone_id, clean_db):
    for i in range(1, 15):
        _register_snapshot(
            clean_db,
            stone_id=stone_id,
            seq=i,
            life_spent=i,
            set_pointer=(i == 14),
        )
    with psycopg.connect(clean_db) as conn:
        plan = plan_snapshot_retention(conn, stone_id=stone_id)
    assert plan.authoritative_latest is not None
    assert plan.authoritative_latest.seq == 14
    assert RetentionRole.AUTHORITATIVE_LATEST in plan.authoritative_latest.roles


def test_watermark_not_used_as_locator(service, stone_id, clean_db):
    _register_snapshot(
        clean_db, stone_id=stone_id, seq=1, life_spent=10, set_pointer=True
    )
    with psycopg.connect(clean_db) as conn:
        conn.execute(
            """
            UPDATE stones SET
              last_verified_at_seq = 999,
              last_verified_at_state_version = 999
            WHERE stone_id=%s
            """,
            (stone_id,),
        )
        conn.commit()
        plan = plan_snapshot_retention(conn, stone_id=stone_id)
    assert plan.last_snapshot_seq == 1
    assert all(d.seq != 999 for d in plan.retained)


def test_retention_stable_when_newer_added(service, stone_id, clean_db):
    for i in range(1, 11):
        _register_snapshot(
            clean_db,
            stone_id=stone_id,
            seq=i,
            life_spent=i,
            set_pointer=(i == 10),
        )
    with psycopg.connect(clean_db) as conn:
        before = plan_snapshot_retention(conn, stone_id=stone_id)
    assert {d.seq for d in before.operational} == set(range(1, 11))
    _register_snapshot(
        clean_db, stone_id=stone_id, seq=11, life_spent=11, set_pointer=True
    )
    with psycopg.connect(clean_db) as conn:
        after = plan_snapshot_retention(conn, stone_id=stone_id)
    assert {d.seq for d in after.operational} == set(range(2, 12))
    assert {c.seq for c in after.cleanup_candidates} == {1}


# ---------------------------------------------------------------------------
# Cleanup lifecycle
# ---------------------------------------------------------------------------


def _seed_cleanup_eligible(service, stone_id, clean_db, storage, n: int = 12):
    ids = []
    for i in range(1, n + 1):
        sid = _register_snapshot(
            clean_db,
            stone_id=stone_id,
            seq=i,
            life_spent=i,
            storage=storage,
            set_pointer=(i == n),
        )
        ids.append(sid)
    return ids


def test_successful_cleanup_deletes_object_and_completes(
    service, stone_id, clean_db
):
    storage = InMemoryObjectStorage()
    ids = _seed_cleanup_eligible(service, stone_id, clean_db, storage)
    victim = ids[0]
    key = snapshot_object_key(stone_id, seq=1, state_version=1)
    assert storage.exists(key)

    result = cleanup_snapshot(
        dsn=clean_db, lifecycle=storage, stone_id=stone_id, snapshot_id=victim
    )
    assert result.status == CleanupStatus.COMPLETED
    assert not storage.exists(key)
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
    ptr = _pointer(clean_db, stone_id)
    assert ptr["last_snapshot_seq"] == 12
    assert ptr["quarantined"] is False


def test_cleanup_idempotent_retry(service, stone_id, clean_db):
    storage = InMemoryObjectStorage()
    ids = _seed_cleanup_eligible(service, stone_id, clean_db, storage)
    victim = ids[0]
    r1 = cleanup_snapshot(
        dsn=clean_db, lifecycle=storage, stone_id=stone_id, snapshot_id=victim
    )
    r2 = cleanup_snapshot(
        dsn=clean_db, lifecycle=storage, stone_id=stone_id, snapshot_id=victim
    )
    assert r1.status == CleanupStatus.COMPLETED
    assert r2.status == CleanupStatus.COMPLETED


def test_cannot_cleanup_latest_or_archival(service, stone_id, clean_db):
    storage = InMemoryObjectStorage()
    latest = _register_snapshot(
        clean_db,
        stone_id=stone_id,
        seq=1,
        life_spent=1_000_000,
        storage=storage,
        set_pointer=True,
    )
    with pytest.raises(CleanupProtectedError):
        cleanup_snapshot(
            dsn=clean_db, lifecycle=storage, stone_id=stone_id, snapshot_id=latest
        )
    assert storage.exists(snapshot_object_key(stone_id, seq=1, state_version=1))


def test_metadata_mismatch_blocks_delete(service, stone_id, clean_db):
    storage = InMemoryObjectStorage()
    ids = _seed_cleanup_eligible(service, stone_id, clean_db, storage, n=12)
    victim = ids[0]
    with psycopg.connect(clean_db) as conn:
        authorize_snapshot_cleanup(conn, stone_id=stone_id, snapshot_id=victim)
    key = snapshot_object_key(stone_id, seq=1, state_version=1)
    # Corrupt identity in store relative to intent sha by replacing object.
    bad_payload = b"DIFFERENT-BYTES"
    bad_meta = build_dentsnp1_metadata(
        stone_id=stone_id, seq=1, state_version=1, payload=bad_payload
    )
    storage._delete_for_tests(key)
    storage.put_if_absent(key, bad_payload, bad_meta)
    with pytest.raises(CleanupConflictError):
        execute_authorized_object_delete(
            dsn=clean_db, lifecycle=storage, snapshot_id=victim
        )


def test_transient_delete_failure_retryable(service, stone_id, clean_db):
    storage = InMemoryObjectStorage()
    ids = _seed_cleanup_eligible(service, stone_id, clean_db, storage)
    victim = ids[0]
    with psycopg.connect(clean_db) as conn:
        authorize_snapshot_cleanup(conn, stone_id=stone_id, snapshot_id=victim)
    storage.force_failure(ObjectStorageFailureError("temporary"))
    with pytest.raises(CleanupTransientError):
        execute_authorized_object_delete(
            dsn=clean_db, lifecycle=storage, snapshot_id=victim
        )
    # Retry succeeds.
    result = execute_authorized_object_delete(
        dsn=clean_db, lifecycle=storage, snapshot_id=victim
    )
    assert result.status == CleanupStatus.OBJECT_DELETED
    with psycopg.connect(clean_db) as conn:
        complete_snapshot_cleanup(conn, snapshot_id=victim)


def test_reconcile_after_object_deleted_db_incomplete(service, stone_id, clean_db):
    storage = InMemoryObjectStorage()
    ids = _seed_cleanup_eligible(service, stone_id, clean_db, storage)
    victim = ids[0]
    with psycopg.connect(clean_db) as conn:
        authorize_snapshot_cleanup(conn, stone_id=stone_id, snapshot_id=victim)
    execute_authorized_object_delete(
        dsn=clean_db, lifecycle=storage, snapshot_id=victim
    )
    # Simulate DB completion failure by leaving status at object_deleted.
    result = reconcile_cleanup_intent(
        dsn=clean_db, lifecycle=storage, snapshot_id=victim
    )
    assert result.status == CleanupStatus.COMPLETED


def test_candidate_protected_before_cleanup_cancelled(
    service, stone_id, clean_db
):
    storage = InMemoryObjectStorage()
    ids = _seed_cleanup_eligible(service, stone_id, clean_db, storage, n=12)
    victim = ids[0]
    with psycopg.connect(clean_db) as conn:
        authorize_snapshot_cleanup(conn, stone_id=stone_id, snapshot_id=victim)
    # Make victim newest pointer (protected) before delete.
    with psycopg.connect(clean_db) as conn:
        conn.execute(
            """
            UPDATE stones SET last_snapshot_id=%s, last_snapshot_seq=1
            WHERE stone_id=%s
            """,
            (victim, stone_id),
        )
        # Also need no newer live snapshots for pointer consistency — purge others' keys?
        # Simpler: delete newer registry rows for this test.
        conn.execute(
            "DELETE FROM stone_snapshots WHERE stone_id=%s AND seq > 1",
            (stone_id,),
        )
        conn.commit()
    with pytest.raises(CleanupProtectedError):
        execute_authorized_object_delete(
            dsn=clean_db, lifecycle=storage, snapshot_id=victim
        )


def test_cleanup_does_not_alter_pointer_or_watermark(
    service, stone_id, clean_db
):
    storage = InMemoryObjectStorage()
    ids = _seed_cleanup_eligible(service, stone_id, clean_db, storage)
    before = _pointer(clean_db, stone_id)
    cleanup_snapshot(
        dsn=clean_db, lifecycle=storage, stone_id=stone_id, snapshot_id=ids[0]
    )
    after = _pointer(clean_db, stone_id)
    assert after["last_snapshot_id"] == before["last_snapshot_id"]
    assert after["last_snapshot_seq"] == before["last_snapshot_seq"]
    assert after["last_verified_at_seq"] == before["last_verified_at_seq"]
    assert (
        after["last_verified_physical_fingerprint"]
        == before["last_verified_physical_fingerprint"]
    )
    assert after["quarantined"] is False


def test_anomaly_blocks_authorize(service, stone_id, clean_db):
    storage = InMemoryObjectStorage()
    a = _register_snapshot(
        clean_db,
        stone_id=stone_id,
        seq=1,
        life_spent=2_000_000,
        storage=storage,
        set_pointer=False,
    )
    _register_snapshot(
        clean_db,
        stone_id=stone_id,
        seq=2,
        life_spent=100,
        storage=storage,
        set_pointer=True,
    )
    with psycopg.connect(clean_db) as conn:
        with pytest.raises(RetentionAnomalyError):
            authorize_snapshot_cleanup(conn, stone_id=stone_id, snapshot_id=a)


# ---------------------------------------------------------------------------
# Concurrency / recovery coordination
# ---------------------------------------------------------------------------


def test_recovery_skips_authorized_cleanup_candidate(
    service, stone_id, principal, asset, clean_db
):
    storage = InMemoryObjectStorage()
    from persistence.tests.test_snapshot_recovery import (
        _accept_n,
        _clear_cache,
        _publish_at,
    )

    _accept_n(service, stone_id, principal, 12)
    # Real tip snapshot at 12; synthetic older rows fill operational window.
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
        older = conn.execute(
            "SELECT snapshot_id FROM stone_snapshots WHERE stone_id=%s AND seq=1",
            (stone_id,),
        ).fetchone()["snapshot_id"]
        authorize_snapshot_cleanup(conn, stone_id=stone_id, snapshot_id=older)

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
    assert result.snapshot_seq != 1
    assert all(a.snapshot_id != older for a in result.attempts if a.snapshot_id)


def test_concurrent_cleanup_idempotent(service, stone_id, clean_db):
    storage = InMemoryObjectStorage()
    ids = _seed_cleanup_eligible(service, stone_id, clean_db, storage)
    victim = ids[0]
    results = []

    def worker():
        results.append(
            cleanup_snapshot(
                dsn=clean_db,
                lifecycle=storage,
                stone_id=stone_id,
                snapshot_id=victim,
            )
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        futs = [pool.submit(worker) for _ in range(2)]
        for f in futs:
            f.result()
    assert all(r.status == CleanupStatus.COMPLETED for r in results)
    key = snapshot_object_key(stone_id, seq=1, state_version=1)
    assert not storage.exists(key)


def test_unpublished_object_not_retention_candidate(service, stone_id, clean_db):
    storage = InMemoryObjectStorage()
    key = snapshot_object_key(stone_id, seq=9, state_version=9)
    payload = b"orphan-only"
    meta = build_dentsnp1_metadata(
        stone_id=stone_id, seq=9, state_version=9, payload=payload
    )
    storage.put_if_absent(key, payload, meta)
    with psycopg.connect(clean_db) as conn:
        plan = plan_snapshot_retention(conn, stone_id=stone_id)
    assert plan.retained == ()
    assert plan.cleanup_candidates == ()


# ---------------------------------------------------------------------------
# Gate 2.2.7.1 — recovery×cleanup and publication×cleanup concurrency
# ---------------------------------------------------------------------------


def _wait_for_lock_waiters(dsn: str, *, min_waiters: int = 1, timeout: float = 30.0) -> None:
    """Poll pg_stat_activity until at least one session waits on a Lock event."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with psycopg.connect(dsn) as conn:
            n = conn.execute(
                """
                SELECT count(*)::int FROM pg_stat_activity
                WHERE datname = current_database()
                  AND wait_event_type = 'Lock'
                  AND pid <> pg_backend_pid()
                """
            ).fetchone()[0]
        if n >= min_waiters:
            return
        time.sleep(0.05)
    raise AssertionError("timed out waiting for PostgreSQL lock waiter")


def _seed_recovery_cleanup_race(service, stone_id, principal, asset, storage):
    """Publish real P1/P2 + tip; fill operational window so P2 is cleanup-eligible.

    Tip object is removed from storage (without cleanup intent) so recovery walks
    down and selects P2 after failing newer candidates.
    """
    from persistence.tests.test_snapshot_recovery import (
        _accept_n,
        _publish_at,
    )

    _accept_n(service, stone_id, principal, 12)
    _publish_at(service, storage, asset, stone_id, 1)
    _publish_at(service, storage, asset, stone_id, 2)
    with psycopg.connect(service.dsn, row_factory=dict_row) as conn:
        ls2 = conn.execute(
            "SELECT life_spent FROM stone_snapshots WHERE stone_id=%s AND seq=2",
            (stone_id,),
        ).fetchone()["life_spent"]
    for i in range(3, 12):
        _register_snapshot(
            service.dsn,
            stone_id=stone_id,
            seq=i,
            life_spent=int(ls2),
            storage=None,
            set_pointer=False,
        )
    _publish_at(service, storage, asset, stone_id, 12)
    tip_key = snapshot_object_key(stone_id, seq=12, state_version=12)
    storage._delete_for_tests(tip_key)
    with psycopg.connect(service.dsn, row_factory=dict_row) as conn:
        rows = {
            int(r["seq"]): r
            for r in conn.execute(
                """
                SELECT snapshot_id, seq, object_key
                FROM stone_snapshots WHERE stone_id=%s AND seq IN (1, 2, 12)
                """,
                (stone_id,),
            ).fetchall()
        }
        plan = plan_snapshot_retention(conn, stone_id=stone_id)
    p2_id = rows[2]["snapshot_id"]
    assert p2_id in {c.snapshot_id for c in plan.cleanup_candidates}
    assert rows[12]["snapshot_id"] == _pointer(service.dsn, stone_id)["last_snapshot_id"]
    return rows[1]["snapshot_id"], p2_id, rows[1]["object_key"], rows[2]["object_key"]


def test_inflight_recovery_vs_cleanup_deletes_selected_snapshot(
    service, stone_id, principal, asset, clean_db
):
    """Cleanup deletes P2 while recovery is paused mid-get; recovery falls back to P1."""
    from persistence.tests.test_snapshot_recovery import _clear_cache

    storage = InMemoryObjectStorage()
    p1_id, p2_id, p1_key, p2_key = _seed_recovery_cleanup_race(
        service, stone_id, principal, asset, storage
    )
    before = _pointer(clean_db, stone_id)
    entered = threading.Event()
    resume = threading.Event()
    p2_gets = {"n": 0}

    def before_get(key: str) -> None:
        if key == p2_key:
            p2_gets["n"] += 1
            if p2_gets["n"] == 1:
                entered.set()
                assert resume.wait(timeout=60)

    storage.before_get = before_get
    recovery_box: list = []
    cleanup_box: list = []

    def recover_worker():
        _clear_cache(service)
        recovery_box.append(
            recover_stone_state(
                dsn=clean_db,
                storage=storage,
                asset=asset,
                stone_id=stone_id,
                cache=service.cache,
                use_fast_core=False,
            )
        )

    def cleanup_worker():
        assert entered.wait(timeout=60)
        cleanup_box.append(
            cleanup_snapshot(
                dsn=clean_db,
                lifecycle=storage,
                stone_id=stone_id,
                snapshot_id=p2_id,
            )
        )
        resume.set()

    with ThreadPoolExecutor(max_workers=2) as pool:
        f_rec = pool.submit(recover_worker)
        f_cln = pool.submit(cleanup_worker)
        f_cln.result(timeout=120)
        f_rec.result(timeout=120)

    assert cleanup_box[0].status == CleanupStatus.COMPLETED
    assert not storage.exists(p2_key)
    assert storage.exists(p1_key)
    result = recovery_box[0]
    assert result.success
    assert result.snapshot_seq == 1
    assert result.snapshot_id == p1_id
    assert result.outcome == RecoveryOutcome.SUCCESS_FALLBACK_SNAPSHOT
    assert result.fallback_required is True
    assert any(
        a.seq == 2 and a.outcome == RecoveryOutcome.SNAPSHOT_OBJECT_MISSING
        for a in result.attempts
    )
    tip = _pointer(clean_db, stone_id)
    cached = service.cache.get(stone_id)
    assert cached is not None
    assert cached.state_version == tip["seq"]
    assert tip["last_snapshot_id"] == before["last_snapshot_id"]
    assert tip["last_snapshot_seq"] == before["last_snapshot_seq"]
    assert tip["quarantined"] is False
    with psycopg.connect(clean_db, row_factory=dict_row) as conn:
        intent = conn.execute(
            "SELECT status FROM snapshot_cleanup_intents WHERE snapshot_id=%s",
            (p2_id,),
        ).fetchone()
        row = conn.execute(
            "SELECT object_key, object_purged_at FROM stone_snapshots WHERE snapshot_id=%s",
            (p2_id,),
        ).fetchone()
    assert intent["status"] == "completed"
    assert row["object_key"] is None
    assert row["object_purged_at"] is not None


def test_already_loaded_snapshot_survives_cleanup_before_install(
    service, stone_id, principal, asset, clean_db
):
    """Private verified P2 state may install after cleanup deletes the object."""
    from persistence.tests.test_snapshot_recovery import _clear_cache

    storage = InMemoryObjectStorage()
    _p1_id, p2_id, _p1_key, p2_key = _seed_recovery_cleanup_race(
        service, stone_id, principal, asset, storage
    )
    before = _pointer(clean_db, stone_id)
    reconstructed = threading.Event()
    resume = threading.Event()
    cleanup_box: list = []

    def after_private() -> None:
        reconstructed.set()
        assert resume.wait(timeout=60)

    def cleanup_worker():
        assert reconstructed.wait(timeout=60)
        cleanup_box.append(
            cleanup_snapshot(
                dsn=clean_db,
                lifecycle=storage,
                stone_id=stone_id,
                snapshot_id=p2_id,
            )
        )
        resume.set()

    def recover_worker():
        _clear_cache(service)
        return recover_stone_state(
            dsn=clean_db,
            storage=storage,
            asset=asset,
            stone_id=stone_id,
            cache=service.cache,
            use_fast_core=False,
            after_private_reconstruct_hook=after_private,
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        f_rec = pool.submit(recover_worker)
        f_cln = pool.submit(cleanup_worker)
        result = f_rec.result(timeout=120)
        f_cln.result(timeout=120)

    assert cleanup_box[0].status == CleanupStatus.COMPLETED
    assert not storage.exists(p2_key)
    assert result.success
    assert result.snapshot_seq == 2
    assert result.snapshot_id == p2_id
    tip = _pointer(clean_db, stone_id)
    cached = service.cache.get(stone_id)
    assert cached is not None
    assert cached.state_version == tip["seq"] == 12
    assert tip["last_snapshot_id"] == before["last_snapshot_id"]
    assert tip["last_snapshot_seq"] == before["last_snapshot_seq"]
    assert tip["quarantined"] is False


def _seed_publish_cleanup_race(service, stone_id, principal, asset, storage):
    """12 published rows (synthetic 1–11 + real tip 12) and a verified seq=13 candidate."""
    from persistence.tests.test_snapshot_recovery import (
        _accept_n,
        _publish_at,
        _store_capture,
    )

    _accept_n(service, stone_id, principal, 13)
    victim = None
    for i in range(1, 12):
        sid = _register_snapshot(
            service.dsn,
            stone_id=stone_id,
            seq=i,
            life_spent=i,
            storage=storage,
            set_pointer=False,
        )
        if i == 1:
            victim = sid
    _publish_at(service, storage, asset, stone_id, 12)
    cap13 = service.capture_pinned_state(stone_id, target_seq=13, use_fast_core=False)
    key13 = _store_capture(storage, cap13)
    candidate13 = verify_stored_snapshot(
        dsn=service.dsn,
        storage=storage,
        object_key=key13,
        asset=asset,
        expected_stone_id=stone_id,
        expected_seq=13,
        use_fast_core=False,
    )
    with psycopg.connect(service.dsn) as conn:
        plan = plan_snapshot_retention(conn, stone_id=stone_id)
    assert victim in {c.snapshot_id for c in plan.cleanup_candidates}
    return victim, key13, candidate13


def test_publish_obtains_lock_before_cleanup_authorization(
    service, stone_id, principal, asset, clean_db
):
    """Publication FOR UPDATE first; cleanup rechecks plan and never deletes latest."""
    storage = InMemoryObjectStorage()
    victim, key13, candidate13 = _seed_publish_cleanup_race(
        service, stone_id, principal, asset, storage
    )
    before = _pointer(clean_db, stone_id)
    assert before["last_snapshot_seq"] == 12

    pub_holds = threading.Event()
    release_pub = threading.Event()
    cleanup_attempting = threading.Event()
    pub_box: list = []
    auth_box: list = []

    def publish_worker():
        with psycopg.connect(clean_db) as conn:

            def hook():
                pub_holds.set()
                assert release_pub.wait(timeout=60)

            r = publish_verified_snapshot(
                conn, candidate13, after_stone_lock_hook=hook
            )
            conn.commit()
            pub_box.append(r)

    def cleanup_worker():
        assert pub_holds.wait(timeout=60)
        cleanup_attempting.set()
        with psycopg.connect(clean_db) as conn:
            auth_box.append(
                authorize_snapshot_cleanup(
                    conn, stone_id=stone_id, snapshot_id=victim
                )
            )

    with ThreadPoolExecutor(max_workers=2) as pool:
        f_pub = pool.submit(publish_worker)
        f_cln = pool.submit(cleanup_worker)
        assert cleanup_attempting.wait(timeout=60)
        _wait_for_lock_waiters(clean_db)
        release_pub.set()
        f_pub.result(timeout=120)
        f_cln.result(timeout=120)

    assert pub_box[0].status == PublishStatus.PUBLISHED
    assert pub_box[0].last_snapshot_seq == 13
    assert auth_box[0].status == CleanupStatus.AUTHORIZED
    after_auth = _pointer(clean_db, stone_id)
    assert after_auth["last_snapshot_seq"] == 13
    with pytest.raises(CleanupProtectedError):
        cleanup_snapshot(
            dsn=clean_db,
            lifecycle=storage,
            stone_id=stone_id,
            snapshot_id=after_auth["last_snapshot_id"],
        )
    # Finish victim cleanup; must not touch new latest or watermark.
    done = execute_authorized_object_delete(
        dsn=clean_db, lifecycle=storage, snapshot_id=victim
    )
    if done.status != CleanupStatus.COMPLETED:
        with psycopg.connect(clean_db) as conn:
            done = complete_snapshot_cleanup(conn, snapshot_id=victim)
    assert done.status == CleanupStatus.COMPLETED
    final = _pointer(clean_db, stone_id)
    assert final["last_snapshot_seq"] == 13
    assert final["last_snapshot_id"] == after_auth["last_snapshot_id"]
    assert final["last_verified_physical_fingerprint"] == after_auth[
        "last_verified_physical_fingerprint"
    ]
    assert storage.exists(key13)


def test_cleanup_obtains_lock_before_publication(
    service, stone_id, principal, asset, clean_db
):
    """Cleanup authorization FOR UPDATE first; later publish advances pointer safely."""
    storage = InMemoryObjectStorage()
    victim, key13, candidate13 = _seed_publish_cleanup_race(
        service, stone_id, principal, asset, storage
    )

    cleanup_holds = threading.Event()
    release_cleanup = threading.Event()
    publish_attempting = threading.Event()
    auth_box: list = []
    pub_box: list = []

    def cleanup_worker():
        with psycopg.connect(clean_db) as conn:

            def hook():
                cleanup_holds.set()
                assert release_cleanup.wait(timeout=60)

            auth_box.append(
                authorize_snapshot_cleanup(
                    conn,
                    stone_id=stone_id,
                    snapshot_id=victim,
                    after_stone_lock_hook=hook,
                )
            )

    def publish_worker():
        assert cleanup_holds.wait(timeout=60)
        publish_attempting.set()
        with psycopg.connect(clean_db) as conn:
            r = publish_verified_snapshot(conn, candidate13)
            conn.commit()
            pub_box.append(r)

    with ThreadPoolExecutor(max_workers=2) as pool:
        f_cln = pool.submit(cleanup_worker)
        f_pub = pool.submit(publish_worker)
        assert publish_attempting.wait(timeout=60)
        _wait_for_lock_waiters(clean_db)
        release_cleanup.set()
        f_cln.result(timeout=120)
        f_pub.result(timeout=120)

    assert auth_box[0].status == CleanupStatus.AUTHORIZED
    assert pub_box[0].status == PublishStatus.PUBLISHED
    assert pub_box[0].last_snapshot_seq == 13
    ptr = _pointer(clean_db, stone_id)
    assert ptr["last_snapshot_seq"] == 13
    latest_id = ptr["last_snapshot_id"]
    with pytest.raises(CleanupProtectedError):
        cleanup_snapshot(
            dsn=clean_db,
            lifecycle=storage,
            stone_id=stone_id,
            snapshot_id=latest_id,
        )
    done = execute_authorized_object_delete(
        dsn=clean_db, lifecycle=storage, snapshot_id=victim
    )
    if done.status != CleanupStatus.COMPLETED:
        with psycopg.connect(clean_db) as conn:
            done = complete_snapshot_cleanup(conn, snapshot_id=victim)
    assert done.status == CleanupStatus.COMPLETED
    final = _pointer(clean_db, stone_id)
    assert final["last_snapshot_seq"] == 13
    assert final["last_snapshot_id"] == latest_id
    assert storage.exists(key13)
    assert not storage.exists(snapshot_object_key(stone_id, seq=1, state_version=1))
