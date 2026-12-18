"""Claim → capture → serialize → upload loop (non-traffic / dry-run path).

Does not authorise Railway cutover. Concurrent p95 is not claimed here.
"""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone

import psycopg
import pytest
from psycopg.rows import dict_row

from persistence.contracts import StrikeRequest
from persistence.object_storage_memory import InMemoryObjectStorage
from persistence.object_storage import snapshot_object_key as snap_key
from persistence.snapshot_claim_capture import (
    ClaimCaptureOutcome,
    list_claimable_jobs,
    run_claim_capture_upload_pass,
)
from persistence.snapshot_workers import EXIT_CONFIG, EXIT_OK, main
from persistence.tests.conftest import ASSET_PATH, face_ray

_MEMORY_ENV = {
    "DENT_OBJECT_STORAGE": "memory",
    "DENT_OBJECT_STORAGE_ALLOW_MEMORY": "1",
}


def _pointer(dsn: str, stone_id: uuid.UUID) -> dict:
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        return conn.execute(
            """
            SELECT seq, last_snapshot_seq, last_snapshot_id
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


def _insert_pending(dsn: str, stone_id: uuid.UUID, requested_seq: int) -> uuid.UUID:
    job_id = uuid.uuid4()
    now = datetime.now(timezone.utc)
    with psycopg.connect(dsn) as conn:
        conn.execute(
            """
            INSERT INTO snapshot_jobs (
              job_id, stone_id, threshold_reasons, requested_seq,
              pin_seq, status, attempt_count, created_at, updated_at
            ) VALUES (
              %s, %s, %s, %s,
              NULL, 'pending', 0, %s, %s
            )
            """,
            (job_id, stone_id, ["strikes"], requested_seq, now, now),
        )
        conn.commit()
    return job_id


def test_claim_capture_upload_cli_requires_target(capsys):
    code = main(
        ["claim-capture-upload", "--asset", str(ASSET_PATH)],
        environ=dict(_MEMORY_ENV),
    )
    err = capsys.readouterr().err
    assert code == EXIT_CONFIG
    assert "--stone-id" in err or "--all" in err


def test_claim_capture_upload_dry_run_cli_no_dsn_still_config(capsys):
    code = main(
        [
            "claim-capture-upload",
            "--all",
            "--dry-run",
            "--asset",
            str(ASSET_PATH),
        ],
        environ=dict(_MEMORY_ENV),
    )
    err = capsys.readouterr().err
    assert code == EXIT_CONFIG
    assert "DENT_STAGE21_DSN" in err


def test_dry_run_lists_pending_without_mutating(
    service, stone_id, principal, asset, clean_db
):
    _accept_n(service, stone_id, principal, 2)
    tip = _pointer(clean_db, stone_id)
    job_id = _insert_pending(clean_db, stone_id, int(tip["seq"]))
    storage = InMemoryObjectStorage()

    report = run_claim_capture_upload_pass(
        dsn=clean_db,
        storage=storage,
        asset=asset,
        stone_id=stone_id,
        dry_run=True,
        publish=True,
        use_fast_core=False,
    )
    assert report.ok
    assert report.dry_run is True
    assert len(report.items) == 1
    item = report.items[0]
    assert item.outcome == ClaimCaptureOutcome.DRY_RUN
    assert item.job_id == job_id
    assert item.pin_seq == int(tip["seq"])

    row = _job_row(clean_db, job_id)
    assert row["status"] == "pending"
    assert row["pin_seq"] is None
    assert tip["last_snapshot_seq"] is None
    assert list(storage.list_keys("dent/v1/stones")) == []


def test_full_loop_pending_to_completed(
    service, stone_id, principal, asset, clean_db
):
    _accept_n(service, stone_id, principal, 3)
    tip = _pointer(clean_db, stone_id)
    seq = int(tip["seq"])
    job_id = _insert_pending(clean_db, stone_id, seq)
    storage = InMemoryObjectStorage()

    report = run_claim_capture_upload_pass(
        dsn=clean_db,
        storage=storage,
        asset=asset,
        job_ids=[job_id],
        lease_owner="test-worker",
        dry_run=False,
        publish=True,
        use_fast_core=False,
    )
    assert report.ok
    assert len(report.items) == 1
    item = report.items[0]
    assert item.outcome == ClaimCaptureOutcome.COMPLETED
    assert item.pin_seq == seq
    assert item.final_status == "completed"
    key = snap_key(stone_id, seq=seq, state_version=seq)
    assert storage.exists(key)

    row = _job_row(clean_db, job_id)
    assert row["status"] == "completed"
    tip2 = _pointer(clean_db, stone_id)
    assert int(tip2["last_snapshot_seq"]) == seq
    assert tip2["last_snapshot_id"] is not None


def test_no_publish_leaves_uploading_for_recovery(
    service, stone_id, principal, asset, clean_db
):
    _accept_n(service, stone_id, principal, 2)
    tip = _pointer(clean_db, stone_id)
    seq = int(tip["seq"])
    job_id = _insert_pending(clean_db, stone_id, seq)
    storage = InMemoryObjectStorage()

    report = run_claim_capture_upload_pass(
        dsn=clean_db,
        storage=storage,
        asset=asset,
        job_ids=[job_id],
        lease_owner="test-worker",
        publish=False,
        use_fast_core=False,
    )
    assert report.ok
    item = report.items[0]
    assert item.outcome == ClaimCaptureOutcome.UPLOADED_PENDING_PUBLISH
    assert item.final_status == "uploading"
    row = _job_row(clean_db, job_id)
    assert row["status"] == "uploading"
    assert storage.exists(snap_key(stone_id, seq=seq, state_version=seq))
    tip2 = _pointer(clean_db, stone_id)
    assert tip2["last_snapshot_seq"] is None


def test_list_claimable_includes_pending(service, stone_id, principal, clean_db):
    _accept_n(service, stone_id, principal, 1)
    tip = _pointer(clean_db, stone_id)
    job_id = _insert_pending(clean_db, stone_id, int(tip["seq"]))
    jobs = list_claimable_jobs(clean_db, stone_id=stone_id)
    assert any(j.job_id == job_id for j in jobs)


def test_dry_run_cli_emits_json(service, stone_id, principal, asset, clean_db, capsys):
    _accept_n(service, stone_id, principal, 2)
    tip = _pointer(clean_db, stone_id)
    _insert_pending(clean_db, stone_id, int(tip["seq"]))
    env = {
        **_MEMORY_ENV,
        "DENT_STAGE21_DSN": clean_db,
        "DENT_DEPLOYMENT_MODE": "prep",
    }
    code = main(
        [
            "claim-capture-upload",
            "--stone-id",
            str(stone_id),
            "--dry-run",
            "--asset",
            str(ASSET_PATH),
        ],
        environ=env,
    )
    out = capsys.readouterr().out
    assert code == EXIT_OK
    payload = json.loads(out.strip().splitlines()[-1])
    assert payload["command"] == "claim-capture-upload"
    assert payload["dry_run"] is True
    assert payload["cutover_authorised"] is False
    assert payload["ok"] is True
    assert len(payload["items"]) >= 1
