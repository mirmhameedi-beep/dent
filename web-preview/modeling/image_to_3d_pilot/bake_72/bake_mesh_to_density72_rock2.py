"""ROCK 2 variant (current_rock/dent_rock.glb -> out_rock2/). Copy of bake_mesh_to_density72.py.

Blender bake: approved Tripo GLB -> 72^3 legacy density (0..240).

Run with Blender 5.3:
  blender -b --python bake_mesh_to_density72.py

Does NOT overwrite the Stage 1 provisional physics asset.
Writes dens_legacy_u8.npy + bake_metrics.json under ./out/
"""
from __future__ import annotations

import json
import math
import sys
import time
from pathlib import Path

import bpy
import numpy as np
from mathutils import Vector
from mathutils.bvhtree import BVHTree

# --- Dent Stage 1 grid contract (must match backend/physics/constants.py) ---
GRID_L = 72
ORIGIN = -1.05
SPAN = 2.10
CS = SPAN / GRID_L  # cell size
DENS_MAX = 240
DENS_ISO = 120
DENS_FAIL = 30
AA_BAND = 0.90  # voxels; ramp crosses ISO=120 at SDF=0

ROOT = Path(__file__).resolve().parent
OUT_DIR = ROOT / "out_rock2"
GLB = ROOT.parents[1] / "current_rock" / "dent_rock.glb"
# Keep ≥4 empty cells of padding on each face of the 72^3 cube.
# Use 5.0 fit margin so post-AA shell still clears the 4-cell research floor.
PAD_CELLS = 5.0
MIN_PAD_CELLS = 4.0
FIT_SPAN = SPAN - 2.0 * PAD_CELLS * CS


def _clear_scene() -> None:
    bpy.ops.wm.read_factory_settings(use_empty=True)


def _import_and_prepare(glb: Path) -> bpy.types.Object:
    before = set(bpy.data.objects)
    bpy.ops.import_scene.gltf(filepath=str(glb))
    meshes = [o for o in bpy.data.objects if o not in before and o.type == "MESH"]
    if not meshes:
        raise RuntimeError("No mesh imported from GLB")
    bpy.ops.object.select_all(action="DESELECT")
    for o in meshes:
        o.select_set(True)
    bpy.context.view_layer.objects.active = meshes[0]
    if len(meshes) > 1:
        bpy.ops.object.join()
    obj = bpy.context.view_layer.objects.active
    obj.name = "ROCK_BAKE_SRC"
    bpy.ops.object.parent_clear(type="CLEAR_KEEP_TRANSFORM")
    bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)

    # Sit on Z=0 (Blender Z-up)
    coords = [obj.matrix_world @ Vector(c) for c in obj.bound_box]
    zmin = min(v.z for v in coords)
    obj.location.z -= zmin
    bpy.ops.object.transform_apply(location=True, rotation=False, scale=False)

    # Uniform fit into physics cube with padding (map Blender Z-up -> physics Y-up later)
    coords = [obj.matrix_world @ Vector(c) for c in obj.bound_box]
    xs = [v.x for v in coords]
    ys = [v.y for v in coords]
    zs = [v.z for v in coords]
    size = Vector((max(xs) - min(xs), max(ys) - min(ys), max(zs) - min(zs)))
    # After axis remap (x,z,y), extents are (sx, sz, sy)
    remapped = Vector((size.x, size.z, size.y))
    scale = FIT_SPAN / max(remapped.x, remapped.y, remapped.z)
    obj.scale = (scale, scale, scale)
    bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)

    # Center in X/Y; keep bottom near physics floor after remap
    coords = [obj.matrix_world @ Vector(c) for c in obj.bound_box]
    xs = [v.x for v in coords]
    ys = [v.y for v in coords]
    zs = [v.z for v in coords]
    cx = 0.5 * (min(xs) + max(xs))
    cy = 0.5 * (min(ys) + max(ys))
    # Blender Z becomes physics Y; put bottom at ORIGIN + PAD_CELLS*CS
    target_zmin = ORIGIN + PAD_CELLS * CS
    obj.location -= Vector((cx, cy, min(zs) - target_zmin))
    bpy.ops.object.transform_apply(location=True, rotation=False, scale=False)

    # Remesh to ~half-cell for SDF speed; 72^3 cannot keep sub-voxel Tripo detail anyway
    remesh = obj.modifiers.new(name="BakeRemesh", type="REMESH")
    remesh.mode = "VOXEL"
    remesh.voxel_size = CS * 0.45
    remesh.use_smooth_shade = False
    bpy.ops.object.modifier_apply(modifier=remesh.name)
    bpy.ops.object.mode_set(mode="EDIT")
    bpy.ops.mesh.select_all(action="SELECT")
    bpy.ops.mesh.normals_make_consistent(inside=False)
    bpy.ops.object.mode_set(mode="OBJECT")

    coords = [obj.matrix_world @ Vector(c) for c in obj.bound_box]
    print(
        "FIT_BOUNDS_BLENDER",
        min(v.x for v in coords),
        max(v.x for v in coords),
        min(v.y for v in coords),
        max(v.y for v in coords),
        min(v.z for v in coords),
        max(v.z for v in coords),
        "verts",
        len(obj.data.vertices),
        "faces",
        len(obj.data.polygons),
    )
    return obj


def _blender_to_physics(p: Vector) -> tuple[float, float, float]:
    """Blender XYZ (Z-up) -> physics XYZ (Y-up): (x, z, y)."""
    return float(p.x), float(p.z), float(p.y)


def _physics_to_blender(x: float, y: float, z: float) -> Vector:
    return Vector((x, z, y))


def _hash_noise(i: int, j: int, k: int, seed: int = 911) -> float:
    h = (i * 374761393 + j * 668265263 + k * 2147483647 + seed * 97) & 0xFFFFFFFF
    h = ((h ^ (h >> 13)) * 1274126177) & 0xFFFFFFFF
    return ((h ^ (h >> 16)) & 0xFFFFFFFF) / 0xFFFFFFFF


def _signed_distance_vox(bvh: BVHTree, phys_pt: tuple[float, float, float]) -> float:
    """Approximate SDF in voxel units. Negative = inside.

    Uses closest-hit plane sign (fast). Near the surface (|dist| < 2 cells)
    confirms with a short parity raycast along +X.
    """
    bx = _physics_to_blender(*phys_pt)
    hit = bvh.find_nearest(bx)
    if hit[0] is None:
        return 1e6
    loc, normal, _index, dist = hit
    side = (bx - loc).dot(normal)
    inside = side < 0.0
    if dist < (2.0 * CS):
        ray_dir = Vector((1.0, 0.0, 0.0))
        pos = bx - ray_dir * 1e-4
        hits = 0
        for _ in range(48):
            r = bvh.ray_cast(pos, ray_dir)
            if r[0] is None:
                break
            hits += 1
            pos = r[0] + ray_dir * 1e-4
        inside = (hits % 2) == 1
    sdf_world = -dist if inside else dist
    return sdf_world / CS


def _prune_to_largest_iso(dens: np.ndarray) -> tuple[np.ndarray, dict]:
    """Keep largest 6-connected ISO body + adjacent sub-ISO AA shell."""
    iso = dens >= DENS_ISO
    visited = np.zeros_like(iso, dtype=bool)
    comps: list[list[tuple[int, int, int]]] = []
    L = dens.shape[0]
    for i, j, k in np.argwhere(iso):
        i, j, k = int(i), int(j), int(k)
        if visited[i, j, k]:
            continue
        stack = [(i, j, k)]
        visited[i, j, k] = True
        comp: list[tuple[int, int, int]] = []
        while stack:
            ci, cj, ck = stack.pop()
            comp.append((ci, cj, ck))
            for di, dj, dk in ((1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0), (0, 0, 1), (0, 0, -1)):
                ni, nj, nk = ci + di, cj + dj, ck + dk
                if 0 <= ni < L and 0 <= nj < L and 0 <= nk < L and iso[ni, nj, nk] and not visited[ni, nj, nk]:
                    visited[ni, nj, nk] = True
                    stack.append((ni, nj, nk))
        comps.append(comp)
    if not comps:
        raise RuntimeError("Bake produced zero ISO cells — mesh/fit failed")
    main = max(comps, key=len)
    keep_iso = np.zeros_like(iso)
    for i, j, k in main:
        keep_iso[i, j, k] = True
    p = np.pad(keep_iso, 1, mode="constant", constant_values=False)
    adj = (
        p[2:, 1:-1, 1:-1]
        | p[:-2, 1:-1, 1:-1]
        | p[1:-1, 2:, 1:-1]
        | p[1:-1, :-2, 1:-1]
        | p[1:-1, 1:-1, 2:]
        | p[1:-1, 1:-1, :-2]
    )
    keep = keep_iso | ((dens >= DENS_FAIL) & (dens < DENS_ISO) & adj)
    out = np.where(keep, dens, 0).astype(np.uint8)
    meta = {
        "iso_components_before_prune": len(comps),
        "pruned_island_components": len(comps) - 1,
        "pruned_island_cells": int(sum(len(c) for c in comps if c is not main)),
        "main_iso_cells": len(main),
    }
    return out, meta


def main() -> int:
    t0 = time.perf_counter()
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    if not GLB.is_file():
        print("MISSING_GLB", GLB, file=sys.stderr)
        return 1

    _clear_scene()
    obj = _import_and_prepare(GLB)
    deps = bpy.context.evaluated_depsgraph_get()
    eo = obj.evaluated_get(deps)
    bvh = BVHTree.FromObject(eo, deps)

    dens = np.zeros((GRID_L, GRID_L, GRID_L), dtype=np.float64)
    coords_1d = ORIGIN + (np.arange(GRID_L, dtype=np.float64) + 0.5) * CS

    t_sdf = time.perf_counter()
    for i in range(GRID_L):
        x = float(coords_1d[i])
        for j in range(GRID_L):
            y = float(coords_1d[j])
            for k in range(GRID_L):
                z = float(coords_1d[k])
                sdf_vox = _signed_distance_vox(bvh, (x, y, z))
                n = _hash_noise(i, j, k)
                core = round(DENS_MAX * (0.925 + 0.075 * (2.0 * n - 1.0)))
                core = float(np.clip(core, 204, DENS_MAX))
                ramp = 120.0 - (sdf_vox / AA_BAND) * 120.0
                if sdf_vox <= -AA_BAND:
                    d = core
                else:
                    d = min(core, float(np.clip(round(ramp), 0.0, float(DENS_MAX))))
                dens[i, j, k] = d if d >= DENS_FAIL else 0.0
        if (i + 1) % 8 == 0:
            print(f"SDF_PROGRESS {i+1}/{GRID_L} elapsed={time.perf_counter()-t_sdf:.1f}s")

    dens_u8 = dens.astype(np.int32)
    dens_u8, prune_meta = _prune_to_largest_iso(dens_u8)

    occupied = int(np.count_nonzero(dens_u8 > 0))
    iso = int(np.count_nonzero(dens_u8 >= DENS_ISO))
    sub = int(np.count_nonzero((dens_u8 >= DENS_FAIL) & (dens_u8 < DENS_ISO)))
    # padding check
    occ = dens_u8 > 0
    if occupied:
        ii, jj, kk = np.where(occ)
        pad_ok = (
            int(ii.min()) >= MIN_PAD_CELLS
            and int(ii.max()) <= GRID_L - 1 - MIN_PAD_CELLS
            and int(jj.min()) >= MIN_PAD_CELLS
            and int(jj.max()) <= GRID_L - 1 - MIN_PAD_CELLS
            and int(kk.min()) >= MIN_PAD_CELLS
            and int(kk.max()) <= GRID_L - 1 - MIN_PAD_CELLS
        )
        bbox = [int(ii.min()), int(ii.max()), int(jj.min()), int(jj.max()), int(kk.min()), int(kk.max())]
    else:
        pad_ok = False
        bbox = []

    npy_path = OUT_DIR / "dens_legacy_u8.npy"
    np.save(npy_path, dens_u8.astype(np.uint8))

    metrics = {
        "source_glb": str(GLB),
        "grid_L": GRID_L,
        "origin": ORIGIN,
        "span": SPAN,
        "cell_size": CS,
        "aa_band_voxels": AA_BAND,
        "axis_map": "blender_(x,y,z)_z_up -> physics_(x,z,y)_y_up",
        "remesh_voxel_size": CS * 0.45,
        "occupied_cells": occupied,
        "iso_visible_cells": iso,
        "sub_iso_shell_cells": sub,
        "occupied_bbox_ijk": bbox,
        "padding_cells_fit_margin": PAD_CELLS,
        "padding_cells_min_required": MIN_PAD_CELLS,
        "padding_ok": pad_ok,
        "prune": prune_meta,
        "elapsed_sec": round(time.perf_counter() - t0, 2),
        "note": (
            "Provisional Tripo->72^3 bake only. Does not freeze canonical asset. "
            "Raw Tripo GLB untouched. Sub-voxel Tripo detail intentionally lost at 72^3."
        ),
    }
    (OUT_DIR / "bake_metrics.json").write_text(json.dumps(metrics, indent=2) + "\n", encoding="utf-8")
    print("WROTE", npy_path)
    print("METRICS", json.dumps(metrics, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
