"""Dent staging physics API — in-memory StoneState, separate from production SQLite.

Run (from backend/):
  uvicorn staging_api:app --host 127.0.0.1 --port 8090

Env:
  DENT_STAGING_ASSET  optional path to dent_stone_v1.bin
  DENT_STAGING_TOKEN  if set, require header X-Dent-Staging-Token

This is NOT production. No Postgres. Process restart resets the stone to genesis.
"""
from __future__ import annotations

import os
import threading
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Header, HTTPException, Request
from pydantic import BaseModel, Field

from physics.asset import load_stone_binary
from physics.constants import (
    EXPECTED_FINGERPRINT_HEX,
    FIX,
    L0_LIFETIME,
    ORIGIN_FIX,
    PERMITTED_TOOLS,
    SPAN_FIX,
)
from physics.state import StoneState

_ASSET_DEFAULT = Path(__file__).resolve().parent / "physics" / "assets" / "dent_stone_v1.bin"
_ASSET_PATH = Path(os.environ.get("DENT_STAGING_ASSET", str(_ASSET_DEFAULT)))
_STAGING_TOKEN = os.environ.get("DENT_STAGING_TOKEN", "").strip()

_lock = threading.RLock()
_state: StoneState | None = None
_asset_fp: str | None = None
_started_at: float = 0.0
_strike_count_process: int = 0


def _require_staging_auth(token: str | None) -> None:
    if not _STAGING_TOKEN:
        return
    if not token or token != _STAGING_TOKEN:
        raise HTTPException(status_code=401, detail="staging auth required")


def _load_genesis() -> StoneState:
    global _asset_fp
    asset = load_stone_binary(_ASSET_PATH, verify_connectivity=True)
    if asset.physical_fingerprint != EXPECTED_FINGERPRINT_HEX:
        raise RuntimeError(
            f"staging asset fingerprint {asset.physical_fingerprint} "
            f"!= frozen expected {EXPECTED_FINGERPRINT_HEX}"
        )
    _asset_fp = asset.physical_fingerprint
    return StoneState.from_asset(asset, verify_invariants=True)


def _stone() -> StoneState:
    if _state is None:
        raise HTTPException(status_code=503, detail="staging stone not loaded")
    return _state


def _public_state(st: StoneState) -> dict[str, Any]:
    return {
        "state_version": st.state_version,
        "life_spent": st.life_spent,
        "life_remaining": st.life_remaining,
        "L0": st.L0,
        "action_count": st.action_count,
        "completed": st.completed,
        "mass_dfix": st.mass_dfix,
        "occupied_count": st.occupied_count,
        "iso_count": st.iso_count,
        "physical_fingerprint_sha256": st.physical_fingerprint(),
    }


@asynccontextmanager
async def lifespan(_app: FastAPI):
    global _state, _started_at, _strike_count_process
    with _lock:
        _state = _load_genesis()
        _started_at = time.time()
        _strike_count_process = 0
    yield


app = FastAPI(
    title="Dent Staging Physics API",
    version="staging-0.1",
    lifespan=lifespan,
    docs_url="/staging/docs",
    redoc_url=None,
)


class StrikeIn(BaseModel):
    client_strike_uuid: str | None = Field(
        default=None,
        description="Optional client UUID for tracing (not durable idempotency yet)",
    )
    origin_fix: tuple[int, int, int]
    dir_fix: tuple[int, int, int]
    tool_k: int = Field(description="Permitted tools: 1, 100, or 1000")


class AimNormIn(BaseModel):
    """Convenience: aim from outside toward a normalized point in the stone AABB.

    u,v,w in [0,1] map across the Stage 1 world box (origin + span).
    """

    u: float = Field(ge=0.0, le=1.0)
    v: float = Field(ge=0.0, le=1.0)
    w: float = Field(ge=0.0, le=1.0)
    tool_k: int = 1
    client_strike_uuid: str | None = None


def _world_from_uvw(u: float, v: float, w: float) -> tuple[int, int, int]:
    return (
        int(ORIGIN_FIX + u * SPAN_FIX),
        int(ORIGIN_FIX + v * SPAN_FIX),
        int(ORIGIN_FIX + w * SPAN_FIX),
    )


@app.get("/staging/health")
def health() -> dict[str, Any]:
    st = _stone()
    with _lock:
        return {
            "ok": True,
            "mode": "staging_in_memory",
            "production": False,
            "postgres": False,
            "asset_path": str(_ASSET_PATH),
            "asset_fingerprint": _asset_fp,
            "expected_fingerprint": EXPECTED_FINGERPRINT_HEX,
            "started_at": _started_at,
            "process_strikes": _strike_count_process,
            "L0": L0_LIFETIME,
            "tools": list(PERMITTED_TOOLS),
            "state_version": st.state_version,
            "life_remaining": st.life_remaining,
            "auth_required": bool(_STAGING_TOKEN),
        }


@app.get("/staging/stone")
def stone(
    x_dent_staging_token: str | None = Header(default=None, alias="X-Dent-Staging-Token"),
) -> dict[str, Any]:
    _require_staging_auth(x_dent_staging_token)
    with _lock:
        st = _stone()
        body = _public_state(st)
        c_iso, c_nz = st.connectivity_counts()
        body["connectivity"] = {"c_iso": c_iso, "c_nz": c_nz}
        body["read_only_hint"] = False
        return body


@app.post("/staging/reset")
def reset(
    x_dent_staging_token: str | None = Header(default=None, alias="X-Dent-Staging-Token"),
) -> dict[str, Any]:
    """Reload genesis from frozen asset (staging only)."""
    global _state, _strike_count_process, _started_at
    _require_staging_auth(x_dent_staging_token)
    with _lock:
        _state = _load_genesis()
        _strike_count_process = 0
        _started_at = time.time()
        return {"ok": True, "state": _public_state(_state)}


def _apply_strike(
    origin_fix: tuple[int, int, int],
    dir_fix: tuple[int, int, int],
    tool_k: int,
    client_strike_uuid: str | None,
) -> dict[str, Any]:
    global _strike_count_process
    if tool_k not in PERMITTED_TOOLS:
        raise HTTPException(status_code=422, detail=f"tool_k must be one of {PERMITTED_TOOLS}")

    with _lock:
        st = _stone()
        before = {
            "state_version": st.state_version,
            "life_spent": st.life_spent,
            "life_remaining": st.life_remaining,
            "action_count": st.action_count,
            "completed": st.completed,
        }
        prop = st.evaluate_strike(origin_fix, dir_fix, tool_k)
        applied = False
        if prop.ok:
            st.apply_proposal(prop)
            applied = True
            _strike_count_process += 1

        deltas = [
            {"p": d.p, "old_density": d.old_density, "new_density": d.new_density}
            for d in prop.cell_deltas[:64]
        ]
        return {
            "ok": prop.ok,
            "applied": applied,
            "reason": prop.reason,
            "detail": prop.detail,
            "client_strike_uuid": client_strike_uuid or str(uuid.uuid4()),
            "k_req": prop.k_req,
            "k_eff": prop.k_eff,
            "allowance_dfix": prop.allowance_dfix,
            "removed_dfix": prop.removed_dfix,
            "hit_point_fix": prop.hit_point_fix,
            "hit_node_cell": prop.hit_node_cell,
            "normal_fix": prop.normal_fix,
            "base_state_version": prop.base_state_version,
            "next_state_version": prop.next_state_version if prop.ok else before["state_version"],
            "cell_delta_count": len(prop.cell_deltas),
            "cell_deltas_preview": deltas,
            "before": before,
            "after": _public_state(st),
            "durable": False,
            "note": "In-memory staging only — restart or /staging/reset restores genesis.",
        }


@app.post("/staging/strike")
def strike(
    payload: StrikeIn,
    x_dent_staging_token: str | None = Header(default=None, alias="X-Dent-Staging-Token"),
) -> dict[str, Any]:
    _require_staging_auth(x_dent_staging_token)
    return _apply_strike(
        payload.origin_fix,
        payload.dir_fix,
        payload.tool_k,
        payload.client_strike_uuid,
    )


@app.post("/staging/strike_aim")
def strike_aim(
    payload: AimNormIn,
    x_dent_staging_token: str | None = Header(default=None, alias="X-Dent-Staging-Token"),
) -> dict[str, Any]:
    """Aim helper: ray from outside the box toward uvw target (staging convenience)."""
    _require_staging_auth(x_dent_staging_token)
    target = _world_from_uvw(payload.u, payload.v, payload.w)
    # Approach from +Y outside the volume.
    origin = (target[0], int(ORIGIN_FIX - SPAN_FIX // 2), target[2])
    direction = (target[0] - origin[0], target[1] - origin[1], target[2] - origin[2])
    # Avoid zero direction
    if direction == (0, 0, 0):
        direction = (0, FIX, 0)
    return _apply_strike(origin, direction, payload.tool_k, payload.client_strike_uuid)


@app.get("/")
def root() -> dict[str, Any]:
    return {
        "service": "dent-staging-physics",
        "docs": "/staging/docs",
        "health": "/staging/health",
        "stone": "/staging/stone",
        "strike": "POST /staging/strike",
        "strike_aim": "POST /staging/strike_aim",
        "reset": "POST /staging/reset",
    }
