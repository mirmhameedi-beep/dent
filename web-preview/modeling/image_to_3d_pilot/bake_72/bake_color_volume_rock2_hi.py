"""HI-RES variant (192^3, shell-only queries, prefiltered 1024 texture).

Bake rock 2's real surface colour into a display-only RGBA8 3D volume.

blender -b --python bake_color_volume_rock2.py

For every voxel centre of a CxCxC grid (same origin/span as the 72^3 density) find the
nearest point on the *unremeshed* rock-2 mesh (same fit transform as the density bake),
interpolate its UV and sample the Tripo base-colour texture.
Output: out_rock2/dent_color_rgba8_192.bin  (x fastest, then y, then z; RGBA8, sRGB-encoded)
        out_rock2/color_meta.json
Colour never feeds back into density/physics.
"""
import json
import sys
import time
from pathlib import Path

import bpy
import numpy as np
from mathutils import Vector
from mathutils.bvhtree import BVHTree

HERE = Path(r"C:\Users\DELL\Documents\dent\dent-preview-physical-rock-web\web-preview\modeling\image_to_3d_pilot\bake_72")
sys.path.insert(0, str(HERE))
import bake_mesh_to_density72_rock2 as bk  # noqa: E402  (constants + GLB path only)

C = 192
BAND = 3  # density cells either side of the iso surface that get real colour
OUT = HERE / "out_rock2"
t0 = time.perf_counter()

# ---- import + identical fit transform as the density bake (but NO remesh) ----
bpy.ops.wm.read_factory_settings(use_empty=True)
before = set(bpy.data.objects)
bpy.ops.import_scene.gltf(filepath=str(bk.GLB))
meshes = [o for o in bpy.data.objects if o not in before and o.type == "MESH"]
bpy.ops.object.select_all(action="DESELECT")
for o in meshes:
    o.select_set(True)
bpy.context.view_layer.objects.active = meshes[0]
if len(meshes) > 1:
    bpy.ops.object.join()
obj = bpy.context.view_layer.objects.active
bpy.ops.object.parent_clear(type="CLEAR_KEEP_TRANSFORM")
bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)

coords = [obj.matrix_world @ Vector(c) for c in obj.bound_box]
zmin = min(v.z for v in coords)
obj.location.z -= zmin
bpy.ops.object.transform_apply(location=True, rotation=False, scale=False)

coords = [obj.matrix_world @ Vector(c) for c in obj.bound_box]
xs = [v.x for v in coords]; ys = [v.y for v in coords]; zs = [v.z for v in coords]
size = Vector((max(xs) - min(xs), max(ys) - min(ys), max(zs) - min(zs)))
remapped = Vector((size.x, size.z, size.y))
scale = bk.FIT_SPAN / max(remapped.x, remapped.y, remapped.z)
obj.scale = (scale, scale, scale)
bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)

coords = [obj.matrix_world @ Vector(c) for c in obj.bound_box]
xs = [v.x for v in coords]; ys = [v.y for v in coords]; zs = [v.z for v in coords]
cx = 0.5 * (min(xs) + max(xs)); cy = 0.5 * (min(ys) + max(ys))
target_zmin = bk.ORIGIN + bk.PAD_CELLS * bk.CS
obj.location -= Vector((cx, cy, min(zs) - target_zmin))
bpy.ops.object.transform_apply(location=True, rotation=False, scale=False)

me = obj.data
print("FIT_BOUNDS_NO_REMESH", [round(v, 4) for v in (min(v.co.x for v in me.vertices), max(v.co.x for v in me.vertices),
      min(v.co.y for v in me.vertices), max(v.co.y for v in me.vertices),
      min(v.co.z for v in me.vertices), max(v.co.z for v in me.vertices))], "polys", len(me.polygons))
assert all(p.loop_total == 3 for p in list(me.polygons)[:2000]), "expected triangles"

# ---- texture ----
mat = obj.active_material or me.materials[0]
img = None
for n in mat.node_tree.nodes:
    if n.type == "TEX_IMAGE" and n.image is not None:
        bsdf = [l for l in mat.node_tree.links if l.from_node == n and l.to_socket.name == "Base Color"]
        if bsdf:
            img = n.image
            break
if img is None:
    raise RuntimeError("no base colour image")
W, H = img.size
px = np.empty(W * H * 4, dtype=np.float32)
img.pixels.foreach_get(px)
px = px.reshape(H, W, 4)[:, :, :3]
F = 4
px = px.reshape(H // F, F, W // F, F, 3).mean(axis=(1, 3)).astype(np.float32)
H, W = px.shape[:2]
print("TEX", img.name, W, H, "colorspace", img.colorspace_settings.name, "mean", px.reshape(-1, 3).mean(0))

uv_layer = me.uv_layers.active
uv = np.empty(len(me.loops) * 2, dtype=np.float32)
uv_layer.data.foreach_get("uv", uv)
uv = uv.reshape(-1, 2)
loop_start = np.empty(len(me.polygons), dtype=np.int32)
me.polygons.foreach_get("loop_start", loop_start)
loop_vert = np.empty(len(me.loops), dtype=np.int32)
me.loops.foreach_get("vertex_index", loop_vert)
vco = np.empty(len(me.vertices) * 3, dtype=np.float32)
me.vertices.foreach_get("co", vco)
vco = vco.reshape(-1, 3)

deps = bpy.context.evaluated_depsgraph_get()
bvh = BVHTree.FromObject(obj.evaluated_get(deps), deps)
print("BVH ready", round(time.perf_counter() - t0, 1), "s")

# ---- query shell voxels ----

dens72 = np.load(OUT / "dens_legacy_u8.npy")
iso72 = dens72 >= bk.DENS_ISO


def _dil(a):
    p = np.pad(a, 1)
    o = np.zeros_like(a)
    for di in (-1, 0, 1):
        for dj in (-1, 0, 1):
            for dk in (-1, 0, 1):
                o |= p[1 + di:1 + di + a.shape[0], 1 + dj:1 + dj + a.shape[1], 1 + dk:1 + dk + a.shape[2]]
    return o


outer = iso72.copy()   # grows outward from the rock
inner = ~iso72         # grows inward from the empty space
for _ in range(BAND):
    outer = _dil(outer)
    inner = _dil(inner)
band72 = outer & inner  # within BAND cells of the iso boundary, on both sides
idx72 = np.minimum(71, ((np.arange(C) + 0.5) * 72.0 / C).astype(int))
band = band72[np.ix_(idx72, idx72, idx72)]          # [i][j][k]
band_kji = np.transpose(band, (2, 1, 0))             # [k][j][i]
print("BAND_VOXELS", int(band_kji.sum()), "of", C ** 3, flush=True)
cs = bk.SPAN / C
ax = bk.ORIGIN + (np.arange(C) + 0.5) * cs
locs = np.zeros((C * C * C, 3), dtype=np.float32)
polys = np.zeros(C * C * C, dtype=np.int32)
dist = np.zeros(C * C * C, dtype=np.float32)
sel = np.zeros(C * C * C, dtype=bool)
n = 0
for k in range(C):
    z = float(ax[k])
    for j in range(C):
        y = float(ax[j])
        for i in range(C):
            if band_kji[k, j, i]:
                x = float(ax[i])
                h = bvh.find_nearest(Vector((x, z, y)))  # physics (x,y,z) -> blender (x,z,y)
                locs[n] = h[0]
                polys[n] = h[2]
                dist[n] = h[3]
                sel[n] = True
            n += 1
    if (k + 1) % 16 == 0:
        print(f"QUERY {k+1}/{C} {time.perf_counter()-t0:.0f}s", flush=True)

# ---- barycentric -> uv -> bilinear colour ----
polys = np.where(sel, polys, 0)
ls = loop_start[polys]
v0 = vco[loop_vert[ls]]; v1 = vco[loop_vert[ls + 1]]; v2 = vco[loop_vert[ls + 2]]
e0 = v1 - v0; e1 = v2 - v0; e2 = locs - v0
d00 = (e0 * e0).sum(1); d01 = (e0 * e1).sum(1); d11 = (e1 * e1).sum(1)
d20 = (e2 * e0).sum(1); d21 = (e2 * e1).sum(1)
den = d00 * d11 - d01 * d01
den = np.where(np.abs(den) < 1e-20, 1e-20, den)
bv = (d11 * d20 - d01 * d21) / den
bw = (d00 * d21 - d01 * d20) / den
bu = 1.0 - bv - bw
puv = bu[:, None] * uv[ls] + bv[:, None] * uv[ls + 1] + bw[:, None] * uv[ls + 2]
u = np.clip(puv[:, 0] % 1.0 if puv[:, 0].max() > 1.5 or puv[:, 0].min() < -0.5 else puv[:, 0], 0, 1)
v = np.clip(puv[:, 1] % 1.0 if puv[:, 1].max() > 1.5 or puv[:, 1].min() < -0.5 else puv[:, 1], 0, 1)
fx = u * (W - 1); fy = v * (H - 1)
x0 = np.floor(fx).astype(np.int64); y0 = np.floor(fy).astype(np.int64)
x1 = np.minimum(x0 + 1, W - 1); y1 = np.minimum(y0 + 1, H - 1)
tx = (fx - x0)[:, None]; ty = (fy - y0)[:, None]
col = (px[y0, x0] * (1 - tx) * (1 - ty) + px[y0, x1] * tx * (1 - ty)
       + px[y1, x0] * (1 - tx) * ty + px[y1, x1] * tx * ty)
col = np.clip(col, 0.0, 1.0)
mean_col = col[sel].mean(0)
col[~sel] = mean_col

vol = np.zeros((C, C, C, 4), dtype=np.uint8)  # [k][j][i] -> x fastest
vol[..., :3] = np.round(col.reshape(C, C, C, 3) * 255.0).astype(np.uint8)
vol[..., 3] = 255
(OUT / "dent_color_rgba8_192.bin").write_bytes(vol.tobytes())

near = dist.reshape(C, C, C)
meta = {
    "format": "dent_color_rgba8_v1", "band_density_cells": BAND, "band_voxels": int(sel.sum()),
    "grid_l": C,
    "dtype": "uint8_rgba",
    "order": "three_data3d_xyz_x_fastest",
    "colorspace": "srgb_encoded_albedo",
    "origin": [bk.ORIGIN] * 3,
    "span": [bk.SPAN] * 3,
    "byte_length": C ** 3 * 4,
    "source_glb": str(bk.GLB),
    "texture": {"name": img.name, "w": W, "h": H, "mean_rgb": [round(float(m), 4) for m in px.reshape(-1, 3).mean(0)]},
    "baked_mean_rgb_near_surface": [round(float(m), 4) for m in col[(dist < 0.02) & sel].mean(0)] if ((dist < 0.02) & sel).any() else None,
    "note": "Display-only colour. Never read by physics. Nearest-surface colour; whole volume filled so trilinear sampling never fades to black.",
    "elapsed_sec": round(time.perf_counter() - t0, 1),
}
(OUT / "color_meta_192.json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
print("COLOR_DONE", json.dumps(meta, indent=2))
