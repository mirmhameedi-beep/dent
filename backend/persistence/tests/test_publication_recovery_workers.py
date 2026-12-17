"""Worker + store integration: outbox publication recovery and completion races.

Covers the Wave 3 worker scenarios against the durable Stage 2.1 store:

1. crash-between-complete-and-publish — object durable, CAS pointer not yet
   advanced; ``recover-publication`` / ``run_publication_recovery_pass`` wins.
2. duplicate UUID — exactly-once accept + D3 permanent retention (no DELETE).
3. final-tap race — concurrent terminal strikes; exactly one completion winner.

Not a Railway cutover. Concurrent same-stone p95 &lt; 15 ms is not claimed here.
"""
from __future__ import annotations

import json
import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import psycopg
import pytest
from psycopg.rows import dict_row

from persistence.contracts import (
    PERMANENT_UUID_RETENTION,
    StrikeRequest,
)
from persistence.object_storage import build_dentsnp1_metadata, snapshot_object_key
from persistence.object_storage_memory import InMemoryObjectStorage
from persistence.pinned_capture import export_dentsnp1_from_capture
from persistence.reconstruction import state_with_opening_life
from persistence.snapshot_publication_recovery import (
    PublicationRecoveryOutcome,
    list_publication_recovery_candidates,
    recover_publication_for_job,
    run_publication_recovery_pass,
)
from persistence.snapshot_recovery import recover_stone_state
from persistence.snapshot_workers import EXIT_CONFIG, EXIT_OK, main
from persistence.stone_service import StoneCache, StrikeService
from persistence.tests.conftest import ASSET_PATH, face_ray
from physics.product_locks import D3_PERMANENT_UUID_RETENTION

_LATE_LIFE_REMAINING = 1_500


def _pointer(dsn: str, stone_id: uuid.UUID) -> dict:
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        return conn.execute(
            """
            SELECT seq, completed, last_snapshot_id, last_snapshot_seq,
                   life_spent, opening_life_spent, "L0", event_chain_digest
            FROM stones WHERE stone_id=%s
            """,
            (stone_id,),
        ).fetchone()


def _job_row(dsn: str, job_id: uuid.UUID) -> dict:
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        return conn.execute(
            "SELECT * FROM snapshot_jobs WHERE job_id=%s",
            (job_id,),
        ).fetchone()


def _accept_n(service, stone_id, principal, n: int) -> None:
    for _ in range(n):
        o, d = face_ray()
        r = service.process_strike(
            principal,
            StrikeRequest(
                stone_id=stone_id,
                client_strike_uuid=uuid.uuid4(),
                origin_fix=o,
                dir_fix=d,
                tool_class="chisel",
            ),
        )
        assert r.outcome_kind == "accepted", r


def _store_capture(storage, cap) -> str:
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


def _seed_crash_between_upload_and_publish(
    *,
    dsn: str,
    service: StrikeService,
    stone_id: uuid.UUID,
    principal,
    asset,
    storage: InMemoryObjectStorage,
    seq: int,
    status: str = "publishing",
) -> uuid.UUID:
    """Capture+upload durable object, leave outbox job stuck before CAS publish."""
    _accept_n(service, stone_id, principal, seq)
    tip = _pointer(dsn, stone_id)
    assert int(tip["seq"]) == seq
    assert tip["last_snapshot_seq"] is None
    cap = service.capture_pinned_state(stone_id, target_seq=seq, use_fast_core=False)
    key = _store_capture(storage, cap)
    assert storage.exists(key)
    job_id = uuid.uuid4()
    now = datetime.now(timezone.utc)
    with psycopg.connect(dsn) as conn:
        conn.execute(
            """
            INSERT INTO snapshot_jobs (
              job_id, stone_id, threshold_reasons, requested_seq,
              pin_seq, status, lease_owner, lease_until, attempt_count,
              created_at, updated_at
            ) VALUES (
              %s, %s, %s, %s,
              %s, %s, %s, %s, 1,
              %s, %s
            )
            """,
            (
                job_id,
                stone_id,
                ["strikes"],
                seq,
                seq,
                status,
                "crashed-worker",
                now - timedelta(minutes=5),
                now,
                now,
            ),
        )
        conn.commit()
    assert tip["last_snapshot_seq"] is None
    return job_id


def _drill_req(stone_id, origin, direction, *, cuid: uuid.UUID | None = None):
    return StrikeRequest(
        stone_id=stone_id,
        client_strike_uuid=cuid or uuid.uuid4(),
        origin_fix=origin,
        dir_fix=direction,
        tool_class="drill",
    )


def _install_late_life_opening(service, stone_id, asset) -> int:
    mem = service.cache.get(stone_id)
    assert mem is not None
    opening = mem.L0 - _LATE_LIFE_REMAINING
    state = state_with_opening_life(mem, asset, opening)
    with psycopg.connect(service.dsn) as conn:
        updated = conn.execute(
            """
            UPDATE stones
               SET life_spent = %s,
                   opening_life_spent = %s
             WHERE stone_id = %s
               AND seq = 0
               AND completed = false
               AND life_spent = 0
            """,
            (opening, opening, stone_id),
        )
        assert updated.rowcount == 1
        conn.commit()
    service.cache.set(stone_id, state)
    return opening


# ---------------------------------------------------------------------------
# 1) crash-between-complete-and-publish
# ---------------------------------------------------------------------------


def test_crash_between_complete_and_publish_recovered_by_worker(
    service, stone_id, principal, asset, clean_db
):
    """Object uploaded; CAS not done; publication recovery advances pointer."""
    storage = InMemoryObjectStorage()
    job_id = _seed_crash_between_upload_and_publish(
        dsn=clean_db,
        service=service,
        stone_id=stone_id,
        principal=principal,
        asset=asset,
        storage=storage,
        seq=2,
        status="publishing",
    )
    before = _pointer(clean_db, stone_id)
    assert before["last_snapshot_seq"] is None
    candidates = list_publication_recovery_candidates(clean_db, stone_id=stone_id)
    assert len(candidates) == 1
    assert candidates[0].job_id == job_id

    report = run_publication_recovery_pass(
        dsn=clean_db,
        storage=storage,
        asset=asset,
        stone_id=stone_id,
        use_fast_core=False,
    )
    assert report.ok
    assert len(report.recovered) == 1
    item = report.recovered[0]
    assert item.outcome == PublicationRecoveryOutcome.PUBLISHED
    assert item.job_completed is True
    assert item.last_snapshot_seq == 2

    after = _pointer(clean_db, stone_id)
    assert after["last_snapshot_seq"] == 2
    assert after["last_snapshot_id"] is not None
    assert _job_row(clean_db, job_id)["status"] == "completed"

    # Idempotent second pass: job terminal, nothing to recover.
    again = run_publication_recovery_pass(
        dsn=clean_db,
        storage=storage,
        asset=asset,
        stone_id=stone_id,
        use_fast_core=False,
    )
    assert again.ok
    assert again.recovered == []
    assert _pointer(clean_db, stone_id)["last_snapshot_seq"] == 2


def test_crash_between_complete_and_publish_via_cli_entrypoint(
    service, stone_id, principal, asset, clean_db, monkeypatch, capsys
):
    storage = InMemoryObjectStorage()
    job_id = _seed_crash_between_upload_and_publish(
        dsn=clean_db,
        service=service,
        stone_id=stone_id,
        principal=principal,
        asset=asset,
        storage=storage,
        seq=1,
        status="verifying",
    )
    monkeypatch.setattr(
        "persistence.snapshot_workers.build_worker_object_storage",
        lambda _env: storage,
    )
    code = main(
        [
            "recover-publication",
            "--stone-id",
            str(stone_id),
            "--asset",
            str(ASSET_PATH),
        ],
        environ={
            "DENT_OBJECT_STORAGE": "memory",
            "DENT_OBJECT_STORAGE_ALLOW_MEMORY": "1",
            "DENT_STAGE21_DSN": clean_db,
        },
    )
    captured = capsys.readouterr()
    assert code == EXIT_OK, captured
    job = _job_row(clean_db, job_id)
    assert job is not None, "publication outbox job missing after recover-publication"
    assert job["status"] == "completed"
    assert _pointer(clean_db, stone_id)["last_snapshot_seq"] == 1
    payload = json.loads(captured.out)
    assert payload["command"] == "recover-publication"
    assert payload["ok"] is True
    assert len(payload["recovered"]) == 1


def test_recover_publication_refuses_implicit_memory(capsys):
    code = main(
        ["recover-publication", "--all", "--asset", str(ASSET_PATH)],
        environ={},
    )
    err = capsys.readouterr().err
    assert code == EXIT_CONFIG
    assert "DENT_OBJECT_STORAGE" in err or "DENT_STAGE21_DSN" in err


# ---------------------------------------------------------------------------
# 2) duplicate UUID — exactly-once / D3 retention
# ---------------------------------------------------------------------------


def test_duplicate_uuid_exactly_once_with_d3_retention(
    service, principal, stone_id, clean_db
):
    """Concurrent same-UUID retries: one fresh accept, one replay; row retained."""
    assert D3_PERMANENT_UUID_RETENTION is True
    assert PERMANENT_UUID_RETENTION is True
    cuid = uuid.uuid4()
    o, d = face_ray()
    req = StrikeRequest(
        stone_id=stone_id,
        client_strike_uuid=cuid,
        origin_fix=o,
        dir_fix=d,
        tool_class="chisel",
    )
    results: list = []
    barrier = threading.Barrier(8)

    def run():
        barrier.wait(timeout=30)
        results.append(service.process_strike(principal, req))

    with ThreadPoolExecutor(max_workers=8) as pool:
        futs = [pool.submit(run) for _ in range(8)]
        for f in futs:
            f.result(timeout=60)

    assert len(results) == 8
    fresh = [r for r in results if not r.idempotent_replay]
    replay = [r for r in results if r.idempotent_replay]
    assert len(fresh) == 1
    assert len(replay) == 7
    assert all(r.outcome_kind == "accepted" for r in results)
    with psycopg.connect(clean_db, row_factory=dict_row) as conn:
        events = conn.execute(
            "SELECT count(*)::int AS c FROM strike_events WHERE stone_id=%s",
            (stone_id,),
        ).fetchone()["c"]
        idem = conn.execute(
            """
            SELECT is_tombstone, response_compact IS NOT NULL AS has_body
            FROM strike_idempotency WHERE client_strike_uuid=%s
            """,
            (cuid,),
        ).fetchone()
    assert events == 1
    assert idem is not None
    assert idem["is_tombstone"] is False
    assert idem["has_body"] is True

    # D3: compact to tombstone must never DELETE the UUID identity row.
    with psycopg.connect(clean_db) as conn:
        conn.execute(
            """
            UPDATE strike_idempotency
               SET full_response_expires_at = %s
             WHERE client_strike_uuid = %s
            """,
            (datetime.now(timezone.utc) - timedelta(seconds=1), cuid),
        )
        conn.commit()
    assert service.compact_expired_full_responses() == 1
    with psycopg.connect(clean_db, row_factory=dict_row) as conn:
        row = conn.execute(
            """
            SELECT is_tombstone, response_compact
            FROM strike_idempotency WHERE client_strike_uuid=%s
            """,
            (cuid,),
        ).fetchone()
        still = conn.execute(
            "SELECT count(*)::int AS c FROM strike_idempotency WHERE client_strike_uuid=%s",
            (cuid,),
        ).fetchone()["c"]
    assert still == 1
    assert row["is_tombstone"] is True
    assert row["response_compact"] is None
    expired = service.process_strike(principal, req)
    assert expired.outcome_kind == "idempotency_expired"
    assert expired.idempotent_replay


# ---------------------------------------------------------------------------
# 3) final-tap race — exactly 1 winner
# ---------------------------------------------------------------------------


def test_final_tap_race_exactly_one_completion_winner(
    service, stone_id, principal, asset, clean_db
):
    """Two concurrent terminal drills at late-life: exactly one completes the stone."""
    _install_late_life_opening(service, stone_id, asset)
    origin, direction = face_ray()
    ordinary = service.process_strike(
        principal, _drill_req(stone_id, origin, direction)
    )
    assert ordinary.outcome_kind == "accepted"
    assert ordinary.reason == "accepted"
    mid = _pointer(clean_db, stone_id)
    assert mid["completed"] is False
    assert int(mid["seq"]) == 1

    # Two racers share the coalescer / FOR UPDATE tip; only one terminal accept.
    a = StrikeService(clean_db, asset, ASSET_PATH, cache=StoneCache())
    b = StrikeService(clean_db, asset, ASSET_PATH, cache=StoneCache())
    barrier = threading.Barrier(2)
    outcomes: list = []

    def race(svc: StrikeService):
        barrier.wait(timeout=30)
        outcomes.append(
            svc.process_strike(
                principal, _drill_req(stone_id, origin, direction)
            )
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        fa = pool.submit(race, a)
        fb = pool.submit(race, b)
        fa.result(timeout=60)
        fb.result(timeout=60)

    assert len(outcomes) == 2
    accepted = [r for r in outcomes if r.outcome_kind == "accepted"]
    rejected = [r for r in outcomes if r.outcome_kind != "accepted"]
    # Exactly one accepted terminal; the other sees completed or is rejected.
    assert len(accepted) == 1, outcomes
    assert accepted[0].reason == "terminal_disposal"
    assert len(rejected) == 1
    assert rejected[0].outcome_kind == "completed"
    assert rejected[0].reason == "completed"
    tip = _pointer(clean_db, stone_id)
    assert tip["completed"] is True
    assert int(tip["seq"]) == 2
    assert int(tip["life_spent"]) == int(tip["L0"])
    with psycopg.connect(clean_db) as conn:
        n = conn.execute(
            "SELECT count(*)::int FROM strike_events WHERE stone_id=%s",
            (stone_id,),
        ).fetchone()[0]
    assert n == 2  # ordinary + exactly one terminal
    # Post-completion strike is refused.
    post = service.process_strike(
        principal, _drill_req(stone_id, origin, direction)
    )
    assert post.outcome_kind == "completed"
    assert post.reason == "completed"
    tip2 = _pointer(clean_db, stone_id)
    assert tip2["completed"] is True
    assert int(tip2["seq"]) == 2


def test_final_tap_then_crash_before_publish_recovers_completed_tip(
    service, stone_id, principal, asset, clean_db
):
    """Completed tip + uploaded object + stuck job → worker publishes → recover installs."""
    _install_late_life_opening(service, stone_id, asset)
    origin, direction = face_ray()
    ordinary = service.process_strike(
        principal, _drill_req(stone_id, origin, direction)
    )
    assert ordinary.outcome_kind == "accepted"
    terminal = service.process_strike(
        principal, _drill_req(stone_id, origin, direction)
    )
    assert terminal.outcome_kind == "accepted"
    assert terminal.reason == "terminal_disposal"
    tip = _pointer(clean_db, stone_id)
    assert tip["completed"] is True
    seq = int(tip["seq"])

    storage = InMemoryObjectStorage()
    cap = service.capture_pinned_state(stone_id, target_seq=seq, use_fast_core=False)
    _store_capture(storage, cap)
    job_id = uuid.uuid4()
    now = datetime.now(timezone.utc)
    with psycopg.connect(clean_db) as conn:
        conn.execute(
            """
            INSERT INTO snapshot_jobs (
              job_id, stone_id, threshold_reasons, requested_seq,
              pin_seq, status, attempt_count, created_at, updated_at
            ) VALUES (
              %s, %s, %s, %s, %s, 'publishing', 1, %s, %s
            )
            """,
            (job_id, stone_id, ["life"], seq, seq, now, now),
        )
        conn.commit()
    assert _pointer(clean_db, stone_id)["last_snapshot_seq"] is None

    report = run_publication_recovery_pass(
        dsn=clean_db,
        storage=storage,
        asset=asset,
        stone_id=stone_id,
        use_fast_core=False,
    )
    assert report.ok and report.recovered
    assert _pointer(clean_db, stone_id)["last_snapshot_seq"] == seq
    assert _job_row(clean_db, job_id)["status"] == "completed"

    service.cache = StoneCache()
    recovered = recover_stone_state(
        dsn=clean_db,
        storage=storage,
        asset=asset,
        stone_id=stone_id,
        cache=service.cache,
        use_fast_core=False,
    )
    assert recovered.success
    assert recovered.completed is True
    assert recovered.recovered_seq == seq
    assert service.cache.get(stone_id).completed is True


def test_concurrent_publication_recovery_exactly_one_publish_winner(
    service, stone_id, principal, asset, clean_db
):
    """Two recovery workers on the same stuck job: one publishes, job completes once."""
    storage = InMemoryObjectStorage()
    job_id = _seed_crash_between_upload_and_publish(
        dsn=clean_db,
        service=service,
        stone_id=stone_id,
        principal=principal,
        asset=asset,
        storage=storage,
        seq=1,
        status="uploading",
    )
    barrier = threading.Barrier(2)
    items = []

    def worker():
        barrier.wait(timeout=30)
        items.append(
            recover_publication_for_job(
                dsn=clean_db,
                storage=storage,
                asset=asset,
                job_id=job_id,
                use_fast_core=False,
            )
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        futs = [pool.submit(worker) for _ in range(2)]
        for f in futs:
            f.result(timeout=60)

    published = [
        i
        for i in items
        if i.outcome == PublicationRecoveryOutcome.PUBLISHED
    ]
    idempotent = [
        i
        for i in items
        if i.outcome == PublicationRecoveryOutcome.IDEMPOTENT
    ]
    locked = [
        i
        for i in items
        if i.outcome == PublicationRecoveryOutcome.SKIPPED_LOCKED
    ]
    # Exactly one CAS publish winner; peer may be idempotent or skipped-locked.
    assert len(published) == 1, items
    assert len(published) + len(idempotent) + len(locked) == 2
    assert _pointer(clean_db, stone_id)["last_snapshot_seq"] == 1
    assert _job_row(clean_db, job_id)["status"] == "completed"
