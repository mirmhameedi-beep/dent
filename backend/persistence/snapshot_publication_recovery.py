"""Outbox / publication recovery for snapshot jobs stuck after object upload.

The durable ``snapshot_jobs`` row is the publication outbox (Gate 2.2.1):
reconcile creates work; a future capture worker would advance
``pending → … → uploading``. This module recovers the post-upload gap:
jobs left in ``uploading`` / ``verifying`` / ``publishing`` with a pinned
sequence whose object is already durable in object storage, but whose CAS
publication pointer was never advanced (crash between complete-upload and
publish).

It does not capture, serialize, or upload. It does not deploy Railway or
authorise production cutover. ``synchronous_commit`` / CAS / idempotency
fences are unchanged — recovery only re-enters ``verify_and_publish_snapshot``.
"""
from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum

import psycopg
from psycopg.rows import dict_row

from physics.asset import LoadedStoneAsset

from .object_storage import ObjectStorage, ObjectStorageError, snapshot_object_key
from .snapshot_publish import (
    PublishResult,
    PublishStatus,
    SnapshotVerificationError,
    verify_and_publish_snapshot,
)

# Job statuses where an object may already exist and only CAS publish remains.
PUBLICATION_RECOVERY_STATUSES: tuple[str, ...] = (
    "uploading",
    "verifying",
    "publishing",
)

_TERMINAL_JOB_STATUSES: frozenset[str] = frozenset(
    {"completed", "failed", "needs_intervention"}
)


class PublicationRecoveryOutcome(str, Enum):
    PUBLISHED = "published"
    IDEMPOTENT = "idempotent"
    SUPERSEDED = "superseded"
    WAITING_FOR_OBJECT = "waiting_for_object"
    SKIPPED_NO_PIN = "skipped_no_pin"
    SKIPPED_TERMINAL = "skipped_terminal"
    SKIPPED_LOCKED = "skipped_locked"
    ERROR = "error"


@dataclass(frozen=True, slots=True)
class PublicationRecoveryCandidate:
    job_id: uuid.UUID
    stone_id: uuid.UUID
    pin_seq: int | None
    status: str
    object_key: str | None


@dataclass(frozen=True, slots=True)
class PublicationRecoveryItem:
    job_id: uuid.UUID
    stone_id: uuid.UUID
    pin_seq: int | None
    outcome: PublicationRecoveryOutcome
    object_key: str | None = None
    publish_status: str | None = None
    last_snapshot_seq: int | None = None
    detail: str = ""
    job_completed: bool = False


@dataclass
class PublicationRecoveryReport:
    recovered: list[PublicationRecoveryItem] = field(default_factory=list)
    waiting: list[PublicationRecoveryItem] = field(default_factory=list)
    skipped: list[PublicationRecoveryItem] = field(default_factory=list)
    errors: list[PublicationRecoveryItem] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors


def list_publication_recovery_candidates(
    dsn: str,
    *,
    stone_id: uuid.UUID | None = None,
) -> list[PublicationRecoveryCandidate]:
    """List outbox jobs that may need post-upload CAS publication recovery."""
    clauses = ["status = ANY(%s)", "pin_seq IS NOT NULL"]
    params: list[object] = [list(PUBLICATION_RECOVERY_STATUSES)]
    if stone_id is not None:
        clauses.append("stone_id = %s")
        params.append(stone_id)
    where = " AND ".join(clauses)
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        with conn.cursor() as cur:
            cur.execute(
                f"""
                SELECT job_id, stone_id, pin_seq, status
                FROM snapshot_jobs
                WHERE {where}
                ORDER BY updated_at, job_id
                """,
                params,
            )
            rows = cur.fetchall()
    out: list[PublicationRecoveryCandidate] = []
    for row in rows:
        pin = int(row["pin_seq"]) if row["pin_seq"] is not None else None
        key = (
            None
            if pin is None
            else snapshot_object_key(row["stone_id"], seq=pin, state_version=pin)
        )
        out.append(
            PublicationRecoveryCandidate(
                job_id=row["job_id"],
                stone_id=row["stone_id"],
                pin_seq=pin,
                status=row["status"],
                object_key=key,
            )
        )
    return out


def mark_snapshot_job_completed(
    conn: psycopg.Connection,
    job_id: uuid.UUID,
    *,
    now: datetime | None = None,
) -> bool:
    """Mark a non-terminal job completed. Returns True if a row was updated."""
    if conn.autocommit:
        raise ValueError(
            "mark_snapshot_job_completed requires autocommit=False so the "
            "job update can share a transaction with publication bookkeeping"
        )
    now = now or datetime.now(timezone.utc)
    with conn.cursor() as cur:
        cur.execute(
            """
            UPDATE snapshot_jobs
               SET status = 'completed',
                   lease_owner = NULL,
                   lease_until = NULL,
                   last_error = NULL,
                   updated_at = %s
             WHERE job_id = %s
               AND status <> ALL(%s)
            """,
            (now, job_id, list(_TERMINAL_JOB_STATUSES)),
        )
        return cur.rowcount == 1


def _item_from_publish(
    candidate: PublicationRecoveryCandidate,
    published: PublishResult,
    *,
    job_completed: bool,
) -> PublicationRecoveryItem:
    if published.status == PublishStatus.PUBLISHED:
        outcome = PublicationRecoveryOutcome.PUBLISHED
    elif published.status == PublishStatus.IDEMPOTENT:
        outcome = PublicationRecoveryOutcome.IDEMPOTENT
    else:
        outcome = PublicationRecoveryOutcome.SUPERSEDED
    return PublicationRecoveryItem(
        job_id=candidate.job_id,
        stone_id=candidate.stone_id,
        pin_seq=candidate.pin_seq,
        outcome=outcome,
        object_key=published.object_key,
        publish_status=published.status.value,
        last_snapshot_seq=published.last_snapshot_seq,
        detail=f"publication {published.status.value}",
        job_completed=job_completed,
    )


def recover_publication_for_job(
    *,
    dsn: str,
    storage: ObjectStorage,
    asset: LoadedStoneAsset,
    job_id: uuid.UUID,
    use_fast_core: bool = True,
) -> PublicationRecoveryItem:
    """Recover one outbox job: verify stored object and CAS-publish if needed.

    Takes ``FOR UPDATE SKIP LOCKED`` on the job so concurrent recovery workers
    serialize without blocking each other indefinitely. Object existence is
    checked before verification. Successful publish (including idempotent /
    superseded CAS results that leave a valid pointer) completes the job.
    """
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT job_id, stone_id, pin_seq, status
                FROM snapshot_jobs
                WHERE job_id = %s
                FOR UPDATE SKIP LOCKED
                """,
                (job_id,),
            )
            row = cur.fetchone()
        if row is None:
            # Either missing or locked by another worker.
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT job_id, stone_id, pin_seq, status
                    FROM snapshot_jobs WHERE job_id = %s
                    """,
                    (job_id,),
                )
                exists = cur.fetchone()
            if exists is None:
                return PublicationRecoveryItem(
                    job_id=job_id,
                    stone_id=job_id,  # unknown stone; keep UUID-shaped field
                    pin_seq=None,
                    outcome=PublicationRecoveryOutcome.ERROR,
                    detail="job not found",
                )
            return PublicationRecoveryItem(
                job_id=job_id,
                stone_id=exists["stone_id"],
                pin_seq=(
                    int(exists["pin_seq"]) if exists["pin_seq"] is not None else None
                ),
                outcome=PublicationRecoveryOutcome.SKIPPED_LOCKED,
                detail=f"job locked or raced; status={exists['status']}",
            )

        candidate = PublicationRecoveryCandidate(
            job_id=row["job_id"],
            stone_id=row["stone_id"],
            pin_seq=int(row["pin_seq"]) if row["pin_seq"] is not None else None,
            status=row["status"],
            object_key=(
                None
                if row["pin_seq"] is None
                else snapshot_object_key(
                    row["stone_id"],
                    seq=int(row["pin_seq"]),
                    state_version=int(row["pin_seq"]),
                )
            ),
        )

        if candidate.status in _TERMINAL_JOB_STATUSES:
            conn.commit()
            return PublicationRecoveryItem(
                job_id=candidate.job_id,
                stone_id=candidate.stone_id,
                pin_seq=candidate.pin_seq,
                outcome=PublicationRecoveryOutcome.SKIPPED_TERMINAL,
                object_key=candidate.object_key,
                detail=f"already {candidate.status}",
            )

        if candidate.pin_seq is None or candidate.object_key is None:
            conn.commit()
            return PublicationRecoveryItem(
                job_id=candidate.job_id,
                stone_id=candidate.stone_id,
                pin_seq=None,
                outcome=PublicationRecoveryOutcome.SKIPPED_NO_PIN,
                detail="pin_seq required for publication recovery",
            )

        # Release the job lock before object-storage I/O / verify; re-lock to complete.
        conn.commit()

    object_key = candidate.object_key
    assert object_key is not None and candidate.pin_seq is not None
    try:
        if not storage.exists(object_key):
            return PublicationRecoveryItem(
                job_id=candidate.job_id,
                stone_id=candidate.stone_id,
                pin_seq=candidate.pin_seq,
                outcome=PublicationRecoveryOutcome.WAITING_FOR_OBJECT,
                object_key=object_key,
                detail="object not durable yet; leave job for retry",
            )
    except ObjectStorageError as exc:
        return PublicationRecoveryItem(
            job_id=candidate.job_id,
            stone_id=candidate.stone_id,
            pin_seq=candidate.pin_seq,
            outcome=PublicationRecoveryOutcome.ERROR,
            object_key=object_key,
            detail=f"object storage exists check failed: {exc}",
        )

    try:
        published = verify_and_publish_snapshot(
            dsn=dsn,
            storage=storage,
            object_key=object_key,
            asset=asset,
            expected_stone_id=candidate.stone_id,
            expected_seq=candidate.pin_seq,
            expected_state_version=candidate.pin_seq,
            use_fast_core=use_fast_core,
        )
    except SnapshotVerificationError as exc:
        return PublicationRecoveryItem(
            job_id=candidate.job_id,
            stone_id=candidate.stone_id,
            pin_seq=candidate.pin_seq,
            outcome=PublicationRecoveryOutcome.ERROR,
            object_key=object_key,
            detail=f"verify/publish failed: {exc}",
        )
    except ObjectStorageError as exc:
        return PublicationRecoveryItem(
            job_id=candidate.job_id,
            stone_id=candidate.stone_id,
            pin_seq=candidate.pin_seq,
            outcome=PublicationRecoveryOutcome.ERROR,
            object_key=object_key,
            detail=f"object storage failed during verify/publish: {exc}",
        )

    # Publication TX already committed inside verify_and_publish_snapshot.
    # Complete the outbox job in a separate short transaction.
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        try:
            completed = mark_snapshot_job_completed(conn, candidate.job_id)
            conn.commit()
        except Exception:
            conn.rollback()
            raise

    return _item_from_publish(candidate, published, job_completed=completed)


def run_publication_recovery_pass(
    *,
    dsn: str,
    storage: ObjectStorage,
    asset: LoadedStoneAsset,
    stone_id: uuid.UUID | None = None,
    job_ids: Sequence[uuid.UUID] | None = None,
    use_fast_core: bool = True,
    stop_on_error: bool = True,
) -> PublicationRecoveryReport:
    """Recover every matching outbox job once.

    Stops early when ``stop_on_error`` is true and a hard error is recorded,
    so one bad artifact cannot hide later recoveries when fail-closed.
    """
    report = PublicationRecoveryReport()
    if job_ids is not None:
        targets = list(job_ids)
    else:
        targets = [
            c.job_id
            for c in list_publication_recovery_candidates(dsn, stone_id=stone_id)
        ]

    for jid in targets:
        item = recover_publication_for_job(
            dsn=dsn,
            storage=storage,
            asset=asset,
            job_id=jid,
            use_fast_core=use_fast_core,
        )
        if item.outcome in {
            PublicationRecoveryOutcome.PUBLISHED,
            PublicationRecoveryOutcome.IDEMPOTENT,
            PublicationRecoveryOutcome.SUPERSEDED,
        }:
            report.recovered.append(item)
        elif item.outcome == PublicationRecoveryOutcome.WAITING_FOR_OBJECT:
            report.waiting.append(item)
        elif item.outcome == PublicationRecoveryOutcome.ERROR:
            report.errors.append(item)
            if stop_on_error:
                return report
        else:
            report.skipped.append(item)
    return report
