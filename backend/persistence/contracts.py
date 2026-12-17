"""Shared helpers for Stage 2.1 persistence."""
from __future__ import annotations

import hashlib
import json
import uuid
from dataclasses import asdict, dataclass
from typing import Any, Callable, Protocol


from physics.product_locks import D3_PERMANENT_UUID_RETENTION

from .durability import (
    ALLOWED_WAL_LEVELS,
    REQUIRED_FSYNC,
    REQUIRED_SYNCHRONOUS_COMMIT,
    DurabilityError,
    assert_session_durability,
    configure_durable_connection,
    read_session_durability,
)

PHYSICS_ENGINE_VERSION = "stage1-physics@e415abb"
ASSET_ID = "dent_stone_v1"
FULL_RESPONSE_GRACE_DAYS = 90

# D3 — permanent UUID retention ON (Policy B: compact → tombstone, never drop row)
PERMANENT_UUID_RETENTION: bool = D3_PERMANENT_UUID_RETENTION
if not PERMANENT_UUID_RETENTION:
    raise RuntimeError("D3 product lock violated: permanent UUID retention must be ON")



@dataclass(frozen=True, slots=True)
class AuthenticatedPrincipal:
    principal_id: uuid.UUID


@dataclass(frozen=True, slots=True)
class StrikeRequest:
    stone_id: uuid.UUID
    client_strike_uuid: uuid.UUID
    origin_fix: tuple[int, int, int]
    dir_fix: tuple[int, int, int]
    tool_class: str
    api_version: str = "stage21/v1"


class RateLimitDecision(Protocol):
    allowed: bool
    detail: str


@dataclass(frozen=True, slots=True)
class SimpleRateLimitDecision:
    allowed: bool
    detail: str = ""


RateLimiter = Callable[[AuthenticatedPrincipal, StrikeRequest], SimpleRateLimitDecision]
ToolResolver = Callable[[AuthenticatedPrincipal, StrikeRequest], int]


def allow_all_rate_limiter(
    _principal: AuthenticatedPrincipal, _request: StrikeRequest
) -> SimpleRateLimitDecision:
    return SimpleRateLimitDecision(allowed=True)


def default_tool_resolver(
    _principal: AuthenticatedPrincipal, request: StrikeRequest
) -> int:
    mapping = {"chisel": 1, "hammer": 100, "drill": 1000, "1": 1, "100": 100, "1000": 1000}
    if request.tool_class not in mapping:
        raise ValueError(f"invalid_tool:{request.tool_class}")
    return mapping[request.tool_class]


def canonical_request_hash(
    principal: AuthenticatedPrincipal, request: StrikeRequest, *, k_req: int
) -> str:
    payload = {
        "api_version": request.api_version,
        "stone_id": str(request.stone_id),
        "principal_id": str(principal.principal_id),
        "client_strike_uuid": str(request.client_strike_uuid),
        "origin_fix": list(request.origin_fix),
        "dir_fix": list(request.dir_fix),
        "tool_class": request.tool_class,
        "k_req": int(k_req),
    }
    blob = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    return hashlib.sha256(blob).hexdigest()


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def compact_response_dict(payload: dict[str, Any]) -> tuple[bytes, str]:
    raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    return raw, sha256_hex(raw)


def parse_compact_response(raw: bytes) -> dict[str, Any]:
    return json.loads(raw.decode("utf-8"))
