"""Measure how faithfully the 72^3 bake represents rock 2's mesh.

blender -b --python _fidelity_rock2.py
Writes out_rock2/fidelity_metrics.json
"""
import json
import sys
from pathlib import Path

import bpy
import numpy as np
from mathutils import Vector
from mathutils.bvhtree import BVHTree

HERE = Path(r"C:\Users\DELL\Documents\dent\dent-preview-physical-rock-web\web-preview\modeling\image_to_3d_pilot\bake_72")
sys.path.insert(0, str(HERE))
import bake_mesh_to_density72_rock2 as bk  # noqa: E402

OUT = HERE / "out_rock2"
dens = np.load(OUT / "dens_legacy_u8.npy")
iso = dens >= bk.DENS_ISO
L, CS, ORG = bk.GRID_L, bk.CS, bk.ORIGIN

bk._clear_scene()
obj = bk._import_and_prepare(bk.GLB)
deps = bpy.context.evaluated_depsgraph_get()
bvh = BVHTree.FromObject(obj.evaluated_get(deps), deps)


def inside_mesh(bp):
    """Majority vote of parity along 3 axes (robust to small holes)."""
    votes = 0
    for d in (Vector((1, 0, 0)), Vector((0, 1, 0)), Vector((0, 0, 1))):
        pos = bp - d * 1e-4
        hits = 0
        for _ in range(64):
            r = bvh.ray_cast(pos, d)
            if r[0] is None:
                break
            hits += 1
            pos = r[0] + d * 1e-4
        votes += hits % 2
    return votes >= 2


# 1) random point volume agreement (physics coords -> blender (x, z, y))
rng = np.random.default_rng(5)
lo, hi = ORG + 4 * CS, ORG + (L - 4) * CS
N = 60000
pts = rng.uniform(lo, hi, size=(N, 3))
tp = fp = fn = tn = 0
for x, y, z in pts:
    m = inside_mesh(Vector((x, z, y)))
    i = min(L - 1, max(0, int((x - ORG) / CS)))
    j = min(L - 1, max(0, int((y - ORG) / CS)))
    k = min(L - 1, max(0, int((z - ORG) / CS)))
    g = bool(iso[i, j, k])
    if m and g:
        tp += 1
    elif m and not g:
        fn += 1
    elif g and not m:
        fp += 1
    else:
        tn += 1
iou = tp / max(1, tp + fp + fn)
vol_ratio = (tp + fp) / max(1, tp + fn)

# 2) surface distance of exposed voxel faces to the mesh surface (in cells)
p = np.pad(iso, 1)
exposed = iso & ~(
    p[2:, 1:-1, 1:-1] & p[:-2, 1:-1, 1:-1] & p[1:-1, 2:, 1:-1] & p[1:-1, :-2, 1:-1] & p[1:-1, 1:-1, 2:] & p[1:-1, 1:-1, :-2]
)
cells = np.argwhere(exposed)
dists = []
for i, j, k in cells:
    x, y, z = ORG + (i + 0.5) * CS, ORG + (j + 0.5) * CS, ORG + (k + 0.5) * CS
    h = bvh.find_nearest(Vector((x, z, y)))
    dists.append(h[3] / CS if h[0] is not None else 99.0)
d = np.array(dists)

# 3) silhouette overlap along each physics axis
def sil_from_points(axis):
    # mesh silhouette via vertex splat is unreliable; use sampled inside points instead
    return None

res = {
    "samples": N,
    "tp": tp, "fp": fp, "fn": fn, "tn": tn,
    "iou_volume": round(iou, 4),
    "volume_ratio_grid_vs_mesh": round(vol_ratio, 4),
    "false_in_frac_of_mesh_vol": round(fp / max(1, tp + fn), 4),
    "false_out_frac_of_mesh_vol": round(fn / max(1, tp + fn), 4),
    "exposed_cells": int(len(cells)),
    "surface_dist_cells_mean": round(float(d.mean()), 3),
    "surface_dist_cells_p95": round(float(np.percentile(d, 95)), 3),
    "surface_dist_cells_max": round(float(d.max()), 3),
    "surface_dist_frac_over_1_cell": round(float((d > 1.0).mean()), 4),
    "cell_size_m_in_fit_units": CS,
}
(OUT / "fidelity_metrics.json").write_text(json.dumps(res, indent=2) + "\n", encoding="utf-8")
print("FIDELITY", json.dumps(res, indent=2))
