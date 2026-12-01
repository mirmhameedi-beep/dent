"""Gate 2.2.1 — durable snapshot scheduling (real PostgreSQL)."""
from __future__ import annotations

import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import psycopg
import pytest
from psycopg.rows import dict_row

from persistence.migrate import apply_migrations
from persistence.snapshot_schedule import (
    LIFE_THRESHOLD,
    STRIKE_THRESHOLD,
    TIME_THRESHOLD,
    evaluate_thresholds,
    reconcile_stone,
    reconcile_stone_transactional,
)
from persistence.stone_service import StoneCache, StrikeService
from persistence.tests.conftest import ASSET_PATH


def _set_tip(conn, stone_id, *, seq: int, life_spent: int | None = None):
    life = 0 if life_spent is None else life_spent
    conn.execute(
        """
        UPDATE stones SET
          seq = %s,
          state_version = %s,
          life_spent = %s,
          updated_at = now()
        WHERE stone_id = %s
        """,
        (seq, seq, life, stone_id),
    )


def _set_baseline(
    conn,
    stone_id,
    *,
    seq: int = 0,
    life: int = 0,
    at: datetime | None = None,
):
    at = at or datetime.now(timezone.utc)
    conn.execute(
        """
        UPDATE stones SET
          snapshot_schedule_baseline_seq = %s,
          snapshot_schedule_baseline_life_spent = %s,
          snapshot_schedule_baseline_at = %s
        WHERE stone_id = %s
        """,
        (seq, life, at, stone_id),
    )


def _active_jobs(conn, stone_id):
    return list(
        conn.execute(
            """
            SELECT job_id, status, requested_seq, threshold_reasons, pin_seq
            FROM snapshot_jobs
            WHERE stone_id = %s
              AND status IN (
                'pending','claimed','capturing','serializing','uploading',
                'verifying','publishing','retry_scheduled'
              )
            """,
            (stone_id,),
        ).fetchall()
    )


def test_migration_002_idempotent_and_columns(migrated_db: str, clean_db: str, service, stone_id):
    with psycopg.connect(migrated_db) as conn:
        again = apply_migrations(conn, dsn=migrated_db)
    assert again == []
    with psycopg.connect(clean_db, row_factory=dict_row) as conn:
        row = conn.execute(
            """
            SELECT last_snapshot_id, last_snapshot_seq,
                   snapshot_schedule_baseline_seq,
                   snapshot_schedule_baseline_life_spent,
                   snapshot_schedule_baseline_at
            FROM stones WHERE stone_id = %s
            """,
            (stone_id,),
        ).fetchone()
    assert row["last_snapshot_id"] is None
    assert row["last_snapshot_seq"] is None
    assert row["snapshot_schedule_baseline_seq"] == 0
    assert row["snapshot_schedule_baseline_life_spent"] == 0
    assert row["snapshot_schedule_baseline_at"] is not None


def test_genesis_baseline_not_verified_snapshot(service, stone_id, clean_db):
    with psycopg.connect(clean_db, row_factory=dict_row) as conn:
        row = conn.execute(
            "SELECT last_snapshot_id, last_snapshot_seq FROM stones WHERE stone_id=%s",
            (stone_id,),
        ).fetchone()
    assert row["last_snapshot_id"] is None and row["last_snapshot_seq"] is None


def test_evaluate_thresholds_pure():
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    base = now - timedelta(minutes=5)
    ev = evaluate_thresholds(
        tip_seq=100,
        tip_life_spent=0,
        baseline_seq=100,
        baseline_life_spent=0,
        baseline_at=base - TIME_THRESHOLD,
        has_verified_snapshot=False,
        now=now,
    )
    assert not ev.eligible  # no progress despite old baseline

    ev2 = evaluate_thresholds(
        tip_seq=STRIKE_THRESHOLD,
        tip_life_spent=0,
        baseline_seq=0,
        baseline_life_spent=0,
        baseline_at=now,
        has_verified_snapshot=False,
        now=now,
    )
    assert ev2.eligible and "strikes" in ev2.reasons


def test_strike_threshold_boundary(service, stone_id, clean_db):
    with psycopg.connect(clean_db) as conn:
        _set_tip(conn, stone_id, seq=STRIKE_THRESHOLD - 1)
        conn.commit()
    r = reconcile_stone_transactional(clean_db, stone_id)
    assert r.action == "noop"

    with psycopg.connect(clean_db) as conn:
        _set_tip(conn, stone_id, seq=STRIKE_THRESHOLD)
        conn.commit()
    r2 = reconcile_stone_transactional(clean_db, stone_id)
    assert r2.action == "created"
    assert "strikes" in r2.threshold_reasons
    assert r2.requested_seq == STRIKE_THRESHOLD


def test_life_and_time_thresholds(service, stone_id, clean_db):
    now = datetime.now(timezone.utc)
    with psycopg.connect(clean_db) as conn:
        _set_tip(conn, stone_id, seq=1, life_spent=LIFE_THRESHOLD - 1)
        _set_baseline(conn, stone_id, seq=0, life=0, at=now)
        conn.commit()
    assert reconcile_stone_transactional(clean_db, stone_id, now=now).action == "noop"

    with psycopg.connect(clean_db) as conn:
        _set_tip(conn, stone_id, seq=1, life_spent=LIFE_THRESHOLD)
        conn.commit()
    r = reconcile_stone_transactional(clean_db, stone_id, now=now)
    assert r.action == "created" and "life" in r.threshold_reasons

    # New stone for time threshold
    stone2 = uuid.uuid4()
    svc = StrikeService(clean_db, service.asset, ASSET_PATH, cache=StoneCache())
    svc.bootstrap_stone(stone2)
    past = now - TIME_THRESHOLD
    with psycopg.connect(clean_db) as conn:
        _set_tip(conn, stone2, seq=1, life_spent=0)
        _set_baseline(conn, stone2, seq=0, life=0, at=past)
        conn.commit()
    # Exactly 10 minutes with progress
    r_time = reconcile_stone_transactional(clean_db, stone2, now=past + TIME_THRESHOLD)
    assert r_time.action == "created" and "time" in r_time.threshold_reasons

    # Time elapsed but no progress → noop
    stone3 = uuid.uuid4()
    svc.bootstrap_stone(stone3)
    with psycopg.connect(clean_db) as conn:
        _set_tip(conn, stone3, seq=0, life_spent=0)
        _set_baseline(conn, stone3, seq=0, life=0, at=past)
        conn.commit()
    assert (
        reconcile_stone_transactional(clean_db, stone3, now=past + TIME_THRESHOLD).action
        == "noop"
    )


def test_coalesce_and_no_duplicate_active(service, stone_id, clean_db):
    with psycopg.connect(clean_db) as conn:
        _set_tip(conn, stone_id, seq=STRIKE_THRESHOLD)
        conn.commit()
    r1 = reconcile_stone_transactional(clean_db, stone_id)
    assert r1.action == "created"
    job_id = r1.job_id

    with psycopg.connect(clean_db) as conn:
        _set_tip(conn, stone_id, seq=STRIKE_THRESHOLD + 10, life_spent=LIFE_THRESHOLD)
        conn.commit()
    r2 = reconcile_stone_transactional(clean_db, stone_id)
    assert r2.action == "coalesced"
    assert r2.job_id == job_id
    assert r2.requested_seq == STRIKE_THRESHOLD + 10
    assert set(r2.threshold_reasons) >= {"strikes", "life"}

    with psycopg.connect(clean_db) as conn:
        jobs = _active_jobs(conn, stone_id)
    assert len(jobs) == 1


def test_pin_seq_not_cleared_on_coalesce(service, stone_id, clean_db):
    """Future worker may set pin_seq; coalesce must not overwrite it."""
    with psycopg.connect(clean_db) as conn:
        _set_tip(conn, stone_id, seq=STRIKE_THRESHOLD)
        conn.commit()
    r1 = reconcile_stone_transactional(clean_db, stone_id)
    with psycopg.connect(clean_db) as conn:
        conn.execute(
            """
            UPDATE snapshot_jobs SET status='claimed', pin_seq=%s, lease_owner='t'
            WHERE job_id=%s
            """,
            (STRIKE_THRESHOLD, r1.job_id),
        )
        _set_tip(conn, stone_id, seq=STRIKE_THRESHOLD + 5)
        conn.commit()
    r2 = reconcile_stone_transactional(clean_db, stone_id)
    assert r2.action == "coalesced"
    with psycopg.connect(clean_db, row_factory=dict_row) as conn:
        row = conn.execute(
            "SELECT pin_seq, requested_seq, status FROM snapshot_jobs WHERE job_id=%s",
            (r1.job_id,),
        ).fetchone()
    assert row["pin_seq"] == STRIKE_THRESHOLD
    assert row["requested_seq"] == STRIKE_THRESHOLD + 5
    assert row["status"] == "claimed"


def test_restart_and_downtime_recover_from_durable_state(service, stone_id, clean_db):
    """Crash after tip advance: next reconcile discovers work (no notify required)."""
    with psycopg.connect(clean_db) as conn:
        _set_tip(conn, stone_id, seq=STRIKE_THRESHOLD)
        conn.commit()
    # Simulate process death with no enqueue — only durable tip exists.
    r = reconcile_stone_transactional(clean_db, stone_id)
    assert r.action == "created"


def test_reconcile_rejects_autocommit_before_any_db_change(service, stone_id, clean_db):
    with psycopg.connect(clean_db) as conn:
        _set_tip(conn, stone_id, seq=STRIKE_THRESHOLD)
        conn.commit()
    with psycopg.connect(clean_db, autocommit=True) as conn:
        with pytest.raises(ValueError, match="autocommit=False"):
            reconcile_stone(conn, stone_id)
    with psycopg.connect(clean_db) as conn:
        assert _active_jobs(conn, stone_id) == []


def test_reconcile_transactional_connection_commits(service, stone_id, clean_db):
    with psycopg.connect(clean_db) as conn:
        assert conn.autocommit is False
        _set_tip(conn, stone_id, seq=STRIKE_THRESHOLD)
        conn.commit()
    r = reconcile_stone_transactional(clean_db, stone_id)
    assert r.action == "created"
    with psycopg.connect(clean_db) as conn:
        assert len(_active_jobs(conn, stone_id)) == 1


def test_reconcile_exception_rolls_back_without_partial_job(service, stone_id, clean_db):
    with psycopg.connect(clean_db) as conn:
        _set_tip(conn, stone_id, seq=STRIKE_THRESHOLD)
        conn.commit()
    with psycopg.connect(clean_db) as conn:
        assert conn.autocommit is False
        result = reconcile_stone(conn, stone_id)
        assert result.action == "created"
        # Job exists only inside the open transaction until commit.
        with pytest.raises(RuntimeError, match="simulated failure"):
            raise RuntimeError("simulated failure before commit")
        conn.rollback()
    with psycopg.connect(clean_db) as conn:
        assert _active_jobs(conn, stone_id) == []
        assert (
            conn.execute(
                "SELECT count(*) FROM snapshot_jobs WHERE stone_id=%s",
                (stone_id,),
            ).fetchone()[0]
            == 0
        )


def test_concurrent_reconcilers_one_job(service, stone_id, clean_db):
    with psycopg.connect(clean_db) as conn:
        _set_tip(conn, stone_id, seq=STRIKE_THRESHOLD)
        conn.commit()

    results: list = []
    errors: list = []

    def run():
        try:
            results.append(reconcile_stone_transactional(clean_db, stone_id))
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    with ThreadPoolExecutor(max_workers=4) as pool:
        futs = [pool.submit(run) for _ in range(8)]
        for f in futs:
            f.result(timeout=30)
    assert not errors
    created = [r for r in results if r.action == "created"]
    coalesced = [r for r in results if r.action == "coalesced"]
    assert len(created) == 1
    assert len(coalesced) == 7
    job_ids = {r.job_id for r in results}
    assert len(job_ids) == 1
    with psycopg.connect(clean_db) as conn:
        assert len(_active_jobs(conn, stone_id)) == 1


def test_independent_stones(service, stone_id, clean_db, asset):
    other = uuid.uuid4()
    StrikeService(clean_db, asset, ASSET_PATH, cache=StoneCache()).bootstrap_stone(other)
    with psycopg.connect(clean_db) as conn:
        _set_tip(conn, stone_id, seq=STRIKE_THRESHOLD)
        _set_tip(conn, other, seq=STRIKE_THRESHOLD)
        conn.commit()
    a = reconcile_stone_transactional(clean_db, stone_id)
    b = reconcile_stone_transactional(clean_db, other)
    assert a.action == "created" and b.action == "created"
    assert a.job_id != b.job_id


def test_reconcile_does_not_mutate_accounting_or_events(service, stone_id, clean_db):
    with psycopg.connect(clean_db, row_factory=dict_row) as conn:
        before = conn.execute(
            "SELECT seq, life_spent, mass_dfix, event_chain_digest FROM stones WHERE stone_id=%s",
            (stone_id,),
        ).fetchone()
        events_before = conn.execute(
            "SELECT count(*) AS c FROM strike_events WHERE stone_id=%s", (stone_id,)
        ).fetchone()["c"]
        idemp_before = conn.execute(
            "SELECT count(*) AS c FROM strike_idempotency WHERE stone_id=%s", (stone_id,)
        ).fetchone()["c"]
        _set_tip(conn, stone_id, seq=STRIKE_THRESHOLD)
        conn.commit()
    reconcile_stone_transactional(clean_db, stone_id)
    with psycopg.connect(clean_db, row_factory=dict_row) as conn:
        after = conn.execute(
            "SELECT seq, life_spent, mass_dfix, event_chain_digest FROM stones WHERE stone_id=%s",
            (stone_id,),
        ).fetchone()
        events_after = conn.execute(
            "SELECT count(*) AS c FROM strike_events WHERE stone_id=%s", (stone_id,)
        ).fetchone()["c"]
        idemp_after = conn.execute(
            "SELECT count(*) AS c FROM strike_idempotency WHERE stone_id=%s", (stone_id,)
        ).fetchone()["c"]
    assert after["seq"] == STRIKE_THRESHOLD
    assert after["life_spent"] == before["life_spent"]
    assert after["mass_dfix"] == before["mass_dfix"]
    assert after["event_chain_digest"] == before["event_chain_digest"]
    assert events_after == events_before == 0
    assert idemp_after == idemp_before == 0


def test_verified_pointer_advances_baseline_at_schema_level(service, stone_id, clean_db):
    """Future publish would update pointer + baseline together; reconcile uses baseline."""
    snap_id = uuid.uuid4()
    now = datetime.now(timezone.utc)
    with psycopg.connect(clean_db) as conn:
        # Minimal verified snapshot row for FK (payload stub).
        conn.execute(
            """
            INSERT INTO stone_snapshots (
              snapshot_id, stone_id, seq, state_version,
              life_spent, action_count, mass_dfix, engine_version,
              asset_binary_sha256, hardness_lut_sha256,
              event_chain_digest, physical_fingerprint,
              payload, payload_sha256
            ) VALUES (
              %s, %s, 100, 100,
              50, 1, (SELECT mass_dfix FROM stones WHERE stone_id=%s), 'test',
              %s, %s,
              %s, %s,
              '\\x00'::bytea, %s
            )
            """,
            (
                snap_id,
                stone_id,
                stone_id,
                "a" * 64,
                "b" * 64,
                "c" * 64,
                "d" * 64,
                "e" * 64,
            ),
        )
        conn.execute(
            """
            UPDATE stones SET
              last_snapshot_id = %s,
              last_snapshot_seq = 100,
              snapshot_schedule_baseline_seq = 100,
              snapshot_schedule_baseline_life_spent = 50,
              snapshot_schedule_baseline_at = %s,
              seq = 100,
              state_version = 100,
              life_spent = 50
            WHERE stone_id = %s
            """,
            (snap_id, now, stone_id),
        )
        conn.commit()
    # Tip equals baseline → no job
    assert reconcile_stone_transactional(clean_db, stone_id, now=now).action == "noop"
    # Progress beyond verified baseline
    with psycopg.connect(clean_db) as conn:
        _set_tip(conn, stone_id, seq=100 + STRIKE_THRESHOLD, life_spent=50)
        conn.commit()
    r = reconcile_stone_transactional(clean_db, stone_id, now=now)
    assert r.action == "created"
    assert r.evaluation.baseline_seq == 100
    assert r.evaluation.has_verified_snapshot is True
