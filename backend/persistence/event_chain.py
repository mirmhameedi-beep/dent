"""DENT_EVENT_CHAIN_ENC_V1 — versioned event-chain canonicalisation.

Implements exactly the field order / widths / endianness / null rules from
docs/engineering/STAGE2_POSTGRESQL_ARCHITECTURE.md §4.3.1.

Physical-state SHA-256 is intentionally separate and never substituted here.
"""
from __future__ import annotations

import hashlib
import struct
import uuid
from dataclasses import dataclass

ENCODING_VERSION = 1
_U16 = struct.Struct("<H")
_U32 = struct.Struct("<I")
_U64 = struct.Struct("<Q")
_I32 = struct.Struct("<i")
_I64 = struct.Struct("<q")


def _uuid_bytes(value: uuid.UUID | str) -> bytes:
    if isinstance(value, str):
        value = uuid.UUID(value)
    return value.bytes  # RFC 4122 network-order raw 16 bytes


def _hex_to_raw32(hex_digest: str) -> bytes:
    raw = bytes.fromhex(hex_digest)
    if len(raw) != 32:
        raise ValueError(f"expected 32-byte digest, got {len(raw)}")
    return raw


def _len_prefixed_utf8(text: str) -> bytes:
    raw = text.encode("utf-8")
    return _U32.pack(len(raw)) + raw


def _len_prefixed_bytes(payload: bytes) -> bytes:
    return _U32.pack(len(payload)) + payload


def canonical_genesis_v1_bytes(
    *,
    stone_id: uuid.UUID | str,
    asset_binary_sha256: str,
    hardness_lut_sha256: str,
    asset_physical_fingerprint: str,
    engine_version_at_create: str,
    encoding_version: int = ENCODING_VERSION,
) -> bytes:
    if encoding_version != ENCODING_VERSION:
        raise ValueError(f"unsupported genesis encoding_version={encoding_version}")
    return b"".join(
        [
            _U16.pack(encoding_version),
            _uuid_bytes(stone_id),
            _hex_to_raw32(asset_binary_sha256),
            _hex_to_raw32(hardness_lut_sha256),
            _hex_to_raw32(asset_physical_fingerprint),
            _len_prefixed_utf8(engine_version_at_create),
        ]
    )


def genesis_digest_hex(**kwargs) -> str:
    return hashlib.sha256(canonical_genesis_v1_bytes(**kwargs)).hexdigest()


@dataclass(frozen=True, slots=True)
class EventChainFields:
    stone_id: uuid.UUID | str
    seq: int
    client_strike_uuid: uuid.UUID | str
    principal_id: uuid.UUID | str
    engine_version: str
    asset_binary_sha256: str
    hardness_lut_sha256: str
    base_state_version: int
    next_state_version: int
    origin_x_fix: int
    origin_y_fix: int
    origin_z_fix: int
    dir_x_fix: int
    dir_y_fix: int
    dir_z_fix: int
    k_req: int
    k_eff: int
    allowance_dfix: int
    removed_dfix: int
    ordinary_removed_dfix: int
    terminal_disposal_dfix: int
    life_spent_after: int
    action_count_after: int
    mass_after_dfix: int
    completed_after: bool
    reason: str
    cell_deltas: bytes
    detached_swept_p: bytes | None


def encode_detached_swept_p(values: tuple[int, ...] | list[int] | None) -> bytes | None:
    """Encode detached cell indices as little-endian uint32 payload (or None)."""
    if values is None:
        return None
    return b"".join(_U32.pack(int(p)) for p in values)


def canonical_event_v1_bytes(
    fields: EventChainFields,
    *,
    encoding_version: int = ENCODING_VERSION,
) -> bytes:
    if encoding_version != ENCODING_VERSION:
        raise ValueError(f"unsupported event encoding_version={encoding_version}")
    detached_payload = b"" if fields.detached_swept_p is None else fields.detached_swept_p
    parts = [
        _U16.pack(encoding_version),
        _uuid_bytes(fields.stone_id),
        _U64.pack(fields.seq),
        _uuid_bytes(fields.client_strike_uuid),
        _uuid_bytes(fields.principal_id),
        _len_prefixed_utf8(fields.engine_version),
        _hex_to_raw32(fields.asset_binary_sha256),
        _hex_to_raw32(fields.hardness_lut_sha256),
        _U64.pack(fields.base_state_version),
        _U64.pack(fields.next_state_version),
        _I32.pack(fields.origin_x_fix),
        _I32.pack(fields.origin_y_fix),
        _I32.pack(fields.origin_z_fix),
        _I32.pack(fields.dir_x_fix),
        _I32.pack(fields.dir_y_fix),
        _I32.pack(fields.dir_z_fix),
        _I32.pack(fields.k_req),
        _I32.pack(fields.k_eff),
        _I64.pack(fields.allowance_dfix),
        _I64.pack(fields.removed_dfix),
        _I64.pack(fields.ordinary_removed_dfix),
        _I64.pack(fields.terminal_disposal_dfix),
        _I64.pack(fields.life_spent_after),
        _I64.pack(fields.action_count_after),
        _I64.pack(fields.mass_after_dfix),
        bytes((1 if fields.completed_after else 0,)),
        _len_prefixed_utf8(fields.reason),
        _len_prefixed_bytes(fields.cell_deltas),
        _len_prefixed_bytes(detached_payload),  # NULL => length 0
    ]
    return b"".join(parts)


def event_chain_digest_hex(prev_digest_hex: str, fields: EventChainFields) -> str:
    prev_raw = _hex_to_raw32(prev_digest_hex)
    body = canonical_event_v1_bytes(fields)
    return hashlib.sha256(prev_raw + body).hexdigest()
