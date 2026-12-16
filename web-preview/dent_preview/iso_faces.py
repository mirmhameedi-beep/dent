"""Deterministic ISO-cell exterior face extraction from the density field.

Each grid cell with density >= ISO_THRESH is solid. A triangle pair is emitted
for every face adjacent to a non-solid neighbour (including grid exterior).

World-space cell bounds follow the Stage 1 contract:
  cell i occupies [ORIGIN + i * SPAN / L, ORIGIN + (i+1) * SPAN / L]

This preserves the jagged ISO occupancy of the provisional density field without
smoothing, fake dents, or detached decorative geometry.
"""
from __future__ import annotations

from .mesh_types import TriangleMesh

# Face normal + 4 corners (unit-cell 0/1 coords) in CCW order from outside.
_FACE_DEFS: tuple[tuple[tuple[float, float, float], tuple[tuple[int, int, int], ...]], ...] = (
    ((-1.0, 0.0, 0.0), ((0, 0, 0), (0, 0, 1), (0, 1, 1), (0, 1, 0))),
    ((1.0, 0.0, 0.0), ((1, 0, 0), (1, 1, 0), (1, 1, 1), (1, 0, 1))),
    ((0.0, -1.0, 0.0), ((0, 0, 0), (1, 0, 0), (1, 0, 1), (0, 0, 1))),
    ((0.0, 1.0, 0.0), ((0, 1, 0), (0, 1, 1), (1, 1, 1), (1, 1, 0))),
    ((0.0, 0.0, -1.0), ((0, 0, 0), (0, 1, 0), (1, 1, 0), (1, 0, 0))),
    ((0.0, 0.0, 1.0), ((0, 0, 1), (1, 0, 1), (1, 1, 1), (0, 1, 1))),
)

_NEIGHBOR_DELTA: tuple[tuple[int, int, int], ...] = (
    (-1, 0, 0),
    (1, 0, 0),
    (0, -1, 0),
    (0, 1, 0),
    (0, 0, -1),
    (0, 0, 1),
)


def hardness_to_color(h: float) -> tuple[float, float, float]:
    """Subtle charcoal→copper tint from Q8.8 hardness (visual only)."""
    t = (h - 193.0) / (437.0 - 193.0)
    if t < 0.0:
        t = 0.0
    elif t > 1.0:
        t = 1.0
    r = 0.22 + 0.20 * t
    g = 0.20 + 0.06 * t
    b = 0.18 + 0.02 * (1.0 - t)
    if t > 0.62:
        u = (t - 0.62) / 0.38
        r += 0.22 * u
        g += 0.08 * u
        b += 0.02 * u
    return (r, g, b)


def extract_iso_surface(
    density,
    hardness_q8,
    *,
    grid_l: int,
    iso_thresh: int,
    origin_fix: int,
    span_fix: int,
    fix: int,
) -> TriangleMesh:
    L = grid_l
    cell_w = (span_fix / fix) / L
    origin = origin_fix / fix

    def is_solid(i: int, j: int, k: int) -> bool:
        if 0 <= i < L and 0 <= j < L and 0 <= k < L:
            return int(density[(i * L + j) * L + k]) >= iso_thresh
        return False

    positions: list[tuple[float, float, float]] = []
    normals: list[tuple[float, float, float]] = []
    colors: list[tuple[float, float, float]] = []
    indices: list[int] = []
    append_p = positions.append
    append_n = normals.append
    append_c = colors.append
    extend_i = indices.extend

    for i in range(L):
        x0 = origin + i * cell_w
        x1 = x0 + cell_w
        for j in range(L):
            y0 = origin + j * cell_w
            y1 = y0 + cell_w
            row = (i * L + j) * L
            for k in range(L):
                if int(density[row + k]) < iso_thresh:
                    continue
                col = hardness_to_color(float(hardness_q8[row + k]))
                z0 = origin + k * cell_w
                z1 = z0 + cell_w
                xs = (x0, x1)
                ys = (y0, y1)
                zs = (z0, z1)

                for face_i, ((nx, ny, nz), corners) in enumerate(_FACE_DEFS):
                    di, dj, dk = _NEIGHBOR_DELTA[face_i]
                    if is_solid(i + di, j + dj, k + dk):
                        continue
                    base = len(positions)
                    for ci, cj, ck in corners:
                        append_p((xs[ci], ys[cj], zs[ck]))
                        append_n((nx, ny, nz))
                        append_c(col)
                    # Duplicate corners into two triangles (unique verts per corner use).
                    # Remap: emit 6 verts for flat shading consistency.
                    # Current 4 verts at base..base+3 — expand to 6 indexed verts.
                    # Simpler: index the 4 verts as two tris.
                    extend_i((base + 0, base + 1, base + 2, base + 0, base + 2, base + 3))

    return TriangleMesh(
        positions=positions,
        normals=normals,
        colors=colors,
        indices=indices,
    )
