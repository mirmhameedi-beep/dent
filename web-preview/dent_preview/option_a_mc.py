"""Option A Marching Cubes isosurface from the provisional density field.

Matches the Stage 1 / founder visual decision:
  Marching Cubes at DENS_ISO = 120 on the same 72^3 density samples used by the
  authoritative trilinear ISO raycaster. Density values are never altered.

Vertex colors follow the approved research material recipe (charcoal basalt +
rusty copper/ochre veins + pale crevice inclusions) — visual only.
"""
from __future__ import annotations

import numpy as np
from skimage.measure import marching_cubes

from .mesh_types import TriangleMesh


def _hash_noise_3d(X: np.ndarray, Y: np.ndarray, Z: np.ndarray, freq: float, seed: int) -> np.ndarray:
    """Same deterministic smooth value noise used by the approved rock renderer."""
    xs = X * freq + seed * 13.7
    ys = Y * freq + seed * 29.3
    zs = Z * freq + seed * 47.1

    ix = np.floor(xs).astype(np.int64)
    iy = np.floor(ys).astype(np.int64)
    iz = np.floor(zs).astype(np.int64)
    fx = xs - ix
    fy = ys - iy
    fz = zs - iz
    ux = fx * fx * fx * (fx * (fx * 6.0 - 15.0) + 10.0)
    uy = fy * fy * fy * (fy * (fy * 6.0 - 15.0) + 10.0)
    uz = fz * fz * fz * (fz * (fz * 6.0 - 15.0) + 10.0)

    def _h(a, b, c):
        v = (a * 374761393 + b * 668265263 + c * 2147483647 + seed * 1597334677) & 0xFFFFFFFF
        v = ((v ^ (v >> 13)) * 1274126177) & 0xFFFFFFFF
        v = v ^ (v >> 16)
        return (v.astype(np.float64) / 2147483647.5) - 1.0

    c000 = _h(ix, iy, iz)
    c100 = _h(ix + 1, iy, iz)
    c010 = _h(ix, iy + 1, iz)
    c110 = _h(ix + 1, iy + 1, iz)
    c001 = _h(ix, iy, iz + 1)
    c101 = _h(ix + 1, iy, iz + 1)
    c011 = _h(ix, iy + 1, iz + 1)
    c111 = _h(ix + 1, iy + 1, iz + 1)

    c00 = c000 + ux * (c100 - c000)
    c10 = c010 + ux * (c110 - c010)
    c01 = c001 + ux * (c101 - c001)
    c11 = c011 + ux * (c111 - c011)
    c0 = c00 + uy * (c10 - c00)
    c1 = c01 + uy * (c11 - c01)
    return c0 + uz * (c1 - c0)


def bake_approved_material_colors(
    positions: np.ndarray,
    normals: np.ndarray,
) -> list[tuple[float, float, float]]:
    """Port of approved `_eval_rock_material` albedo (0..1 linear RGB).

    AO is approximated from the outward normal (no ray-AO in the mesh bake).
    Geometry / density are untouched.
    """
    X, Y, Z = positions[:, 0], positions[:, 1], positions[:, 2]
    # Approximate ambient occlusion: downward / recessed faces darker / more stained.
    up = np.clip(normals[:, 1], -1.0, 1.0)
    ao = np.clip(0.42 + 0.50 * up, 0.15, 0.98)

    u = 0.78 * X + 0.44 * Y - 0.44 * Z
    v = -0.34 * X + 0.88 * Y + 0.33 * Z
    w = 0.52 * X - 0.12 * Y + 0.85 * Z

    n_broad = _hash_noise_3d(u, v, w, freq=2.8, seed=401)
    n_med = _hash_noise_3d(u, v, w, freq=8.5, seed=509)
    n_fine = _hash_noise_3d(u, v, w, freq=24.0, seed=617)
    n_grain = _hash_noise_3d(X, Y, Z, freq=62.0, seed=733)
    n_micro = _hash_noise_3d(u, v, w, freq=115.0, seed=857)

    # 1. Deep charcoal basalt (RGB ~20..42 in 8-bit)
    base_tone = 0.5 + 0.5 * n_broad
    grain_var = 5.0 * n_med + 5.5 * n_fine + 4.5 * n_grain + 3.0 * n_micro
    base_r = 21.0 + 16.0 * base_tone + grain_var
    base_g = 21.0 + 15.0 * base_tone + grain_var * 0.96
    base_b = 23.0 + 16.0 * base_tone + grain_var * 0.94
    albedo = np.stack([base_r, base_g, base_b], axis=1)

    # 2. Rusty copper / burnt-bronze / ochre mineral veins (matches decision sheet)
    warp = _hash_noise_3d(u, v, w, freq=5.2, seed=821)
    ox_zone = np.clip(
        0.5
        + 0.65
        * _hash_noise_3d(
            u + 0.25 * warp, v - 0.20 * warp, w + 0.22 * warp, freq=3.4, seed=443
        ),
        0.0,
        1.0,
    )
    seam_field = np.exp(-((np.abs(n_med + 0.42 * n_fine + 0.18 * warp) / 0.22) ** 2))
    crevice_bias = np.clip((0.92 - ao) * 2.1, 0.0, 1.0)
    height_bias = np.clip(1.05 - (Y + 0.20) / 0.95, 0.22, 1.0)
    rust_raw = (
        0.52 * ox_zone * (0.35 + 0.65 * crevice_bias) * height_bias
        + 0.42 * seam_field * ox_zone * (0.40 + 0.60 * height_bias)
        + 0.18 * n_fine
    )
    rust_mask = np.clip((rust_raw - 0.36) * 2.5, 0.0, 1.0)
    rust_mask = np.clip(
        rust_mask * (0.68 + 0.45 * np.clip(0.5 + 0.5 * n_grain, 0.0, 1.0)), 0.0, 0.88
    )

    rv = np.clip(0.5 + 0.45 * n_med + 0.35 * n_fine + 0.20 * n_grain, 0.0, 1.0)
    copper_col = np.stack(
        [
            96.0 + 74.0 * rv,
            44.0 + 44.0 * rv,
            18.0 + 22.0 * rv,
        ],
        axis=1,
    )
    albedo = albedo * (1.0 - rust_mask[:, None]) + copper_col * rust_mask[:, None]

    # 3. Pale quartz / calcite in deep crevices
    deep_crevice = np.clip((0.76 - ao) * 3.8, 0.0, 1.0)
    quartz_pocket = np.clip(0.55 + 0.70 * _hash_noise_3d(u, v, w, freq=5.2, seed=661), 0.0, 1.0)
    quartz_grains = np.clip(0.45 + 0.65 * n_grain + 0.45 * n_micro, 0.0, 1.0)
    quartz_mask = np.clip((deep_crevice * quartz_pocket * quartz_grains - 0.12) * 2.8, 0.0, 0.92)
    quartz_col = np.stack(
        [
            202.0 + 26.0 * n_grain,
            192.0 + 24.0 * n_grain,
            178.0 + 22.0 * n_grain,
        ],
        axis=1,
    )
    albedo = albedo * (1.0 - quartz_mask[:, None]) + quartz_col * quartz_mask[:, None]

    # 4. Ridge dust on exposed high faces
    exposed_ridge = np.clip((ao - 0.80) * 4.6, 0.0, 1.0) * np.clip(0.45 + 0.60 * n_fine, 0.0, 1.0)
    ridge_col = np.array([[114.0, 110.0, 108.0]])
    albedo = albedo * (1.0 - 0.42 * exposed_ridge[:, None]) + ridge_col * (
        0.42 * exposed_ridge[:, None]
    )

    albedo = np.clip(albedo, 10.0, 240.0) / 255.0

    # Visual-only: the approved density has a designed flat underside cap.
    # Darken near-horizontal downward faces at the base so the planar cut reads as
    # shadow rather than a tabletop (does not move geometry or change density).
    y_min = float(np.min(Y))
    y_span = float(np.max(Y) - y_min) + 1e-9
    bottomness = np.clip(1.0 - (Y - y_min) / (0.18 * y_span), 0.0, 1.0)
    down = np.clip((-normals[:, 1] - 0.55) / 0.45, 0.0, 1.0)
    under = (bottomness * down)[:, None]
    albedo = albedo * (1.0 - 0.72 * under)

    return [tuple(map(float, c)) for c in albedo]


def extract_option_a_mesh(
    density,
    *,
    grid_l: int,
    iso_thresh_dfix: int,
    origin_fix: int,
    span_fix: int,
    fix: int,
) -> TriangleMesh:
    """Extract Option A MC mesh. `density` is flat lex uint32[72^3] in dfix units."""
    L = grid_l
    vol = np.asarray(density, dtype=np.float64).reshape((L, L, L))
    cell_w = (span_fix / fix) / L
    origin = origin_fix / fix

    verts, faces, normals, _values = marching_cubes(
        vol,
        level=float(iso_thresh_dfix),
        spacing=(cell_w, cell_w, cell_w),
        gradient_direction="descent",
        allow_degenerate=False,
    )
    positions = verts + (origin + 0.5 * cell_w)

    nlen = np.linalg.norm(normals, axis=1, keepdims=True)
    nlen = np.maximum(nlen, 1e-12)
    normals = normals / nlen

    # Faceted micro-cleavage on normals only (visual; does not move verts).
    eps_b = 0.006
    X, Y, Z = positions[:, 0], positions[:, 1], positions[:, 2]

    def _faceted_h(x, y, z):
        r1 = 1.0 - np.abs(_hash_noise_3d(x, y, z, freq=14.0, seed=941))
        r2 = 1.0 - np.abs(_hash_noise_3d(x, y, z, freq=34.0, seed=977))
        r3 = _hash_noise_3d(x, y, z, freq=78.0, seed=997)
        return 0.55 * r1 + 0.30 * r2 + 0.15 * r3

    h0 = _faceted_h(X, Y, Z)
    gx = (_faceted_h(X + eps_b, Y, Z) - h0) / eps_b
    gy = (_faceted_h(X, Y + eps_b, Z) - h0) / eps_b
    gz = (_faceted_h(X, Y, Z + eps_b) - h0) / eps_b
    grad = np.stack([gx, gy, gz], axis=1)
    proj = grad - np.sum(grad * normals, axis=1, keepdims=True) * normals
    shaded = normals - 0.015 * proj
    shaded /= np.maximum(np.linalg.norm(shaded, axis=1, keepdims=True), 1e-9)

    colors = bake_approved_material_colors(positions, shaded)

    pos_list: list[tuple[float, float, float]] = []
    nrm_list: list[tuple[float, float, float]] = []
    col_list: list[tuple[float, float, float]] = []
    indices: list[int] = []
    for tri in faces:
        for vi in tri:
            indices.append(len(pos_list))
            p = positions[vi]
            n = shaded[vi]
            pos_list.append((float(p[0]), float(p[1]), float(p[2])))
            nrm_list.append((float(n[0]), float(n[1]), float(n[2])))
            col_list.append(colors[vi])

    if not pos_list:
        raise RuntimeError("Option A Marching Cubes produced an empty mesh")

    return TriangleMesh(
        positions=pos_list,
        normals=nrm_list,
        colors=col_list,
        indices=indices,
    )
