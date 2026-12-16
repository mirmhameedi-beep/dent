"""Minimal binary glTF (GLB) writer for triangle meshes."""
from __future__ import annotations

import json
import struct
from pathlib import Path

from .mesh_types import TriangleMesh


def _pad4(n: int) -> int:
    return (4 - (n % 4)) % 4


def write_glb(mesh: TriangleMesh, path: str | Path, *, include_colors: bool = True) -> dict:
    """Write a single-mesh GLB. Returns summary stats."""
    path = Path(path)
    n_verts = len(mesh.positions)
    if n_verts == 0 or len(mesh.indices) == 0:
        raise ValueError("Refusing to write empty mesh")

    # Positions
    pos_bytes = bytearray()
    min_v = [float("inf")] * 3
    max_v = [float("-inf")] * 3
    for x, y, z in mesh.positions:
        pos_bytes.extend(struct.pack("<fff", x, y, z))
        if x < min_v[0]:
            min_v[0] = x
        if y < min_v[1]:
            min_v[1] = y
        if z < min_v[2]:
            min_v[2] = z
        if x > max_v[0]:
            max_v[0] = x
        if y > max_v[1]:
            max_v[1] = y
        if z > max_v[2]:
            max_v[2] = z

    nor_bytes = bytearray()
    for x, y, z in mesh.normals:
        nor_bytes.extend(struct.pack("<fff", x, y, z))

    idx_bytes = bytearray()
    # Use uint32 indices for safety
    for i in mesh.indices:
        idx_bytes.extend(struct.pack("<I", i))

    col_bytes = bytearray()
    if include_colors:
        for r, g, b in mesh.colors:
            col_bytes.extend(struct.pack("<fff", r, g, b))

    # Buffer layout: POSITION | NORMAL | COLOR_0? | INDICES
    bin_blob = bytearray()
    pos_offset = 0
    bin_blob.extend(pos_bytes)
    nor_offset = len(bin_blob)
    bin_blob.extend(nor_bytes)
    col_offset = None
    if include_colors:
        col_offset = len(bin_blob)
        bin_blob.extend(col_bytes)
    idx_offset = len(bin_blob)
    bin_blob.extend(idx_bytes)
    pad = _pad4(len(bin_blob))
    if pad:
        bin_blob.extend(b"\x00" * pad)

    buffer_views = [
        {"buffer": 0, "byteOffset": pos_offset, "byteLength": len(pos_bytes), "target": 34962},
        {"buffer": 0, "byteOffset": nor_offset, "byteLength": len(nor_bytes), "target": 34962},
    ]
    accessors = [
        {
            "bufferView": 0,
            "componentType": 5126,
            "count": n_verts,
            "type": "VEC3",
            "max": max_v,
            "min": min_v,
        },
        {
            "bufferView": 1,
            "componentType": 5126,
            "count": n_verts,
            "type": "VEC3",
        },
    ]
    attributes = {"POSITION": 0, "NORMAL": 1}
    next_view = 2
    next_acc = 2
    if include_colors:
        buffer_views.append(
            {"buffer": 0, "byteOffset": col_offset, "byteLength": len(col_bytes), "target": 34962}
        )
        accessors.append(
            {
                "bufferView": next_view,
                "componentType": 5126,
                "count": n_verts,
                "type": "VEC3",
            }
        )
        attributes["COLOR_0"] = next_acc
        next_view += 1
        next_acc += 1

    buffer_views.append(
        {"buffer": 0, "byteOffset": idx_offset, "byteLength": len(idx_bytes), "target": 34963}
    )
    accessors.append(
        {
            "bufferView": next_view,
            "componentType": 5125,
            "count": len(mesh.indices),
            "type": "SCALAR",
        }
    )
    indices_accessor = next_acc

    gltf = {
        "asset": {"version": "2.0", "generator": "dent-web-preview"},
        "buffers": [{"byteLength": len(bin_blob)}],
        "bufferViews": buffer_views,
        "accessors": accessors,
        "materials": [
            {
                "name": "DentStoneCharcoal",
                "pbrMetallicRoughness": {
                    "baseColorFactor": [0.28, 0.26, 0.24, 1.0],
                    "metallicFactor": 0.08,
                    "roughnessFactor": 0.92,
                },
                "doubleSided": False,
            }
        ],
        "meshes": [
            {
                "name": "DentPhysicalRock",
                "primitives": [
                    {
                        "attributes": attributes,
                        "indices": indices_accessor,
                        "material": 0,
                        "mode": 4,
                    }
                ],
            }
        ],
        "nodes": [{"name": "DentRock", "mesh": 0}],
        "scenes": [{"name": "Preview", "nodes": [0]}],
        "scene": 0,
    }

    json_bytes = json.dumps(gltf, separators=(",", ":")).encode("utf-8")
    json_pad = _pad4(len(json_bytes))
    if json_pad:
        json_bytes += b" " * json_pad

    total_len = 12 + 8 + len(json_bytes) + 8 + len(bin_blob)
    out = bytearray()
    out.extend(struct.pack("<4sII", b"glTF", 2, total_len))
    out.extend(struct.pack("<I4s", len(json_bytes), b"JSON"))
    out.extend(json_bytes)
    out.extend(struct.pack("<I4s", len(bin_blob), b"BIN\x00"))
    out.extend(bin_blob)

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(out)
    return {
        "path": str(path),
        "byte_length": len(out),
        "vertex_count": n_verts,
        "triangle_count": len(mesh.indices) // 3,
        "bounds_min": min_v,
        "bounds_max": max_v,
    }
