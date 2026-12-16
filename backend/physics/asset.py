"""Provisional binary asset loader & full integrity verifier for dent_stone_v1.bin.

Production runtime MUST NEVER import Python pickle. This module reads ONLY the
self-verifying little-endian binary format specified in STAGE1_ENGINEERING_DESIGN.md
Section 2.2 (plus optional trailing UTF-8 JSON provenance metadata covered by
payload_sha256).

Pure-Python reference implementations (*_py) are preserved intact as the canonical
correctness reference and automatic runtime fallback when _fast_core is absent.
"""
from __future__ import annotations

import hashlib
import json
import struct
from array import array
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .connectivity import build_padded_masks, count_components_global
from .constants import (
    ASSET_FORMAT_VERSION,
    ASSET_HEADER_SIZE,
    ASSET_MAGIC,
    DENS_MAX_DFIX,
    DFIX,
    GRID_L,
    GRID_N,
    HARDNESS_QBITS,
    ISO_THRESH_DFIX,
    L0_LIFETIME,
    ORIGIN_FIX,
    SPAN_FIX,
    ijk_to_p,
    spec_idx_to_ijk,
)

try:
    from . import _fast_core as _FAST_CORE
except ImportError:  # pragma: no cover - pure-Python fallback path
    _FAST_CORE = None

# 144-byte little-endian fixed header (8-byte aligned uint64 fields)
HEADER_STRUCT = struct.Struct("<8sIIIii4xQQQQIIII32s32s")
assert HEADER_STRUCT.size == ASSET_HEADER_SIZE


class AssetIntegrityError(ValueError):
    """Raised when dent_stone_v1.bin fails any format or integrity verification."""


@dataclass(frozen=True)
class LoadedStoneAsset:
    format_version: int
    L: int
    dfix: int
    origin_fix: int
    span_fix: int
    L0: int
    M0_dfix: int
    q_base_dfix: int
    remainder_dfix: int
    occupied_count: int
    iso_count: int
    sub_iso_count: int
    hardness_lut_qbits: int
    physical_fingerprint: str
    payload_sha256: str
    binary_file_sha256: str
    density: array           # uint32[72^3] indexed by lex p = (i*72 + j)*72 + k
    hardness_q8: array       # uint16[72^3] indexed by lex p = (i*72 + j)*72 + k
    metadata: dict[str, Any]


def compute_physical_fingerprint_py(density_arr: array) -> str:
    """Pure-Python canonical SHA-256 physical-state fingerprint over occupied
    cells sorted in lexicographic (i, j, k) order, matching stone_spike.
    """
    L = GRID_L
    parts: list[str] = []
    append = parts.append
    p = 0
    for i in range(L):
        for j in range(L):
            prefix = f"{i},{j},"
            for k in range(L):
                d = density_arr[p]
                if d:
                    append(f"{prefix}{k},{d};")
                p += 1
    return hashlib.sha256("".join(parts).encode("ascii")).hexdigest()


def compute_physical_fingerprint(
    density_arr: array,
    *,
    use_fast_core: bool = True,
) -> str:
    """Canonical SHA-256 physical-state fingerprint (`aab34781...20` format).

    Uses _fast_core ASCII formatter when available; falls back seamlessly to
    pure-Python reference implementation with bit-for-bit identical output.
    """
    if use_fast_core and _FAST_CORE is not None:
        raw_bytes = _FAST_CORE.format_canonical_fingerprint_bytes_fast(density_arr)
        return hashlib.sha256(raw_bytes).hexdigest()
    return compute_physical_fingerprint_py(density_arr)


def pack_stone_binary(
    density_arr: array,
    hardness_q8_arr: array,
    metadata: dict[str, Any] | None = None,
    L0: int = L0_LIFETIME,
) -> tuple[bytes, dict[str, Any]]:
    """Serialize flat uint32[72^3] density + uint16[72^3] hardness_q8 into the
    144-byte header + Payload 1 + Payload 2 (+ optional UTF-8 JSON provenance).
    """
    if len(density_arr) != GRID_N:
        raise ValueError(f"density_arr length {len(density_arr)} != {GRID_N}")
    if len(hardness_q8_arr) != GRID_N:
        raise ValueError(f"hardness_q8_arr length {len(hardness_q8_arr)} != {GRID_N}")

    sparse_entries: list[tuple[int, int]] = []
    hardness_spec = array("H", [0]) * GRID_N
    m0 = 0
    iso_count = 0

    for k in range(GRID_L):
        k_base = k * GRID_L * GRID_L
        for j in range(GRID_L):
            jk_base = k_base + j * GRID_L
            for i in range(GRID_L):
                spec_idx = jk_base + i
                p = ijk_to_p(i, j, k)
                d = int(density_arr[p])
                h_val = int(hardness_q8_arr[p])
                if h_val <= 0:
                    raise ValueError(f"Invalid hardness_q8={h_val} at ({i},{j},{k})")
                hardness_spec[spec_idx] = h_val
                if d > 0:
                    if d > DENS_MAX_DFIX:
                        raise ValueError(f"density {d} > DENS_MAX_DFIX at ({i},{j},{k})")
                    sparse_entries.append((spec_idx, d))
                    m0 += d
                    if d >= ISO_THRESH_DFIX:
                        iso_count += 1

    occupied_count = len(sparse_entries)
    q_base, remainder = divmod(m0, L0)

    payload1 = bytearray(occupied_count * 8)
    pack_into = struct.Struct("<II").pack_into
    for idx, (spec_idx, d) in enumerate(sparse_entries):
        pack_into(payload1, idx * 8, spec_idx, d)

    if struct.unpack("<H", array("H", [1]).tobytes())[0] != 1:
        hardness_spec.byteswap()
    payload2 = hardness_spec.tobytes()

    meta_bytes = (
        json.dumps(metadata, sort_keys=True, separators=(",", ":")).encode("utf-8")
        if metadata
        else b""
    )
    payload_all = bytes(payload1) + payload2 + meta_bytes
    payload_sha256_bytes = hashlib.sha256(payload_all).digest()

    fp_hex = compute_physical_fingerprint(density_arr)
    fp_bytes = bytes.fromhex(fp_hex)

    header = HEADER_STRUCT.pack(
        ASSET_MAGIC,
        ASSET_FORMAT_VERSION,
        GRID_L,
        DFIX,
        ORIGIN_FIX,
        SPAN_FIX,
        L0,
        m0,
        q_base,
        remainder,
        occupied_count,
        iso_count,
        HARDNESS_QBITS,
        len(meta_bytes),
        fp_bytes,
        payload_sha256_bytes,
    )

    blob = header + payload_all
    file_sha256 = hashlib.sha256(blob).hexdigest()
    summary = {
        "format_version": ASSET_FORMAT_VERSION,
        "L": GRID_L,
        "dfix": DFIX,
        "L0": L0,
        "M0_dfix": m0,
        "q_base_dfix": q_base,
        "remainder_dfix": remainder,
        "occupied_count": occupied_count,
        "iso_count": iso_count,
        "sub_iso_count": occupied_count - iso_count,
        "physical_fingerprint_sha256": fp_hex,
        "payload_sha256": payload_sha256_bytes.hex(),
        "binary_file_sha256": file_sha256,
        "binary_size_bytes": len(blob),
    }
    return blob, summary


def load_stone_binary(
    path: str | Path,
    verify_connectivity: bool = True,
    *,
    use_fast_core: bool = True,
) -> LoadedStoneAsset:
    """Load and cryptographically verify dent_stone_v1.bin into flat contiguous
    uint32[72^3] density and uint16[72^3] hardness arrays.
    """
    raw = Path(path).read_bytes()
    if len(raw) < ASSET_HEADER_SIZE:
        raise AssetIntegrityError(
            f"Asset truncated: {len(raw)} bytes < {ASSET_HEADER_SIZE} header size"
        )

    binary_file_sha256 = hashlib.sha256(raw).hexdigest()

    (
        magic,
        format_version,
        L,
        dfix,
        origin_fix,
        span_fix,
        L0,
        m0_dfix,
        q_base_dfix,
        remainder_dfix,
        occupied_count,
        iso_count,
        hardness_qbits,
        metadata_len,
        fp_bytes,
        payload_sha256_bytes,
    ) = HEADER_STRUCT.unpack_from(raw, 0)

    if magic != ASSET_MAGIC:
        raise AssetIntegrityError(f"Invalid magic {magic!r}, expected {ASSET_MAGIC!r}")
    if format_version != ASSET_FORMAT_VERSION:
        raise AssetIntegrityError(
            f"Unsupported format_version {format_version}, expected {ASSET_FORMAT_VERSION}"
        )
    if L != GRID_L or dfix != DFIX:
        raise AssetIntegrityError(f"Unexpected grid/dfix: L={L}, dfix={dfix}")
    if origin_fix != ORIGIN_FIX or span_fix != SPAN_FIX:
        raise AssetIntegrityError(
            f"Unexpected world box: origin_fix={origin_fix}, span_fix={span_fix}"
        )
    if hardness_qbits != HARDNESS_QBITS:
        raise AssetIntegrityError(f"Unexpected hardness_qbits={hardness_qbits}")
    if L0 <= 0 or q_base_dfix * L0 + remainder_dfix != m0_dfix or remainder_dfix >= L0:
        raise AssetIntegrityError(
            "Euclidean accounting identity failed in header: "
            f"{q_base_dfix} * {L0} + {remainder_dfix} != {m0_dfix}"
        )

    p1_size = occupied_count * 8
    p2_size = GRID_N * 2
    expected_total = ASSET_HEADER_SIZE + p1_size + p2_size + metadata_len
    if len(raw) != expected_total:
        raise AssetIntegrityError(
            f"File size mismatch: got {len(raw)} bytes, expected {expected_total}"
        )

    payload_view = memoryview(raw)[ASSET_HEADER_SIZE:]
    actual_payload_sha256 = hashlib.sha256(payload_view).digest()
    if actual_payload_sha256 != payload_sha256_bytes:
        raise AssetIntegrityError(
            f"Payload SHA-256 mismatch: expected {payload_sha256_bytes.hex()}, "
            f"got {actual_payload_sha256.hex()}"
        )

    # Hydrate Payload 1 (sorted sparse density table)
    density = array("I", [0]) * GRID_N
    prev_spec_idx = -1
    sum_mass = 0
    actual_iso = 0
    p1_offset = ASSET_HEADER_SIZE
    unpack_entry = struct.Struct("<II").unpack_from
    for idx in range(occupied_count):
        spec_idx, d = unpack_entry(raw, p1_offset + idx * 8)
        if spec_idx <= prev_spec_idx or spec_idx >= GRID_N:
            raise AssetIntegrityError(
                f"Unsorted or out-of-range cell_idx={spec_idx} (prev={prev_spec_idx})"
            )
        prev_spec_idx = spec_idx
        if d == 0 or d > DENS_MAX_DFIX:
            raise AssetIntegrityError(f"Invalid occupied density {d} at cell_idx={spec_idx}")
        i, j, k = spec_idx_to_ijk(spec_idx)
        density[ijk_to_p(i, j, k)] = d
        sum_mass += d
        if d >= ISO_THRESH_DFIX:
            actual_iso += 1

    if sum_mass != m0_dfix:
        raise AssetIntegrityError(f"Mass mismatch: header={m0_dfix}, payload={sum_mass}")
    if actual_iso != iso_count:
        raise AssetIntegrityError(f"ISO count mismatch: header={iso_count}, payload={actual_iso}")

    # Hydrate Payload 2 (pre-baked Q8.8 hardness LUT)
    p2_offset = p1_offset + p1_size
    hardness_spec = array("H")
    hardness_spec.frombytes(raw[p2_offset : p2_offset + p2_size])
    if struct.unpack("<H", array("H", [1]).tobytes())[0] != 1:
        hardness_spec.byteswap()

    if use_fast_core and _FAST_CORE is not None:
        try:
            hardness_q8 = _FAST_CORE.transpose_hardness_spec_to_lex_fast(hardness_spec)
        except ValueError as exc:
            raise AssetIntegrityError(str(exc)) from exc
    else:
        hardness_q8 = array("H", [0]) * GRID_N
        for k in range(GRID_L):
            k_base = k * GRID_L * GRID_L
            for j in range(GRID_L):
                jk_base = k_base + j * GRID_L
                for i in range(GRID_L):
                    h_val = hardness_spec[jk_base + i]
                    if h_val == 0:
                        raise AssetIntegrityError(f"Zero hardness_q8 at ({i},{j},{k})")
                    hardness_q8[ijk_to_p(i, j, k)] = h_val

    # Parse optional provenance metadata
    metadata: dict[str, Any] = {}
    if metadata_len > 0:
        meta_offset = p2_offset + p2_size
        try:
            metadata = json.loads(raw[meta_offset : meta_offset + metadata_len].decode("utf-8"))
        except Exception as exc:
            raise AssetIntegrityError(f"Invalid UTF-8 JSON provenance metadata: {exc}") from exc

    # Verify canonical physical fingerprint
    expected_fp = fp_bytes.hex()
    actual_fp = compute_physical_fingerprint(density, use_fast_core=use_fast_core)
    if actual_fp != expected_fp:
        raise AssetIntegrityError(
            f"Physical fingerprint mismatch: header={expected_fp}, computed={actual_fp}"
        )

    # Verify initial topological invariants: C_iso == 1 and C_nz == 1
    if verify_connectivity:
        iso_mask, nz_mask, mask_iso, mask_nz = build_padded_masks(
            density, use_fast_core=use_fast_core
        )
        if mask_iso != iso_count or mask_nz != occupied_count:
            raise AssetIntegrityError("Internal mask count mismatch on load")
        c_iso = count_components_global(iso_mask, use_fast_core=use_fast_core)
        c_nz = count_components_global(nz_mask, use_fast_core=use_fast_core)
        if c_iso != 1:
            raise AssetIntegrityError(f"Asset C_iso invariant violated: {c_iso} != 1")
        if c_nz != 1:
            raise AssetIntegrityError(f"Asset C_nz invariant violated: {c_nz} != 1")

    return LoadedStoneAsset(
        format_version=format_version,
        L=L,
        dfix=dfix,
        origin_fix=origin_fix,
        span_fix=span_fix,
        L0=L0,
        M0_dfix=m0_dfix,
        q_base_dfix=q_base_dfix,
        remainder_dfix=remainder_dfix,
        occupied_count=occupied_count,
        iso_count=iso_count,
        sub_iso_count=occupied_count - iso_count,
        hardness_lut_qbits=hardness_qbits,
        physical_fingerprint=actual_fp,
        payload_sha256=payload_sha256_bytes.hex(),
        binary_file_sha256=binary_file_sha256,
        density=density,
        hardness_q8=hardness_q8,
        metadata=metadata,
    )
