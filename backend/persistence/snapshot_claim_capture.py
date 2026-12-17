"""Claim → capture → serialize → upload for pending snapshot jobs.

Completes the designed Gate 2.2 job loop up through a durable object write,
then either CAS-publishes (full loop) or leaves the job in ``uploading`` for
``recover-publication`` when publish is deferred.

Job states (STAGE2_SNAPSHOT_ARCHITECTURE)::

    pending → claimed → capturing → serializing → uploading
        → verifying → publishing → completed

This module does not deploy Railway and does not authorise production cutover.
``--dry-run`` lists claimable work without mutating PostgreSQL or object storage.
"""
from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from enum import Enum

import psycopg
from psycopg.rows import dict_row

from physics.asset import LoadedStoneAsset

from .object_storage import (
    ObjectStorage,
    ObjectStorageError,
    build_dentsnp1_metadata,
    snapshot_object_key,
)
from .pinned_capture import (
    CaptureError,
    capture_pinned_state,
    export_dentsnp1_from_capture,
)
from .snapshot_publication_recovery import mark_snapshot_job_completed
from .snapshot_publish import (
    SnapshotVerificationError,
    verify_and_publish_snapshot,
)
from .stone_service import StoneCache

# Statuses a worker may claim (fresh pending, or lease-expired in-flight before upload).
CLAIMABLE_STATUSES: tuple[str, ...] = (
    "pending",
    "retry_scheduled",
    "claimed",
    "capturing",
    "serializing",
)

# In-flight statuses that require an expired lease before another worker may steal.
LEASE_PROTECTED_STATUSES: frozenset[str] = frozenset(
    {"claimed", "capturing", "serializing"}
)

DEFAULT_LEASE = timedelta(minutes=10)


class ClaimCaptureOutcome(str, Enum):
    DRY_RUN = "dry_run"
    COMPLETED = "completed"
    UPLOADED_PENDING_PUBLISH = "uploaded_pending_publish"
    SKIPPED_LOCKED = "skipped_locked"
    SKIPPED_NO_TIP = "skipped_no_tip"
    SKIPPED_EMPTY = "skipped_empty"
    ERROR = "error"


@dataclass(frozen=True, slots=True)
class ClaimableJob:
    job_id: uuid.UUID
    stone_id: uuid.UUID
    status: str
    requested_seq: int
    pin_seq: int | None
    lease_owner: str | None
    lease_until: datetime | None


@dataclass(frozen=True, slots=True)
class ClaimCaptureItem:
    job_id: uuid.UUID
    stone_id: uuid.UUID | None
    outcome: ClaimCaptureOutcome
    pin_seq: int | None = None
    object_key: str | None = None
    final_status: str | None = None
    publish_status: str | None = None
    detail: str = ""


@dataclass
class ClaimCaptureReport:
    items: list[ClaimCaptureItem] = field(default_factory=list)
    dry_run: bool = False

    @property
    def ok(self) -> bool:
        return not any(i.outcome == ClaimCaptureOutcome.ERROR for i in self.items)


def list_claimable_jobs(
    dsn: str,
    *,
    stone_id: uuid.UUID | None = None,
    now: datetime | None = None,
) -> list[ClaimableJob]:
    """List jobs a worker may claim (pending / retry / expired lease)."""
    now = now or datetime.now(timezone.utc)
    clauses = ["status = ANY(%s)"]
    params: list[object] = [list(CLAIMABLE_STATUSES)]
    if stone_id is not None:
        clauses.append("stone_id = %s")
        params.append(stone_id)
    where = " AND ".join(clauses)
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"""
                SELECT job_id, stone_id, status, requested_seq, pin_seq,
                       lease_owner, lease_until
                FROM snapshot_jobs
                WHERE {where}
                ORDER BY updated_at, job_id
                """,
                params,
            )
            rows = cur.fetchall()
    out: list[ClaimableJob] = []
    for row in rows:
        status = str(row["status"])
        lease_until = row["lease_until"]
        if status in LEASE_PROTECTED_STATUSES:
            if lease_until is not None and lease_until > now:
                continue
        out.append(
            ClaimableJob(
                job_id=row["job_id"],
                stone_id=row["stone_id"],
                status=status,
                requested_seq=int(row["requested_seq"]),
                pin_seq=(
                    int(row["pin_seq"]) if row["pin_seq"] is not None else None
                ),
                lease_owner=row["lease_owner"],
                lease_until=lease_until,
            )
        )
    return out


def _advance_job(
    conn: psycopg.Connection,
    job_id: uuid.UUID,
    *,
    status: str,
    lease_owner: str,
    lease_until: datetime,
    pin_seq: int | None = None,
    last_error: str | None = None,
    bump_attempt: bool = False,
) -> bool:
    if conn.autocommit:
        raise ValueError("_advance_job requires autocommit=False")
    sets = [
        "status = %s",
        "lease_owner = %s",
        "lease_until = %s",
        "updated_at = %s",
        "last_error = %s",
    ]
    params: list[object] = [
        status,
        lease_owner,
        lease_until,
        datetime.now(timezone.utc),
        last_error,
    ]
    if pin_seq is not None:
        sets.append("pin_seq = COALESCE(pin_seq, %s)")
        params.append(pin_seq)
    if bump_attempt:
        sets.append("attempt_count = attempt_count + 1")
    params.append(job_id)
    with conn.cursor() as cur:
        cur.execute(
            f"""
            UPDATE snapshot_jobs
               SET {", ".join(sets)}
             WHERE job_id = %s
            """,
            params,
        )
        return cur.rowcount == 1


def _read_tip_seq(conn: psycopg.Connection, stone_id: uuid.UUID) -> int:
    with conn.cursor() as cur:
        cur.execute("SELECT seq FROM stones WHERE stone_id = %s", (stone_id,))
        row = cur.fetchone()
    if row is None:
        raise LookupError(f"stone {stone_id} not found")
    return int(row["seq"])


def claim_job(
    dsn: str,
    job_id: uuid.UUID,
    *,
    lease_owner: str,
    lease: timedelta = DEFAULT_LEASE,
    now: datetime | None = None,
) -> ClaimableJob | None:
    """Atomically claim one job. Returns None if locked or not claimable."""
    now = now or datetime.now(timezone.utc)
    lease_until = now + lease
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT job_id, stone_id, status, requested_seq, pin_seq,
                       lease_owner, lease_until
                FROM snapshot_jobs
                WHERE job_id = %s
                FOR UPDATE SKIP LOCKED
                """,
                (job_id,),
            )
            row = cur.fetchone()
        if row is None:
            conn.commit()
            return None
        status = str(row["status"])
        if status not in CLAIMABLE_STATUSES:
            conn.commit()
            return None
        if status in LEASE_PROTECTED_STATUSES:
            existing_until = row["lease_until"]
            if existing_until is not None and existing_until > now:
                conn.commit()
                return None
        tip = _read_tip_seq(conn, row["stone_id"])
        if tip <= 0:
            conn.commit()
            return None
        pin = int(row["pin_seq"]) if row["pin_seq"] is not None else tip
        if tip < pin:
            # Tip cannot go backwards; refuse rather than pin above tip.
            conn.commit()
            return None
        # Prefer existing pin; otherwise pin to tip at claim time.
        if row["pin_seq"] is None:
            pin = tip
        _advance_job(
            conn,
            job_id,
            status="claimed",
            lease_owner=lease_owner,
            lease_until=lease_until,
            pin_seq=pin,
            bump_attempt=True,
        )
        conn.commit()
        return ClaimableJob(
            job_id=job_id,
            stone_id=row["stone_id"],
            status="claimed",
            requested_seq=int(row["requested_seq"]),
            pin_seq=pin,
            lease_owner=lease_owner,
            lease_until=lease_until,
        )


def run_claim_capture_upload_for_job(
    *,
    dsn: str,
    storage: ObjectStorage,
    asset: LoadedStoneAsset,
    job_id: uuid.UUID,
    lease_owner: str,
    cache: StoneCache | None = None,
    dry_run: bool = False,
    publish: bool = True,
    use_fast_core: bool = True,
    lease: timedelta = DEFAULT_LEASE,
) -> ClaimCaptureItem:
    """Run one job through claim → capture → serialize → upload [(→ publish)]."""
    if dry_run:
        candidates = [
            c for c in list_claimable_jobs(dsn) if c.job_id == job_id
        ]
        if not candidates:
            return ClaimCaptureItem(
                job_id=job_id,
                stone_id=None,
                outcome=ClaimCaptureOutcome.SKIPPED_EMPTY,
                detail="not claimable (missing, locked, or active lease)",
            )
        c = candidates[0]
        with psycopg.connect(dsn, row_factory=dict_row) as conn:
            tip = _read_tip_seq(conn, c.stone_id)
        planned_pin = c.pin_seq if c.pin_seq is not None else tip
        key = (
            None
            if planned_pin <= 0
            else snapshot_object_key(
                c.stone_id, seq=planned_pin, state_version=planned_pin
            )
        )
        return ClaimCaptureItem(
            job_id=c.job_id,
            stone_id=c.stone_id,
            outcome=ClaimCaptureOutcome.DRY_RUN,
            pin_seq=planned_pin if planned_pin > 0 else None,
            object_key=key,
            final_status=c.status,
            detail=(
                f"would claim status={c.status} → claimed→…→"
                f"{'completed' if publish else 'uploading'}; tip={tip}"
            ),
        )

    claimed = claim_job(dsn, job_id, lease_owner=lease_owner, lease=lease)
    if claimed is None:
        with psycopg.connect(dsn, row_factory=dict_row) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT stone_id, status FROM snapshot_jobs WHERE job_id=%s",
                    (job_id,),
                )
                exists = cur.fetchone()
        if exists is None:
            return ClaimCaptureItem(
                job_id=job_id,
                stone_id=None,
                outcome=ClaimCaptureOutcome.ERROR,
                detail="job not found",
            )
        return ClaimCaptureItem(
            job_id=job_id,
            stone_id=exists["stone_id"],
            outcome=ClaimCaptureOutcome.SKIPPED_LOCKED,
            final_status=str(exists["status"]),
            detail=f"not claimable; status={exists['status']}",
        )

    assert claimed.pin_seq is not None
    pin_seq = claimed.pin_seq
    if pin_seq <= 0:
        return ClaimCaptureItem(
            job_id=claimed.job_id,
            stone_id=claimed.stone_id,
            outcome=ClaimCaptureOutcome.SKIPPED_NO_TIP,
            pin_seq=pin_seq,
            detail="pin_seq must be > 0",
        )

    stone_cache = cache if cache is not None else StoneCache()
    lease_until = datetime.now(timezone.utc) + lease
    object_key = snapshot_object_key(
        claimed.stone_id, seq=pin_seq, state_version=pin_seq
    )

    try:
        with psycopg.connect(dsn, row_factory=dict_row) as conn:
            _advance_job(
                conn,
                claimed.job_id,
                status="capturing",
                lease_owner=lease_owner,
                lease_until=lease_until,
                pin_seq=pin_seq,
            )
            conn.commit()

        capture = capture_pinned_state(
            dsn=dsn,
            stone_id=claimed.stone_id,
            asset=asset,
            cache=stone_cache,
            target_seq=pin_seq,
            use_fast_core=use_fast_core,
        )

        with psycopg.connect(dsn, row_factory=dict_row) as conn:
            _advance_job(
                conn,
                claimed.job_id,
                status="serializing",
                lease_owner=lease_owner,
                lease_until=datetime.now(timezone.utc) + lease,
                pin_seq=pin_seq,
            )
            conn.commit()

        payload = export_dentsnp1_from_capture(capture)
        meta = build_dentsnp1_metadata(
            stone_id=claimed.stone_id,
            seq=pin_seq,
            state_version=pin_seq,
            payload=payload,
        )

        with psycopg.connect(dsn, row_factory=dict_row) as conn:
            _advance_job(
                conn,
                claimed.job_id,
                status="uploading",
                lease_owner=lease_owner,
                lease_until=datetime.now(timezone.utc) + lease,
                pin_seq=pin_seq,
            )
            conn.commit()

        storage.put_if_absent(object_key, payload, meta)

        if not publish:
            return ClaimCaptureItem(
                job_id=claimed.job_id,
                stone_id=claimed.stone_id,
                outcome=ClaimCaptureOutcome.UPLOADED_PENDING_PUBLISH,
                pin_seq=pin_seq,
                object_key=object_key,
                final_status="uploading",
                detail="object durable; left for recover-publication",
            )

        with psycopg.connect(dsn, row_factory=dict_row) as conn:
            _advance_job(
                conn,
                claimed.job_id,
                status="verifying",
                lease_owner=lease_owner,
                lease_until=datetime.now(timezone.utc) + lease,
                pin_seq=pin_seq,
            )
            conn.commit()

        published = verify_and_publish_snapshot(
            dsn=dsn,
            storage=storage,
            object_key=object_key,
            asset=asset,
            expected_stone_id=claimed.stone_id,
            expected_seq=pin_seq,
            expected_state_version=pin_seq,
            use_fast_core=use_fast_core,
        )

        with psycopg.connect(dsn, row_factory=dict_row) as conn:
            _advance_job(
                conn,
                claimed.job_id,
                status="publishing",
                lease_owner=lease_owner,
                lease_until=datetime.now(timezone.utc) + lease,
                pin_seq=pin_seq,
            )
            completed = mark_snapshot_job_completed(conn, claimed.job_id)
            conn.commit()

        return ClaimCaptureItem(
            job_id=claimed.job_id,
            stone_id=claimed.stone_id,
            outcome=ClaimCaptureOutcome.COMPLETED,
            pin_seq=pin_seq,
            object_key=object_key,
            final_status="completed" if completed else "publishing",
            publish_status=published.status.value,
            detail=f"published={published.status.value}",
        )
    except (CaptureError, SnapshotVerificationError, ObjectStorageError) as exc:
        try:
            with psycopg.connect(dsn, row_factory=dict_row) as conn:
                _advance_job(
                    conn,
                    claimed.job_id,
                    status="retry_scheduled",
                    lease_owner=lease_owner,
                    lease_until=datetime.now(timezone.utc),
                    pin_seq=pin_seq,
                    last_error=str(exc)[:2000],
                )
                conn.commit()
        except Exception:  # noqa: BLE001 — surface original failure
            pass
        return ClaimCaptureItem(
            job_id=claimed.job_id,
            stone_id=claimed.stone_id,
            outcome=ClaimCaptureOutcome.ERROR,
            pin_seq=pin_seq,
            object_key=object_key,
            detail=str(exc),
        )


def run_claim_capture_upload_pass(
    *,
    dsn: str,
    storage: ObjectStorage,
    asset: LoadedStoneAsset,
    stone_id: uuid.UUID | None = None,
    job_ids: Sequence[uuid.UUID] | None = None,
    lease_owner: str | None = None,
    cache: StoneCache | None = None,
    dry_run: bool = False,
    publish: bool = True,
    use_fast_core: bool = True,
    stop_on_error: bool = True,
    limit: int | None = None,
) -> ClaimCaptureReport:
    """Claim and process matching pending jobs once."""
    owner = lease_owner or f"claim-capture-{uuid.uuid4()}"
    report = ClaimCaptureReport(dry_run=dry_run)
    if job_ids is not None:
        targets = list(job_ids)
    else:
        targets = [
            c.job_id for c in list_claimable_jobs(dsn, stone_id=stone_id)
        ]
    if limit is not None:
        targets = targets[: max(0, int(limit))]

    stone_cache = cache if cache is not None else StoneCache()
    for jid in targets:
        item = run_claim_capture_upload_for_job(
            dsn=dsn,
            storage=storage,
            asset=asset,
            job_id=jid,
            lease_owner=owner,
            cache=stone_cache,
            dry_run=dry_run,
            publish=publish,
            use_fast_core=use_fast_core,
        )
        report.items.append(item)
        if item.outcome == ClaimCaptureOutcome.ERROR and stop_on_error:
            return report
    return report
