"""Transactional strike service (Stage 2.1.1) — no HTTP routes.

evaluate → durable persist (incl. occupancy cache) → COMMIT → version-fenced apply.
"""
from __future__ import annotations

import threading
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterator

import psycopg
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from physics.asset import LoadedStoneAsset
from physics.constants import PERMITTED_TOOLS
from physics.state import StoneState, encode_deltas

from .contracts import (
    ASSET_ID,
    FULL_RESPONSE_GRACE_DAYS,
    PHYSICS_ENGINE_VERSION,
    AuthenticatedPrincipal,
    RateLimiter,
    SimpleRateLimitDecision,
    StrikeRequest,
    ToolResolver,
    allow_all_rate_limiter,
    canonical_request_hash,
    compact_response_dict,
    default_tool_resolver,
    parse_compact_response,
)
from .db import get_pool
from .event_chain import (
    EventChainFields,
    encode_detached_swept_p,
    event_chain_digest_hex,
    genesis_digest_hex,
)
from .partitions import ensure_next_partition
from .reconstruction import (
    ReconstructionError,
    hardness_lut_sha256,
    new_stone_state_from_asset,
    preview_occupancy_after_proposal,
    reconstruct_to_seq,
)


@dataclass(slots=True)
class StrikeServiceResult:
    outcome_kind: str
    http_status: int
    reason: str
    detail: str
    k_req: int
    k_eff: int
    event_seq: int | None
    request_hash: str
    idempotent_replay: bool
    payload: dict[str, Any]


@dataclass
class LatencyProbe:
    """Optional per-phase timings in milliseconds (engineering only)."""

    phases: dict[str, float] = field(default_factory=dict)

    def mark(self, name: str, seconds: float) -> None:
        self.phases[name] = seconds * 1000.0


class StoneCache:
    """Process-local StoneState cache; never authoritative vs PostgreSQL."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._states: dict[uuid.UUID, StoneState] = {}
        self._quarantined: set[uuid.UUID] = set()
        self._transition_locks: dict[uuid.UUID, threading.RLock] = {}

    def transition_lock(self, stone_id: uuid.UUID) -> threading.RLock:
        with self._lock:
            lock = self._transition_locks.get(stone_id)
            if lock is None:
                lock = threading.RLock()
                self._transition_locks[stone_id] = lock
            return lock

    def get(self, stone_id: uuid.UUID) -> StoneState | None:
        with self._lock:
            return self._states.get(stone_id)

    def set(self, stone_id: uuid.UUID, state: StoneState) -> None:
        with self._lock:
            self._states[stone_id] = state
            self._quarantined.discard(stone_id)

    def quarantine(self, stone_id: uuid.UUID) -> None:
        with self._lock:
            self._quarantined.add(stone_id)
            self._states.pop(stone_id, None)

    def is_quarantined(self, stone_id: uuid.UUID) -> bool:
        with self._lock:
            return stone_id in self._quarantined


class StrikeService:
    def __init__(
        self,
        dsn: str,
        asset: LoadedStoneAsset,
        asset_path: Path,
        *,
        cache: StoneCache | None = None,
        rate_limiter: RateLimiter = allow_all_rate_limiter,
        tool_resolver: ToolResolver = default_tool_resolver,
        pool: ConnectionPool | None = None,
        use_pool: bool = True,
        # Test hooks
        fail_before_commit: bool = False,
        fail_after_commit_before_apply: bool = False,
        lose_commit_ack: bool = False,
        post_commit_delay_s: float = 0.0,
        post_commit_gate: threading.Event | None = None,
        post_commit_released: threading.Event | None = None,
        latency_probe: LatencyProbe | None = None,
        auto_provision_partitions: bool = False,
        evaluate_override: Callable[..., Any] | None = None,
    ) -> None:
        self.dsn = dsn
        self.asset = asset
        self.asset_path = asset_path
        self.cache = cache or StoneCache()
        self.rate_limiter = rate_limiter
        self.tool_resolver = tool_resolver
        self.use_pool = use_pool
        self._pool = pool
        self.fail_before_commit = fail_before_commit
        self.fail_after_commit_before_apply = fail_after_commit_before_apply
        self.lose_commit_ack = lose_commit_ack
        self.post_commit_delay_s = post_commit_delay_s
        self.post_commit_gate = post_commit_gate
        self.post_commit_released = post_commit_released
        self.latency_probe = latency_probe
        self.auto_provision_partitions = auto_provision_partitions
        self.evaluate_override = evaluate_override
        self.asset_binary_sha256 = asset.binary_file_sha256
        self.asset_payload_sha256 = asset.payload_sha256
        self.asset_physical_fingerprint = asset.physical_fingerprint
        self.hardness_sha256 = hardness_lut_sha256(asset)

    def _pool_or_none(self) -> ConnectionPool | None:
        if not self.use_pool:
            return None
        if self._pool is None:
            self._pool = get_pool(self.dsn)
        return self._pool

    @contextmanager
    def connection(self) -> Iterator[psycopg.Connection]:
        pool = self._pool_or_none()
        t0 = time.perf_counter()
        if pool is not None:
            with pool.connection() as conn:
                if self.latency_probe is not None:
                    self.latency_probe.mark(
                        "pool_acquire", time.perf_counter() - t0
                    )
                yield conn
        else:
            with psycopg.connect(self.dsn, row_factory=dict_row) as conn:
                if self.latency_probe is not None:
                    self.latency_probe.mark(
                        "connect_open", time.perf_counter() - t0
                    )
                yield conn

    # Back-compat name used by older tests
    def connect(self) -> psycopg.Connection:
        return psycopg.connect(self.dsn, row_factory=dict_row)

    def bootstrap_stone(self, stone_id: uuid.UUID) -> None:
        genesis = genesis_digest_hex(
            stone_id=stone_id,
            asset_binary_sha256=self.asset_binary_sha256,
            hardness_lut_sha256=self.hardness_sha256,
            asset_physical_fingerprint=self.asset_physical_fingerprint,
            engine_version_at_create=PHYSICS_ENGINE_VERSION,
        )
        state = new_stone_state_from_asset(self.asset)
        tip_fp, tip_ver = state.physical_fingerprint_with_version()
        assert tip_ver == 0
        with self.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO stones (
                      stone_id, engine_version, asset_id, asset_format_version,
                      asset_binary_sha256, asset_payload_sha256, asset_physical_fingerprint,
                      hardness_lut_sha256, seq, state_version,
                      "L0", "M0_dfix", q_base, remainder_dfix,
                      life_spent, action_count, mass_dfix,
                      consumed_ordinary_dfix, terminal_disposal_dfix,
                      occupied_count, iso_count, completed, completed_at,
                      event_chain_digest,
                      last_verified_physical_fingerprint,
                      last_verified_at_seq, last_verified_at_state_version,
                      quarantined,
                      last_snapshot_id, last_snapshot_seq,
                      snapshot_schedule_baseline_seq,
                      snapshot_schedule_baseline_life_spent,
                      snapshot_schedule_baseline_at
                    ) VALUES (
                      %s,%s,%s,%s,
                      %s,%s,%s,
                      %s,0,0,
                      %s,%s,%s,%s,
                      0,0,%s,
                      0,0,
                      %s,%s,false,NULL,
                      %s,
                      %s,
                      0,0,
                      false,
                      NULL,NULL,
                      0,0,now()
                    )
                    ON CONFLICT (stone_id) DO NOTHING
                    """,
                    (
                        stone_id,
                        PHYSICS_ENGINE_VERSION,
                        ASSET_ID,
                        int(self.asset.format_version),
                        self.asset_binary_sha256,
                        self.asset_payload_sha256,
                        self.asset_physical_fingerprint,
                        self.hardness_sha256,
                        int(self.asset.L0),
                        int(self.asset.M0_dfix),
                        int(self.asset.q_base_dfix),
                        int(self.asset.remainder_dfix),
                        int(state.mass_dfix),
                        int(state.occupied_count),
                        int(state.iso_count),
                        genesis,
                        tip_fp,
                    ),
                )
            conn.commit()
        self.cache.set(stone_id, state)

    def process_strike(
        self,
        principal: AuthenticatedPrincipal | None,
        request: StrikeRequest,
    ) -> StrikeServiceResult:
        # Auth gate: missing/invalid principal never reserves a UUID.
        if principal is None or not isinstance(principal.principal_id, uuid.UUID):
            return StrikeServiceResult(
                outcome_kind="unauthenticated",
                http_status=401,
                reason="unauthenticated",
                detail="missing or invalid principal",
                k_req=0,
                k_eff=0,
                event_seq=None,
                request_hash="",
                idempotent_replay=False,
                payload={"outcome_kind": "unauthenticated"},
            )

        try:
            k_req = self.tool_resolver(principal, request)
        except ValueError as exc:
            return self._persist_rejection(
                principal,
                request,
                k_req=0,
                outcome_kind="invalid_tool",
                http_status=400,
                reason="invalid_tool",
                detail=str(exc),
            )

        if k_req not in PERMITTED_TOOLS:
            return self._persist_rejection(
                principal,
                request,
                k_req=k_req,
                outcome_kind="invalid_tool",
                http_status=400,
                reason="invalid_tool",
                detail=f"k_req={k_req} not permitted",
            )

        req_hash = canonical_request_hash(principal, request, k_req=k_req)

        rl = self.rate_limiter(principal, request)
        if not rl.allowed:
            return StrikeServiceResult(
                outcome_kind="rate_limited",
                http_status=429,
                reason="rate_limited",
                detail=rl.detail or "rate_limited",
                k_req=k_req,
                k_eff=0,
                event_seq=None,
                request_hash=req_hash,
                idempotent_replay=False,
                payload={"outcome_kind": "rate_limited"},
            )

        proposal_to_apply = None
        result: StrikeServiceResult

        with self.connection() as conn:
            # psycopg opens the transaction on the first statement. An extra
            # BEGIN would be a second round trip and a no-op on the server.
            t_lock = time.perf_counter()
            try:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT * FROM stones WHERE stone_id = %s FOR UPDATE",
                        (request.stone_id,),
                    )
                    stone = cur.fetchone()
                    if self.latency_probe is not None:
                        self.latency_probe.mark(
                            "row_lock", time.perf_counter() - t_lock
                        )
                    if stone is None:
                        raise RuntimeError(f"unknown stone_id={request.stone_id}")

                    if stone["quarantined"]:
                        conn.rollback()
                        return StrikeServiceResult(
                            outcome_kind="quarantined",
                            http_status=503,
                            reason="quarantined",
                            detail="stone quarantined",
                            k_req=k_req,
                            k_eff=0,
                            event_seq=None,
                            request_hash=req_hash,
                            idempotent_replay=False,
                            payload={"outcome_kind": "quarantined"},
                        )

                    # Separate statement after FOR UPDATE. In READ COMMITTED the
                    # lock wait re-reads the stone row; a same-statement EXISTS
                    # can still observe the pre-wait snapshot and miss a
                    # duplicate that committed while we waited.
                    t_idemp = time.perf_counter()
                    cur.execute(
                        """
                        SELECT * FROM strike_idempotency
                        WHERE stone_id = %s AND principal_id = %s
                          AND client_strike_uuid = %s
                        """,
                        (
                            request.stone_id,
                            principal.principal_id,
                            request.client_strike_uuid,
                        ),
                    )
                    existing = cur.fetchone()
                    if self.latency_probe is not None:
                        self.latency_probe.mark(
                            "idempotency_lookup", time.perf_counter() - t_idemp
                        )
                    if existing is not None:
                        # Synchronise memory to durable tip on replay (lost-ack /
                        # post-commit crash recovery must not leave stale cache).
                        if not stone["quarantined"]:
                            try:
                                self._ensure_memory_matches(
                                    conn, request.stone_id, stone
                                )
                            except Exception:
                                # Tip sync failure quarantines; still return durable result.
                                pass
                        conn.commit()
                        return self._result_from_idempotency_row(existing, req_hash)

                    if stone["completed"]:
                        result = self._write_idempotency(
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
                        if self.fail_before_commit:
                            raise RuntimeError("injected_fail_before_commit")
                        conn.commit()
                        return result

                    state = self._ensure_memory_matches(conn, request.stone_id, stone)

                    t_phys = time.perf_counter()
                    if self.evaluate_override is not None:
                        prop = self.evaluate_override(
                            state, request, k_req
                        )
                    else:
                        prop = state.evaluate_strike(
                            request.origin_fix,
                            request.dir_fix,
                            k_req,
                            compute_fingerprint=False,
                        )
                    if self.latency_probe is not None:
                        self.latency_probe.mark(
                            "physics_evaluate", time.perf_counter() - t_phys
                        )

                    if not prop.ok:
                        kind = prop.reason
                        if kind not in {
                            "miss",
                            "topology_reject",
                            "insufficient_local_capacity",
                            "completed",
                            "invalid_tool",
                        }:
                            kind = (
                                "topology_reject"
                                if "topology" in kind
                                else kind
                            )
                        result = self._write_idempotency(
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
                            response_payload=self._proposal_payload(
                                prop, req_hash, None
                            ),
                        )
                        if self.fail_before_commit:
                            raise RuntimeError("injected_fail_before_commit")
                        conn.commit()
                        return result

                    next_seq = int(stone["seq"]) + 1
                    if self.auto_provision_partitions:
                        # Outside the mental model of "inside strike writes": still
                        # under FOR UPDATE but DDL uses its own advisory lock on a
                        # separate connection — never CREATE PARTITION here.
                        pass

                    cell_blob = encode_deltas(prop)
                    detached_blob = encode_detached_swept_p(
                        prop.detached_swept_p or None
                    )
                    fields = EventChainFields(
                        stone_id=request.stone_id,
                        seq=next_seq,
                        client_strike_uuid=request.client_strike_uuid,
                        principal_id=principal.principal_id,
                        engine_version=PHYSICS_ENGINE_VERSION,
                        asset_binary_sha256=self.asset_binary_sha256,
                        hardness_lut_sha256=self.hardness_sha256,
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
                        mass_after_dfix=state.mass_dfix - prop.removed_dfix,
                        completed_after=prop.next_completed,
                        reason=prop.reason,
                        cell_deltas=cell_blob,
                        detached_swept_p=detached_blob,
                    )
                    new_digest = event_chain_digest_hex(
                        stone["event_chain_digest"], fields
                    )
                    next_occ, next_iso = preview_occupancy_after_proposal(state, prop)

                    t_write = time.perf_counter()
                    completed_at = (
                        datetime.now(timezone.utc)
                        if prop.next_completed
                        else None
                    )
                    result = self._write_accepted_strike(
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
                    )
                    if self.latency_probe is not None:
                        self.latency_probe.mark(
                            "sql_writes", time.perf_counter() - t_write
                        )
                    proposal_to_apply = prop

                    if self.fail_before_commit:
                        raise RuntimeError("injected_fail_before_commit")
                    t_commit = time.perf_counter()
                    conn.commit()
                    if self.latency_probe is not None:
                        self.latency_probe.mark(
                            "commit", time.perf_counter() - t_commit
                        )
                    if self.lose_commit_ack:
                        # COMMIT succeeded on server; application lost the ack.
                        raise RuntimeError("injected_lost_commit_ack")
            except Exception:
                # If commit already succeeded, rollback is a no-op / may error — ignore.
                try:
                    conn.rollback()
                except Exception:
                    pass
                raise

        # Connection is fully released before post-commit apply / test gates.
        if proposal_to_apply is not None:
            if self.post_commit_gate is not None:
                if self.post_commit_released is not None:
                    self.post_commit_released.set()
                # Timed wait so a failing peer cannot hang the strike forever.
                self.post_commit_gate.wait(timeout=30.0)
            if self.post_commit_delay_s > 0:
                if self.post_commit_released is not None:
                    self.post_commit_released.set()
                time.sleep(self.post_commit_delay_s)
            if self.fail_after_commit_before_apply:
                self.cache.quarantine(request.stone_id)
                raise RuntimeError("injected_fail_after_commit_before_apply")
            t_apply = time.perf_counter()
            self._apply_after_commit(request.stone_id, proposal_to_apply)
            if self.latency_probe is not None:
                self.latency_probe.mark(
                    "memory_apply", time.perf_counter() - t_apply
                )

        return result

    def maybe_provision_partitions(self, tip_seq: int | None = None):
        """Call outside strike transactions (ops / background)."""
        with self.connection() as conn:
            return ensure_next_partition(conn, tip_seq=tip_seq)

    def capture_pinned_state(
        self,
        stone_id: uuid.UUID,
        *,
        target_seq: int | None = None,
        use_fast_core: bool = True,
        timings=None,
    ):
        """Gate 2.2.3: immutable pinned capture at tip or exact historical P."""
        from .pinned_capture import CaptureTimings, capture_pinned_state

        return capture_pinned_state(
            dsn=self.dsn,
            stone_id=stone_id,
            asset=self.asset,
            cache=self.cache,
            target_seq=target_seq,
            expected_engine_version=PHYSICS_ENGINE_VERSION,
            use_fast_core=use_fast_core,
            timings=timings if timings is not None else CaptureTimings(),
        )

    def _apply_after_commit(self, stone_id: uuid.UUID, proposal) -> None:
        """Version-fenced local apply; never re-executes a committed strike as new work."""
        with self.cache.transition_lock(stone_id):
            mem = self.cache.get(stone_id)
            if mem is not None and mem.state_version >= proposal.next_state_version:
                return
            try:
                if mem is None or mem.state_version != proposal.base_state_version:
                    # Another worker may have reconstructed through our seq already.
                    with self.connection() as conn:
                        result = reconstruct_to_seq(
                            conn,
                            stone_id=stone_id,
                            asset=self.asset,
                            target_seq=proposal.next_state_version,
                            expected_engine_version=PHYSICS_ENGINE_VERSION,
                            asset_binary_sha256=self.asset_binary_sha256,
                            hardness_sha256=self.hardness_sha256,
                        )
                    self.cache.set(stone_id, result.state)
                    return
                mem.apply_proposal(proposal)
                self.cache.set(stone_id, mem)
            except Exception:
                self.cache.quarantine(stone_id)
                raise

    def compact_expired_full_responses(self, *, now: datetime | None = None) -> int:
        now = now or datetime.now(timezone.utc)
        with self.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE strike_idempotency SET
                      response_compact = NULL,
                      response_sha256 = NULL,
                      is_tombstone = true,
                      tombstoned_at = %s
                    WHERE is_tombstone = false
                      AND full_response_expires_at IS NOT NULL
                      AND full_response_expires_at <= %s
                    """,
                    (now, now),
                )
                n = cur.rowcount
            conn.commit()
        return int(n)

    def _ensure_memory_matches(
        self, conn: psycopg.Connection, stone_id: uuid.UUID, stone: dict[str, Any]
    ) -> StoneState:
        tip_seq = int(stone["seq"])
        with self.cache.transition_lock(stone_id):
            mem = self.cache.get(stone_id)
            if (
                mem is not None
                and mem.state_version == tip_seq
                and not self.cache.is_quarantined(stone_id)
                and mem.life_spent == int(stone["life_spent"])
                and mem.action_count == int(stone["action_count"])
                and mem.mass_dfix == int(stone["mass_dfix"])
                and mem.occupied_count == int(stone["occupied_count"])
                and mem.iso_count == int(stone["iso_count"])
            ):
                return mem
            try:
                t0 = time.perf_counter()
                result = reconstruct_to_seq(
                    conn,
                    stone_id=stone_id,
                    asset=self.asset,
                    target_seq=tip_seq,
                    expected_engine_version=PHYSICS_ENGINE_VERSION,
                    asset_binary_sha256=self.asset_binary_sha256,
                    hardness_sha256=self.hardness_sha256,
                    compute_tip_fingerprint=False,
                )
                if self.latency_probe is not None:
                    self.latency_probe.mark(
                        "reconstruction", time.perf_counter() - t0
                    )
            except ReconstructionError:
                with conn.cursor() as cur:
                    cur.execute(
                        "UPDATE stones SET quarantined = true WHERE stone_id = %s",
                        (stone_id,),
                    )
                self.cache.quarantine(stone_id)
                raise
            state = result.state
            if (
                state.life_spent != int(stone["life_spent"])
                or state.action_count != int(stone["action_count"])
                or state.mass_dfix != int(stone["mass_dfix"])
                or state.completed != bool(stone["completed"])
                or state.occupied_count != int(stone["occupied_count"])
                or state.iso_count != int(stone["iso_count"])
                or result.tip_event_chain_digest != stone["event_chain_digest"]
            ):
                with conn.cursor() as cur:
                    cur.execute(
                        "UPDATE stones SET quarantined = true WHERE stone_id = %s",
                        (stone_id,),
                    )
                self.cache.quarantine(stone_id)
                raise RuntimeError("accounting mismatch during reconstruction")
            self.cache.set(stone_id, state)
            return state

    def _write_accepted_strike(
        self,
        cur,
        principal: AuthenticatedPrincipal,
        request: StrikeRequest,
        req_hash: str,
        stone: dict[str, Any],
        prop,
        *,
        next_seq: int,
        cell_blob: bytes,
        detached_blob: bytes | None,
        new_digest: str,
        mass_after: int,
        next_occ: int,
        next_iso: int,
        completed_at: datetime | None,
    ) -> StrikeServiceResult:
        """Insert the event, tip update, and idempotency row in one statement.

        Same rows, same version fence, same transaction as three separate
        writes. One round trip; the caller still commits explicitly.
        """
        payload = self._proposal_payload(prop, req_hash, next_seq)
        raw, raw_sha = compact_response_dict(payload)
        expires = None
        if prop.next_completed and completed_at is not None:
            expires = completed_at + timedelta(days=FULL_RESPONSE_GRACE_DAYS)
        cur.execute(
            """
            WITH ins AS (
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
              ) VALUES (
                %s,%s,%s,%s,%s,
                %s,%s,
                %s,%s,
                %s,%s,%s,
                %s,%s,%s,
                %s,%s,%s,%s,
                %s,%s,
                %s,%s,%s,
                %s,%s,%s,%s,
                %s,NULL
              )
              RETURNING 1
            ),
            upd AS (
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
                completed_at = %s,
                event_chain_digest = %s,
                engine_version = %s,
                updated_at = now()
              WHERE stone_id = %s AND state_version = %s
              RETURNING 1
            ),
            idemp AS (
              INSERT INTO strike_idempotency (
                stone_id, principal_id, client_strike_uuid, request_hash,
                outcome_kind, http_status, evaluated_at_seq, evaluated_at_version,
                k_req, k_eff, reason, detail, event_seq,
                response_compact, response_sha256, is_tombstone,
                full_response_expires_at
              )
              SELECT
                %s,%s,%s,%s,
                %s,%s,%s,%s,
                %s,%s,%s,%s,%s,
                %s,%s,false,
                %s
              FROM upd
              RETURNING 1
            )
            SELECT
              (SELECT count(*) FROM ins) AS inserted_events,
              (SELECT count(*) FROM upd) AS updated_stones,
              (SELECT count(*) FROM idemp) AS inserted_idem
            """,
            (
                request.stone_id,
                next_seq,
                request.client_strike_uuid,
                principal.principal_id,
                PHYSICS_ENGINE_VERSION,
                self.asset_binary_sha256,
                self.hardness_sha256,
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
                mass_after,
                prop.next_completed,
                prop.reason,
                cell_blob,
                detached_blob,
                new_digest,
                next_seq,
                prop.next_state_version,
                prop.next_life_spent,
                prop.next_action_count,
                prop.removed_dfix,
                prop.ordinary_removed_dfix,
                prop.terminal_disposal_dfix,
                next_occ,
                next_iso,
                prop.next_completed,
                completed_at,
                new_digest,
                PHYSICS_ENGINE_VERSION,
                request.stone_id,
                stone["state_version"],
                request.stone_id,
                principal.principal_id,
                request.client_strike_uuid,
                req_hash,
                "accepted",
                200,
                int(stone["seq"]),
                int(stone["state_version"]),
                prop.k_req,
                prop.k_eff,
                prop.reason,
                prop.detail,
                next_seq,
                raw,
                raw_sha,
                expires,
            ),
        )
        counts = cur.fetchone()
        if (
            counts is None
            or int(counts["inserted_events"]) != 1
            or int(counts["updated_stones"]) != 1
            or int(counts["inserted_idem"]) != 1
        ):
            raise RuntimeError("stones version fence failed")
        return StrikeServiceResult(
            outcome_kind="accepted",
            http_status=200,
            reason=prop.reason,
            detail=prop.detail,
            k_req=prop.k_req,
            k_eff=prop.k_eff,
            event_seq=next_seq,
            request_hash=req_hash,
            idempotent_replay=False,
            payload=payload,
        )

    def _write_idempotency(
        self,
        cur,
        principal: AuthenticatedPrincipal,
        request: StrikeRequest,
        req_hash: str,
        stone: dict[str, Any],
        *,
        outcome_kind: str,
        http_status: int,
        reason: str,
        detail: str,
        k_req: int,
        k_eff: int,
        event_seq: int | None,
        response_payload: dict[str, Any],
        completed_stone: bool = False,
        completed_at: datetime | None = None,
    ) -> StrikeServiceResult:
        raw, raw_sha = compact_response_dict(response_payload)
        expires = None
        if completed_stone and completed_at is not None:
            expires = completed_at + timedelta(days=FULL_RESPONSE_GRACE_DAYS)
        elif stone.get("completed") and stone.get("completed_at") is not None:
            expires = stone["completed_at"] + timedelta(days=FULL_RESPONSE_GRACE_DAYS)

        cur.execute(
            """
            INSERT INTO strike_idempotency (
              stone_id, principal_id, client_strike_uuid, request_hash,
              outcome_kind, http_status, evaluated_at_seq, evaluated_at_version,
              k_req, k_eff, reason, detail, event_seq,
              response_compact, response_sha256, is_tombstone,
              full_response_expires_at
            ) VALUES (
              %s,%s,%s,%s,
              %s,%s,%s,%s,
              %s,%s,%s,%s,%s,
              %s,%s,false,
              %s
            )
            """,
            (
                request.stone_id,
                principal.principal_id,
                request.client_strike_uuid,
                req_hash,
                outcome_kind,
                http_status,
                int(stone["seq"]),
                int(stone["state_version"]),
                k_req,
                k_eff,
                reason,
                detail,
                event_seq,
                raw,
                raw_sha,
                expires,
            ),
        )
        return StrikeServiceResult(
            outcome_kind=outcome_kind,
            http_status=http_status,
            reason=reason,
            detail=detail,
            k_req=k_req,
            k_eff=k_eff,
            event_seq=event_seq,
            request_hash=req_hash,
            idempotent_replay=False,
            payload=response_payload,
        )

    def _persist_rejection(
        self,
        principal: AuthenticatedPrincipal,
        request: StrikeRequest,
        *,
        k_req: int,
        outcome_kind: str,
        http_status: int,
        reason: str,
        detail: str,
    ) -> StrikeServiceResult:
        req_hash = canonical_request_hash(principal, request, k_req=k_req)
        with self.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT * FROM stones WHERE stone_id = %s FOR UPDATE",
                    (request.stone_id,),
                )
                stone = cur.fetchone()
                if stone is None:
                    raise RuntimeError("unknown stone")
                cur.execute(
                    """
                    SELECT * FROM strike_idempotency
                    WHERE stone_id = %s AND principal_id = %s AND client_strike_uuid = %s
                    """,
                    (
                        request.stone_id,
                        principal.principal_id,
                        request.client_strike_uuid,
                    ),
                )
                existing = cur.fetchone()
                if existing is not None:
                    conn.commit()
                    return self._result_from_idempotency_row(existing, req_hash)
                result = self._write_idempotency(
                    cur,
                    principal,
                    request,
                    req_hash,
                    stone,
                    outcome_kind=outcome_kind,
                    http_status=http_status,
                    reason=reason,
                    detail=detail,
                    k_req=k_req,
                    k_eff=0,
                    event_seq=None,
                    response_payload={
                        "outcome_kind": outcome_kind,
                        "reason": reason,
                        "detail": detail,
                    },
                )
            conn.commit()
        return result

    def _result_from_idempotency_row(
        self, row: dict[str, Any], req_hash: str
    ) -> StrikeServiceResult:
        if row["request_hash"] != req_hash:
            return StrikeServiceResult(
                outcome_kind="conflict_payload",
                http_status=409,
                reason="conflict_payload",
                detail="same UUID with different request hash",
                k_req=int(row["k_req"]),
                k_eff=int(row["k_eff"]),
                event_seq=row["event_seq"],
                request_hash=req_hash,
                idempotent_replay=True,
                payload={"outcome_kind": "conflict_payload"},
            )
        if row["is_tombstone"]:
            return StrikeServiceResult(
                outcome_kind="idempotency_expired",
                http_status=410,
                reason="idempotency_expired",
                detail="full response expired; tombstone match",
                k_req=int(row["k_req"]),
                k_eff=int(row["k_eff"]),
                event_seq=row["event_seq"],
                request_hash=req_hash,
                idempotent_replay=True,
                payload={
                    "outcome_kind": "idempotency_expired",
                    "original_outcome_kind": row["outcome_kind"],
                    "event_seq": row["event_seq"],
                    "evaluated_at_version": row["evaluated_at_version"],
                },
            )
        payload = parse_compact_response(bytes(row["response_compact"]))
        return StrikeServiceResult(
            outcome_kind=row["outcome_kind"],
            http_status=int(row["http_status"]),
            reason=row["reason"],
            detail=row["detail"],
            k_req=int(row["k_req"]),
            k_eff=int(row["k_eff"]),
            event_seq=row["event_seq"],
            request_hash=req_hash,
            idempotent_replay=True,
            payload=payload,
        )

    @staticmethod
    def _proposal_payload(prop, req_hash: str, event_seq: int | None) -> dict[str, Any]:
        return {
            "outcome_kind": "accepted" if prop.ok else prop.reason,
            "ok": prop.ok,
            "reason": prop.reason,
            "detail": prop.detail,
            "k_req": prop.k_req,
            "k_eff": prop.k_eff,
            "removed_dfix": prop.removed_dfix,
            "ordinary_removed_dfix": prop.ordinary_removed_dfix,
            "terminal_disposal_dfix": prop.terminal_disposal_dfix,
            "event_seq": event_seq,
            "request_hash": req_hash,
            "changed_cells": prop.changed_cells,
            # Shared display scars need the same hit every viewer paints.
            "hit_point_fix": list(prop.hit_point_fix)
            if getattr(prop, "hit_point_fix", None) is not None
            else None,
        }
