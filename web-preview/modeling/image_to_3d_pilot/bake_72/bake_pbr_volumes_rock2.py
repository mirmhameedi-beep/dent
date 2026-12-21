"""Bake rock 2's original 4096 PBR maps into display-only 192^3 volumes.

blender -b --python bake_pbr_volumes_rock2.py

Uses the unremeshed Tripo mesh (same fit as the density bake). For each shell voxel,
find the nearest surface point, interpolate UV / tangent frame, and sample:
  - base colour (sRGB)           -> dent_color_rgba8.bin
  - normal map + roughness       -> dent_normal_rgba8.bin  (world normal xyz, roughness a)

Physics never reads these volumes. The visible / hittable surface stays the 72^3 ISO.
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import bpy
import numpy as np
from mathutils import Vector
from mathutils.bvhtree import BVHTree

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import bake_mesh_to_density72_rock2 as bk  # noqa: E402

C = 192
BAND = 3
OUT = HERE / "out_rock2"
MESH = HERE.parents[2] / "static" / "mesh"
t0 = time.perf_counter()


def _image_pixels(img, non_color: bool) -> np.ndarray:
    img.colorspace_settings.name = "Non-Color" if non_color else "sRGB"
    w, h = img.size
    px = np.empty(w * h * 4, dtype=np.float32)
    img.pixels.foreach_get(px)
    return px.reshape(h, w, 4)


def _bilinear(px: np.ndarray, u: np.ndarray, v: np.ndarray) -> np.ndarray:
    h, w = px.shape[:2]
    fx = np.clip(u, 0.0, 1.0) * (w - 1)
    fy = np.clip(v, 0.0, 1.0) * (h - 1)
    x0 = np.floor(fx).astype(np.int64)
    y0 = np.floor(fy).astype(np.int64)
    x1 = np.minimum(x0 + 1, w - 1)
    y1 = np.minimum(y0 + 1, h - 1)
    tx = (fx - x0)[:, None]
    ty = (fy - y0)[:, None]
    return (
        px[y0, x0] * (1.0 - tx) * (1.0 - ty)
        + px[y0, x1] * tx * (1.0 - ty)
        + px[y1, x0] * (1.0 - tx) * ty
        + px[y1, x1] * tx * ty
    )


def _find_maps(obj):
    mat = obj.active_material or obj.data.materials[0]
    albedo = normal = orm = None
    for node in mat.node_tree.nodes:
        if node.type != "TEX_IMAGE" or node.image is None:
            continue
        for link in mat.node_tree.links:
            if link.from_node != node:
                continue
            sock = link.to_socket.name
            if sock == "Base Color":
                albedo = node.image
            elif sock == "Normal":
                normal = node.image
            elif sock in {"Metallic", "Roughness"}:
                orm = node.image
            # glTF importer often routes ORM through Separate Color
            elif link.to_node.type == "SEPARATE_COLOR":
                orm = node.image
            elif link.to_node.type == "NORMAL_MAP":
                normal = node.image
    if albedo is None:
        raise RuntimeError("no base colour image")
    if normal is None or orm is None:
        # Fallback: match by Tripo image names
        for img in bpy.data.images:
            name = img.name.lower()
            if normal is None and "normal" in name:
                normal = img
            if orm is None and ("orm" in name or "metal" in name or "rough" in name):
                orm = img
    if normal is None or orm is None:
        raise RuntimeError(f"missing PBR maps normal={normal} orm={orm}")
    return albedo, normal, orm


# ---- import + identical fit transform as the density bake (NO remesh) ----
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
obj.location.z -= min(v.z for v in coords)
bpy.ops.object.transform_apply(location=True, rotation=False, scale=False)

coords = [obj.matrix_world @ Vector(c) for c in obj.bound_box]
xs = [v.x for v in coords]
ys = [v.y for v in coords]
zs = [v.z for v in coords]
size = Vector((max(xs) - min(xs), max(ys) - min(ys), max(zs) - min(zs)))
remapped = Vector((size.x, size.z, size.y))
scale = bk.FIT_SPAN / max(remapped.x, remapped.y, remapped.z)
obj.scale = (scale, scale, scale)
bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)

coords = [obj.matrix_world @ Vector(c) for c in obj.bound_box]
xs = [v.x for v in coords]
ys = [v.y for v in coords]
zs = [v.z for v in coords]
cx = 0.5 * (min(xs) + max(xs))
cy = 0.5 * (min(ys) + max(ys))
target_zmin = bk.ORIGIN + bk.PAD_CELLS * bk.CS
obj.location -= Vector((cx, cy, min(zs) - target_zmin))
bpy.ops.object.transform_apply(location=True, rotation=False, scale=False)

me = obj.data
print(
    "FIT_BOUNDS_NO_REMESH",
    [
        round(v, 4)
        for v in (
            min(v.co.x for v in me.vertices),
            max(v.co.x for v in me.vertices),
            min(v.co.y for v in me.vertices),
            max(v.co.y for v in me.vertices),
            min(v.co.z for v in me.vertices),
            max(v.co.z for v in me.vertices),
        )
    ],
    "polys",
    len(me.polygons),
    flush=True,
)
assert all(p.loop_total == 3 for p in list(me.polygons)[:2000]), "expected triangles"

albedo_img, normal_img, orm_img = _find_maps(obj)
print("MAPS", albedo_img.name, tuple(albedo_img.size), normal_img.name, tuple(normal_img.size), orm_img.name, tuple(orm_img.size), flush=True)
albedo_px = _image_pixels(albedo_img, non_color=False)[:, :, :3]
normal_px = _image_pixels(normal_img, non_color=True)[:, :, :3]
orm_px = _image_pixels(orm_img, non_color=True)

uv_layer = me.uv_layers.active
me.calc_tangents(uvmap=uv_layer.name)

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
vn = np.empty(len(me.vertices) * 3, dtype=np.float32)
me.vertices.foreach_get("normal", vn)
vn = vn.reshape(-1, 3)
lt = np.empty(len(me.loops) * 3, dtype=np.float32)
me.loops.foreach_get("tangent", lt)
lt = lt.reshape(-1, 3)
lsign = np.empty(len(me.loops), dtype=np.float32)
me.loops.foreach_get("bitangent_sign", lsign)

deps = bpy.context.evaluated_depsgraph_get()
bvh = BVHTree.FromObject(obj.evaluated_get(deps), deps)
print("BVH ready", round(time.perf_counter() - t0, 1), "s", flush=True)

dens = np.fromfile(MESH / "dent_density_f32.bin", dtype="<f4")
if dens.size != 72 ** 3:
    raise RuntimeError(f"density size {dens.size}")
dens72 = dens.reshape(72, 72, 72)  # [k][j][i], i fastest
iso72 = dens72 >= bk.DENS_ISO


def _dil(a):
    p = np.pad(a, 1)
    o = np.zeros_like(a)
    for di in (-1, 0, 1):
        for dj in (-1, 0, 1):
            for dk in (-1, 0, 1):
                o |= p[1 + di : 1 + di + a.shape[0], 1 + dj : 1 + dj + a.shape[1], 1 + dk : 1 + dk + a.shape[2]]
    return o


outer = iso72.copy()
inner = ~iso72
for _ in range(BAND):
    outer = _dil(outer)
    inner = _dil(inner)
band72 = outer & inner  # [k][j][i], matching density bytes (i fastest)
idx72 = np.minimum(71, ((np.arange(C) + 0.5) * 72.0 / C).astype(int))
band_kji = band72[np.ix_(idx72, idx72, idx72)]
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
                hit = bvh.find_nearest(Vector((x, z, y)))  # physics (x,y,z) -> blender (x,z,y)
                locs[n] = hit[0]
                polys[n] = hit[2]
                dist[n] = hit[3]
                sel[n] = True
            n += 1
    if (k + 1) % 16 == 0:
        print(f"QUERY {k+1}/{C} {time.perf_counter()-t0:.0f}s", flush=True)

polys_s = np.where(sel, polys, 0)
ls = loop_start[polys_s]
i0 = loop_vert[ls]
i1 = loop_vert[ls + 1]
i2 = loop_vert[ls + 2]
v0 = vco[i0]
v1 = vco[i1]
v2 = vco[i2]
e0 = v1 - v0
e1 = v2 - v0
e2 = locs - v0
d00 = (e0 * e0).sum(1)
d01 = (e0 * e1).sum(1)
d11 = (e1 * e1).sum(1)
d20 = (e2 * e0).sum(1)
d21 = (e2 * e1).sum(1)
den = d00 * d11 - d01 * d01
den = np.where(np.abs(den) < 1e-20, 1e-20, den)
bv = (d11 * d20 - d01 * d21) / den
bw = (d00 * d21 - d01 * d20) / den
bu = 1.0 - bv - bw
puv = bu[:, None] * uv[ls] + bv[:, None] * uv[ls + 1] + bw[:, None] * uv[ls + 2]
u = np.clip(puv[:, 0] % 1.0 if puv[:, 0].max() > 1.5 or puv[:, 0].min() < -0.5 else puv[:, 0], 0, 1)
v = np.clip(puv[:, 1] % 1.0 if puv[:, 1].max() > 1.5 or puv[:, 1].min() < -0.5 else puv[:, 1], 0, 1)

col = np.clip(_bilinear(albedo_px, u, v), 0.0, 1.0)
mean_col = col[sel].mean(0)
col[~sel] = mean_col

# Tangent frame in Blender space, then perturb by the original normal map.
nb = bu[:, None] * vn[i0] + bv[:, None] * vn[i1] + bw[:, None] * vn[i2]
tb = bu[:, None] * lt[ls] + bv[:, None] * lt[ls + 1] + bw[:, None] * lt[ls + 2]
nb /= np.maximum(np.linalg.norm(nb, axis=1, keepdims=True), 1e-8)
tb = tb - nb * (tb * nb).sum(1, keepdims=True)
tb /= np.maximum(np.linalg.norm(tb, axis=1, keepdims=True), 1e-8)
sign = bu * lsign[ls] + bv * lsign[ls + 1] + bw * lsign[ls + 2]
bb = np.cross(nb, tb) * np.where(sign >= 0.0, 1.0, -1.0)[:, None]
nmap = _bilinear(normal_px, u, v) * 2.0 - 1.0
nmap /= np.maximum(np.linalg.norm(nmap, axis=1, keepdims=True), 1e-8)
n_bl = tb * nmap[:, 0:1] + bb * nmap[:, 1:2] + nb * nmap[:, 2:3]
n_bl /= np.maximum(np.linalg.norm(n_bl, axis=1, keepdims=True), 1e-8)
# Blender (x,y,z) -> physics (x, z, y)
n_phys = np.stack([n_bl[:, 0], n_bl[:, 2], n_bl[:, 1]], axis=1)
n_phys[~sel] = np.array([0.0, 1.0, 0.0], dtype=np.float32)

rough = np.clip(_bilinear(orm_px, u, v)[:, 1], 0.0, 1.0)  # glTF ORM: G = roughness
mean_rough = float(rough[sel].mean())
rough[~sel] = mean_rough

OUT.mkdir(parents=True, exist_ok=True)
color_vol = np.zeros((C, C, C, 4), dtype=np.uint8)
color_vol[..., :3] = np.round(col.reshape(C, C, C, 3) * 255.0).astype(np.uint8)
color_vol[..., 3] = 255
nrm_vol = np.zeros((C, C, C, 4), dtype=np.uint8)
nrm_vol[..., :3] = np.round((n_phys.reshape(C, C, C, 3) * 0.5 + 0.5) * 255.0).astype(np.uint8)
nrm_vol[..., 3] = np.round(rough.reshape(C, C, C) * 255.0).astype(np.uint8)

color_bytes = color_vol.tobytes()
nrm_bytes = nrm_vol.tobytes()
(OUT / "dent_color_rgba8.bin").write_bytes(color_bytes)
(OUT / "dent_normal_rgba8.bin").write_bytes(nrm_bytes)
MESH.mkdir(parents=True, exist_ok=True)
(MESH / "dent_color_rgba8.bin").write_bytes(color_bytes)
(MESH / "dent_normal_rgba8.bin").write_bytes(nrm_bytes)

near = (dist < 0.02) & sel
color_meta = {
    "format": "dent_color_rgba8_v1",
    "band_density_cells": BAND,
    "band_voxels": int(sel.sum()),
    "grid_l": C,
    "dtype": "uint8_rgba",
    "order": "three_data3d_xyz_x_fastest",
    "colorspace": "srgb_encoded_albedo",
    "origin": [bk.ORIGIN] * 3,
    "span": [bk.SPAN] * 3,
    "byte_length": C ** 3 * 4,
    "source_glb": "web-preview/modeling/current_rock/dent_rock.glb",
    "texture": {
        "name": albedo_img.name,
        "w": int(albedo_img.size[0]),
        "h": int(albedo_img.size[1]),
        "mean_rgb": [round(float(m), 4) for m in albedo_px.reshape(-1, 3).mean(0)],
    },
    "baked_mean_rgb_near_surface": [round(float(m), 4) for m in col[near].mean(0)] if near.any() else None,
    "note": "Display-only colour from the original 4096 Tripo albedo. Never read by physics. Nearest-surface sample; whole volume filled so trilinear sampling never fades to black.",
    "elapsed_sec": round(time.perf_counter() - t0, 1),
}
normal_meta = {
    "format": "dent_normal_rgba8_v1",
    "band_density_cells": BAND,
    "band_voxels": int(sel.sum()),
    "grid_l": C,
    "dtype": "uint8_rgba",
    "order": "three_data3d_xyz_x_fastest",
    "channels": "rgb=world_normal_physics_xyz_encoded, a=roughness",
    "origin": [bk.ORIGIN] * 3,
    "span": [bk.SPAN] * 3,
    "byte_length": C ** 3 * 4,
    "source_glb": "web-preview/modeling/current_rock/dent_rock.glb",
    "normal_texture": {"name": normal_img.name, "w": int(normal_img.size[0]), "h": int(normal_img.size[1])},
    "orm_texture": {"name": orm_img.name, "w": int(orm_img.size[0]), "h": int(orm_img.size[1])},
    "baked_mean_roughness_near_surface": round(float(rough[near].mean()), 4) if near.any() else None,
    "note": "Display-only world normals and roughness from the original Tripo maps. Never read by physics. Shading only; hit surface remains ISO=120.",
    "elapsed_sec": round(time.perf_counter() - t0, 1),
}
for dest in (OUT, MESH):
    (dest / "color_meta.json").write_text(json.dumps(color_meta, indent=2) + "\n", encoding="utf-8")
    (dest / "normal_meta.json").write_text(json.dumps(normal_meta, indent=2) + "\n", encoding="utf-8")
print("PBR_DONE", json.dumps({"color": color_meta, "normal": normal_meta}, indent=2), flush=True)
