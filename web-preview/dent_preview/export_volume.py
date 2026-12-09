"""Export the provisional density field as a GPU-ready float32 volume."""
from __future__ import annotations

import hashlib
import json
import struct
from pathlib import Path
from typing import Any


def export_density_volume_f32(
    density,
    *,
    grid_l: int,
    dfix: int,
    origin_fix: int,
    span_fix: int,
    fix: int,
    iso_thresh_dfix: int,
    out_bin: Path,
    out_meta: Path,
) -> dict[str, Any]:
    """Write little-endian float32[L*L*L] density units (dfix/DFIX), lex (i,j,k)."""
    L = grid_l
    n = L * L * L
    # Three.js Data3DTexture layout: index = x + y*L + z*L*L (x fastest).
    # Map texture (x,y,z) → density (i,j,k) so worldToTex uses (i,j,k) directly.
    buf = bytearray(n * 4)
    pack = struct.Struct("<f").pack_into
    for k in range(L):
        for j in range(L):
            for i in range(L):
                p_lex = (i * L + j) * L + k
                p_tex = i + j * L + k * L * L
                pack(buf, p_tex * 4, float(int(density[p_lex])) / float(dfix))

    out_bin.parent.mkdir(parents=True, exist_ok=True)
    out_bin.write_bytes(buf)
    sha = hashlib.sha256(buf).hexdigest()

    origin = origin_fix / fix
    span = span_fix / fix
    meta = {
        "format": "dent_density_f32_v1",
        "grid_l": L,
        "dtype": "float32_le",
        "order": "three_data3d_xyz_i_fastest",
        "axis_map": {"tex_x": "i", "tex_y": "j", "tex_z": "k"},
        "units": "density_absolute",
        "iso_level": float(iso_thresh_dfix) / float(dfix),
        "origin": [origin, origin, origin],
        "span": [span, span, span],
        "byte_length": len(buf),
        "sha256": sha,
        "filename": out_bin.name,
        "render_method": "option_a_volume_raymarch_iso120",
        "note": (
            "Authoritative provisional density for Option A trilinear ISO preview. "
            "Density values are unchanged from the canonical dent_stone_v1.bin."
        ),
    }
    out_meta.write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
    return meta
