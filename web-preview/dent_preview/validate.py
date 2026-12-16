"""Geometry validation against the canonical density state."""
from __future__ import annotations

from collections import deque
from typing import Any

from .mesh_types import TriangleMesh


def iso_cell_bounds(
    density,
    *,
    grid_l: int,
    iso_thresh: int,
    origin_fix: int,
    span_fix: int,
    fix: int,
) -> dict[str, Any]:
    L = grid_l
    cell_w = (span_fix / fix) / L
    origin = origin_fix / fix
    imin = jmin = kmin = L
    imax = jmax = kmax = -1
    iso_count = 0
    for i in range(L):
        for j in range(L):
            row = (i * L + j) * L
            for k in range(L):
                if int(density[row + k]) < iso_thresh:
                    continue
                iso_count += 1
                if i < imin:
                    imin = i
                if j < jmin:
                    jmin = j
                if k < kmin:
                    kmin = k
                if i > imax:
                    imax = i
                if j > jmax:
                    jmax = j
                if k > kmax:
                    kmax = k
    if iso_count == 0:
        raise ValueError("No ISO cells in density field")
    return {
        "iso_count": iso_count,
        "index_min": [imin, jmin, kmin],
        "index_max": [imax, jmax, kmax],
        "world_min": [origin + imin * cell_w, origin + jmin * cell_w, origin + kmin * cell_w],
        "world_max": [
            origin + (imax + 1) * cell_w,
            origin + (jmax + 1) * cell_w,
            origin + (kmax + 1) * cell_w,
        ],
        "occupied_volume_cells": iso_count,
        "occupied_volume_world": iso_count * (cell_w ** 3),
    }


def count_iso_components(
    density,
    *,
    grid_l: int,
    iso_thresh: int,
) -> int:
    """6-connected component count over ISO cells."""
    L = grid_l
    L2 = L * L
    N = L * L2
    seen = bytearray(N)
    comps = 0
    deltas = (-L2, L2, -L, L, -1, 1)

    def inside(p: int, axis_delta: int) -> bool:
        if axis_delta in (-1, 1):
            k = p % L
            if axis_delta == -1 and k == 0:
                return False
            if axis_delta == 1 and k == L - 1:
                return False
        elif axis_delta in (-L, L):
            j = (p // L) % L
            if axis_delta == -L and j == 0:
                return False
            if axis_delta == L and j == L - 1:
                return False
        elif axis_delta in (-L2, L2):
            i = p // L2
            if axis_delta == -L2 and i == 0:
                return False
            if axis_delta == L2 and i == L - 1:
                return False
        return 0 <= p < N

    for seed in range(N):
        if seen[seed] or int(density[seed]) < iso_thresh:
            continue
        comps += 1
        q: deque[int] = deque([seed])
        seen[seed] = 1
        while q:
            p = q.popleft()
            for d in deltas:
                n = p + d
                if not inside(p, d) or n < 0 or n >= N or seen[n]:
                    continue
                if int(density[n]) < iso_thresh:
                    continue
                seen[n] = 1
                q.append(n)
    return comps


def mesh_bounds(mesh: TriangleMesh) -> tuple[list[float], list[float]]:
    if not mesh.positions:
        raise ValueError("Empty mesh")
    mn = [float("inf")] * 3
    mx = [float("-inf")] * 3
    for x, y, z in mesh.positions:
        if x < mn[0]:
            mn[0] = x
        if y < mn[1]:
            mn[1] = y
        if z < mn[2]:
            mn[2] = z
        if x > mx[0]:
            mx[0] = x
        if y > mx[1]:
            mx[1] = y
        if z > mx[2]:
            mx[2] = z
    return mn, mx


def count_mesh_components(mesh: TriangleMesh) -> int:
    """Connected components over triangle vertex adjacency (shared positions)."""
    # Quantize positions for welding
    key_to_id: dict[tuple[int, int, int], int] = {}
    vert_ids: list[int] = []
    next_id = 0
    for x, y, z in mesh.positions:
        key = (round(x * 1_000_000), round(y * 1_000_000), round(z * 1_000_000))
        vid = key_to_id.get(key)
        if vid is None:
            vid = next_id
            key_to_id[key] = vid
            next_id += 1
        vert_ids.append(vid)

    adj: list[set[int]] = [set() for _ in range(next_id)]
    for t in range(0, len(mesh.indices), 3):
        a = vert_ids[mesh.indices[t]]
        b = vert_ids[mesh.indices[t + 1]]
        c = vert_ids[mesh.indices[t + 2]]
        adj[a].update((b, c))
        adj[b].update((a, c))
        adj[c].update((a, b))

    seen = [False] * next_id
    comps = 0
    for s in range(next_id):
        if seen[s]:
            continue
        comps += 1
        stack = [s]
        seen[s] = True
        while stack:
            u = stack.pop()
            for v in adj[u]:
                if not seen[v]:
                    seen[v] = True
                    stack.append(v)
    return comps


def validate_geometry(
    mesh: TriangleMesh,
    density,
    *,
    grid_l: int,
    iso_thresh: int,
    origin_fix: int,
    span_fix: int,
    fix: int,
    expected_iso_count: int,
    expected_c_iso: int = 1,
) -> dict[str, Any]:
    src = iso_cell_bounds(
        density,
        grid_l=grid_l,
        iso_thresh=iso_thresh,
        origin_fix=origin_fix,
        span_fix=span_fix,
        fix=fix,
    )
    c_iso = count_iso_components(density, grid_l=grid_l, iso_thresh=iso_thresh)
    mn, mx = mesh_bounds(mesh)
    mesh_comps = count_mesh_components(mesh)

    # Option A MC surface lies near ISO cell centers; allow ±1 cell vs ISO AABB.
    cell_w = (span_fix / fix) / grid_l
    pad = cell_w + 1e-9
    bounds_within = all(mn[i] >= src["world_min"][i] - pad for i in range(3)) and all(
        mx[i] <= src["world_max"][i] + pad for i in range(3)
    )
    # Must still occupy most of the physical silhouette (not a tiny patch).
    span_ok = all(
        (mx[i] - mn[i]) >= 0.55 * (src["world_max"][i] - src["world_min"][i]) for i in range(3)
    )

    checks = {
        "surface_non_empty": mesh.triangle_count > 0 and mesh.vertex_count > 0,
        "iso_count_matches_asset": src["iso_count"] == expected_iso_count,
        "density_c_iso": c_iso,
        "density_c_iso_ok": c_iso == expected_c_iso,
        "mesh_components": mesh_comps,
        "mesh_single_component": mesh_comps == 1,
        "bounds_within_iso_aabb": bounds_within,
        "bounds_span_plausible": span_ok,
        "no_detached_decorative_geometry": mesh_comps == 1 and c_iso == 1,
    }
    ok = all(
        [
            checks["surface_non_empty"],
            checks["iso_count_matches_asset"],
            checks["density_c_iso_ok"],
            checks["mesh_single_component"],
            checks["bounds_within_iso_aabb"],
            checks["bounds_span_plausible"],
        ]
    )
    return {
        "ok": ok,
        "checks": checks,
        "source_iso_bounds": src,
        "mesh_bounds_min": mn,
        "mesh_bounds_max": mx,
        "triangle_count": mesh.triangle_count,
        "vertex_count": mesh.vertex_count,
        "method": "option_a_marching_cubes_iso120",
        "method_note": (
            "Option A Marching Cubes isosurface at density ISO=120 on the provisional "
            "canonical 72^3 density field (same field as the approved visual decision). "
            "No density mutation; charcoal/copper colors are visual-only."
        ),
    }
