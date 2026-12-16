"""Durable snapshot job reconciliation (Stage 2.2 Gate 2.2.1).

Database-driven threshold evaluation and coalesced pending job creation.
No physics, fingerprinting, serialization, compression, or object storage.
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Sequence

import psycopg
from psycopg.rows import dict_row

# Approved Stage 2.2.0 triggers (docs/engineering/STAGE2_SNAPSHOT_ARCHITECTURE.md)
STRIKE_THRESHOLD = 25_000
LIFE_THRESHOLD = 1_000_000
TIME_THRESHOLD = timedelta(minutes=10)

ACTIVE_JOB_STATUSES: tuple[str, ...] = (
    "pending",
    "claimed",
    "capturing",
    "serializing",
    "uploading",
    "verifying",
    "publishing",
    "retry_scheduled",
)


@dataclass(frozen=True, slots=True)
class ThresholdEvaluation:
    eligible: bool
    reasons: tuple[str, ...]
    tip_seq: int
    tip_life_spent: int
    baseline_seq: int
    baseline_life_spent: int
    baseline_at: datetime
    has_verified_snapshot: bool
    delta_seq: int
    delta_life: int
    delta_time: timedelta


@dataclass(frozen=True, slots=True)
class ReconcileResult:
    stone_id: uuid.UUID
    action: str  # "noop" | "created" | "coalesced"
    evaluation: ThresholdEvaluation
    job_id: uuid.UUID | None
    requested_seq: int | None
    threshold_reasons: tuple[str, ...]


def evaluate_thresholds(
    *,
    tip_seq: int,
    tip_life_spent: int,
    baseline_seq: int,
    baseline_life_spent: int,
    baseline_at: datetime,
    has_verified_snapshot: bool,
    now: datetime | None = None,
) -> ThresholdEvaluation:
    """Pure threshold logic (no I/O)."""
    now = now or datetime.now(timezone.utc)
    if baseline_at.tzinfo is None:
        baseline_at = baseline_at.replace(tzinfo=timezone.utc)

    delta_seq = int(tip_seq) - int(baseline_seq)
    delta_life = int(tip_life_spent) - int(baseline_life_spent)
    delta_time = now - baseline_at

    reasons: list[str] = []
    # No accepted progress beyond baseline → never schedule (incl. time-only).
    if tip_seq <= baseline_seq:
        return ThresholdEvaluation(
            eligible=False,
            reasons=(),
            tip_seq=tip_seq,
            tip_life_spent=tip_life_spent,
            baseline_seq=baseline_seq,
            baseline_life_spent=baseline_life_spent,
            baseline_at=baseline_at,
            has_verified_snapshot=has_verified_snapshot,
            delta_seq=delta_seq,
            delta_life=delta_life,
            delta_time=delta_time,
        )

    # First snapshot before any verified publish still requires tip_seq > 0
    # (equivalent to tip_seq > genesis baseline_seq which is 0).
    if delta_seq >= STRIKE_THRESHOLD:
        reasons.append("strikes")
    if delta_life >= LIFE_THRESHOLD:
        reasons.append("life")
    if delta_time >= TIME_THRESHOLD:
        reasons.append("time")

    return ThresholdEvaluation(
        eligible=bool(reasons),
        reasons=tuple(reasons),
        tip_seq=tip_seq,
        tip_life_spent=tip_life_spent,
        baseline_seq=baseline_seq,
        baseline_life_spent=baseline_life_spent,
        baseline_at=baseline_at,
        has_verified_snapshot=has_verified_snapshot,
        delta_seq=delta_seq,
        delta_life=delta_life,
        delta_time=delta_time,
    )


def _merge_reasons(existing: Sequence[str] | None, new: Sequence[str]) -> list[str]:
    out: list[str] = []
    for r in list(existing or []) + list(new):
        if r and r not in out:
            out.append(r)
    return out


def reconcile_stone(
    conn: psycopg.Connection,
    stone_id: uuid.UUID,
    *,
    now: datetime | None = None,
) -> ReconcileResult:
    """Evaluate thresholds and create/coalesce at most one active job.

    Requires a transactional connection (`autocommit=False`) so that
    `SELECT … FOR UPDATE` remains held through job insert/coalescing.

    Takes FOR UPDATE on the stone row so concurrent reconcilers serialize.
    Does not modify strike accounting, events, or idempotency.
    """
    if conn.autocommit:
        raise ValueError(
            "reconcile_stone requires autocommit=False so FOR UPDATE locks "
            "are held through job insert/coalescing"
        )
    now = now or datetime.now(timezone.utc)
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            """
            SELECT stone_id, seq, life_spent,
                   last_snapshot_id, last_snapshot_seq,
                   snapshot_schedule_baseline_seq,
                   snapshot_schedule_baseline_life_spent,
                   snapshot_schedule_baseline_at
            FROM stones
            WHERE stone_id = %s
            FOR UPDATE
            """,
            (stone_id,),
        )
        stone = cur.fetchone()
        if stone is None:
            raise LookupError(f"unknown stone_id={stone_id}")

        has_verified = stone["last_snapshot_id"] is not None
        evaluation = evaluate_thresholds(
            tip_seq=int(stone["seq"]),
            tip_life_spent=int(stone["life_spent"]),
            baseline_seq=int(stone["snapshot_schedule_baseline_seq"]),
            baseline_life_spent=int(stone["snapshot_schedule_baseline_life_spent"]),
            baseline_at=stone["snapshot_schedule_baseline_at"],
            has_verified_snapshot=has_verified,
            now=now,
        )

        if not evaluation.eligible:
            return ReconcileResult(
                stone_id=stone_id,
                action="noop",
                evaluation=evaluation,
                job_id=None,
                requested_seq=None,
                threshold_reasons=(),
            )

        cur.execute(
            """
            SELECT job_id, requested_seq, pin_seq, status, threshold_reasons
            FROM snapshot_jobs
            WHERE stone_id = %s
              AND status = ANY(%s)
            FOR UPDATE
            """,
            (stone_id, list(ACTIVE_JOB_STATUSES)),
        )
        existing = cur.fetchone()
        tip_seq = evaluation.tip_seq

        if existing is not None:
            # Do not mutate pin_seq once a future worker has claimed/pinned.
            new_requested = max(int(existing["requested_seq"]), tip_seq)
            merged = _merge_reasons(existing["threshold_reasons"], evaluation.reasons)
            # Never let coalescing reduce requested_seq or drop reasons.
            if (
                new_requested == int(existing["requested_seq"])
                and list(merged) == list(existing["threshold_reasons"] or [])
            ):
                return ReconcileResult(
                    stone_id=stone_id,
                    action="coalesced",
                    evaluation=evaluation,
                    job_id=existing["job_id"],
                    requested_seq=new_requested,
                    threshold_reasons=tuple(merged),
                )
            cur.execute(
                """
                UPDATE snapshot_jobs SET
                  requested_seq = %s,
                  threshold_reasons = %s,
                  updated_at = %s
                WHERE job_id = %s
                """,
                (new_requested, merged, now, existing["job_id"]),
            )
            return ReconcileResult(
                stone_id=stone_id,
                action="coalesced",
                evaluation=evaluation,
                job_id=existing["job_id"],
                requested_seq=new_requested,
                threshold_reasons=tuple(merged),
            )

        job_id = uuid.uuid4()
        reasons = list(evaluation.reasons)
        cur.execute(
            """
            INSERT INTO snapshot_jobs (
              job_id, stone_id, threshold_reasons, requested_seq,
              pin_seq, status, attempt_count, created_at, updated_at
            ) VALUES (
              %s, %s, %s, %s,
              NULL, 'pending', 0, %s, %s
            )
            """,
            (job_id, stone_id, reasons, tip_seq, now, now),
        )
        return ReconcileResult(
            stone_id=stone_id,
            action="created",
            evaluation=evaluation,
            job_id=job_id,
            requested_seq=tip_seq,
            threshold_reasons=tuple(reasons),
        )


def reconcile_stone_transactional(
    dsn: str,
    stone_id: uuid.UUID,
    *,
    now: datetime | None = None,
) -> ReconcileResult:
    """Open a transactional connection, reconcile one stone, commit or roll back.

    Uses the default psycopg setting ``autocommit=False`` so row locks from
    ``reconcile_stone`` span the full create/coalesce operation. This is not
    PostgreSQL autocommit mode.
    """
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        try:
            result = reconcile_stone(conn, stone_id, now=now)
            conn.commit()
            return result
        except Exception:
            conn.rollback()
            raise
