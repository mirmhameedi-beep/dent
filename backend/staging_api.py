"""Dent staging physics API — in-memory or durable Postgres StrikeService.

Run (from backend/):
  uvicorn staging_api:app --host 127.0.0.1 --port 8090

Env:
  DENT_STAGING_ASSET           optional path to dent_stone_v1.bin
  DENT_STAGING_TOKEN           if set, require header X-Dent-Staging-Token
  DENT_STAGING_DSN             Postgres DSN → durable mode (preferred)
  DENT_STAGE21_DSN             fallback DSN (same Stage 2.1 DB convention)
  DENT_STAGING_STONE_ID        fixed staging stone UUID (durable)
  DENT_STAGING_PRINCIPAL_ID    fixed staging principal UUID (durable)
  DENT_STAGING_ALLOW_RESET=1   allow POST /staging/reset in durable mode
  DENT_STAGING_MARKS_DIR       optional dir for memory-mode mark JSON files
  DENT_REQUIRE_FAST_CORE=1     fail boot if Cython _fast_core is not loaded
                               (CI/container set this; omit locally for pure-Python)

No DSN → in-memory StoneState (process restart restores genesis; marks may
survive via file tip under DENT_STAGING_MARKS_DIR / system temp).
With DSN → StrikeService: idempotent, survives restart. Display marks tip is
kept in staging_display_marks. POST /staging/recover calls recover_stone_state
for one stone.

Wave 7 production cutover: when ``DENT_DEPLOYMENT_MODE=production``, boot
fail-closes on S3 + DSN durability via ``assert_deployment_ready``. A truthy
``DENT_CUTOVER_AUTHORISED`` is accepted only after those contracts pass.
"""
from __future__ import annotations

import hmac
import math
import os
import struct
import threading
import time
import uuid
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Header, HTTPException, Query, Response
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, field_validator

from physics.asset import LoadedStoneAsset, load_stone_binary
from physics.constants import (
    DFIX,
    EXPECTED_FINGERPRINT_HEX,
    FIX,
    GRID_L,
    L0_LIFETIME,
    ORIGIN_FIX,
    PERMITTED_TOOLS,
    SPAN_FIX,
)
from physics.state import StoneState

try:  # numpy is only needed for fast density packing and the strike delta log
    from staging_delta import SAME, DeltaLog
except ImportError:  # pragma: no cover - degrades to full-density downloads
    DeltaLog = None  # type: ignore[assignment,misc]
    SAME = "same"

from staging_mark_store import (
    FileMarkStore,
    MarkStore,
    MarkTip,
    PostgresMarkStore,
    ensure_postgres_schema,
)
from staging_marks import MarkLog
from staging_wall import (
    WALL_DEFAULT_LIMIT,
    MemoryWallStore,
    PostgresWallStore,
    WallStore,
    clamp_wall_limit,
)

_ASSET_DEFAULT = Path(__file__).resolve().parent / "physics" / "assets" / "dent_stone_v1.bin"
_DEFAULT_STONE_ID = uuid.UUID("00000000-0000-4000-8000-000000000001")
_DEFAULT_PRINCIPAL_ID = uuid.UUID("00000000-0000-4000-8000-0000000000a1")
_TOOL_CLASS = {1: "chisel", 100: "hammer", 1000: "drill"}

# Input bounds for untrusted strike vectors (the stone box is ~2 world units wide).
_MAX_WORLD_ABS = 1000.0
_MAX_FIX_ABS = int(_MAX_WORLD_ABS * FIX)


@dataclass
class _Runtime:
    """All mutable process state of the staging API in one place.

    Module-level code only reads and writes `_RT.<field>`; there are no `global` statements.
    `lifespan` fills it at boot, `reset()` replaces the stone, and nothing else is shared.
    """

    lock: threading.RLock = field(default_factory=threading.RLock)  # guards the in-memory stone
    state: StoneState | None = None  # in-memory stone (None in durable mode)
    asset: LoadedStoneAsset | None = None
    asset_fp: str | None = None
    asset_path: Path = _ASSET_DEFAULT
    started_at: float = 0.0
    strike_count: int = 0
    mode: str = "staging_in_memory"
    svc: Any = None  # StrikeService | None; typed Any to keep psycopg optional
    dsn: str = ""
    staging_token: str = ""
    allow_durable_reset: bool = False
    stone_id: uuid.UUID = _DEFAULT_STONE_ID
    principal_id: uuid.UUID = _DEFAULT_PRINCIPAL_ID
    # Density serving: packed-volume cache and the strike delta log (see staging_delta.py).
    density_cache: tuple[tuple[Any, ...], bytes] | None = None
    density_cache_lock: threading.Lock = field(default_factory=threading.Lock)
    density_gen: int = 0  # bumped on reset so a slow in-flight pack cannot alias a new timeline
    delta_log: Any = field(default_factory=lambda: DeltaLog(GRID_L, DFIX) if DeltaLog is not None else None)
    mark_log: MarkLog = field(default_factory=MarkLog)
    mark_store: MarkStore | None = None
    wall_store: WallStore | None = None
    memory_idempotency: dict[uuid.UUID, dict[str, Any]] = field(default_factory=dict)
    connectivity_cache: tuple[tuple[int, int], tuple[int, int]] | None = None


_RT = _Runtime()



def _refresh_env() -> None:
    """Read env at boot (and on reload) so tests can monkeypatch."""
    _RT.asset_path = Path(os.environ.get("DENT_STAGING_ASSET", str(_ASSET_DEFAULT)))
    _RT.staging_token = os.environ.get("DENT_STAGING_TOKEN", "").strip()
    _RT.dsn = (
        os.environ.get("DENT_STAGING_DSN", "").strip()
        or os.environ.get("DENT_STAGE21_DSN", "").strip()
    )
    _RT.allow_durable_reset = os.environ.get("DENT_STAGING_ALLOW_RESET", "").strip() in {
        "1",
        "true",
        "TRUE",
        "yes",
        "YES",
    }
    _RT.stone_id = uuid.UUID(os.environ.get("DENT_STAGING_STONE_ID", str(_DEFAULT_STONE_ID)))
    _RT.principal_id = uuid.UUID(
        os.environ.get("DENT_STAGING_PRINCIPAL_ID", str(_DEFAULT_PRINCIPAL_ID))
    )


def _env_flag(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in {"1", "true", "yes"}


def _enforce_fast_core_requirement() -> None:
    """Fail closed when CI/container expects Cython; local pure-Python stays optional."""
    if not _env_flag("DENT_REQUIRE_FAST_CORE"):
        return
    from physics.carving import HAS_FAST_CORE

    if not HAS_FAST_CORE:
        raise RuntimeError(
            "DENT_REQUIRE_FAST_CORE=1 but Cython _fast_core did not load "
            "(HAS_FAST_CORE is False). Build backend/physics with "
            "`python setup.py build_ext --inplace`, or unset DENT_REQUIRE_FAST_CORE "
            "for a pure-Python local session."
        )


def _require_staging_auth(token: str | None) -> None:
    if not _RT.staging_token:
        return
    if not token or not hmac.compare_digest(
        token.encode("utf-8"), _RT.staging_token.encode("utf-8")
    ):
        raise HTTPException(status_code=401, detail="staging auth required")


def _load_asset() -> LoadedStoneAsset:
    asset = load_stone_binary(_RT.asset_path, verify_connectivity=True)
    if asset.physical_fingerprint != EXPECTED_FINGERPRINT_HEX:
        raise RuntimeError(
            f"staging asset fingerprint {asset.physical_fingerprint} "
            f"!= frozen expected {EXPECTED_FINGERPRINT_HEX}"
        )
    _RT.asset_fp = asset.physical_fingerprint
    return asset


def _load_genesis_memory() -> StoneState:
    assert _RT.asset is not None
    return StoneState.from_asset(_RT.asset, verify_invariants=True)


def _stone_memory() -> StoneState:
    if _RT.state is None:
        raise HTTPException(status_code=503, detail="staging stone not loaded")
    return _RT.state


def _public_state_from_memory(st: StoneState, *, fingerprint: bool = True) -> dict[str, Any]:
    """Public state. The physical fingerprint is a full 72^3 SHA-256 recompute after every
    strike (about 0.7 s in pure Python, three quarters of a strike), so the hot path leaves it
    out (`fingerprint=False`); GET /staging/stone still returns it, cached per version."""
    body = {
        "state_version": st.state_version,
        "life_spent": st.life_spent,
        "life_remaining": st.life_remaining,
        "L0": st.L0,
        "action_count": st.action_count,
        "completed": st.completed,
        "mass_dfix": st.mass_dfix,
        "occupied_count": st.occupied_count,
        "iso_count": st.iso_count,
    }
    if fingerprint:
        body["physical_fingerprint_sha256"] = st.physical_fingerprint()
    return body


def _public_state_from_db_row(row: dict[str, Any]) -> dict[str, Any]:
    life_spent = int(row["life_spent"])
    L0 = int(row["L0"])
    return {
        "state_version": int(row["state_version"]),
        "life_spent": life_spent,
        "life_remaining": L0 - life_spent,
        "L0": L0,
        "action_count": int(row["action_count"]),
        "completed": bool(row["completed"]),
        "mass_dfix": int(row["mass_dfix"]),
        "occupied_count": int(row["occupied_count"]),
        "iso_count": int(row["iso_count"]),
        "seq": int(row["seq"]),
        "physical_fingerprint_sha256": row.get("last_verified_physical_fingerprint"),
    }


def _fetch_durable_stone_row() -> dict[str, Any]:
    if _RT.svc is None:
        raise HTTPException(status_code=503, detail="durable staging not loaded")
    with _RT.svc.connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT * FROM stones WHERE stone_id = %s", (_RT.stone_id,))
            row = cur.fetchone()
    if row is None:
        raise HTTPException(status_code=503, detail="staging stone row missing")
    return dict(row)


def _hydrate_cache_to_tip() -> None:
    """After bootstrap (ON CONFLICT DO NOTHING), sync process cache to durable tip."""
    from persistence.reconstruction import reconstruct_to_seq

    assert _RT.svc is not None and _RT.asset is not None
    with _RT.svc.connection() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT seq FROM stones WHERE stone_id = %s", (_RT.stone_id,))
            row = cur.fetchone()
        if row is None:
            return
        seq = int(row["seq"])
        recon = reconstruct_to_seq(
            conn,
            stone_id=_RT.stone_id,
            asset=_RT.asset,
            target_seq=seq,
            asset_binary_sha256=_RT.svc.asset_binary_sha256,
            hardness_sha256=_RT.svc.hardness_sha256,
        )
        _RT.svc.cache.set(_RT.stone_id, recon.state)


def _persist_marks() -> None:
    """Flush the current MarkLog tip to the configured store (best-effort)."""
    store = _RT.mark_store
    if store is None:
        return
    tip = MarkTip(
        marks=_RT.mark_log.export_records(),
        state_version=int(_RT.mark_log.snapshot()["version"] or 0),
    )
    store.save(_RT.stone_id, tip)


def _clear_persisted_marks() -> None:
    store = _RT.mark_store
    if store is None:
        return
    store.clear(_RT.stone_id)


def _hydrate_marks() -> None:
    """Reload shared scars into MarkLog under the current process epoch."""
    store = _RT.mark_store
    if store is None:
        _RT.mark_log.reset(_epoch(_RT.density_gen))
        return
    tip = store.load(_RT.stone_id)
    if tip is None or not tip.marks:
        _RT.mark_log.reset(_epoch(_RT.density_gen))
        return
    _RT.mark_log.load(
        tip.marks,
        epoch=_epoch(_RT.density_gen),
        version=tip.state_version,
    )


def _deployment_flags() -> tuple[bool, bool]:
    """Return ``(production_mode, cutover_authorised)`` from env (fail-closed)."""
    try:
        from persistence.production_env import (
            assert_cutover_authorisation,
            resolve_deployment_mode,
        )
    except ImportError:
        return False, False
    mode = resolve_deployment_mode(os.environ)
    production = mode == "production"
    cutover = assert_cutover_authorisation(os.environ, deployment_mode=mode)
    return production, cutover


def _enforce_production_contracts() -> None:
    """Fail closed when production mode is set (Wave 7 cutover path)."""
    try:
        from persistence.production_env import (
            ProductionEnvError,
            assert_deployment_ready,
            resolve_deployment_mode,
        )
        from persistence.object_storage_config import ObjectStorageConfigError
    except ImportError as exc:
        raise RuntimeError(
            "production deployment requires persistence deps "
            "(pip install -r persistence/requirements.txt)"
        ) from exc
    if resolve_deployment_mode(os.environ) != "production":
        return
    try:
        assert_deployment_ready(os.environ, dsn=_RT.dsn or None)
    except (ProductionEnvError, ObjectStorageConfigError, RuntimeError):
        raise


def _boot_durable(asset: LoadedStoneAsset) -> None:
    try:
        import psycopg
        from persistence.migrate import apply_migrations
        from persistence.stone_service import StoneCache, StrikeService
    except ImportError as exc:
        raise RuntimeError(
            "durable staging requires persistence deps "
            "(pip install -r persistence/requirements.txt)"
        ) from exc

    _enforce_production_contracts()

    with psycopg.connect(_RT.dsn) as conn:
        apply_migrations(conn, dsn=_RT.dsn)
        ensure_postgres_schema(conn)

    _RT.svc = StrikeService(_RT.dsn, asset, _RT.asset_path, cache=StoneCache())
    _RT.mark_store = PostgresMarkStore(_RT.svc.connection)
    _RT.wall_store = PostgresWallStore(_RT.svc.connection)
    _RT.svc.bootstrap_stone(_RT.stone_id)
    _hydrate_cache_to_tip()
    _hydrate_marks()
    production, _cutover = _deployment_flags()
    _RT.mode = "production_postgres" if production else "staging_postgres"


def _boot_memory() -> None:
    _RT.svc = None
    _RT.mode = "staging_in_memory"
    _RT.state = _load_genesis_memory()
    _RT.mark_store = FileMarkStore()
    _RT.wall_store = MemoryWallStore()
    _RT.memory_idempotency = {}
    _hydrate_marks()


def _delete_durable_stone() -> None:
    """Remove staging stone row + dependents (child tables first)."""
    assert _RT.svc is not None
    tables = (
        "wall_strike_contributors",
        "wall_contributors",
        "staging_display_marks",
        "snapshot_jobs",
        "stone_snapshots",
        "strike_idempotency",
        "strike_events",
        "stones",
    )
    with _RT.svc.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT c.relname
                FROM pg_class c
                JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = 'public'
                  AND c.relkind IN ('r', 'p')
                  AND c.relname = ANY(%s)
                """,
                (list(tables),),
            )
            existing = {row["relname"] for row in cur.fetchall()}
            for table in tables:
                if table in existing:
                    cur.execute(
                        f"DELETE FROM {table} WHERE stone_id = %s",  # noqa: S608
                        (_RT.stone_id,),
                    )
        conn.commit()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    with _RT.lock:
        _refresh_env()
        _enforce_fast_core_requirement()
        _RT.asset = _load_asset()
        _RT.started_at = time.time()
        _RT.strike_count = 0
        if _RT.dsn:
            _boot_durable(_RT.asset)
            _RT.state = None
        else:
            # Production must never silently fall back to in-memory.
            try:
                from persistence.production_env import resolve_deployment_mode

                if resolve_deployment_mode(os.environ) == "production":
                    raise RuntimeError(
                        "DENT_DEPLOYMENT_MODE=production requires "
                        "DENT_STAGING_DSN or DENT_STAGE21_DSN"
                    )
            except ImportError:
                pass
            _boot_memory()
    yield
    if _RT.svc is not None:
        try:
            from persistence.db import close_all_pools

            close_all_pools()
        except Exception:
            pass


app = FastAPI(
    title="Dent Staging Physics API",
    version="staging-0.2",
    lifespan=lifespan,
    docs_url="/staging/docs",
    redoc_url=None,
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://127.0.0.1:8080",
        "http://localhost:8080",
        "http://127.0.0.1:8090",
        "http://localhost:8090",
    ],
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["*"],
)


@app.exception_handler(RequestValidationError)
async def _safe_validation_error(_request: Any, exc: RequestValidationError) -> JSONResponse:
    """422 without echoing `input`.

    The default handler serialises the offending input back to the client; a body
    containing NaN/Infinity then fails JSON encoding and surfaces as a 500.
    """
    errors = [
        {"loc": list(e.get("loc", ())), "msg": str(e.get("msg", "invalid")), "type": e.get("type")}
        for e in exc.errors()
    ]
    return JSONResponse(status_code=422, content={"detail": errors})


class StrikeIn(BaseModel):
    client_strike_uuid: str | None = Field(
        default=None,
        description="Required for durable idempotency; optional tracing in memory mode",
    )
    contributor_id: uuid.UUID = Field(
        description="Required Wall contributor UUID. Missing or invalid => 422.",
    )
    origin_fix: tuple[int, int, int]
    dir_fix: tuple[int, int, int]
    tool_k: int = Field(description="Permitted tools: 1, 100, or 1000")

    @field_validator("origin_fix", "dir_fix")
    @classmethod
    def _bounded_fix(cls, v: tuple[int, int, int]) -> tuple[int, int, int]:
        if any(abs(c) > _MAX_FIX_ABS for c in v):
            raise ValueError("fixed-point vector out of range")
        return v


class AimNormIn(BaseModel):
    """Convenience: aim from outside toward a normalized point in the stone AABB.

    u,v,w in [0,1] map across the Stage 1 world box (origin + span).
    """

    u: float = Field(ge=0.0, le=1.0)
    v: float = Field(ge=0.0, le=1.0)
    w: float = Field(ge=0.0, le=1.0)
    tool_k: int = 1
    client_strike_uuid: str | None = None
    contributor_id: uuid.UUID = Field(
        description="Required Wall contributor UUID. Missing or invalid => 422.",
    )
    origin_world: tuple[float, float, float] | None = Field(
        default=None,
        description="Optional camera/world origin so a viewer click can strike the visible face",
    )
    dir_world: tuple[float, float, float] | None = Field(
        default=None,
        description="Optional world-space ray direction paired with origin_world",
    )

    @field_validator("origin_world", "dir_world")
    @classmethod
    def _finite_bounded_world(
        cls, v: tuple[float, float, float] | None
    ) -> tuple[float, float, float] | None:
        # NaN/inf would otherwise crash int(round(...)) downstream (HTTP 500).
        if v is not None and any(not math.isfinite(c) or abs(c) > _MAX_WORLD_ABS for c in v):
            raise ValueError("world vector must be finite and within range")
        return v


class RecoverIn(BaseModel):
    """One-stone recover on staging. Does not authorise production cutover."""

    stone_id: str | None = Field(
        default=None,
        description="Stone UUID. Defaults to the configured staging stone.",
    )


def _parse_recover_stone_id(raw: str | None) -> uuid.UUID:
    if raw is None or not str(raw).strip():
        return _RT.stone_id
    try:
        return uuid.UUID(str(raw).strip())
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="stone_id is not a UUID") from exc


def _recovery_http_body(result: Any) -> dict[str, Any]:
    """Public contract: stone_id plus the outcome fields recovery already returns."""
    source = None if result.recovery_source is None else result.recovery_source.value
    production, cutover_authorised = _deployment_flags()
    return {
        "ok": bool(result.success),
        "production": production,
        "cutover_authorised": cutover_authorised,
        "cache_scope": "staging-process",
        "stone_id": str(result.stone_id),
        "outcome": result.outcome.value,
        "success": bool(result.success),
        "original_tip_seq": result.original_tip_seq,
        "original_tip_state_version": result.original_tip_state_version,
        "recovered_seq": result.recovered_seq,
        "recovered_state_version": result.recovered_state_version,
        "recovery_source": source,
        "snapshot_seq": result.snapshot_seq,
        "snapshot_id": None if result.snapshot_id is None else str(result.snapshot_id),
        "snapshot_object_key": result.snapshot_object_key,
        "events_replayed": result.events_replayed,
        "life_spent": result.life_spent,
        "life_remaining": result.life_remaining,
        "consumed_ordinary": result.consumed_ordinary,
        "terminal_disposal": result.terminal_disposal,
        "mass_dfix": result.mass_dfix,
        "occupied_count": result.occupied_count,
        "iso_count": result.iso_count,
        "completed": result.completed,
        "physical_fingerprint": result.physical_fingerprint,
        "event_chain_digest": result.event_chain_digest,
        "fallback_required": result.fallback_required,
        "watermark_advanced": result.watermark_advanced,
        "cache_installed": result.cache_installed,
        "detail": result.detail,
        "attempts": [
            {
                "seq": attempt.seq,
                "snapshot_id": None if attempt.snapshot_id is None else str(attempt.snapshot_id),
                "object_key": attempt.object_key,
                "permanent_failure": attempt.permanent_failure,
                "outcome": attempt.outcome.value,
                "detail": attempt.detail,
            }
            for attempt in result.attempts
        ],
    }


def _world_from_uvw(u: float, v: float, w: float) -> tuple[int, int, int]:
    return (
        int(ORIGIN_FIX + u * SPAN_FIX),
        int(ORIGIN_FIX + v * SPAN_FIX),
        int(ORIGIN_FIX + w * SPAN_FIX),
    )


def _world_vec_to_fix(vec: tuple[float, float, float]) -> tuple[int, int, int]:
    return (int(round(vec[0] * FIX)), int(round(vec[1] * FIX)), int(round(vec[2] * FIX)))


def _dir_world_to_fix(vec: tuple[float, float, float]) -> tuple[int, int, int]:
    dx, dy, dz = _world_vec_to_fix(vec)
    if dx == 0 and dy == 0 and dz == 0:
        # Preserve a tiny non-zero aim if the float direction rounded away.
        sx = 1 if vec[0] >= 0 else -1
        sy = 1 if vec[1] >= 0 else -1
        sz = 1 if vec[2] >= 0 else -1
        mag = abs(vec[0]) + abs(vec[1]) + abs(vec[2])
        if mag <= 0:
            return (0, FIX, 0)
        if abs(vec[0]) >= abs(vec[1]) and abs(vec[0]) >= abs(vec[2]):
            return (sx * FIX, 0, 0)
        if abs(vec[1]) >= abs(vec[2]):
            return (0, sy * FIX, 0)
        return (0, 0, sz * FIX)
    return (dx, dy, dz)


def _density_state() -> StoneState:
    if _RT.svc is not None:
        st = _RT.svc.cache.get(_RT.stone_id)
        if st is None:
            with _RT.lock:
                _hydrate_cache_to_tip()
                st = _RT.svc.cache.get(_RT.stone_id)
        if st is None:
            raise HTTPException(status_code=503, detail="durable staging density unavailable")
        return st
    with _RT.lock:
        return _stone_memory()


_BOOT_ID = uuid.uuid4().hex[:8]  # a restart is a new timeline for delta clients





def _connectivity_cached(st: StoneState) -> tuple[int, int]:
    """Exact component counts, recomputed only when the state changed.

    A full flood fill is about 1 s in pure Python and this is called under `_RT.lock`, so an
    uncached public route could keep strikes waiting. Callers hold `_RT.lock` (memory mode).
    """
    key = (_RT.density_gen, st.state_version)
    hit = _RT.connectivity_cache
    if hit is not None and hit[0] == key:
        return hit[1]
    counts = st.connectivity_counts()
    _RT.connectivity_cache = (key, counts)
    return counts


def _epoch(gen: int) -> str:
    """Identifies one continuous timeline (process boot + reset generation). Lower-case hex."""
    return f"{_BOOT_ID}{gen:x}"


def _snapshot_density(st: StoneState) -> tuple[bytes, int, int]:
    """(raw density bytes, state_version, reset generation) taken together.

    A 1.5 MB memcpy, so a concurrent strike cannot tear the volume mid-conversion. In durable mode
    the version is read *before* the copy: the data can only be newer than its label, never older,
    and delta clients are told about the extra cells again (harmless, values are absolute).
    """
    if _RT.svc is None:
        with _RT.lock:
            return bytes(st.density_view), st.state_version, _RT.density_gen
    gen = _RT.density_gen
    version = st.state_version
    return bytes(st.density_view), version, gen


def _life_remaining(st: StoneState) -> int:
    """Current life for display headers (durable: the stone row is the source of truth)."""
    if _RT.svc is not None:
        row = _fetch_durable_stone_row()
        return int(row["L0"]) - int(row["life_spent"])
    with _RT.lock:
        return int(st.life_remaining)


def _density_f32_cached(st: StoneState) -> tuple[bytes, int, str]:
    """Packed density for the current tip, cached per state_version; also the delta baseline.

    Returns (payload, state_version, epoch). Repeated GETs at the same version cost nothing.
    """
    if _RT.svc is None:
        with _RT.lock:
            key: tuple[Any, ...] = ("mem", _RT.density_gen, st.state_version)
            hit = _RT.density_cache
            if hit is not None and hit[0] == key:
                return hit[1], st.state_version, _epoch(_RT.density_gen)
    else:
        key = ("dur", _RT.density_gen, str(_RT.stone_id), st.state_version)
        hit = _RT.density_cache
        if hit is not None and hit[0] == key:
            return hit[1], st.state_version, _epoch(_RT.density_gen)
    snap, version, gen = _snapshot_density(st)
    key = (key[0], gen, version) if key[0] == "mem" else (key[0], gen, str(_RT.stone_id), version)
    payload = _pack_density_f32(memoryview(snap).cast("I"))
    with _RT.density_cache_lock:
        _RT.density_cache = (key, payload)
    if _RT.delta_log is not None:
        _RT.delta_log.publish(snap, version, _epoch(gen))
    return payload, version, _epoch(gen)


def _pack_density_f32(dens: Any) -> bytes:
    """Little-endian float32 (dfix/DFIX), Three.js i-fastest layout. numpy fast path."""
    L = GRID_L
    try:
        import numpy as np
    except ImportError:
        return _pack_density_f32_py(dens)
    a = np.frombuffer(dens, dtype=np.uint32).reshape(L, L, L)  # [i, j, k]
    out = (a.astype(np.float64) * (1.0 / float(DFIX))).astype("<f4")
    return np.ascontiguousarray(out.transpose(2, 1, 0)).tobytes()  # [k, j, i]


def _density_f32_bytes(st: StoneState) -> bytes:
    """Pack current density (reference implementation, pure Python)."""
    return _pack_density_f32_py(st.density_view)


def _pack_density_f32_py(dens: Any) -> bytes:
    L = GRID_L
    buf = bytearray(L * L * L * 4)
    pack = struct.Struct("<f").pack_into
    inv = 1.0 / float(DFIX)
    for k in range(L):
        for j in range(L):
            for i in range(L):
                p_lex = (i * L + j) * L + k
                p_tex = i + j * L + k * L * L
                pack(buf, p_tex * 4, float(int(dens[p_lex])) * inv)
    return bytes(buf)


def _parse_client_uuid(raw: str | None, *, required: bool) -> uuid.UUID:
    if raw is None or not str(raw).strip():
        if required:
            raise HTTPException(
                status_code=422,
                detail="client_strike_uuid is required in durable staging",
            )
        return uuid.uuid4()
    try:
        return uuid.UUID(str(raw))
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="invalid client_strike_uuid") from exc


@app.get("/staging/health")
def health() -> dict[str, Any]:
    production, cutover_authorised = _deployment_flags()
    body: dict[str, Any] = {
        "ok": True,
        "mode": _RT.mode,
        "production": production,
        "cutover_authorised": cutover_authorised,
        "postgres": _RT.svc is not None,
        "asset_path": str(_RT.asset_path),
        "asset_fingerprint": _RT.asset_fp,
        "expected_fingerprint": EXPECTED_FINGERPRINT_HEX,
        "started_at": _RT.started_at,
        "process_strikes": _RT.strike_count,
        "L0": L0_LIFETIME,
        "tools": list(PERMITTED_TOOLS),
        "auth_required": bool(_RT.staging_token),
        "durable_reset_allowed": _RT.allow_durable_reset if _RT.svc is not None else True,
    }
    if _RT.svc is not None:
        row = _fetch_durable_stone_row()
        body["stone_id"] = str(_RT.stone_id)
        body["principal_id"] = str(_RT.principal_id)
        body["state_version"] = int(row["state_version"])
        body["life_remaining"] = int(row["L0"]) - int(row["life_spent"])
        body["seq"] = int(row["seq"])
    else:
        st = _stone_memory()
        with _RT.lock:
            body["state_version"] = st.state_version
            body["life_remaining"] = st.life_remaining
    return body


@app.get("/staging/stone")
def stone(
    x_dent_staging_token: str | None = Header(default=None, alias="X-Dent-Staging-Token"),
) -> dict[str, Any]:
    _require_staging_auth(x_dent_staging_token)
    if _RT.svc is not None:
        row = _fetch_durable_stone_row()
        body = _public_state_from_db_row(row)
        body["stone_id"] = str(_RT.stone_id)
        body["durable"] = True
        body["read_only_hint"] = False
        return body
    with _RT.lock:
        st = _stone_memory()
        body = _public_state_from_memory(st)
        c_iso, c_nz = _connectivity_cached(st)
        body["connectivity"] = {"c_iso": c_iso, "c_nz": c_nz}
        body["durable"] = False
        body["read_only_hint"] = False
        return body


@app.get("/staging/density")
def density(
    x_dent_staging_token: str | None = Header(default=None, alias="X-Dent-Staging-Token"),
) -> Response:
    """Current tip density as the preview float32 volume (dfix/DFIX)."""
    _require_staging_auth(x_dent_staging_token)
    st = _density_state()
    payload, version, epoch = _density_f32_cached(st)
    return Response(
        content=payload,
        media_type="application/octet-stream",
        headers={
            "X-Dent-Grid-L": str(GRID_L),
            "X-Dent-State-Version": str(version),
            "X-Dent-Epoch": epoch,
            "X-Dent-Life-Remaining": str(_life_remaining(st)),
            "Cache-Control": "no-store",
        },
    )


@app.get("/staging/delta")
def delta(
    since: int = Query(ge=0, le=2**53),
    epoch: str = Query(min_length=1, max_length=32, pattern="^[0-9a-f]+$"),
    x_dent_staging_token: str | None = Header(default=None, alias="X-Dent-Staging-Token"),
) -> Response:
    """Cells that changed after (`since`, `epoch`), as the same float32 values /density serves.

    200: body = count x u32 volume indices, then count x f32 values (little endian).
    204: the caller is already at the tip.  410: cannot answer exactly, fetch /staging/density.
    """
    _require_staging_auth(x_dent_staging_token)
    if _RT.delta_log is None:
        return JSONResponse({"ok": False, "resync": True, "reason": "delta_unavailable"}, 410)
    st = _density_state()
    if st.state_version != _RT.delta_log.version:
        snap, version, gen = _snapshot_density(st)
        _RT.delta_log.publish(snap, version, _epoch(gen))
    result = _RT.delta_log.delta_since(since, epoch)
    headers = {"X-Dent-Epoch": _RT.delta_log.epoch or "", "Cache-Control": "no-store"}
    if result is None:
        return JSONResponse({"ok": False, "resync": True, "reason": "resync"}, 410, headers=headers)
    headers["X-Dent-State-Version"] = str(_RT.delta_log.version)
    if result == SAME:
        return Response(status_code=204, headers=headers)
    headers["X-Dent-Delta-Count"] = str(result.count)
    # So a viewer can update its life counter for strikes made by other people (only on change).
    headers["X-Dent-Life-Remaining"] = str(_life_remaining(st))
    return Response(content=result.encode(), media_type="application/octet-stream", headers=headers)


@app.get("/staging/marks")
def marks(
    x_dent_staging_token: str | None = Header(default=None, alias="X-Dent-Staging-Token"),
) -> dict[str, Any]:
    """Authoritative display scars for the current staging timeline (shared by every viewer)."""
    _require_staging_auth(x_dent_staging_token)
    snap = _RT.mark_log.snapshot(epoch=_epoch(_RT.density_gen))
    snap["mark_count"] = len(snap["marks"])
    return snap


def _wall_store() -> WallStore:
    if _RT.wall_store is None:
        raise HTTPException(status_code=503, detail="staging wall not loaded")
    return _RT.wall_store


def _record_wall_contribution(
    *,
    contributor_id: uuid.UUID,
    event_seq: int,
    client_strike_uuid: uuid.UUID,
) -> None:
    """Map an accepted applied strike to a contributor. Replay is a no-op insert."""
    _wall_store().record_accepted(
        stone_id=_RT.stone_id,
        contributor_id=contributor_id,
        event_seq=int(event_seq),
        client_strike_uuid=client_strike_uuid,
    )


@app.get("/staging/wall")
def wall(
    limit: int = Query(default=WALL_DEFAULT_LIMIT, ge=1),
    x_dent_staging_token: str | None = Header(default=None, alias="X-Dent-Staging-Token"),
) -> dict[str, Any]:
    """Ranked physical-rock Wall. Public ids only; no raw contributor UUID."""
    _require_staging_auth(x_dent_staging_token)
    return _wall_store().snapshot(_RT.stone_id, limit=clamp_wall_limit(limit))


def _record_display_mark(
    *,
    hit_point_fix: Any,
    k_eff: Any,
    state_version: int,
) -> list[dict[str, float]]:
    """Stamp a shared scar for an accepted (non-replay) strike."""
    if hit_point_fix is None:
        return _RT.mark_log.snapshot(epoch=_epoch(_RT.density_gen))["marks"]
    try:
        hit = (int(hit_point_fix[0]), int(hit_point_fix[1]), int(hit_point_fix[2]))
        k = int(k_eff)
    except (TypeError, ValueError, IndexError):
        return _RT.mark_log.snapshot(epoch=_epoch(_RT.density_gen))["marks"]
    tip = _RT.mark_log.record_hit(
        hit_point_fix=hit,
        k_eff=k,
        state_version=int(state_version),
        epoch=_epoch(_RT.density_gen),
    )
    _persist_marks()
    return tip


@app.post("/staging/reset")
def reset(
    x_dent_staging_token: str | None = Header(default=None, alias="X-Dent-Staging-Token"),
) -> dict[str, Any]:
    """Reload genesis. Durable mode requires DENT_STAGING_ALLOW_RESET=1."""
    _require_staging_auth(x_dent_staging_token)
    with _RT.lock:
        if _RT.svc is not None and not _RT.allow_durable_reset:
            raise HTTPException(
                status_code=403,
                detail="durable reset disabled; set DENT_STAGING_ALLOW_RESET=1",
            )
        with _RT.density_cache_lock:
            # State versions restart at 0 after a reset; a stale entry could alias.
            _RT.density_gen += 1
            _RT.density_cache = None
        if _RT.delta_log is not None:
            # New timeline: delta clients resync with one full download.
            _RT.delta_log.reset(_epoch(_RT.density_gen))
        _RT.mark_log.reset(_epoch(_RT.density_gen))
        _clear_persisted_marks()
        if _RT.wall_store is not None:
            _RT.wall_store.clear(_RT.stone_id)
        _RT.memory_idempotency.clear()
        if _RT.svc is not None:
            _delete_durable_stone()
            _RT.svc.bootstrap_stone(_RT.stone_id)
            _hydrate_cache_to_tip()
            _RT.strike_count = 0
            _RT.started_at = time.time()
            row = _fetch_durable_stone_row()
            return {
                "ok": True,
                "durable": True,
                "state": _public_state_from_db_row(row),
            }
        _RT.state = _load_genesis_memory()
        _RT.strike_count = 0
        _RT.started_at = time.time()
        return {"ok": True, "durable": False, "state": _public_state_from_memory(_RT.state)}


@app.post("/staging/recover")
def recover(
    payload: RecoverIn | None = None,
    x_dent_staging_token: str | None = Header(default=None, alias="X-Dent-Staging-Token"),
) -> JSONResponse:
    """Recover one stone into the staging process cache.

    Uses the canonical asset already loaded for other staging paths and
    ``build_object_storage`` (unset ``DENT_OBJECT_STORAGE`` stays in-memory).
    Not on the public preview proxy. Not a Railway worker. Not a cutover.
    """
    _require_staging_auth(x_dent_staging_token)
    if _RT.svc is None or not _RT.dsn:
        raise HTTPException(
            status_code=503,
            detail="recover requires durable staging (DENT_STAGING_DSN or DENT_STAGE21_DSN)",
        )
    if _RT.asset is None:
        raise HTTPException(status_code=503, detail="staging asset not loaded")

    stone_id = _parse_recover_stone_id(None if payload is None else payload.stone_id)
    from physics.carving import HAS_FAST_CORE
    from persistence.object_storage_config import (
        ObjectStorageConfigError,
        build_object_storage,
    )
    from persistence.snapshot_recovery import recover_stone_state

    try:
        storage = build_object_storage()
    except ObjectStorageConfigError as exc:
        raise HTTPException(
            status_code=503,
            detail="staging recover object storage is not configured",
        ) from exc

    result = recover_stone_state(
        dsn=_RT.dsn,
        storage=storage,
        asset=_RT.asset,
        stone_id=stone_id,
        cache=_RT.svc.cache,
        use_fast_core=HAS_FAST_CORE,
    )
    body = _recovery_http_body(result)
    return JSONResponse(status_code=200 if result.success else 409, content=body)


def _apply_strike_memory(
    origin_fix: tuple[int, int, int],
    dir_fix: tuple[int, int, int],
    tool_k: int,
    client_strike_uuid: str | None,
    contributor_id: uuid.UUID,
) -> dict[str, Any]:
    if tool_k not in PERMITTED_TOOLS:
        raise HTTPException(status_code=422, detail=f"tool_k must be one of {PERMITTED_TOOLS}")

    cuid = _parse_client_uuid(client_strike_uuid, required=False)
    with _RT.lock:
        prior = _RT.memory_idempotency.get(cuid)
        if prior is not None:
            replay = dict(prior)
            replay["applied"] = False
            replay["idempotent_replay"] = True
            return replay
        st = _stone_memory()
        version_before = st.state_version
        prop = st.evaluate_strike(origin_fix, dir_fix, tool_k)
        applied = False
        display_marks: list[dict[str, float]] = _RT.mark_log.snapshot(
            epoch=_epoch(_RT.density_gen)
        )["marks"]
        if prop.ok:
            st.apply_proposal(prop)
            applied = True
            _RT.strike_count += 1
            display_marks = _record_display_mark(
                hit_point_fix=prop.hit_point_fix,
                k_eff=prop.k_eff,
                state_version=st.state_version,
            )
            _record_wall_contribution(
                contributor_id=contributor_id,
                event_seq=st.state_version,
                client_strike_uuid=cuid,
            )

        # The changed cells are not echoed here: viewers fetch them from GET /staging/delta.
        body = {
            "ok": prop.ok,
            "applied": applied,
            "reason": prop.reason,
            "detail": prop.detail,
            "client_strike_uuid": str(cuid),
            "k_req": prop.k_req,
            "k_eff": prop.k_eff,
            "allowance_dfix": prop.allowance_dfix,
            "removed_dfix": prop.removed_dfix,
            "hit_point_fix": prop.hit_point_fix,
            "hit_node_cell": prop.hit_node_cell,
            "normal_fix": prop.normal_fix,
            "base_state_version": prop.base_state_version,
            "next_state_version": prop.next_state_version if prop.ok else version_before,
            "cell_delta_count": len(prop.cell_deltas),
            "after": _public_state_from_memory(st, fingerprint=False),
            "durable": False,
            "idempotent_replay": False,
            "display_marks": display_marks,
        }
        _RT.memory_idempotency[cuid] = dict(body)
        return body


def _apply_strike_durable(
    origin_fix: tuple[int, int, int],
    dir_fix: tuple[int, int, int],
    tool_k: int,
    client_strike_uuid: str | None,
    contributor_id: uuid.UUID,
) -> Response:
    from persistence.contracts import AuthenticatedPrincipal, StrikeRequest

    if tool_k not in PERMITTED_TOOLS:
        raise HTTPException(status_code=422, detail=f"tool_k must be one of {PERMITTED_TOOLS}")
    if _RT.svc is None:
        raise HTTPException(status_code=503, detail="durable staging not loaded")

    cuid = _parse_client_uuid(client_strike_uuid, required=True)
    principal = AuthenticatedPrincipal(principal_id=_RT.principal_id)
    req = StrikeRequest(
        stone_id=_RT.stone_id,
        client_strike_uuid=cuid,
        origin_fix=origin_fix,
        dir_fix=dir_fix,
        tool_class=_TOOL_CLASS[tool_k],
    )
    result = _RT.svc.process_strike(principal, req)
    applied = result.outcome_kind == "accepted" and not result.idempotent_replay
    if applied:
        _RT.strike_count += 1

    after = _public_state_from_db_row(_fetch_durable_stone_row())
    display_marks = _RT.mark_log.snapshot(epoch=_epoch(_RT.density_gen))["marks"]
    if applied:
        hit = result.payload.get("hit_point_fix")
        display_marks = _record_display_mark(
            hit_point_fix=hit,
            k_eff=result.k_eff,
            state_version=int(after.get("state_version") or 0),
        )
    # Record contributor only on newly applied accepted strikes.
    # Replay must not double-count, and must not backfill identity onto
    # pre-contributor events that used only the shared staging principal.
    if applied and result.event_seq is not None:
        _record_wall_contribution(
            contributor_id=contributor_id,
            event_seq=int(result.event_seq),
            client_strike_uuid=cuid,
        )
    body: dict[str, Any] = {
        "ok": bool(result.payload.get("ok", result.outcome_kind == "accepted")),
        "applied": applied,
        "outcome_kind": result.outcome_kind,
        "reason": result.reason,
        "detail": result.detail,
        "client_strike_uuid": str(cuid),
        "stone_id": str(_RT.stone_id),
        "k_req": result.k_req,
        "k_eff": result.k_eff,
        "event_seq": result.event_seq,
        "request_hash": result.request_hash,
        "idempotent_replay": result.idempotent_replay,
        "removed_dfix": result.payload.get("removed_dfix"),
        "changed_cells": result.payload.get("changed_cells"),
        "hit_point_fix": result.payload.get("hit_point_fix"),
        "after": after,
        "durable": True,
        "payload": result.payload,
        "display_marks": display_marks,
    }
    return JSONResponse(status_code=result.http_status, content=body)


def _apply_strike(
    origin_fix: tuple[int, int, int],
    dir_fix: tuple[int, int, int],
    tool_k: int,
    client_strike_uuid: str | None,
    contributor_id: uuid.UUID,
) -> Any:
    if _RT.svc is not None:
        return _apply_strike_durable(
            origin_fix, dir_fix, tool_k, client_strike_uuid, contributor_id
        )
    return _apply_strike_memory(
        origin_fix, dir_fix, tool_k, client_strike_uuid, contributor_id
    )


@app.post("/staging/strike")
def strike(
    payload: StrikeIn,
    x_dent_staging_token: str | None = Header(default=None, alias="X-Dent-Staging-Token"),
) -> Any:
    _require_staging_auth(x_dent_staging_token)
    return _apply_strike(
        payload.origin_fix,
        payload.dir_fix,
        payload.tool_k,
        payload.client_strike_uuid,
        payload.contributor_id,
    )


@app.post("/staging/strike_aim")
def strike_aim(
    payload: AimNormIn,
    x_dent_staging_token: str | None = Header(default=None, alias="X-Dent-Staging-Token"),
) -> Any:
    """Aim helper: ray from outside the box toward uvw target (staging convenience).

    If origin_world + dir_world are supplied (preview click), use that camera ray
    so the strike approaches the visible face. Otherwise keep the +Y approach.
    """
    _require_staging_auth(x_dent_staging_token)
    if (payload.origin_world is None) != (payload.dir_world is None):
        raise HTTPException(
            status_code=422,
            detail="origin_world and dir_world must be provided together",
        )
    if payload.origin_world is not None and payload.dir_world is not None:
        origin = _world_vec_to_fix(payload.origin_world)
        direction = _dir_world_to_fix(payload.dir_world)
        return _apply_strike(
            origin, direction, payload.tool_k, payload.client_strike_uuid, payload.contributor_id
        )
    target = _world_from_uvw(payload.u, payload.v, payload.w)
    # Approach from +Y outside the volume.
    origin = (target[0], int(ORIGIN_FIX - SPAN_FIX // 2), target[2])
    direction = (target[0] - origin[0], target[1] - origin[1], target[2] - origin[2])
    if direction == (0, 0, 0):
        direction = (0, FIX, 0)
    return _apply_strike(
        origin, direction, payload.tool_k, payload.client_strike_uuid, payload.contributor_id
    )


@app.get("/")
def root() -> dict[str, Any]:
    return {
        "service": "dent-staging-physics",
        "mode": _RT.mode,
        "docs": "/staging/docs",
        "health": "/staging/health",
        "stone": "/staging/stone",
        "strike": "POST /staging/strike",
        "strike_aim": "POST /staging/strike_aim",
        "density": "GET /staging/density",
        "marks": "GET /staging/marks",
        "wall": "GET /staging/wall",
        "reset": "POST /staging/reset",
    }
