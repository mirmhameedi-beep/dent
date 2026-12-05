"""Gate 2.2.7 — deterministic snapshot retention planning and safe cleanup.

Retention roles are derived from published ``stone_snapshots`` rows:

* Operational: latest 10 by descending ``seq``.
* Archival: for each milestone ``N * 1_000_000``, the earliest published
  snapshot with absolute historical ``life_spent >= milestone``.
* Authoritative latest: ``stones.last_snapshot_id`` / ``last_snapshot_seq``.

Final retain set = operational ∪ archival ∪ authoritative latest.

Cleanup uses durable PostgreSQL intents and a separate
``ObjectLifecycleDeleter`` — never ``ObjectStorage`` overwrite/delete APIs.
"""
from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
from typing import Any

import psycopg
from psycopg.rows import dict_row

from physics.constants import SNAPSHOT_FORMAT_VERSION, SNAPSHOT_MAGIC

from .object_lifecycle import (
    ObjectDeleteStatus,
    ObjectLifecycleConflictError,
    ObjectLifecycleDeleter,
)
from .object_storage import (
    DENTSNP1_CONTENT_TYPE,
    ImmutableObjectMetadata,
    ObjectNotFoundError,
    ObjectStorageFailureError,
)


OPERATIONAL_LIMIT = 10
ARCHIVAL_LIFE_UNIT = 1_000_000

ACTIVE_CLEANUP_STATUSES = ("authorized", "object_deleted")
BLOCKING_CLEANUP_STATUSES = ("authorized", "object_deleted", "completed")


class RetentionRole(str, Enum):
    OPERATIONAL = "operational"
    ARCHIVAL = "archival"
    AUTHORITATIVE_LATEST = "authoritative_latest"


class CleanupStatus(str, Enum):
    AUTHORIZED = "authorized"
    OBJECT_DELETED = "object_deleted"
    COMPLETED = "completed"
    CANCELLED = "cancelled"


class RetentionError(Exception):
    """Base class for retention / cleanup failures."""


class RetentionAnomalyError(RetentionError):
    """Authoritative snapshot metadata is inconsistent; cleanup blocked."""


class CleanupProtectedError(RetentionError):
    """Candidate is retained / protected and must not be deleted."""


class CleanupConflictError(RetentionError):
    """Cleanup state conflicts with expected registry / intent identity."""


class CleanupTransientError(RetentionError):
    """Retryable cleanup failure (storage or database connectivity)."""


@dataclass(frozen=True, slots=True)
class PublishedSnapshotRecord:
    snapshot_id: uuid.UUID
    stone_id: uuid.UUID
    seq: int
    state_version: int
    life_spent: int
    object_key: str | None
    payload_sha256: str
    content_type: str | None
    physical_fingerprint: str
    event_chain_digest: str
    object_purged_at: Any | None


@dataclass(frozen=True, slots=True)
class RetentionDecision:
    snapshot_id: uuid.UUID
    seq: int
    life_spent: int
    roles: tuple[RetentionRole, ...]
    reasons: tuple[str, ...]
    archival_milestones: tuple[int, ...] = ()


@dataclass(frozen=True, slots=True)
class CleanupCandidate:
    snapshot_id: uuid.UUID
    seq: int
    life_spent: int
    object_key: str
    payload_sha256: str
    content_type: str | None
    reason: str


@dataclass(frozen=True, slots=True)
class RetentionPlan:
    stone_id: uuid.UUID
    last_snapshot_id: uuid.UUID | None
    last_snapshot_seq: int | None
    operational: tuple[RetentionDecision, ...]
    archival: tuple[RetentionDecision, ...]
    both_roles: tuple[RetentionDecision, ...]
    authoritative_latest: RetentionDecision | None
    retained: tuple[RetentionDecision, ...]
    cleanup_candidates: tuple[CleanupCandidate, ...]
    anomalies: tuple[str, ...]
    cleanup_blocked: bool
    block_reason: str | None = None


@dataclass(frozen=True, slots=True)
class CleanupResult:
    snapshot_id: uuid.UUID
    stone_id: uuid.UUID
    seq: int
    status: CleanupStatus
    object_key: str
    detail: str
    object_deleted: bool
    registry_completed: bool


def _load_published_rows(
    conn: psycopg.Connection, stone_id: uuid.UUID
) -> list[PublishedSnapshotRecord]:
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            """
            SELECT snapshot_id, stone_id, seq, state_version, life_spent,
                   object_key, payload_sha256, content_type,
                   physical_fingerprint, event_chain_digest, object_purged_at
            FROM stone_snapshots
            WHERE stone_id = %s
            ORDER BY seq ASC
            """,
            (stone_id,),
        )
        rows = cur.fetchall()
    out: list[PublishedSnapshotRecord] = []
    for row in rows:
        out.append(
            PublishedSnapshotRecord(
                snapshot_id=row["snapshot_id"],
                stone_id=row["stone_id"],
                seq=int(row["seq"]),
                state_version=int(row["state_version"]),
                life_spent=int(row["life_spent"]),
                object_key=None if row["object_key"] is None else str(row["object_key"]),
                payload_sha256=str(row["payload_sha256"]),
                content_type=(
                    None if row["content_type"] is None else str(row["content_type"])
                ),
                physical_fingerprint=str(row["physical_fingerprint"]),
                event_chain_digest=str(row["event_chain_digest"]),
                object_purged_at=row["object_purged_at"],
            )
        )
    return out


def _read_pointer(
    conn: psycopg.Connection, stone_id: uuid.UUID
) -> tuple[uuid.UUID | None, int | None]:
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            """
            SELECT last_snapshot_id, last_snapshot_seq
            FROM stones WHERE stone_id = %s
            """,
            (stone_id,),
        )
        row = cur.fetchone()
    if row is None:
        raise RetentionError(f"unknown stone_id={stone_id}")
    ptr_id = row["last_snapshot_id"]
    ptr_seq = row["last_snapshot_seq"]
    if ptr_id is None and ptr_seq is None:
        return None, None
    if ptr_id is None or ptr_seq is None:
        raise RetentionAnomalyError(
            "last_snapshot_id / last_snapshot_seq pair partially set"
        )
    return ptr_id, int(ptr_seq)


def _active_object_rows(
    rows: list[PublishedSnapshotRecord],
) -> list[PublishedSnapshotRecord]:
    """Published rows that still reference a live object (retention domain)."""
    return [
        r
        for r in rows
        if r.object_purged_at is None
        and r.object_key is not None
        and r.object_key.strip() != ""
    ]


def plan_snapshot_retention(
    conn: psycopg.Connection,
    *,
    stone_id: uuid.UUID,
) -> RetentionPlan:
    """Read-only deterministic retention plan for one stone.

    Does not touch object storage and does not mutate PostgreSQL.
    """
    rows = _load_published_rows(conn, stone_id)
    ptr_id, ptr_seq = _read_pointer(conn, stone_id)
    anomalies: list[str] = []
    cleanup_blocked = False
    block_reason: str | None = None

    # Incomplete / inconsistent published rows are protected from cleanup.
    protected_incomplete: set[uuid.UUID] = set()
    for r in rows:
        if r.seq != r.state_version:
            anomalies.append(
                f"seq/state_version mismatch snapshot_id={r.snapshot_id} "
                f"seq={r.seq} sv={r.state_version}"
            )
            protected_incomplete.add(r.snapshot_id)
            cleanup_blocked = True
            block_reason = "inconsistent snapshot identity metadata"
        if r.object_purged_at is None and (
            r.object_key is None or r.object_key.strip() == ""
        ):
            # Live registry without object key and not purged — incomplete.
            if r.payload_sha256:
                anomalies.append(
                    f"published row missing object_key snapshot_id={r.snapshot_id}"
                )
                protected_incomplete.add(r.snapshot_id)
                cleanup_blocked = True
                block_reason = "incomplete published object identity"

    active = _active_object_rows(rows)

    # Monotonic life_spent vs ascending seq among all registry rows with objects
    # or purged provenance (full published history).
    history = sorted(rows, key=lambda r: r.seq)
    for prev, cur in zip(history, history[1:]):
        if cur.life_spent < prev.life_spent:
            anomalies.append(
                f"life_spent decreased seq {prev.seq}->{cur.seq}: "
                f"{prev.life_spent}->{cur.life_spent}"
            )
            cleanup_blocked = True
            block_reason = "life_spent not nondecreasing with sequence"

    if ptr_id is not None:
        match = next((r for r in rows if r.snapshot_id == ptr_id), None)
        if match is None:
            anomalies.append("last_snapshot_id references missing stone_snapshots row")
            cleanup_blocked = True
            block_reason = "publication pointer inconsistency"
        elif ptr_seq is not None and match.seq != ptr_seq:
            anomalies.append(
                f"last_snapshot_seq ({ptr_seq}) disagrees with registry seq ({match.seq})"
            )
            cleanup_blocked = True
            block_reason = "publication pointer inconsistency"
        elif rows:
            newest_live = max(
                (r for r in rows if r.object_purged_at is None),
                key=lambda r: r.seq,
                default=None,
            )
            if (
                newest_live is not None
                and newest_live.snapshot_id != ptr_id
            ):
                anomalies.append(
                    "newest published snapshot disagrees with last_snapshot pointer"
                )
                cleanup_blocked = True
                block_reason = "publication pointer inconsistency"

    # --- operational: latest 10 by descending seq among active published ---
    by_seq_desc = sorted(active, key=lambda r: r.seq, reverse=True)
    operational_ids = {r.snapshot_id for r in by_seq_desc[:OPERATIONAL_LIMIT]}

    # --- archival: first published (lowest seq) with life_spent >= N*1e6 ---
    archival_by_id: dict[uuid.UUID, list[int]] = {}
    if active and not any("life_spent decreased" in a for a in anomalies):
        max_life = max(r.life_spent for r in active)
        max_n = max_life // ARCHIVAL_LIFE_UNIT
        # Use full active history ordered by seq ascending for "earliest".
        active_asc = sorted(active, key=lambda r: r.seq)
        for n in range(1, max_n + 1):
            milestone = n * ARCHIVAL_LIFE_UNIT
            chosen = next(
                (r for r in active_asc if r.life_spent >= milestone),
                None,
            )
            if chosen is None:
                continue
            archival_by_id.setdefault(chosen.snapshot_id, []).append(milestone)

    # If monotonicity anomaly, still compute archival for diagnostics but block cleanup.
    if any("life_spent decreased" in a for a in anomalies):
        archival_by_id = {}

    role_map: dict[uuid.UUID, set[RetentionRole]] = {}
    reason_map: dict[uuid.UUID, list[str]] = {}
    milestone_map: dict[uuid.UUID, list[int]] = {}
    life_map = {r.snapshot_id: r for r in rows}

    for r in by_seq_desc[:OPERATIONAL_LIMIT]:
        role_map.setdefault(r.snapshot_id, set()).add(RetentionRole.OPERATIONAL)
        reason_map.setdefault(r.snapshot_id, []).append(
            f"operational latest-{OPERATIONAL_LIMIT} (seq={r.seq})"
        )

    for sid, milestones in archival_by_id.items():
        role_map.setdefault(sid, set()).add(RetentionRole.ARCHIVAL)
        milestone_map[sid] = list(milestones)
        for m in milestones:
            reason_map.setdefault(sid, []).append(
                f"archival first published with life_spent>= {m}"
            )

    if ptr_id is not None:
        role_map.setdefault(ptr_id, set()).add(RetentionRole.AUTHORITATIVE_LATEST)
        reason_map.setdefault(ptr_id, []).append(
            f"authoritative last_snapshot pointer (seq={ptr_seq})"
        )

    for sid in protected_incomplete:
        # Ensure incomplete rows are not cleanup candidates.
        role_map.setdefault(sid, set())
        reason_map.setdefault(sid, []).append("protected: incomplete/inconsistent metadata")

    def _decision(sid: uuid.UUID) -> RetentionDecision:
        rec = life_map[sid]
        roles = tuple(sorted(role_map.get(sid, set()), key=lambda x: x.value))
        return RetentionDecision(
            snapshot_id=sid,
            seq=rec.seq,
            life_spent=rec.life_spent,
            roles=roles,
            reasons=tuple(reason_map.get(sid, ())),
            archival_milestones=tuple(milestone_map.get(sid, ())),
        )

    retained_ids = set(role_map.keys())
    # Only active object rows that acquired a retention role are "retained objects".
    # Incomplete protected rows without object_key are retained-from-cleanup but not
    # listed as operational/archival decisions unless they have roles.
    retained_decisions = tuple(
        sorted(
            (_decision(sid) for sid in retained_ids if sid in life_map),
            key=lambda d: d.seq,
            reverse=True,
        )
    )

    operational = tuple(d for d in retained_decisions if RetentionRole.OPERATIONAL in d.roles)
    archival = tuple(d for d in retained_decisions if RetentionRole.ARCHIVAL in d.roles)
    both = tuple(
        d
        for d in retained_decisions
        if RetentionRole.OPERATIONAL in d.roles and RetentionRole.ARCHIVAL in d.roles
    )
    authoritative = None
    if ptr_id is not None and ptr_id in life_map:
        authoritative = _decision(ptr_id)

    cleanup: list[CleanupCandidate] = []
    if not cleanup_blocked:
        for r in active:
            if r.snapshot_id in retained_ids:
                continue
            if r.snapshot_id in protected_incomplete:
                continue
            assert r.object_key is not None
            cleanup.append(
                CleanupCandidate(
                    snapshot_id=r.snapshot_id,
                    seq=r.seq,
                    life_spent=r.life_spent,
                    object_key=r.object_key,
                    payload_sha256=r.payload_sha256,
                    content_type=r.content_type,
                    reason=(
                        f"beyond operational latest-{OPERATIONAL_LIMIT} "
                        "and not an archival milestone representative"
                    ),
                )
            )
        cleanup.sort(key=lambda c: c.seq)

    return RetentionPlan(
        stone_id=stone_id,
        last_snapshot_id=ptr_id,
        last_snapshot_seq=ptr_seq,
        operational=operational,
        archival=archival,
        both_roles=both,
        authoritative_latest=authoritative,
        retained=retained_decisions,
        cleanup_candidates=tuple(cleanup),
        anomalies=tuple(anomalies),
        cleanup_blocked=cleanup_blocked,
        block_reason=block_reason,
    )


def authorize_snapshot_cleanup(
    conn: psycopg.Connection,
    *,
    stone_id: uuid.UUID,
    snapshot_id: uuid.UUID,
    after_stone_lock_hook: Callable[[], None] | None = None,
) -> CleanupResult:
    """Durably authorise cleanup for one snapshot after rechecking eligibility.

    Holds a short PostgreSQL transaction only. Performs no object-storage I/O.
    ``after_stone_lock_hook`` is test-only coordination after ``stones`` FOR UPDATE.
    """
    conn.execute("BEGIN")
    try:
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                """
                SELECT stone_id, last_snapshot_id, last_snapshot_seq, quarantined
                FROM stones WHERE stone_id = %s FOR UPDATE
                """,
                (stone_id,),
            )
            stone = cur.fetchone()
            if stone is None:
                raise RetentionError(f"unknown stone_id={stone_id}")
            if after_stone_lock_hook is not None:
                after_stone_lock_hook()

            cur.execute(
                """
                SELECT snapshot_id, stone_id, seq, state_version, life_spent,
                       object_key, payload_sha256, content_type, object_purged_at
                FROM stone_snapshots
                WHERE snapshot_id = %s AND stone_id = %s
                FOR UPDATE
                """,
                (snapshot_id, stone_id),
            )
            snap = cur.fetchone()
            if snap is None:
                raise CleanupConflictError(f"unknown snapshot_id={snapshot_id}")

            # Existing intent?
            cur.execute(
                """
                SELECT status, object_key, payload_sha256, seq, detail
                FROM snapshot_cleanup_intents
                WHERE snapshot_id = %s
                FOR UPDATE
                """,
                (snapshot_id,),
            )
            intent = cur.fetchone()
            if intent is not None:
                st = CleanupStatus(str(intent["status"]))
                if st == CleanupStatus.COMPLETED:
                    conn.commit()
                    return CleanupResult(
                        snapshot_id=snapshot_id,
                        stone_id=stone_id,
                        seq=int(intent["seq"]),
                        status=st,
                        object_key=str(intent["object_key"]),
                        detail="already completed",
                        object_deleted=True,
                        registry_completed=True,
                    )
                if st in (CleanupStatus.AUTHORIZED, CleanupStatus.OBJECT_DELETED):
                    conn.commit()
                    return CleanupResult(
                        snapshot_id=snapshot_id,
                        stone_id=stone_id,
                        seq=int(intent["seq"]),
                        status=st,
                        object_key=str(intent["object_key"]),
                        detail="intent already active",
                        object_deleted=(st == CleanupStatus.OBJECT_DELETED),
                        registry_completed=False,
                    )

            plan = plan_snapshot_retention(conn, stone_id=stone_id)
            if plan.cleanup_blocked:
                raise RetentionAnomalyError(
                    plan.block_reason or "cleanup blocked by retention anomaly"
                )

            retained_ids = {d.snapshot_id for d in plan.retained}
            if snapshot_id in retained_ids:
                raise CleanupProtectedError(
                    f"snapshot {snapshot_id} is retained by current policy"
                )
            if stone["last_snapshot_id"] == snapshot_id:
                raise CleanupProtectedError(
                    "refusing to cleanup authoritative last_snapshot_id"
                )
            if snap["object_purged_at"] is not None:
                conn.commit()
                return CleanupResult(
                    snapshot_id=snapshot_id,
                    stone_id=stone_id,
                    seq=int(snap["seq"]),
                    status=CleanupStatus.COMPLETED,
                    object_key=str(snap["object_key"] or ""),
                    detail="object already purged in registry",
                    object_deleted=True,
                    registry_completed=True,
                )
            if snap["object_key"] is None or str(snap["object_key"]).strip() == "":
                raise CleanupConflictError("snapshot has no object_key to delete")

            eligible = {
                c.snapshot_id: c for c in plan.cleanup_candidates
            }
            if snapshot_id not in eligible:
                raise CleanupProtectedError(
                    f"snapshot {snapshot_id} is not a current cleanup candidate"
                )
            cand = eligible[snapshot_id]

            cur.execute(
                """
                INSERT INTO snapshot_cleanup_intents (
                  snapshot_id, stone_id, seq, object_key, payload_sha256,
                  content_type, status, detail, authorized_at, updated_at
                ) VALUES (
                  %s,%s,%s,%s,%s,
                  %s,%s,%s,now(),now()
                )
                """,
                (
                    snapshot_id,
                    stone_id,
                    cand.seq,
                    cand.object_key,
                    cand.payload_sha256,
                    cand.content_type,
                    CleanupStatus.AUTHORIZED.value,
                    "authorized by retention recheck",
                ),
            )
        conn.commit()
        return CleanupResult(
            snapshot_id=snapshot_id,
            stone_id=stone_id,
            seq=cand.seq,
            status=CleanupStatus.AUTHORIZED,
            object_key=cand.object_key,
            detail="authorized",
            object_deleted=False,
            registry_completed=False,
        )
    except Exception:
        conn.rollback()
        raise


def _load_intent(
    conn: psycopg.Connection, snapshot_id: uuid.UUID
) -> dict[str, Any] | None:
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            """
            SELECT snapshot_id, stone_id, seq, object_key, payload_sha256,
                   content_type, status, detail
            FROM snapshot_cleanup_intents
            WHERE snapshot_id = %s
            """,
            (snapshot_id,),
        )
        return cur.fetchone()


def execute_authorized_object_delete(
    *,
    dsn: str,
    lifecycle: ObjectLifecycleDeleter,
    snapshot_id: uuid.UUID,
    expected_size_bytes: int | None = None,
) -> CleanupResult:
    """Delete the exact object for an authorized intent (no long-lived PG TX)."""
    try:
        with psycopg.connect(dsn, row_factory=dict_row) as conn:
            intent = _load_intent(conn, snapshot_id)
            if intent is None:
                raise CleanupConflictError("no cleanup intent")
            status = CleanupStatus(str(intent["status"]))
            if status == CleanupStatus.COMPLETED:
                return CleanupResult(
                    snapshot_id=snapshot_id,
                    stone_id=intent["stone_id"],
                    seq=int(intent["seq"]),
                    status=status,
                    object_key=str(intent["object_key"]),
                    detail="already completed",
                    object_deleted=True,
                    registry_completed=True,
                )
            if status == CleanupStatus.CANCELLED:
                raise CleanupProtectedError("cleanup intent cancelled")
            if status == CleanupStatus.OBJECT_DELETED:
                return CleanupResult(
                    snapshot_id=snapshot_id,
                    stone_id=intent["stone_id"],
                    seq=int(intent["seq"]),
                    status=status,
                    object_key=str(intent["object_key"]),
                    detail="object already deleted; reconcile registry",
                    object_deleted=True,
                    registry_completed=False,
                )
            # Re-check protection quickly before storage I/O.
            plan = plan_snapshot_retention(conn, stone_id=intent["stone_id"])
            if snapshot_id in {d.snapshot_id for d in plan.retained}:
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        UPDATE snapshot_cleanup_intents SET
                          status = %s, detail = %s, updated_at = now()
                        WHERE snapshot_id = %s AND status = %s
                        """,
                        (
                            CleanupStatus.CANCELLED.value,
                            "cancelled: became retained before object delete",
                            snapshot_id,
                            CleanupStatus.AUTHORIZED.value,
                        ),
                    )
                conn.commit()
                raise CleanupProtectedError(
                    "snapshot became retained before object deletion"
                )
            key = str(intent["object_key"])
            size = expected_size_bytes
            head_meta = None
            already_absent = False
            if hasattr(lifecycle, "head"):
                try:
                    head_meta = lifecycle.head(key)  # type: ignore[attr-defined]
                    size = int(head_meta.size_bytes)
                except ObjectNotFoundError:
                    already_absent = True
            if already_absent:
                expected = None
            elif head_meta is not None:
                expected = head_meta
                if (
                    expected.content_sha256 != str(intent["payload_sha256"])
                    or expected.stone_id != intent["stone_id"]
                    or expected.seq != int(intent["seq"])
                    or expected.state_version != int(intent["seq"])
                ):
                    raise CleanupConflictError(
                        "stored object identity diverges from cleanup intent"
                    )
            elif size is not None:
                expected = ImmutableObjectMetadata(
                    content_type=str(intent["content_type"] or DENTSNP1_CONTENT_TYPE),
                    content_sha256=str(intent["payload_sha256"]),
                    size_bytes=int(size),
                    stone_id=intent["stone_id"],
                    seq=int(intent["seq"]),
                    state_version=int(intent["seq"]),
                    format_magic=SNAPSHOT_MAGIC.decode("ascii"),
                    format_version=SNAPSHOT_FORMAT_VERSION,
                )
            else:
                raise CleanupConflictError(
                    "cannot build expected metadata without object size "
                    "(lifecycle adapter must support head or caller must pass size)"
                )
    except (RetentionAnomalyError, CleanupProtectedError, CleanupConflictError):
        raise
    except ObjectStorageFailureError as exc:
        raise CleanupTransientError(str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        if isinstance(exc, RetentionError):
            raise
        raise CleanupTransientError(str(exc)) from exc

    # Storage I/O outside any open transaction.
    if expected is None:
        delete_result_status = ObjectDeleteStatus.ALREADY_ABSENT
    else:
        try:
            delete_result = lifecycle.delete_if_matches(key, expected)
        except ObjectLifecycleConflictError as exc:
            raise CleanupConflictError(str(exc)) from exc
        except ObjectStorageFailureError as exc:
            raise CleanupTransientError(str(exc)) from exc
        except ObjectNotFoundError:
            delete_result_status = ObjectDeleteStatus.ALREADY_ABSENT
        else:
            delete_result_status = delete_result.status

    try:
        with psycopg.connect(dsn, row_factory=dict_row) as conn:
            with conn.cursor(row_factory=dict_row) as cur:
                cur.execute(
                    """
                    UPDATE snapshot_cleanup_intents SET
                      status = %s,
                      object_deleted_at = COALESCE(object_deleted_at, now()),
                      detail = %s,
                      updated_at = now()
                    WHERE snapshot_id = %s
                      AND status IN (%s, %s)
                    RETURNING stone_id, seq, object_key, status
                    """,
                    (
                        CleanupStatus.OBJECT_DELETED.value,
                        f"object delete status={delete_result_status.value}",
                        snapshot_id,
                        CleanupStatus.AUTHORIZED.value,
                        CleanupStatus.OBJECT_DELETED.value,
                    ),
                )
                row = cur.fetchone()
            if row is None:
                # Intent cancelled or completed concurrently.
                intent2 = _load_intent(conn, snapshot_id)
                if intent2 and CleanupStatus(str(intent2["status"])) == CleanupStatus.COMPLETED:
                    return CleanupResult(
                        snapshot_id=snapshot_id,
                        stone_id=intent2["stone_id"],
                        seq=int(intent2["seq"]),
                        status=CleanupStatus.COMPLETED,
                        object_key=str(intent2["object_key"]),
                        detail="completed concurrently",
                        object_deleted=True,
                        registry_completed=True,
                    )
                raise CleanupConflictError(
                    "cleanup intent missing or not deletable after object operation"
                )
            conn.commit()
            return CleanupResult(
                snapshot_id=snapshot_id,
                stone_id=row["stone_id"],
                seq=int(row["seq"]),
                status=CleanupStatus.OBJECT_DELETED,
                object_key=str(row["object_key"]),
                detail=f"object delete status={delete_result_status.value}",
                object_deleted=True,
                registry_completed=False,
            )
    except CleanupConflictError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise CleanupTransientError(
            f"object deleted or absent but intent update failed: {exc}"
        ) from exc


def complete_snapshot_cleanup(
    conn: psycopg.Connection,
    *,
    snapshot_id: uuid.UUID,
) -> CleanupResult:
    """Mark registry purged after object deletion (short PG transaction)."""
    conn.execute("BEGIN")
    try:
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(
                """
                SELECT i.snapshot_id, i.stone_id, i.seq, i.object_key, i.status,
                       s.last_snapshot_id
                FROM snapshot_cleanup_intents i
                JOIN stones s ON s.stone_id = i.stone_id
                WHERE i.snapshot_id = %s
                FOR UPDATE OF i, s
                """,
                (snapshot_id,),
            )
            row = cur.fetchone()
            if row is None:
                raise CleanupConflictError("no cleanup intent to complete")
            status = CleanupStatus(str(row["status"]))
            if status == CleanupStatus.COMPLETED:
                conn.commit()
                return CleanupResult(
                    snapshot_id=snapshot_id,
                    stone_id=row["stone_id"],
                    seq=int(row["seq"]),
                    status=status,
                    object_key=str(row["object_key"]),
                    detail="already completed",
                    object_deleted=True,
                    registry_completed=True,
                )
            if status == CleanupStatus.CANCELLED:
                raise CleanupProtectedError("cannot complete cancelled intent")
            if status == CleanupStatus.AUTHORIZED:
                raise CleanupConflictError(
                    "object deletion not recorded; run execute_authorized_object_delete"
                )
            if row["last_snapshot_id"] == snapshot_id:
                raise CleanupProtectedError(
                    "refusing to purge authoritative last_snapshot_id"
                )

            # Final retention recheck
            plan = plan_snapshot_retention(conn, stone_id=row["stone_id"])
            if snapshot_id in {d.snapshot_id for d in plan.retained}:
                cur.execute(
                    """
                    UPDATE snapshot_cleanup_intents SET
                      status = %s, detail = %s, updated_at = now()
                    WHERE snapshot_id = %s
                    """,
                    (
                        CleanupStatus.CANCELLED.value,
                        "cancelled at complete: now retained",
                        snapshot_id,
                    ),
                )
                conn.commit()
                raise CleanupProtectedError("snapshot became retained before complete")

            cur.execute(
                """
                UPDATE stone_snapshots SET
                  object_key = NULL,
                  object_purged_at = COALESCE(object_purged_at, now())
                WHERE snapshot_id = %s
                  AND stone_id = %s
                  AND object_purged_at IS NULL
                """,
                (snapshot_id, row["stone_id"]),
            )
            cur.execute(
                """
                UPDATE snapshot_cleanup_intents SET
                  status = %s,
                  completed_at = now(),
                  detail = %s,
                  updated_at = now()
                WHERE snapshot_id = %s
                """,
                (
                    CleanupStatus.COMPLETED.value,
                    "registry object purged; provenance retained",
                    snapshot_id,
                ),
            )
            # Ensure publication pointer / watermark untouched — no stones UPDATE.
        conn.commit()
        return CleanupResult(
            snapshot_id=snapshot_id,
            stone_id=row["stone_id"],
            seq=int(row["seq"]),
            status=CleanupStatus.COMPLETED,
            object_key=str(row["object_key"]),
            detail="completed",
            object_deleted=True,
            registry_completed=True,
        )
    except Exception:
        conn.rollback()
        raise


def cleanup_snapshot(
    *,
    dsn: str,
    lifecycle: ObjectLifecycleDeleter,
    stone_id: uuid.UUID,
    snapshot_id: uuid.UUID,
) -> CleanupResult:
    """Full cleanup: authorize → delete object → complete registry."""
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        auth = authorize_snapshot_cleanup(
            conn, stone_id=stone_id, snapshot_id=snapshot_id
        )
    if auth.status == CleanupStatus.COMPLETED:
        return auth
    if auth.status == CleanupStatus.CANCELLED:
        return auth

    deleted = execute_authorized_object_delete(
        dsn=dsn, lifecycle=lifecycle, snapshot_id=snapshot_id
    )
    if deleted.status == CleanupStatus.COMPLETED:
        return deleted

    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        return complete_snapshot_cleanup(conn, snapshot_id=snapshot_id)


def reconcile_cleanup_intent(
    *,
    dsn: str,
    lifecycle: ObjectLifecycleDeleter,
    snapshot_id: uuid.UUID,
) -> CleanupResult:
    """Resume interrupted cleanup (object deleted / absent → complete)."""
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        intent = _load_intent(conn, snapshot_id)
    if intent is None:
        raise CleanupConflictError("no cleanup intent")
    status = CleanupStatus(str(intent["status"]))
    if status == CleanupStatus.COMPLETED:
        return CleanupResult(
            snapshot_id=snapshot_id,
            stone_id=intent["stone_id"],
            seq=int(intent["seq"]),
            status=status,
            object_key=str(intent["object_key"]),
            detail="already completed",
            object_deleted=True,
            registry_completed=True,
        )
    if status == CleanupStatus.AUTHORIZED:
        return execute_authorized_object_delete(
            dsn=dsn, lifecycle=lifecycle, snapshot_id=snapshot_id
        )
    if status == CleanupStatus.OBJECT_DELETED:
        # Confirm absence then complete.
        key = str(intent["object_key"])
        if hasattr(lifecycle, "exists") and lifecycle.exists(key):  # type: ignore[attr-defined]
            # Object still present — retry delete.
            return execute_authorized_object_delete(
                dsn=dsn, lifecycle=lifecycle, snapshot_id=snapshot_id
            )
        with psycopg.connect(dsn, row_factory=dict_row) as conn:
            return complete_snapshot_cleanup(conn, snapshot_id=snapshot_id)
    raise CleanupConflictError(f"cannot reconcile status={status}")
