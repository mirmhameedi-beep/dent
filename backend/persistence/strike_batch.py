"""One synchronous commit for a sealed same-stone strike batch.

A batch of one keeps the single-row write. A larger batch evaluates in queue
order on the live cache tip (no density-grid fork), inserts one event and one
idempotency row per strike that needs them, updates the stone tip once, and
commits once. Follower gather happens before ``FOR UPDATE`` so Sleep(0) yields
are not held under the row lock. Compact idempotency payloads are prepared
during planning. On rollback the cache is restored to the locked durable tip.
``synchronous_commit`` is never changed. A version-fence miss rolls the whole
transaction back, reconstructs, and retries the same strikes. Nothing in the
batch is visible unless the commit succeeds.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from typing import Any

from physics.state import StoneState, encode_deltas

from .contracts import FULL_RESPONSE_GRACE_DAYS, PHYSICS_ENGINE_VERSION, compact_response_dict
from .event_chain import EventChainFields, encode_detached_swept_p, event_chain_digest_hex
from .reconstruction import preview_occupancy_after_proposal
from .strike_coalescer import CoalesceOps, StrikeWork

_MAX_BATCH = 32

_REJECT_KINDS = frozenset(
    {
        "miss",
        "topology_reject",
        "insufficient_local_capacity",
        "completed",
        "invalid_tool",
    }
)

_STONE_LOCK = """
SELECT stone_id, seq, state_version, life_spent, action_count, mass_dfix,
       occupied_count, iso_count, completed, completed_at, event_chain_digest,
       quarantined, consumed_ordinary_dfix, terminal_disposal_dfix
FROM stones WHERE stone_id = %s FOR UPDATE
"""

_TIP_UPDATE = """
UPDATE stones SET
  seq = %s,
  state_version = %s,
  life_spent = %s,
  action_count = %s,
  mass_dfix = mass_dfix - %s,
  consumed_ordinary_dfix = consumed_ordinary_dfix + %s,
  terminal_disposal_dfix = terminal_disposal_dfix + %s,
  occupied_count = %s,
  iso_count = %s,
  completed = %s,
  completed_at = CASE WHEN %s THEN %s ELSE completed_at END,
  event_chain_digest = %s,
  engine_version = %s,
  updated_at = now()
WHERE stone_id = %s AND state_version = %s
RETURNING 1
"""

@dataclass
class _Plan:
    work: StrikeWork
    action: str  # accept | reject | ready
    prop: Any = None
    next_seq: int | None = None
    cell_blob: bytes | None = None
    detached_blob: bytes | None = None
    digest: str | None = None
    mass_after: int | None = None
    next_occ: int | None = None
    next_iso: int | None = None
    outcome_kind: str = ""
    http_status: int = 200
    reason: str = ""
    detail: str = ""
    k_eff: int = 0
    evaluated_at_seq: int = 0
    evaluated_at_version: int = 0
    response_payload: dict[str, Any] | None = None
    compact_raw: bytes | None = None
    compact_sha: str | None = None
    event_seq: int | None = None
    expires: datetime | None = None
    tip_completed_at: datetime | None = None
    dup_of: StrikeWork | None = None


def run_coalesced_batch(service: Any, works: list[StrikeWork], ops: CoalesceOps) -> None:
    if not works:
        raise RuntimeError("empty coalesce batch")
    stone_id = works[0].request.stone_id
    if any(w.request.stone_id != stone_id for w in works):
        raise RuntimeError("cross-stone commit batch")
    try:
        with service.connection() as conn:
            _transaction(service, conn, works, ops)
    except Exception:
        ops.handoff()
        raise
    _note_stats(service, works)
    # Drop leadership before the post-commit gate so a peer can lock the row
    # while this caller is still between commit and memory apply.
    ops.handoff()
    try:
        _after_commit(service, stone_id, works)
    finally:
        _finish_probes(works)


def _transaction(service: Any, conn: Any, works: list[StrikeWork], ops: CoalesceOps) -> None:
    from .stone_service import VersionFenceError

    collected = False
    for attempt in range(3):
        for work in works:
            work.result = None
            work.apply_prop = None
        try:
            _attempt(service, conn, works, ops, collect=not collected)
            return
        except VersionFenceError:
            collected = True
            with service._stats_lock:
                service._coalesce_fence_retries += 1
            try:
                conn.rollback()
            except Exception:
                pass
            if attempt == 2:
                raise


def _attempt(
    service: Any,
    conn: Any,
    works: list[StrikeWork],
    ops: CoalesceOps,
    *,
    collect: bool,
) -> None:
    from .stone_service import VersionFenceError

    # Gather while the lane is still open, before FOR UPDATE. Holding the row
    # lock across Sleep(0) follower yields inflated critical-section time for
    # every strike in the batch without buying durability.
    overflow: list[StrikeWork] = []
    if collect:
        _cap(works, overflow)
        _pull_more(works, ops, overflow)
        if len(works) > 1:
            _yield_for_followers(works, ops, overflow)

    t_lock = time.perf_counter()
    try:
        with conn.cursor() as cur:
            cur.execute(_STONE_LOCK, (works[0].request.stone_id,))
            stone = cur.fetchone()
            service._mark_phase("row_lock", t_lock)
            if stone is None:
                raise RuntimeError(f"unknown stone_id={works[0].request.stone_id}")
            if stone["quarantined"]:
                conn.rollback()
                for work in works:
                    work.result = _quarantine_result(work)
                return
            existing = None
            if collect:
                # Catch strikers that arrived while this leader waited on FOR UPDATE.
                _pull_more(works, ops, overflow)
                if len(works) == 1:
                    t_idemp = time.perf_counter()
                    existing = _fetch_one(cur, works[0])
                    service._mark_phase("idempotency_lookup", t_idemp)
                    _pull_more(works, ops, overflow)
                elif len(works) > 1:
                    # One short yield under the lock for lock-wait stragglers only.
                    _yield_for_followers(works, ops, overflow, rounds=2)
                _seal(works, ops, overflow)
            elif len(works) == 1:
                t_idemp = time.perf_counter()
                existing = _fetch_one(cur, works[0])
                service._mark_phase("idempotency_lookup", t_idemp)
            _note_wait(works)
            service.last_coalesced_uuids = [w.request.client_strike_uuid for w in works]
            _share_phase(works, "row_lock")
            if len(works) == 1:
                _solo_rest(service, conn, cur, works[0], stone, existing, t_lock)
                return
            _multi_rest(service, conn, cur, works, stone, t_lock)
    except VersionFenceError:
        raise
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass
        raise


def _cap(works: list[StrikeWork], overflow: list[StrikeWork]) -> None:
    if len(works) > _MAX_BATCH:
        overflow.extend(works[_MAX_BATCH:])
        del works[_MAX_BATCH:]


def _pull_more(
    works: list[StrikeWork], ops: CoalesceOps, overflow: list[StrikeWork]
) -> None:
    while len(works) < _MAX_BATCH:
        extra = ops.pull()
        if not extra:
            return
        room = _MAX_BATCH - len(works)
        if len(extra) > room:
            overflow.extend(extra[room:])
            extra = extra[:room]
        works.extend(extra)


def _yield_for_followers(
    works: list[StrikeWork],
    ops: CoalesceOps,
    overflow: list[StrikeWork],
    *,
    rounds: int = 12,
) -> None:
    for _ in range(rounds):
        if len(works) >= _MAX_BATCH:
            return
        before = len(works)
        time.sleep(0)
        _pull_more(works, ops, overflow)
        if len(works) == before:
            return


def _seal(
    works: list[StrikeWork], ops: CoalesceOps, overflow: list[StrikeWork]
) -> None:
    if len(works) >= _MAX_BATCH:
        ops.close()
    else:
        tail = ops.seal()
        room = _MAX_BATCH - len(works)
        if len(tail) > room:
            works.extend(tail[:room])
            overflow.extend(tail[room:])
        else:
            works.extend(tail)
    if overflow:
        ops.requeue(overflow)


def _fetch_one(cur: Any, work: StrikeWork) -> dict[str, Any] | None:
    cur.execute(
        """
        SELECT * FROM strike_idempotency
        WHERE stone_id = %s AND principal_id = %s
          AND client_strike_uuid = %s
        """,
        (
            work.request.stone_id,
            work.principal.principal_id,
            work.request.client_strike_uuid,
        ),
    )
    return cur.fetchone()


def _solo_rest(
    service: Any,
    conn: Any,
    cur: Any,
    work: StrikeWork,
    stone: dict[str, Any],
    existing: dict[str, Any] | None,
    t_lock: float,
) -> None:
    """Single-strike body after the row lock and idempotency lookup."""
    request = work.request
    principal = work.principal
    k_req = work.k_req
    req_hash = work.req_hash
    if existing is not None:
        if not stone["quarantined"]:
            try:
                service._ensure_memory_matches(conn, request.stone_id, stone)
            except Exception:
                pass
        conn.commit()
        work.result = service._result_from_idempotency_row(existing, req_hash)
        return

    if stone["completed"]:
        work.result = service._write_idempotency(
            cur,
            principal,
            request,
            req_hash,
            stone,
            outcome_kind="completed",
            http_status=409,
            reason="completed",
            detail="stone completed",
            k_req=k_req,
            k_eff=0,
            event_seq=None,
            response_payload={
                "outcome_kind": "completed",
                "reason": "completed",
            },
        )
        if service.fail_before_commit:
            raise RuntimeError("injected_fail_before_commit")
        conn.commit()
        return

    state = service._ensure_memory_matches(conn, request.stone_id, stone)
    prop = _evaluate(service, state, work)
    if not prop.ok:
        kind = _rejection_kind(prop.reason)
        work.result = service._write_idempotency(
            cur,
            principal,
            request,
            req_hash,
            stone,
            outcome_kind=kind,
            http_status=200,
            reason=prop.reason,
            detail=prop.detail,
            k_req=k_req,
            k_eff=prop.k_eff,
            event_seq=None,
            response_payload=service._proposal_payload(prop, req_hash, None),
        )
        if service.fail_before_commit:
            raise RuntimeError("injected_fail_before_commit")
        conn.commit()
        return

    next_seq = int(stone["seq"]) + 1
    t_cpu = time.perf_counter()
    cell_blob = encode_deltas(prop)
    detached_blob = encode_detached_swept_p(prop.detached_swept_p or None)
    fields = _chain_fields(
        service,
        request,
        principal,
        prop,
        next_seq=next_seq,
        cell_blob=cell_blob,
        detached_blob=detached_blob,
        mass_after=state.mass_dfix - prop.removed_dfix,
    )
    new_digest = event_chain_digest_hex(stone["event_chain_digest"], fields)
    next_occ, next_iso = preview_occupancy_after_proposal(state, prop)
    service._mark_phase("pre_write_cpu", t_cpu)

    t_write = time.perf_counter()
    completed_at = datetime.now(timezone.utc) if prop.next_completed else None
    work.result = service._write_accepted_strike(
        cur,
        principal,
        request,
        req_hash,
        stone,
        prop,
        next_seq=next_seq,
        cell_blob=cell_blob,
        detached_blob=detached_blob,
        new_digest=new_digest,
        mass_after=state.mass_dfix - prop.removed_dfix,
        next_occ=next_occ,
        next_iso=next_iso,
        completed_at=completed_at,
        expected_state_version=_expected_version(service, stone),
    )
    service._mark_phase("sql_writes", t_write)
    work.apply_prop = prop
    if service.fail_before_commit:
        raise RuntimeError("injected_fail_before_commit")
    t_commit = time.perf_counter()
    conn.commit()
    service._mark_phase("commit", t_commit)
    service._mark_phase("critical_section", t_lock)
    if service.lose_commit_ack:
        raise RuntimeError("injected_lost_commit_ack")


def _multi_rest(
    service: Any,
    conn: Any,
    cur: Any,
    works: list[StrikeWork],
    stone: dict[str, Any],
    t_lock: float,
) -> None:
    t_idemp = time.perf_counter()
    db_rows = _fetch_many(cur, works)
    _stamp(service, works, "idempotency_lookup", t_idemp)
    stone_id = works[0].request.stone_id
    # Plan on the live cache tip under the transition lock. Avoids a ~1.5MB
    # density fork per batch. On any failure before commit, restore to the
    # locked durable tip so the next attempt (or caller) sees a consistent tip.
    tip_before = int(stone["seq"])
    plans: list[_Plan] = []
    with service.cache.transition_lock(stone_id):
        mem = service.cache.get(stone_id)
        if (
            mem is None
            or mem.state_version != tip_before
            or service.cache.is_quarantined(stone_id)
        ):
            mem = service._ensure_memory_matches(conn, stone_id, stone)
        try:
            plans = _plan_batch(service, works, stone, mem, db_rows)
            _resolve_dups(service, plans)
            accepts = [p for p in plans if p.action == "accept"]
            writes = [p for p in plans if p.action in {"accept", "reject"}]
            t_write = time.perf_counter()
            if writes or accepts:
                # Accept path: one CTE statement (idemp + events + tip). Not a
                # commit — synchronous_commit stays on; COMMIT flushes after.
                _persist_multi(conn, cur, service, stone, writes, accepts)
            _stamp(service, works, "sql_writes", t_write)
            if service.fail_before_commit:
                raise RuntimeError("injected_fail_before_commit")
            t_commit = time.perf_counter()
            conn.commit()
            _stamp(service, works, "commit", t_commit)
            _stamp(service, works, "critical_section", t_lock)
        except Exception:
            cached = service.cache.get(stone_id)
            if cached is not None and cached.state_version != tip_before:
                _restore_memory_to_stone(service, conn, stone)
            raise
    for plan in plans:
        if plan.action == "accept":
            # Live tip already advanced during in-place planning; skip re-apply.
            plan.work.apply_prop = None
            plan.work.result = _accept_result(service, plan)
        elif plan.action == "reject" and plan.work.result is None:
            plan.work.result = _reject_result(plan)
    if service.lose_commit_ack:
        raise RuntimeError("injected_lost_commit_ack")


def _restore_memory_to_stone(
    service: Any, conn: Any, stone: dict[str, Any]
) -> None:
    """Reset the process cache to the durable tip after a rolled-back in-place plan."""
    from .reconstruction import reconstruct_to_seq

    stone_id = stone["stone_id"]
    tip_seq = int(stone["seq"])
    # Caller already holds transition_lock.
    result = reconstruct_to_seq(
        conn,
        stone_id=stone_id,
        asset=service.asset,
        target_seq=tip_seq,
        expected_engine_version=PHYSICS_ENGINE_VERSION,
        asset_binary_sha256=service.asset_binary_sha256,
        hardness_sha256=service.hardness_sha256,
        compute_tip_fingerprint=False,
    )
    service.cache.set(stone_id, result.state)


def _plan_batch(
    service: Any,
    works: list[StrikeWork],
    stone: dict[str, Any],
    live: StoneState,
    db_rows: dict[tuple[Any, Any], dict[str, Any]],
) -> list[_Plan]:
    """Evaluate the sealed batch in queue order, mutating ``live`` in place.

    Multi-strike batches previously forked the full density grid (~1.5MB) under
    the row lock. Same-stone leadership already serializes writers, so planning
    on the live tip is safe when paired with restore-on-rollback.
    """
    plans: list[_Plan] = []
    seen: dict[tuple[Any, Any], StrikeWork] = {}
    running_digest = stone["event_chain_digest"]
    batch_completed_at: datetime | None = (
        stone["completed_at"] if stone["completed"] else None
    )
    state = live

    for work in works:
        key = (work.principal.principal_id, work.request.client_strike_uuid)
        if key in seen:
            plans.append(_Plan(work=work, action="ready", dup_of=seen[key]))
            continue
        seen[key] = work
        row = db_rows.get(key)
        if row is not None:
            work.result = service._result_from_idempotency_row(row, work.req_hash)
            plans.append(_Plan(work=work, action="ready"))
            continue
        if state.completed or stone["completed"]:
            completed_at = batch_completed_at
            plan = _completed_plan(work, state, stone, completed_at)
            plans.append(plan)
            continue
        prop = _evaluate(service, state, work)
        if not prop.ok:
            kind = _rejection_kind(prop.reason)
            if kind == "completed" and batch_completed_at is None and prop.next_completed:
                batch_completed_at = datetime.now(timezone.utc)
            plans.append(
                _reject_plan(
                    service,
                    work,
                    prop,
                    kind=kind,
                    evaluated_at_seq=int(state.state_version),
                    evaluated_at_version=int(state.state_version),
                    completed_at=batch_completed_at if kind == "completed" else None,
                )
            )
            continue
        next_seq = int(state.state_version) + 1
        t_cpu = time.perf_counter()
        cell_blob = encode_deltas(prop)
        detached_blob = encode_detached_swept_p(prop.detached_swept_p or None)
        mass_after = state.mass_dfix - prop.removed_dfix
        fields = _chain_fields(
            service,
            work.request,
            work.principal,
            prop,
            next_seq=next_seq,
            cell_blob=cell_blob,
            detached_blob=detached_blob,
            mass_after=mass_after,
        )
        running_digest = event_chain_digest_hex(running_digest, fields)
        next_occ, next_iso = preview_occupancy_after_proposal(state, prop)
        payload = service._proposal_payload(prop, work.req_hash, next_seq)
        compact_raw, compact_sha = compact_response_dict(payload)
        if work.probe is not None:
            work.probe.mark("pre_write_cpu", time.perf_counter() - t_cpu)
        completed_at = None
        if prop.next_completed:
            completed_at = batch_completed_at or datetime.now(timezone.utc)
            batch_completed_at = completed_at
        plan = _Plan(
            work=work,
            action="accept",
            prop=prop,
            next_seq=next_seq,
            cell_blob=cell_blob,
            detached_blob=detached_blob,
            digest=running_digest,
            mass_after=mass_after,
            next_occ=next_occ,
            next_iso=next_iso,
            outcome_kind="accepted",
            http_status=200,
            reason=prop.reason,
            detail=prop.detail,
            k_eff=prop.k_eff,
            evaluated_at_seq=int(prop.base_state_version),
            evaluated_at_version=int(prop.base_state_version),
            response_payload=payload,
            compact_raw=compact_raw,
            compact_sha=compact_sha,
            event_seq=next_seq,
            expires=_grace(completed_at) if prop.next_completed else None,
            tip_completed_at=completed_at if prop.next_completed else None,
        )
        plans.append(plan)
        # Advance the live tip for the next strike in this batch. Durable tip
        # still moves only on commit; rollback restores via reconstruct.
        state.apply_proposal(prop)
    return plans


def _resolve_dups(service: Any, plans: list[_Plan]) -> None:
    from .stone_service import StrikeServiceResult

    by_work = {id(p.work): p for p in plans}
    for plan in plans:
        if plan.dup_of is None:
            continue
        src = plan.dup_of
        if src.result is None:
            src_plan = by_work.get(id(src))
            if src_plan is not None and src_plan.action == "accept":
                src.result = _accept_result(service, src_plan)
            elif src_plan is not None and src_plan.action == "reject":
                src.result = _reject_result(src_plan)
        if src.result is None:
            raise RuntimeError("duplicate strike resolved before its source")
        if src.req_hash != plan.work.req_hash:
            plan.work.result = StrikeServiceResult(
                outcome_kind="conflict_payload",
                http_status=409,
                reason="conflict_payload",
                detail="same UUID with different request hash",
                k_req=int(src.result.k_req),
                k_eff=int(src.result.k_eff),
                event_seq=src.result.event_seq,
                request_hash=plan.work.req_hash,
                idempotent_replay=True,
                payload={"outcome_kind": "conflict_payload"},
            )
        else:
            plan.work.result = replace(src.result, idempotent_replay=True)
        plan.action = "ready"


def _completed_plan(
    work: StrikeWork,
    state: StoneState,
    stone: dict[str, Any],
    completed_at: datetime | None,
) -> _Plan:
    payload = {"outcome_kind": "completed", "reason": "completed"}
    compact_raw, compact_sha = compact_response_dict(payload)
    expires = None
    if completed_at is not None:
        expires = completed_at + timedelta(days=FULL_RESPONSE_GRACE_DAYS)
    elif stone.get("completed_at") is not None:
        expires = stone["completed_at"] + timedelta(days=FULL_RESPONSE_GRACE_DAYS)
    return _Plan(
        work=work,
        action="reject",
        outcome_kind="completed",
        http_status=409,
        reason="completed",
        detail="stone completed",
        k_eff=0,
        evaluated_at_seq=int(state.state_version),
        evaluated_at_version=int(state.state_version),
        response_payload=payload,
        compact_raw=compact_raw,
        compact_sha=compact_sha,
        event_seq=None,
        expires=expires,
    )


def _reject_plan(
    service: Any,
    work: StrikeWork,
    prop: Any,
    *,
    kind: str,
    evaluated_at_seq: int,
    evaluated_at_version: int,
    completed_at: datetime | None,
) -> _Plan:
    payload = service._proposal_payload(prop, work.req_hash, None)
    compact_raw, compact_sha = compact_response_dict(payload)
    expires = None
    if kind == "completed" and completed_at is not None:
        expires = completed_at + timedelta(days=FULL_RESPONSE_GRACE_DAYS)
    return _Plan(
        work=work,
        action="reject",
        prop=prop,
        outcome_kind=kind,
        http_status=409 if kind == "completed" else 200,
        reason=prop.reason,
        detail=prop.detail,
        k_eff=prop.k_eff,
        evaluated_at_seq=evaluated_at_seq,
        evaluated_at_version=evaluated_at_version,
        response_payload=payload,
        compact_raw=compact_raw,
        compact_sha=compact_sha,
        event_seq=None,
        expires=expires,
    )


_IDEMP_UNNEST = """
INSERT INTO strike_idempotency (
  stone_id, principal_id, client_strike_uuid, request_hash,
  outcome_kind, http_status, evaluated_at_seq, evaluated_at_version,
  k_req, k_eff, reason, detail, event_seq,
  response_compact, response_sha256, is_tombstone,
  full_response_expires_at
)
SELECT
  stone_id, principal_id, client_strike_uuid, request_hash,
  outcome_kind, http_status, evaluated_at_seq, evaluated_at_version,
  k_req, k_eff, reason, detail, event_seq,
  response_compact, response_sha256, false, full_response_expires_at
FROM unnest(
  %s::uuid[], %s::uuid[], %s::uuid[], %s::text[],
  %s::text[], %s::int[], %s::bigint[], %s::bigint[],
  %s::int[], %s::int[], %s::text[], %s::text[], %s::bigint[],
  %s::bytea[], %s::text[], %s::timestamptz[]
) AS u(
  stone_id, principal_id, client_strike_uuid, request_hash,
  outcome_kind, http_status, evaluated_at_seq, evaluated_at_version,
  k_req, k_eff, reason, detail, event_seq,
  response_compact, response_sha256, full_response_expires_at
)
"""

# One statement: both inserts + fenced tip update. Avoids a multi-command
# pipeline sync round trip on the hot multi-accept path.
_MULTI_ACCEPT_CTE = """
WITH idemp AS (
  INSERT INTO strike_idempotency (
    stone_id, principal_id, client_strike_uuid, request_hash,
    outcome_kind, http_status, evaluated_at_seq, evaluated_at_version,
    k_req, k_eff, reason, detail, event_seq,
    response_compact, response_sha256, is_tombstone,
    full_response_expires_at
  )
  SELECT
    stone_id, principal_id, client_strike_uuid, request_hash,
    outcome_kind, http_status, evaluated_at_seq, evaluated_at_version,
    k_req, k_eff, reason, detail, event_seq,
    response_compact, response_sha256, false, full_response_expires_at
  FROM unnest(
    %s::uuid[], %s::uuid[], %s::uuid[], %s::text[],
    %s::text[], %s::int[], %s::bigint[], %s::bigint[],
    %s::int[], %s::int[], %s::text[], %s::text[], %s::bigint[],
    %s::bytea[], %s::text[], %s::timestamptz[]
  ) AS u(
    stone_id, principal_id, client_strike_uuid, request_hash,
    outcome_kind, http_status, evaluated_at_seq, evaluated_at_version,
    k_req, k_eff, reason, detail, event_seq,
    response_compact, response_sha256, full_response_expires_at
  )
),
ev AS (
  INSERT INTO strike_events (
    stone_id, seq, client_strike_uuid, principal_id, engine_version,
    asset_binary_sha256, hardness_lut_sha256,
    base_state_version, next_state_version,
    origin_x_fix, origin_y_fix, origin_z_fix,
    dir_x_fix, dir_y_fix, dir_z_fix,
    k_req, k_eff, allowance_dfix, removed_dfix,
    ordinary_removed_dfix, terminal_disposal_dfix,
    life_spent_after, action_count_after, mass_after_dfix,
    completed_after, reason, cell_deltas, detached_swept_p,
    event_chain_digest, physical_fingerprint_after
  )
  SELECT
    stone_id, seq, client_strike_uuid, principal_id, engine_version,
    asset_binary_sha256, hardness_lut_sha256,
    base_state_version, next_state_version,
    origin_x_fix, origin_y_fix, origin_z_fix,
    dir_x_fix, dir_y_fix, dir_z_fix,
    k_req, k_eff, allowance_dfix, removed_dfix,
    ordinary_removed_dfix, terminal_disposal_dfix,
    life_spent_after, action_count_after, mass_after_dfix,
    completed_after, reason, cell_deltas, detached_swept_p,
    event_chain_digest, NULL
  FROM unnest(
    %s::uuid[], %s::bigint[], %s::uuid[], %s::uuid[], %s::text[],
    %s::text[], %s::text[],
    %s::bigint[], %s::bigint[],
    %s::int[], %s::int[], %s::int[],
    %s::int[], %s::int[], %s::int[],
    %s::int[], %s::int[], %s::bigint[], %s::bigint[],
    %s::bigint[], %s::bigint[],
    %s::bigint[], %s::bigint[], %s::bigint[],
    %s::boolean[], %s::text[], %s::bytea[], %s::bytea[],
    %s::text[]
  ) AS u(
    stone_id, seq, client_strike_uuid, principal_id, engine_version,
    asset_binary_sha256, hardness_lut_sha256,
    base_state_version, next_state_version,
    origin_x_fix, origin_y_fix, origin_z_fix,
    dir_x_fix, dir_y_fix, dir_z_fix,
    k_req, k_eff, allowance_dfix, removed_dfix,
    ordinary_removed_dfix, terminal_disposal_dfix,
    life_spent_after, action_count_after, mass_after_dfix,
    completed_after, reason, cell_deltas, detached_swept_p,
    event_chain_digest
  )
)
UPDATE stones SET
  seq = %s,
  state_version = %s,
  life_spent = %s,
  action_count = %s,
  mass_dfix = mass_dfix - %s,
  consumed_ordinary_dfix = consumed_ordinary_dfix + %s,
  terminal_disposal_dfix = terminal_disposal_dfix + %s,
  occupied_count = %s,
  iso_count = %s,
  completed = %s,
  completed_at = CASE WHEN %s THEN %s ELSE completed_at END,
  event_chain_digest = %s,
  engine_version = %s,
  updated_at = now()
WHERE stone_id = %s AND state_version = %s
RETURNING 1
"""


def _persist_multi(
    conn: Any,
    cur: Any,
    service: Any,
    stone: dict[str, Any],
    writes: list[_Plan],
    accepts: list[_Plan],
) -> None:
    """Insert every row and move the tip in one statement when accepting.

    Still one open transaction; ``synchronous_commit`` is unchanged and the
    caller commits afterwards. A missed version fence leaves the inserts in
    the open transaction; the caller rolls that back, so no tip or event
    becomes visible. Compact payloads are prepared during planning.
    """
    from .stone_service import VersionFenceError

    if writes:
        rows = [_idemp_params(plan) for plan in writes]
        cur_idemp = tuple(_cols_from_rows(rows, i) for i in range(16))
    else:
        cur_idemp = None

    if accepts:
        if cur_idemp is None:
            raise RuntimeError("accept batch missing idempotency rows")
        events = [_event_params(service, plan) for plan in accepts]
        cur_events = tuple(_cols_from_rows(events, i) for i in range(29))
        tip = _tip_params(service, stone, accepts)
        cur.execute(_MULTI_ACCEPT_CTE, cur_idemp + cur_events + tip)
        if cur.fetchone() is None:
            raise VersionFenceError("stones version fence failed")
        return

    if cur_idemp is not None:
        cur.execute(_IDEMP_UNNEST, cur_idemp)


def _cols_from_rows(rows: list[tuple[Any, ...]], index: int) -> list[Any]:
    return [row[index] for row in rows]


def _event_params(service: Any, plan: _Plan) -> tuple[Any, ...]:
    request = plan.work.request
    prop = plan.prop
    assert plan.cell_blob is not None
    assert plan.digest is not None
    assert plan.mass_after is not None
    return (
        request.stone_id,
        plan.next_seq,
        request.client_strike_uuid,
        plan.work.principal.principal_id,
        PHYSICS_ENGINE_VERSION,
        service.asset_binary_sha256,
        service.hardness_sha256,
        prop.base_state_version,
        prop.next_state_version,
        request.origin_fix[0],
        request.origin_fix[1],
        request.origin_fix[2],
        request.dir_fix[0],
        request.dir_fix[1],
        request.dir_fix[2],
        prop.k_req,
        prop.k_eff,
        prop.allowance_dfix,
        prop.removed_dfix,
        prop.ordinary_removed_dfix,
        prop.terminal_disposal_dfix,
        prop.next_life_spent,
        prop.next_action_count,
        plan.mass_after,
        prop.next_completed,
        prop.reason,
        plan.cell_blob,
        plan.detached_blob,
        plan.digest,
    )


def _idemp_params(plan: _Plan) -> tuple[Any, ...]:
    assert plan.compact_raw is not None
    assert plan.compact_sha is not None
    return (
        plan.work.request.stone_id,
        plan.work.principal.principal_id,
        plan.work.request.client_strike_uuid,
        plan.work.req_hash,
        plan.outcome_kind,
        plan.http_status,
        plan.evaluated_at_seq,
        plan.evaluated_at_version,
        plan.prop.k_req if plan.action == "accept" else plan.work.k_req,
        plan.k_eff,
        plan.reason or "",
        "" if plan.detail is None else plan.detail,
        plan.event_seq,
        plan.compact_raw,
        plan.compact_sha,
        plan.expires,
    )


def _tip_params(service: Any, stone: dict[str, Any], accepts: list[_Plan]) -> tuple[Any, ...]:
    last = accepts[-1]
    prop = last.prop
    removed = sum(int(p.prop.removed_dfix) for p in accepts)
    ordinary = sum(int(p.prop.ordinary_removed_dfix) for p in accepts)
    terminal = sum(int(p.prop.terminal_disposal_dfix) for p in accepts)
    completed = bool(prop.next_completed)
    completed_at = last.tip_completed_at if completed else None
    return (
        int(prop.next_state_version),
        int(prop.next_state_version),
        int(prop.next_life_spent),
        int(prop.next_action_count),
        removed,
        ordinary,
        terminal,
        int(last.next_occ),
        int(last.next_iso),
        completed,
        completed,
        completed_at,
        last.digest,
        PHYSICS_ENGINE_VERSION,
        stone["stone_id"],
        _expected_version(service, stone),
    )


_IDEMP_LOOKUP_COLS = """
  stone_id, principal_id, client_strike_uuid, request_hash,
  outcome_kind, http_status, evaluated_at_seq, evaluated_at_version,
  k_req, k_eff, reason, detail, event_seq,
  response_compact, response_sha256, is_tombstone,
  full_response_expires_at, created_at, tombstoned_at
"""


def _fetch_many(cur: Any, works: list[StrikeWork]) -> dict[tuple[Any, Any], dict[str, Any]]:
    stone_id = works[0].request.stone_id
    principals = [w.principal.principal_id for w in works]
    uuids = [w.request.client_strike_uuid for w in works]
    if len(set(principals)) == 1:
        # Same shape as the solo primary-key lookup, for the whole batch.
        cur.execute(
            f"""
            SELECT {_IDEMP_LOOKUP_COLS}
            FROM strike_idempotency
            WHERE stone_id = %s AND principal_id = %s
              AND client_strike_uuid = ANY(%s)
            """,
            (stone_id, principals[0], uuids),
        )
    else:
        cur.execute(
            f"""
            SELECT {_IDEMP_LOOKUP_COLS}
            FROM strike_idempotency
            WHERE stone_id = %s
              AND (principal_id, client_strike_uuid) IN (
                    SELECT * FROM unnest(%s::uuid[], %s::uuid[])
                  )
            """,
            (stone_id, principals, uuids),
        )
    out: dict[tuple[Any, Any], dict[str, Any]] = {}
    for row in cur.fetchall():
        out[(row["principal_id"], row["client_strike_uuid"])] = row
    return out


def _accept_result(service: Any, plan: _Plan) -> Any:
    from .stone_service import StrikeServiceResult

    assert plan.response_payload is not None
    return StrikeServiceResult(
        outcome_kind="accepted",
        http_status=200,
        reason=plan.reason,
        detail=plan.detail,
        k_req=plan.prop.k_req,
        k_eff=plan.prop.k_eff,
        event_seq=plan.next_seq,
        request_hash=plan.work.req_hash,
        idempotent_replay=False,
        payload=plan.response_payload,
    )


def _reject_result(plan: _Plan) -> Any:
    from .stone_service import StrikeServiceResult

    assert plan.response_payload is not None
    return StrikeServiceResult(
        outcome_kind=plan.outcome_kind,
        http_status=plan.http_status,
        reason=plan.reason,
        detail=plan.detail,
        k_req=plan.work.k_req,
        k_eff=plan.k_eff,
        event_seq=None,
        request_hash=plan.work.req_hash,
        idempotent_replay=False,
        payload=plan.response_payload,
    )


def _after_commit(service: Any, stone_id: Any, works: list[StrikeWork]) -> None:
    props = [w.apply_prop for w in works if w.apply_prop is not None]
    if service.post_commit_gate is not None:
        if service.post_commit_released is not None:
            service.post_commit_released.set()
        service.post_commit_gate.wait(timeout=30.0)
    if service.post_commit_delay_s > 0:
        if service.post_commit_released is not None:
            service.post_commit_released.set()
        time.sleep(service.post_commit_delay_s)
    if service.fail_after_commit_before_apply:
        service.cache.quarantine(stone_id)
        raise RuntimeError("injected_fail_after_commit_before_apply")
    if not props:
        # Multi-batch already advanced the live tip under the transition lock.
        return
    # A lost ack must not apply. That path raises before we get here.
    t_apply = time.perf_counter()
    for prop in props:
        service._apply_after_commit(stone_id, prop)
    _stamp(service, works, "memory_apply", t_apply)


def _evaluate(service: Any, state: StoneState, work: StrikeWork) -> Any:
    t_phys = time.perf_counter()
    if service.evaluate_override is not None:
        prop = service.evaluate_override(state, work.request, work.k_req)
    else:
        prop = state.evaluate_strike(
            work.request.origin_fix,
            work.request.dir_fix,
            work.k_req,
            compute_fingerprint=False,
        )
    if work.probe is not None:
        work.probe.mark("physics_evaluate", time.perf_counter() - t_phys)
    else:
        service._mark_phase("physics_evaluate", t_phys)
    return prop


def _chain_fields(
    service: Any,
    request: Any,
    principal: Any,
    prop: Any,
    *,
    next_seq: int,
    cell_blob: bytes,
    detached_blob: bytes | None,
    mass_after: int,
) -> EventChainFields:
    return EventChainFields(
        stone_id=request.stone_id,
        seq=next_seq,
        client_strike_uuid=request.client_strike_uuid,
        principal_id=principal.principal_id,
        engine_version=PHYSICS_ENGINE_VERSION,
        asset_binary_sha256=service.asset_binary_sha256,
        hardness_lut_sha256=service.hardness_sha256,
        base_state_version=prop.base_state_version,
        next_state_version=prop.next_state_version,
        origin_x_fix=request.origin_fix[0],
        origin_y_fix=request.origin_fix[1],
        origin_z_fix=request.origin_fix[2],
        dir_x_fix=request.dir_fix[0],
        dir_y_fix=request.dir_fix[1],
        dir_z_fix=request.dir_fix[2],
        k_req=prop.k_req,
        k_eff=prop.k_eff,
        allowance_dfix=prop.allowance_dfix,
        removed_dfix=prop.removed_dfix,
        ordinary_removed_dfix=prop.ordinary_removed_dfix,
        terminal_disposal_dfix=prop.terminal_disposal_dfix,
        life_spent_after=prop.next_life_spent,
        action_count_after=prop.next_action_count,
        mass_after_dfix=mass_after,
        completed_after=prop.next_completed,
        reason=prop.reason,
        cell_deltas=cell_blob,
        detached_swept_p=detached_blob,
    )


def _rejection_kind(reason: str) -> str:
    if reason in _REJECT_KINDS:
        return reason
    if "topology" in reason:
        return "topology_reject"
    return reason


def _expected_version(service: Any, stone: dict[str, Any]) -> int:
    expected = int(stone["state_version"])
    with service._stats_lock:
        if service.inject_fence_failures > 0:
            service.inject_fence_failures -= 1
            return -1
    return expected


def _quarantine_result(work: StrikeWork) -> Any:
    from .stone_service import StrikeServiceResult

    return StrikeServiceResult(
        outcome_kind="quarantined",
        http_status=503,
        reason="quarantined",
        detail="stone quarantined",
        k_req=work.k_req,
        k_eff=0,
        event_seq=None,
        request_hash=work.req_hash,
        idempotent_replay=False,
        payload={"outcome_kind": "quarantined"},
    )


def _grace(moment: datetime | None) -> datetime | None:
    if moment is None:
        return None
    return moment + timedelta(days=FULL_RESPONSE_GRACE_DAYS)


def _stamp(service: Any, works: list[StrikeWork], name: str, started: float) -> None:
    elapsed = time.perf_counter() - started
    marked = False
    for work in works:
        if work.probe is not None:
            work.probe.mark(name, elapsed)
            marked = True
    if not marked:
        service._mark_phase(name, started)


def _share_phase(works: list[StrikeWork], name: str) -> None:
    leader = works[0].probe
    if leader is None or name not in leader.phases:
        return
    value = leader.phases[name]
    for work in works[1:]:
        if work.probe is not None and name not in work.probe.phases:
            work.probe.phases[name] = value


def _note_wait(works: list[StrikeWork]) -> None:
    now = time.perf_counter()
    size = float(len(works))
    for work in works:
        if work.probe is None:
            continue
        work.probe.phases.setdefault("coalesce_wait", (now - work.enqueued_at) * 1000.0)
        work.probe.phases["__batch_size"] = size


def _finish_probes(works: list[StrikeWork]) -> None:
    leader = works[0].probe
    size = float(len(works))
    for work in works:
        if work.probe is None:
            continue
        work.probe.phases["__batch_size"] = size
        if leader is None or work.probe is leader:
            continue
        for key in ("pool_acquire", "connect_open", "reconstruction"):
            if key in leader.phases and key not in work.probe.phases:
                work.probe.phases[key] = leader.phases[key]


def _note_stats(service: Any, works: list[StrikeWork]) -> None:
    n = len(works)
    with service._stats_lock:
        service._coalesce_batches += 1
        service._coalesce_strikes += n
        if n > 1:
            service._coalesce_multi_batches += 1
        if n > service._coalesce_max_batch:
            service._coalesce_max_batch = n
