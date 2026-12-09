#!/usr/bin/env python3
"""Dent Rock V2.3 — angular geological sculpt on V2.2 volumetric foundation.

Preserves V2 / V2.1 / V2.2. Writes only:
  Dent_Rock_V2_3_Development.blend
  exports/Dent_Rock_V2_3_Visual.glb
  v2_3_review/*

Run:
  blender.exe --background --python build_v2_3_angular_sculpt.py
"""
from __future__ import annotations

import json
import math
import subprocess
from pathlib import Path

import bpy
import bmesh
import numpy as np
from mathutils import Vector, Matrix, noise

ROOT = Path(__file__).resolve().parent
PREVIEW = ROOT.parent
REF = PREVIEW / "references" / "approved-rock-reference.png"
V22_BLEND = ROOT / "Dent_Rock_V2_2_Development.blend"
OUT_BLEND = ROOT / "Dent_Rock_V2_3_Development.blend"
NPZ = ROOT / "v2_build" / "silhouette_data.npz"
REVIEW = ROOT / "v2_3_review"
EXPORT = ROOT / "exports"
GLB = EXPORT / "Dent_Rock_V2_3_Visual.glb"

PRESERVE = [
    ROOT / "Dent_Rock_V2_Development.blend",
    EXPORT / "Dent_Rock_V2_Visual.glb",
    ROOT / "Dent_Rock_V2_1_Development.blend",
    EXPORT / "Dent_Rock_V2_1_Visual.glb",
    V22_BLEND,
    EXPORT / "Dent_Rock_V2_2_Visual.glb",
]


def log(m: str) -> None:
    print(f"[v2.3] {m}", flush=True)


def load_v22() -> bpy.types.Object:
    bpy.ops.wm.open_mainfile(filepath=str(V22_BLEND))
    # Find rock mesh
    obj = None
    for o in bpy.data.objects:
        if o.type == "MESH" and ("ROCK" in o.name.upper() or o.name.startswith("Mesh")):
            if obj is None or len(o.data.vertices) > len(obj.data.vertices):
                obj = o
    if obj is None:
        meshes = [o for o in bpy.data.objects if o.type == "MESH"]
        if not meshes:
            raise RuntimeError("No mesh in V2.2 blend")
        obj = max(meshes, key=lambda o: len(o.data.vertices))
    obj.name = "ROCK_V2_3"
    # Remove other ROCK leftovers
    for o in list(bpy.data.objects):
        if o != obj and o.type == "MESH" and "ROCK" in o.name.upper() and "V2_3" not in o.name:
            bpy.data.objects.remove(o, do_unlink=True)
    # Hide guides
    for name in ("REF_Front_RenderPlate", "REF_Front_Approved_Rock", "GUIDE_Ground_Plane"):
        o = bpy.data.objects.get(name)
        if o:
            o.hide_render = True
    world = bpy.context.scene.world
    if world and world.node_tree:
        for n in world.node_tree.nodes:
            if n.type == "BACKGROUND":
                n.inputs[0].default_value = (0.01, 0.01, 0.012, 1)
                n.inputs[1].default_value = 0.35
    sc = bpy.context.scene
    sc.render.engine = "BLENDER_EEVEE"
    sc.render.resolution_percentage = 100
    if hasattr(sc.eevee, "taa_render_samples"):
        sc.eevee.taa_render_samples = 24
    log(f"loaded {obj.name} verts={len(obj.data.vertices)}")
    return obj


def densify(obj: bpy.types.Object, voxel: float = 0.018) -> None:
    bpy.context.view_layer.objects.active = obj
    obj.select_set(True)
    mod = obj.modifiers.new("V23_Dense", "REMESH")
    mod.mode = "VOXEL"
    mod.voxel_size = voxel
    mod.use_smooth_shade = False
    bpy.ops.object.modifier_apply(modifier=mod.name)
    for p in obj.data.polygons:
        p.use_smooth = False
    log(f"densify verts={len(obj.data.vertices)}")


def angular_sculpt(obj: bpy.types.Object, data) -> None:
    """Hard reshape: peak to upper-right, angular planes, carved crevices."""
    world_w = float(data["world_w"])
    world_h = float(data["world_h"])
    peak_rel_x = float(data["peak_rel_x"])  # ~0.86
    peak_x = (peak_rel_x - 0.5) * world_w
    lum = np.asarray(data["lum"], dtype=np.float32)
    rock = np.asarray(data["rock"], dtype=bool)
    height = np.asarray(data["height"], dtype=np.float32)
    bbox = [int(v) for v in np.asarray(data["bbox"])]
    xmin, ymin, xmax, ymax = bbox
    bw, bh = xmax - xmin + 1, ymax - ymin + 1

    # Formation centers (photo-guided)
    peak = Vector((peak_x, -0.85, 0.92 * world_h))
    center = Vector((0.02 * world_w, -0.45, 0.58 * world_h))
    left = Vector((-0.32 * world_w, -0.25, 0.45 * world_h))
    base = Vector((0.05 * world_w, -0.30, 0.22 * world_h))
    right_shoulder = Vector((0.28 * world_w, -0.55, 0.55 * world_h))

    bm = bmesh.new()
    bm.from_mesh(obj.data)
    bm.normal_update()
    bm.verts.ensure_lookup_table()

    # Pass A: redistribute mass — pull toward formations, shift peak right/up/rear
    for v in bm.verts:
        p = v.co.copy()
        # Weights by proximity to formation targets in XZ (+ mild Y)
        def w(target, rad):
            d = (Vector((p.x, p.y * 0.6, p.z)) - Vector((target.x, target.y * 0.6, target.z))).length
            return math.exp(-(d * d) / (2 * rad * rad))

        wp = w(peak, 0.45)
        wc = w(center, 0.40)
        wl = w(left, 0.38)
        wb = w(base, 0.50)
        wr = w(right_shoulder, 0.35)

        # Move peak region toward dominant peak locus (critical: not centered)
        if wp > 0.05:
            toward = peak - p
            v.co += toward * (0.22 * wp)
            # Lean: rear + right bias
            v.co.x += 0.04 * wp
            v.co.y -= 0.06 * wp
            v.co.z += 0.05 * wp

        # Inflate central interlocking mass slightly with irregularity
        if wc > 0.08:
            n = v.normal.normalized()
            nA = noise.noise(Vector((p.x * 3.1, p.y * 2.8, p.z * 3.0)))
            v.co += n * (0.035 * wc * (0.4 + abs(nA)))

        # Left secondary: lower, more broken outward
        if wl > 0.08:
            n = v.normal.normalized()
            nB = noise.noise(Vector((p.x * 4.0 + 1.5, p.y * 3.5, p.z * 3.8)))
            v.co += n * (0.03 * wl * math.copysign(1.0, nB))
            v.co.z -= 0.02 * wl  # keep left lower than peak

        # Broad base: flatten bottom, widen irregularly
        if wb > 0.1 and p.z < 0.35 * world_h:
            nC = noise.noise(Vector((p.x * 2.5, p.y * 2.2, 0.7)))
            v.co.z *= 0.92 + 0.06 * abs(nC)
            v.co.x += 0.025 * nC * wb

        if wr > 0.08:
            n = v.normal.normalized()
            v.co += n * (0.02 * wr)

    bm.normal_update()

    # Pass B: angular planar fracturing — large irregular planes, not uniform facets
    # Seed several fracture planes from noise + formation axes
    planes = []
    rng_seeds = [
        (peak, Vector((0.55, -0.35, 0.75)).normalized(), 0.04),
        (peak, Vector((0.15, -0.8, 0.4)).normalized(), 0.035),
        (center, Vector((-0.4, -0.3, 0.85)).normalized(), 0.045),
        (center, Vector((0.7, -0.5, 0.3)).normalized(), 0.04),
        (left, Vector((-0.6, -0.2, 0.5)).normalized(), 0.038),
        (left, Vector((0.2, -0.7, 0.55)).normalized(), 0.032),
        (base, Vector((0.1, -0.2, 1.0)).normalized(), 0.03),
        (base, Vector((0.8, -0.4, 0.2)).normalized(), 0.035),
        (right_shoulder, Vector((0.4, -0.75, 0.4)).normalized(), 0.036),
        (Vector((0, -0.5, 0.5 * world_h)), Vector((0.2, 1.0, 0.1)).normalized(), 0.028),
    ]
    for origin, normal, strength in rng_seeds:
        # Jitter plane orientation for natural irregularity
        j = noise.noise(Vector((origin.x * 2.1, origin.y * 2.1, origin.z * 2.1)))
        n = (normal + Vector((0.15 * j, 0.1 * j, -0.12 * j))).normalized()
        planes.append((origin, n, strength))

    for v in bm.verts:
        p = v.co
        nrm = v.normal.normalized()
        for origin, pn, strength in planes:
            # Distance to plane
            d = (p - origin).dot(pn)
            # Influence falloff in band around plane
            band = math.exp(-(d * d) / (2 * 0.12 * 0.12))
            # Only flatten if facing somewhat with plane (avoid opposite side)
            if nrm.dot(pn) < -0.15:
                continue
            # Push toward plane (angular face), with uneven strength
            irreg = 0.55 + 0.45 * abs(noise.noise(Vector((p.x * 6, p.y * 5, p.z * 5.5))))
            v.co -= pn * (d * strength * 8.0 * band * irreg)

    bm.normal_update()

    # Pass C: deep crevices from photo darkness + ridged carve
    for v in bm.verts:
        x, y, z = v.co.x, v.co.y, v.co.z
        n = v.normal.normalized()
        u = x / world_w + 0.5
        vv = 1.0 - z / max(world_h, 1e-6)
        px = int(min(max(xmin + u * (bw - 1), xmin), xmax))
        py = int(min(max(ymin + vv * (bh - 1), ymin), ymax))
        photo_in = 0.0
        if 0 <= py < rock.shape[0] and rock[py, px]:
            L = float(lum[py, px])
            h = float(height[py, px])
            crevice = max(0.0, 0.20 - L)
            # Carve into volume (along -normal), stronger on front hemisphere
            front = max(0.0, min(1.0, (y + 0.9) / 1.2))
            photo_in = -0.055 * crevice * (0.45 + 0.55 * front) * (0.7 + 0.3 * (1.0 - h))
        # Geological ridge carve (irregular, not repetitive)
        n1 = noise.noise(Vector((x * 2.2, y * 2.0, z * 2.3)))
        n2 = noise.noise(Vector((x * 5.5 + 3.0, y * 5.0, z * 4.8)))
        ridged = (1.0 - abs(n1)) ** 2
        carve = -0.022 * ridged * (0.5 + abs(n2)) if ridged > 0.55 else 0.012 * (ridged - 0.3)
        # Micro erosion
        micro = 0.004 * noise.noise(Vector((x * 11, y * 10, z * 9)))
        v.co += n * (photo_in + carve + micro)

    # Pass D: kill remaining roundness — amplify high-curvature corners asymmetrically
    bm.normal_update()
    for v in bm.verts:
        # Approximate: if normal varies from neighbor avg, sharpen
        if not v.link_edges:
            continue
        nbr_n = Vector((0, 0, 0))
        cnt = 0
        for e in v.link_edges:
            ov = e.other_vert(v)
            nbr_n += ov.normal
            cnt += 1
        if cnt == 0:
            continue
        nbr_n /= cnt
        sharp = (v.normal - nbr_n).length
        if sharp > 0.35:
            v.co += v.normal.normalized() * (0.012 * min(sharp, 1.2))

    # Ground plant
    zmin = min(v.co.z for v in bm.verts)
    for v in bm.verts:
        if v.co.z < zmin + 0.045:
            nG = noise.noise(Vector((v.co.x * 7, v.co.y * 7, 0.2)))
            v.co.z = zmin + 0.008 * abs(nG)
    for v in bm.verts:
        v.co.z -= zmin

    bm.to_mesh(obj.data)
    bm.free()
    obj.data.update()
    obj.location.z = 0
    log(f"angular sculpt verts={len(obj.data.vertices)}")


def silhouette_constrain(obj: bpy.types.Object, data, iterations: int = 4, pull: float = 0.78) -> None:
    """Stronger XZ pull to photo mask while keeping volumetric Y."""
    rock = np.asarray(data["rock"], dtype=bool)
    bbox = [int(v) for v in np.asarray(data["bbox"])]
    world_w = float(data["world_w"])
    world_h = float(data["world_h"])
    xmin, ymin, xmax, ymax = bbox
    bw, bh = xmax - xmin + 1, ymax - ymin + 1
    crop = rock[ymin : ymax + 1, xmin : xmax + 1]

    step = max(1, min(bw, bh) // 180)
    mh, mw = bh // step, bw // step
    mask_s = np.zeros((mh, mw), dtype=bool)
    for iy in range(mh):
        for ix in range(mw):
            block = crop[iy * step : (iy + 1) * step, ix * step : (ix + 1) * step]
            mask_s[iy, ix] = block.size > 0 and float(block.mean()) >= 0.28

    from collections import deque

    nearest = np.full((mh, mw, 2), -1, dtype=np.int32)
    q = deque()
    for iy in range(mh):
        for ix in range(mw):
            if mask_s[iy, ix]:
                nearest[iy, ix] = (ix, iy)
                q.append((ix, iy))
    while q:
        ix, iy = q.popleft()
        for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            jx, jy = ix + dx, iy + dy
            if 0 <= jx < mw and 0 <= jy < mh and nearest[jy, jx, 0] < 0:
                nearest[jy, jx] = nearest[iy, ix]
                q.append((jx, jy))

    # Also: expand thin regions — if inside but near empty, allow slight outward for teeth
    # (skip for stability; pull-only for outside)

    def world_to_cell(x, z):
        u = x / world_w + 0.5
        v = 1.0 - z / max(world_h, 1e-6)
        return int(np.clip(u * (mw - 1), 0, mw - 1)), int(np.clip(v * (mh - 1), 0, mh - 1))

    def cell_to_world(ix, iy):
        u = (ix + 0.5) / mw
        v = (iy + 0.5) / mh
        return (u - 0.5) * world_w, (1.0 - v) * world_h

    bm = bmesh.new()
    bm.from_mesh(obj.data)
    for _ in range(iterations):
        for v in bm.verts:
            ix, iy = world_to_cell(v.co.x, v.co.z)
            if mask_s[iy, ix]:
                continue
            nix, niy = int(nearest[iy, ix, 0]), int(nearest[iy, ix, 1])
            if nix < 0:
                continue
            nx, nz = cell_to_world(nix, niy)
            v.co.x = pull * nx + (1 - pull) * v.co.x
            v.co.z = max(0.0, pull * nz + (1 - pull) * v.co.z)
    zmin = min(v.co.z for v in bm.verts)
    for v in bm.verts:
        v.co.z -= zmin
    bm.to_mesh(obj.data)
    bm.free()
    log("silhouette constrain done")


def heal_and_validate(obj: bpy.types.Object) -> dict:
    bpy.context.view_layer.objects.active = obj
    obj.select_set(True)

    # Remesh to close after sculpt
    mod = obj.modifiers.new("V23_Heal", "REMESH")
    mod.mode = "VOXEL"
    mod.voxel_size = 0.016
    mod.use_smooth_shade = False
    bpy.ops.object.modifier_apply(modifier=mod.name)

    bpy.ops.object.mode_set(mode="EDIT")
    bpy.ops.mesh.select_all(action="SELECT")
    bpy.ops.mesh.remove_doubles(threshold=0.0004)
    bpy.ops.mesh.dissolve_degenerate(threshold=0.0001)
    bpy.ops.mesh.normals_make_consistent(inside=False)
    bpy.ops.mesh.fill_holes(sides=8)
    bpy.ops.object.mode_set(mode="OBJECT")

    # Separate loose / keep largest
    bpy.ops.object.mode_set(mode="EDIT")
    bpy.ops.mesh.select_all(action="SELECT")
    bpy.ops.mesh.separate(type="LOOSE")
    bpy.ops.object.mode_set(mode="OBJECT")
    parts = [o for o in bpy.context.selected_objects if o.type == "MESH"]
    n_parts = len(parts)
    if n_parts > 1:
        parts = sorted(parts, key=lambda o: len(o.data.vertices), reverse=True)
        obj = parts[0]
        obj.name = "ROCK_V2_3"
        for p in parts[1:]:
            bpy.data.objects.remove(p, do_unlink=True)
        log(f"kept 1 of {n_parts} parts")

    # Second heal if still nonmanifold
    bm = bmesh.new()
    bm.from_mesh(obj.data)
    nonman = sum(1 for e in bm.edges if not e.is_manifold)
    bm.free()
    if nonman > 0:
        bpy.context.view_layer.objects.active = obj
        obj.select_set(True)
        mod = obj.modifiers.new("V23_Heal2", "REMESH")
        mod.mode = "VOXEL"
        mod.voxel_size = 0.014
        mod.use_smooth_shade = False
        bpy.ops.object.modifier_apply(modifier=mod.name)
        bpy.ops.object.mode_set(mode="EDIT")
        bpy.ops.mesh.select_all(action="SELECT")
        bpy.ops.mesh.remove_doubles(threshold=0.0003)
        bpy.ops.mesh.normals_make_consistent(inside=False)
        bpy.ops.object.mode_set(mode="OBJECT")

    bm = bmesh.new()
    bm.from_mesh(obj.data)
    nonman = sum(1 for e in bm.edges if not e.is_manifold)
    zero_area = sum(1 for f in bm.faces if f.calc_area() < 1e-10)
    wall_like = 0
    for f in bm.faces:
        verts = [v.co for v in f.verts]
        dx = max(v.x for v in verts) - min(v.x for v in verts)
        dy = max(v.y for v in verts) - min(v.y for v in verts)
        dz = max(v.z for v in verts) - min(v.z for v in verts)
        if dy > 0.2 and f.calc_area() > 0.003 and (dx < 0.04 or dz < 0.04):
            wall_like += 1
    from collections import Counter

    fc = Counter(len(e.link_faces) for e in bm.edges)
    bm.free()

    for p in obj.data.polygons:
        p.use_smooth = False

    deps = bpy.context.evaluated_depsgraph_get()
    eo = obj.evaluated_get(deps)
    bb = [eo.matrix_world @ Vector(c) for c in eo.bound_box]
    info = {
        "verts": len(obj.data.vertices),
        "faces": len(obj.data.polygons),
        "nonmanifold_edges": nonman,
        "zero_area_faces": zero_area,
        "wall_like_streak_faces": wall_like,
        "parts_before_keep": n_parts,
        "edge_face_hist": {str(k): int(v) for k, v in sorted(fc.items())},
        "bounds_x": [min(v.x for v in bb), max(v.x for v in bb)],
        "bounds_y": [min(v.y for v in bb), max(v.y for v in bb)],
        "bounds_z": [min(v.z for v in bb), max(v.z for v in bb)],
    }
    log(f"validate {info}")
    return info, obj


def clay_mat():
    mat = bpy.data.materials.get("MAT_V23_Clay")
    if mat is None:
        mat = bpy.data.materials.new("MAT_V23_Clay")
        mat.use_nodes = True
        bsdf = mat.node_tree.nodes.get("Principled BSDF")
        if bsdf:
            bsdf.inputs["Base Color"].default_value = (0.40, 0.40, 0.42, 1)
            bsdf.inputs["Roughness"].default_value = 0.93
    return mat


def setup_lights():
    for nm, loc, en in (
        ("V23_Key", (2.5, -3.3, 3.5), 210),
        ("V23_Fill", (-2.8, -1.7, 2.0), 50),
        ("V23_Rim", (0.3, 3.3, 2.1), 75),
    ):
        if bpy.data.objects.get(nm):
            continue
        ld = bpy.data.lights.new(nm, type="AREA")
        ld.energy = en
        ld.size = 2.4
        lo = bpy.data.objects.new(nm, ld)
        lo.location = loc
        bpy.context.scene.collection.objects.link(lo)
        lo.rotation_euler = (Vector((0, 0, 0.4)) - Vector(loc)).to_track_quat("-Z", "Y").to_euler()


def orbit_cam(name, loc, target):
    cd = bpy.data.cameras.get(name) or bpy.data.cameras.new(name)
    cd.type = "PERSP"
    cd.lens = 50
    cam = bpy.data.objects.get(name)
    if cam is None:
        cam = bpy.data.objects.new(name, cd)
        bpy.context.scene.collection.objects.link(cam)
    cam.data = cd
    cam.location = loc
    cam.rotation_euler = (Vector(target) - Vector(loc)).to_track_quat("-Z", "Y").to_euler()
    return cam


def render(cam, path, res=(1280, 720)):
    sc = bpy.context.scene
    sc.camera = cam
    sc.render.resolution_x, sc.render.resolution_y = res
    sc.render.resolution_percentage = 100
    sc.render.film_transparent = False
    sc.render.image_settings.file_format = "PNG"
    sc.render.filepath = str(path)
    bpy.ops.render.render(write_still=True)
    log(f"render {path.name}")


def render_true_front(obj):
    orig = tuple(obj.rotation_euler)
    obj.rotation_euler = (math.radians(90), 0, 0)
    bpy.context.view_layer.update()
    deps = bpy.context.evaluated_depsgraph_get()
    eo = obj.evaluated_get(deps)
    bb = [eo.matrix_world @ Vector(c) for c in eo.bound_box]
    xs, ys, zs = [v.x for v in bb], [v.y for v in bb], [v.z for v in bb]
    cx = 0.5 * (min(xs) + max(xs))
    cy = 0.5 * (min(ys) + max(ys))
    cd = bpy.data.cameras.get("CAM_V23_TrueFront") or bpy.data.cameras.new("CAM_V23_TrueFront")
    cd.type = "ORTHO"
    cd.ortho_scale = max(max(xs) - min(xs), (max(ys) - min(ys)) * (1024 / 607)) * 1.03
    cam = bpy.data.objects.get("CAM_V23_TrueFront")
    if cam is None:
        cam = bpy.data.objects.new("CAM_V23_TrueFront", cd)
        bpy.context.scene.collection.objects.link(cam)
    cam.data = cd
    cam.location = (cx, cy, max(zs) + 5)
    cam.rotation_euler = (0, 0, 0)

    mat_e = bpy.data.materials.get("MAT_V23_Sil")
    if mat_e is None:
        mat_e = bpy.data.materials.new("MAT_V23_Sil")
        mat_e.use_nodes = True
        nt = mat_e.node_tree
        nt.nodes.clear()
        out = nt.nodes.new("ShaderNodeOutputMaterial")
        em = nt.nodes.new("ShaderNodeEmission")
        em.inputs[0].default_value = (1, 1, 1, 1)
        nt.links.new(em.outputs[0], out.inputs[0])
    mat_e.use_backface_culling = False
    obj.data.materials.clear()
    obj.data.materials.append(mat_e)
    render(cam, REVIEW / "front_sil.png", (1024, 607))
    obj.data.materials.clear()
    obj.data.materials.append(clay_mat())
    render(cam, REVIEW / "front_clay.png", (1024, 607))
    obj.rotation_euler = orig
    bpy.context.view_layer.update()


def main() -> int:
    REVIEW.mkdir(parents=True, exist_ok=True)
    EXPORT.mkdir(parents=True, exist_ok=True)
    stamps = {str(p): p.stat().st_mtime for p in PRESERVE if p.is_file()}

    data = np.load(NPZ)
    obj = load_v22()
    setup_lights()
    densify(obj, voxel=0.018)
    angular_sculpt(obj, data)
    silhouette_constrain(obj, data, iterations=4, pull=0.80)
    # Light angular pass again after constrain (restore planes without breaking outline)
    angular_sculpt(obj, data)
    silhouette_constrain(obj, data, iterations=2, pull=0.72)
    info, obj = heal_and_validate(obj)

    # If nonmanifold still > 0, one more remesh
    if info["nonmanifold_edges"] > 0:
        bpy.context.view_layer.objects.active = obj
        mod = obj.modifiers.new("V23_FinalManifold", "REMESH")
        mod.mode = "VOXEL"
        mod.voxel_size = 0.012
        mod.use_smooth_shade = False
        bpy.ops.object.modifier_apply(modifier=mod.name)
        bpy.ops.object.mode_set(mode="EDIT")
        bpy.ops.mesh.select_all(action="SELECT")
        bpy.ops.mesh.remove_doubles(threshold=0.00025)
        bpy.ops.mesh.normals_make_consistent(inside=False)
        bpy.ops.object.mode_set(mode="OBJECT")
        info, obj = heal_and_validate(obj)

    obj.data.materials.clear()
    obj.data.materials.append(clay_mat())
    render_true_front(obj)

    subprocess.check_call(
        [
            "python",
            str(ROOT / "orient_front_helper.py"),
            str(REVIEW / "front_sil.png"),
            str(REVIEW / "front_clay.png"),
            str(REF),
            str(ROOT / "v2_build" / "sil_mask.png"),
            str(REVIEW),
            str(REVIEW / "silhouette_metrics.json"),
        ]
    )
    metrics = json.loads((REVIEW / "silhouette_metrics.json").read_text(encoding="utf-8"))
    log(f"IoU={metrics.get('iou')} peak={metrics.get('model_moments', {}).get('peak_x')}")

    deps = bpy.context.evaluated_depsgraph_get()
    eo = obj.evaluated_get(deps)
    bb = [eo.matrix_world @ Vector(c) for c in eo.bound_box]
    target = Vector(
        (
            0.5 * (min(v.x for v in bb) + max(v.x for v in bb)),
            0.5 * (min(v.y for v in bb) + max(v.y for v in bb)),
            0.5 * (min(v.z for v in bb) + max(v.z for v in bb)),
        )
    )
    r = 3.5
    for fname, loc in {
        "rear_clay.png": (target.x, target.y - r, target.z + 0.25),
        "left_clay.png": (target.x - r, target.y, target.z + 0.3),
        "right_clay.png": (target.x + r, target.y, target.z + 0.3),
        "three_quarter_a_clay.png": (target.x + r * 0.75, target.y + r * 0.75, target.z + 0.5),
        "three_quarter_b_clay.png": (target.x - r * 0.7, target.y + r * 0.8, target.z + 0.45),
        "top_clay.png": (target.x, target.y - 0.15, target.z + r * 1.05),
        "bottom_clay.png": (target.x, target.y - 0.15, target.z - r * 0.85),
    }.items():
        render(orbit_cam(f"CAM_{fname}", loc, target), REVIEW / fname, (1280, 720))

    for i in range(12):
        ang = i * (2 * math.pi / 12)
        loc = (target.x + r * math.sin(ang), target.y + r * math.cos(ang), target.z + 0.35)
        render(orbit_cam(f"CAM_TT{i:02d}", loc, target), REVIEW / f"turntable_{i:02d}.png", (960, 540))

    bpy.ops.object.select_all(action="DESELECT")
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj
    bpy.ops.export_scene.gltf(
        filepath=str(GLB),
        use_selection=True,
        export_format="GLB",
        export_apply=True,
        export_materials="EXPORT",
        export_yup=True,
    )
    bpy.ops.wm.save_as_mainfile(filepath=str(OUT_BLEND))

    for p, mt in stamps.items():
        assert abs(Path(p).stat().st_mtime - mt) < 0.01, f"Preserved file modified: {p}"

    report = {
        "status": "ready_for_founder_review_NOT_approved",
        "method": (
            "V2.2 volumetric base → densify → formation-guided angular sculpt "
            "(peak/center/left/base planes + photo crevice carve) → silhouette constrain → manifold remesh cleanup"
        ),
        "formations": [
            "dominant rear-right leaning peak (~0.86)",
            "central interlocking angular masses",
            "left secondary fractured formations",
            "broad irregular lower base",
            "photo-guided deep crevices carved into volume",
        ],
        "silhouette_metrics": metrics,
        "baselines": {"v2_iou": 0.3084, "v21_iou": 0.8205, "v22_iou": 0.4989},
        "mesh": info,
        "blend": str(OUT_BLEND),
        "glb": str(GLB),
        "glb_bytes": GLB.stat().st_size if GLB.is_file() else 0,
        "preserved": ["V2", "V2.1", "V2.2"],
        "materials": "neutral clay only",
        "physics": "untouched",
    }
    (REVIEW / "v2_3_report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    (REVIEW / "v2_3_report.txt").write_text(json.dumps(report, indent=2), encoding="utf-8")
    log(f"DONE iou={metrics.get('iou')} nonman={info.get('nonmanifold_edges')} peak={metrics.get('model_moments', {}).get('peak_x')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
