"""Transactional strike service (Stage 2.1.1) — no HTTP routes.

evaluate → durable persist (incl. occupancy cache) → COMMIT → version-fenced apply.

Same-stone strikes already waiting in this process share one ``SELECT …
FOR UPDATE``, one tip update, and one synchronous commit: N events, N
idempotency rows. ``synchronous_commit`` is never turned off. A version-fence
miss rolls the whole batch back, reconstructs, and retries. Other stones are
not pulled into the batch.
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
from physics.state import StoneState

from .contracts import (
    ASSET_ID,
    FULL_RESPONSE_GRACE_DAYS,
    PERMANENT_UUID_RETENTION,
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
from .durability import configure_durable_connection
from .strike_coalescer import CoalesceOps, StrikeCoalescer, StrikeWork
from .event_chain import genesis_digest_hex
from .partitions import ensure_next_partition
from .reconstruction import (
    ReconstructionError,
    hardness_lut_sha256,
    new_stone_state_from_asset,
    reconstruct_to_seq,
)


class VersionFenceError(RuntimeError):
    """Stones version fence missed. The open transaction must be rolled back."""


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
        self._probe_local = threading.local()
        self.auto_provision_partitions = auto_provision_partitions
        self.evaluate_override = evaluate_override
        self._coalescer = StrikeCoalescer()
        # Test hook: threads wait after enqueue so a batch is deterministic.
        self.gather_barrier: threading.Barrier | None = None
        # Test hook: next N tip updates use an impossible version, then retry.
        self.inject_fence_failures = 0
        self._stats_lock = threading.Lock()
        self._coalesce_batches = 0
        self._coalesce_strikes = 0
        self._coalesce_multi_batches = 0
        self._coalesce_max_batch = 0
        self._coalesce_fence_retries = 0
        self.asset_binary_sha256 = asset.binary_file_sha256
        self.asset_payload_sha256 = asset.payload_sha256
        self.asset_physical_fingerprint = asset.physical_fingerprint
        self.hardness_sha256 = hardness_lut_sha256(asset)

    def bind_thread_probe(self, probe: LatencyProbe | None) -> None:
        """Attach a probe to this thread only.

        Concurrent strikes must not share one LatencyProbe. ``latency_probe``
        remains the fallback for single-threaded callers.
        """
        if probe is None:
            if hasattr(self._probe_local, "probe"):
                del self._probe_local.probe
        else:
            self._probe_local.probe = probe

    def _active_probe(self) -> LatencyProbe | None:
        probe = getattr(self._probe_local, "probe", None)
        if probe is not None:
            return probe
        return self.latency_probe

    def _mark_phase(self, name: str, started: float) -> None:
        probe = self._active_probe()
        if probe is not None:
            probe.mark(name, time.perf_counter() - started)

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
                self._mark_phase("pool_acquire", t0)
                yield conn
        else:
            with psycopg.connect(self.dsn, row_factory=dict_row) as conn:
                # Pooled connections are checked in ``get_pool`` configure;
                # direct sessions must assert the same durability contract.
                configure_durable_connection(conn)
                self._mark_phase("connect_open", t0)
                yield conn

    # Back-compat name used by older tests
    def connect(self) -> psycopg.Connection:
        conn = psycopg.connect(self.dsn, row_factory=dict_row)
        configure_durable_connection(conn)
        return conn

    def lookup_idempotency(
        self,
        *,
        stone_id: uuid.UUID,
        principal_id: uuid.UUID,
        client_strike_uuid: uuid.UUID,
    ) -> dict[str, Any] | None:
        """Read the durable completion/idempotency row for a scoped UUID.

        Used by recovery / uncertain-COMMIT retry (H3) without evaluating
        physics. Returns the raw ``strike_idempotency`` row or ``None``.
        """
        with self.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT * FROM strike_idempotency
                    WHERE stone_id = %s
                      AND principal_id = %s
                      AND client_strike_uuid = %s
                    """,
                    (stone_id, principal_id, client_strike_uuid),
                )
                return cur.fetchone()

    def stone_tip(self, stone_id: uuid.UUID) -> dict[str, Any] | None:
        """Read the durable stone tip (seq, completed, accounting) without locking."""
        with self.connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT * FROM stones WHERE stone_id = %s",
                    (stone_id,),
                )
                return cur.fetchone()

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

        work = StrikeWork(
            principal=principal,
            request=request,
            k_req=k_req,
            req_hash=req_hash,
            probe=self._active_probe(),
        )
        return self._coalescer.submit(
            request.stone_id,
            work,
            self._run_coalesced_batch,
            gather_barrier=self.gather_barrier,
        )

    def _run_coalesced_batch(self, works: list[StrikeWork], ops: CoalesceOps) -> None:
        from .strike_batch import run_coalesced_batch

        run_coalesced_batch(self, works, ops)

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
        """Compact expired full responses to permanent UUID tombstones (D3).

        Never DELETE ``strike_idempotency`` rows: Policy B + D3 require the
        tombstone identity to remain indefinitely so a reused UUID can never
        be treated as a new request.
        """
        if not PERMANENT_UUID_RETENTION:
            raise RuntimeError("D3 product lock violated: permanent UUID retention must be ON")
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
                self._mark_phase("reconstruction", t0)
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
        expected_state_version: int | None = None,
    ) -> StrikeServiceResult:
        """Insert the event, tip update, and idempotency row in one statement.

        Same rows, same version fence, same transaction as three separate
        writes. One round trip; the caller still commits explicitly.
        ``expected_state_version`` overrides only the fence predicate.
        """
        payload = self._proposal_payload(prop, req_hash, next_seq)
        fence_version = (
            int(stone["state_version"])
            if expected_state_version is None
            else int(expected_state_version)
        )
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
                fence_version,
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
            raise VersionFenceError("stones version fence failed")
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
