#!/usr/bin/env python3
"""Dent Rock V2.2 — genuine volumetric construction (no silhouette extrusion).

Preserves V2 and V2.1 artifacts. Writes only:
  Dent_Rock_V2_2_Development.blend
  exports/Dent_Rock_V2_2_Visual.glb
  v2_2_review/*

Method:
  1. Overlapping metaball geological masses from photo structure
  2. Convert + voxel remesh → closed manifold volume
  3. Normal-space fracture displace (not Y-column walls)
  4. Soft XZ silhouette constraint from approved mask
  5. Neutral clay multi-view review

Run:
  blender.exe --background --python build_v2_2_volumetric.py
"""
from __future__ import annotations

import json
import math
import subprocess
from pathlib import Path

import bpy
import bmesh
import numpy as np
from mathutils import Vector, noise

ROOT = Path(__file__).resolve().parent
PREVIEW = ROOT.parent
REF = PREVIEW / "references" / "approved-rock-reference.png"
SRC = ROOT / "Dent_Rock_Sculpt.blend"
OUT_BLEND = ROOT / "Dent_Rock_V2_2_Development.blend"
NPZ = ROOT / "v2_build" / "silhouette_data.npz"
REVIEW = ROOT / "v2_2_review"
EXPORT = ROOT / "exports"
GLB = EXPORT / "Dent_Rock_V2_2_Visual.glb"

# Must not touch:
V2_BLEND = ROOT / "Dent_Rock_V2_Development.blend"
V2_GLB = EXPORT / "Dent_Rock_V2_Visual.glb"
V21_BLEND = ROOT / "Dent_Rock_V2_1_Development.blend"
V21_GLB = EXPORT / "Dent_Rock_V2_1_Visual.glb"


def log(m: str) -> None:
    print(f"[v2.2] {m}", flush=True)


def setup_scene() -> None:
    if SRC.is_file():
        bpy.ops.wm.open_mainfile(filepath=str(SRC))
    else:
        bpy.ops.wm.read_factory_settings(use_empty=True)
    for name in list(bpy.data.objects.keys()):
        if name.startswith("ROCK_V2") or name.startswith("MBALL_V22") or name.startswith("V22_"):
            bpy.data.objects.remove(bpy.data.objects[name], do_unlink=True)
    for name in ("REF_Front_RenderPlate", "REF_Front_Approved_Rock", "GUIDE_Ground_Plane"):
        o = bpy.data.objects.get(name)
        if o:
            o.hide_render = True
    world = bpy.context.scene.world
    if world and world.node_tree:
        for n in world.node_tree.nodes:
            if n.type == "BACKGROUND":
                n.inputs[0].default_value = (0.01, 0.01, 0.012, 1)
                n.inputs[1].default_value = 0.4
    sc = bpy.context.scene
    sc.render.engine = "BLENDER_EEVEE"
    sc.render.resolution_percentage = 100
    if hasattr(sc.eevee, "taa_render_samples"):
        sc.eevee.taa_render_samples = 24
    # Lights
    for nm, loc, en, size in (
        ("V22_Key", (2.4, -3.2, 3.4), 200, 2.4),
        ("V22_Fill", (-2.8, -1.6, 2.0), 55, 3.2),
        ("V22_Rim", (0.4, 3.4, 2.2), 80, 2.0),
    ):
        if bpy.data.objects.get(nm):
            continue
        ld = bpy.data.lights.new(nm, type="AREA")
        ld.energy = en
        ld.size = size
        lo = bpy.data.objects.new(nm, ld)
        lo.location = loc
        bpy.context.scene.collection.objects.link(lo)
        lo.rotation_euler = (Vector((0, 0, 0.45)) - Vector(loc)).to_track_quat("-Z", "Y").to_euler()


def geo_col():
    col = bpy.data.collections.get("02_Geometry")
    if col is None:
        col = bpy.data.collections.new("02_Geometry")
        bpy.context.scene.collection.children.link(col)
    return col


def link_exclusive(obj, col):
    for c in list(obj.users_collection):
        c.objects.unlink(obj)
    col.objects.link(obj)


def add_mball(name: str, loc, radius: float, stiffness: float = 2.0) -> bpy.types.Object:
    """Add metaball element (BALL) contributing to one metaball object family."""
    # Blender metaballs: first creates object; subsequent with same family join
    bpy.ops.object.metaball_add(type="BALL", enter_editmode=False, location=loc)
    obj = bpy.context.active_object
    obj.name = name
    el = obj.data.elements[0]
    el.radius = radius
    el.stiffness = stiffness
    obj.data.resolution = 0.12
    obj.data.render_resolution = 0.08
    return obj


def build_metaball_masses(data) -> bpy.types.Object:
    """Place overlapping geological masses from photo structure — not an extrude."""
    world_w = float(data["world_w"])
    world_h = float(data["world_h"])
    peak_rel_x = float(data["peak_rel_x"])
    # Peak world X
    peak_x = (peak_rel_x - 0.5) * world_w

    # Clear any leftover
    for o in list(bpy.data.objects):
        if o.type == "META" or o.name.startswith("MBALL_V22"):
            bpy.data.objects.remove(o, do_unlink=True)

    # Primary metaball object — subsequent balls with same data name join family via ops
    # Use one META object and add elements manually for control
    mb_data = bpy.data.metaballs.new("ROCK_V22_Meta")
    mb_data.resolution = 0.06
    mb_data.render_resolution = 0.05
    mb_obj = bpy.data.objects.new("ROCK_V22_Meta", mb_data)
    bpy.context.scene.collection.objects.link(mb_obj)

    def el(loc, radius, stiffness=2.2, etype="BALL"):
        e = mb_data.elements.new(type=etype)
        e.co = loc
        e.radius = radius
        e.stiffness = stiffness
        return e

    # --- Formation layout from photo reading ---
    # Broad irregular lower / central mass
    el(Vector((0.05 * world_w, -0.35, 0.38 * world_h)), 0.55, 2.0)
    el(Vector((-0.12 * world_w, -0.25, 0.28 * world_h)), 0.42, 2.1)
    el(Vector((0.18 * world_w, -0.45, 0.32 * world_h)), 0.40, 2.0)

    # Left secondary formations (lower, stepped)
    el(Vector((-0.32 * world_w, -0.20, 0.42 * world_h)), 0.34, 2.3)
    el(Vector((-0.38 * world_w, -0.15, 0.22 * world_h)), 0.28, 2.4)
    el(Vector((-0.22 * world_w, -0.30, 0.55 * world_h)), 0.30, 2.2)

    # Centre interlocking shoulder
    el(Vector((0.02 * world_w, -0.55, 0.62 * world_h)), 0.36, 2.1)
    el(Vector((-0.05 * world_w, -0.40, 0.72 * world_h)), 0.28, 2.3)

    # Tall leaning dominant peak — rear-right (deeper -Y, higher Z)
    el(Vector((peak_x * 0.85, -0.75, 0.78 * world_h)), 0.38, 2.0)
    el(Vector((peak_x * 0.95, -0.95, 0.92 * world_h)), 0.30, 2.2)
    el(Vector((peak_x * 1.05, -0.70, 0.70 * world_h)), 0.26, 2.4)
    # Peak lean: ellipsoidal stretch via additional offset mass
    el(Vector((peak_x * 1.1, -1.05, 0.85 * world_h)), 0.22, 2.5)

    # Right lower debris / jagged base extension
    el(Vector((0.28 * world_w, -0.35, 0.18 * world_h)), 0.24, 2.3)
    el(Vector((0.35 * world_w, -0.50, 0.35 * world_h)), 0.22, 2.4)

    # Forward foot mass (slightly toward +Y / camera)
    el(Vector((0.0, -0.08, 0.25 * world_h)), 0.32, 2.0)

    bpy.context.view_layer.objects.active = mb_obj
    mb_obj.select_set(True)
    # Update metaball
    bpy.context.view_layer.update()
    log(f"metaballs elements={len(mb_data.elements)}")
    return mb_obj


def convert_meta_to_mesh(mb_obj: bpy.types.Object) -> bpy.types.Object:
    bpy.context.view_layer.objects.active = mb_obj
    mb_obj.select_set(True)
    bpy.ops.object.convert(target="MESH")
    obj = bpy.context.active_object
    obj.name = "ROCK_V2_2"
    link_exclusive(obj, geo_col())
    # Remove leftover meta data objects
    for o in list(bpy.data.objects):
        if o.type == "META":
            bpy.data.objects.remove(o, do_unlink=True)
    log(f"converted verts={len(obj.data.vertices)} faces={len(obj.data.polygons)}")
    return obj


def voxel_remesh(obj: bpy.types.Object, voxel: float = 0.028) -> None:
    bpy.context.view_layer.objects.active = obj
    obj.select_set(True)
    mod = obj.modifiers.new("V22_VoxelRemesh", "REMESH")
    mod.mode = "VOXEL"
    mod.voxel_size = voxel
    mod.use_smooth_shade = False
    bpy.ops.object.modifier_apply(modifier=mod.name)
    for p in obj.data.polygons:
        p.use_smooth = False
    log(f"remesh verts={len(obj.data.vertices)} faces={len(obj.data.polygons)}")


def fracture_displace(obj: bpy.types.Object, data) -> None:
    """Angular geological breakup along normals — not Y-column walls."""
    world_w = float(data["world_w"])
    world_h = float(data["world_h"])
    lum = np.asarray(data["lum"], dtype=np.float32)
    rock = np.asarray(data["rock"], dtype=bool)
    bbox = [int(v) for v in np.asarray(data["bbox"])]
    xmin, ymin, xmax, ymax = bbox
    bw, bh = xmax - xmin + 1, ymax - ymin + 1

    bm = bmesh.new()
    bm.from_mesh(obj.data)
    bm.normal_update()
    bm.verts.ensure_lookup_table()

    for v in bm.verts:
        x, y, z = v.co.x, v.co.y, v.co.z
        n = v.normal.normalized()
        # Ridged angular noise
        n1 = noise.noise(Vector((x * 1.7, y * 1.7, z * 1.7)))
        n2 = noise.noise(Vector((x * 4.2 + 2.0, y * 3.8, z * 4.0)))
        n3 = noise.noise(Vector((x * 9.0, y * 8.5, z * 8.0)))
        ridged = (1.0 - abs(n1)) ** 2
        facet = 0.028 * (ridged - 0.35) + 0.016 * math.copysign(abs(n2) ** 0.6, n2)
        micro = 0.006 * n3
        # Stronger breakup on sides/rear (not front plate)
        side = min(1.0, abs(y + 0.3) * 0.9 + abs(x) * 0.2)
        amp = 0.55 + 0.7 * side
        # Photo crevices on front hemisphere only — push inward along normal
        u = x / world_w + 0.5
        vv = 1.0 - z / max(world_h, 1e-6)
        px = int(min(max(xmin + u * (bw - 1), xmin), xmax))
        py = int(min(max(ymin + vv * (bh - 1), ymin), ymax))
        photo = 0.0
        if y > -0.55 and 0 <= py < rock.shape[0] and rock[py, px]:
            L = float(lum[py, px])
            crevice = max(0.0, 0.18 - L)
            photo = -0.045 * crevice * 3.0  # inward
        v.co += n * ((facet + micro) * amp + photo)

    # Plant base
    zmin = min(v.co.z for v in bm.verts)
    for v in bm.verts:
        if v.co.z < zmin + 0.04:
            v.co.z = zmin + 0.002 * abs(noise.noise(Vector((v.co.x * 8, v.co.y * 8, 0))))
    bm.to_mesh(obj.data)
    bm.free()
    obj.data.update()
    # Light heal remesh to keep manifold after displace
    voxel_remesh(obj, voxel=0.022)
    log(f"fracture verts={len(obj.data.vertices)}")


def silhouette_soft_constrain(obj: bpy.types.Object, data, iterations: int = 3) -> None:
    """Move verts in XZ toward photo mask; preserve volumetric Y.

    Uses a precomputed nearest-inside lookup grid (O(grid + verts)), not per-vert search.
    """
    rock = np.asarray(data["rock"], dtype=bool)
    bbox = [int(v) for v in np.asarray(data["bbox"])]
    world_w = float(data["world_w"])
    world_h = float(data["world_h"])
    xmin, ymin, xmax, ymax = bbox
    bw, bh = xmax - xmin + 1, ymax - ymin + 1
    crop = rock[ymin : ymax + 1, xmin : xmax + 1]

    # Downsample mask for lookup
    step = max(1, min(bw, bh) // 160)
    mh, mw = bh // step, bw // step
    mask_s = np.zeros((mh, mw), dtype=bool)
    for iy in range(mh):
        for ix in range(mw):
            block = crop[iy * step : (iy + 1) * step, ix * step : (ix + 1) * step]
            mask_s[iy, ix] = bool(block.any()) and float(block.mean()) >= 0.25

    # Nearest inside map via simple multi-source flood (BFS)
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

    def world_to_cell(x, z):
        u = x / world_w + 0.5
        v = 1.0 - z / max(world_h, 1e-6)
        ix = int(np.clip(u * (mw - 1), 0, mw - 1))
        iy = int(np.clip(v * (mh - 1), 0, mh - 1))
        return ix, iy

    def cell_to_world(ix, iy):
        u = (ix + 0.5) / mw
        v = (iy + 0.5) / mh
        return (u - 0.5) * world_w, (1.0 - v) * world_h

    bm = bmesh.new()
    bm.from_mesh(obj.data)
    for _ in range(iterations):
        for v in bm.verts:
            x, z = v.co.x, v.co.z
            ix, iy = world_to_cell(x, z)
            if mask_s[iy, ix]:
                continue
            nix, niy = int(nearest[iy, ix, 0]), int(nearest[iy, ix, 1])
            if nix < 0:
                continue
            nx, nz = cell_to_world(nix, niy)
            v.co.x = 0.7 * nx + 0.3 * x
            v.co.z = max(0.0, 0.7 * nz + 0.3 * z)
    zmin = min(v.co.z for v in bm.verts)
    for v in bm.verts:
        v.co.z -= zmin
    bm.to_mesh(obj.data)
    bm.free()
    obj.location.z = 0
    log(f"silhouette soft-constrain applied (grid {mw}x{mh})")


def validate_mesh(obj: bpy.types.Object) -> dict:
    bpy.context.view_layer.objects.active = obj
    obj.select_set(True)
    bpy.ops.object.mode_set(mode="EDIT")
    bpy.ops.mesh.select_all(action="SELECT")
    bpy.ops.mesh.remove_doubles(threshold=0.0005)
    bpy.ops.mesh.normals_make_consistent(inside=False)
    bpy.ops.mesh.dissolve_degenerate(threshold=0.0001)
    bpy.ops.object.mode_set(mode="OBJECT")

    # Loose parts
    bpy.ops.object.mode_set(mode="EDIT")
    bpy.ops.mesh.select_all(action="SELECT")
    bpy.ops.mesh.separate(type="LOOSE")
    bpy.ops.object.mode_set(mode="OBJECT")
    parts = [o for o in bpy.context.selected_objects if o.type == "MESH"]
    n_parts = len(parts)
    if n_parts > 1:
        parts_sorted = sorted(parts, key=lambda o: len(o.data.vertices), reverse=True)
        main = parts_sorted[0]
        for p in parts_sorted[1:]:
            bpy.data.objects.remove(p, do_unlink=True)
        main.name = "ROCK_V2_2"
        obj = main
        log(f"kept largest of {n_parts} parts")

    bm = bmesh.new()
    bm.from_mesh(obj.data)
    nonman = sum(1 for e in bm.edges if not e.is_manifold)
    zero_area = sum(1 for f in bm.faces if f.calc_area() < 1e-10)
    # streak heuristic: faces with large dy and thin dx/dz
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
    deps = bpy.context.evaluated_depsgraph_get()
    eo = obj.evaluated_get(deps)
    bb = [eo.matrix_world @ Vector(c) for c in eo.bound_box]
    info = {
        "verts": len(obj.data.vertices),
        "faces": len(obj.data.polygons),
        "nonmanifold_edges": nonman,
        "zero_area_faces": zero_area,
        "parts_before_keep": n_parts,
        "wall_like_streak_faces": wall_like,
        "edge_face_hist": {str(k): int(v) for k, v in sorted(fc.items())},
        "bounds_x": [min(v.x for v in bb), max(v.x for v in bb)],
        "bounds_y": [min(v.y for v in bb), max(v.y for v in bb)],
        "bounds_z": [min(v.z for v in bb), max(v.z for v in bb)],
    }
    log(f"validate {info}")
    return info, obj


def clay_mat():
    mat = bpy.data.materials.get("MAT_V22_Clay")
    if mat is None:
        mat = bpy.data.materials.new("MAT_V22_Clay")
        mat.use_nodes = True
        bsdf = mat.node_tree.nodes.get("Principled BSDF")
        if bsdf:
            bsdf.inputs["Base Color"].default_value = (0.42, 0.42, 0.44, 1)
            bsdf.inputs["Roughness"].default_value = 0.92
    return mat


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


def front_ortho(obj):
    """True front: rotate object Rx(90), cam look -Z, then restore — same as V2.1 fix."""
    deps = bpy.context.evaluated_depsgraph_get()
    eo = obj.evaluated_get(deps)
    bb = [eo.matrix_world @ Vector(c) for c in eo.bound_box]
    # Use track from +Y
    xs = [v.x for v in bb]
    ys = [v.y for v in bb]
    zs = [v.z for v in bb]
    cx = 0.5 * (min(xs) + max(xs))
    cz = 0.5 * (min(zs) + max(zs))
    span_x = max(xs) - min(xs)
    span_z = max(zs) - min(zs)
    cd = bpy.data.cameras.get("CAM_V22_Front") or bpy.data.cameras.new("CAM_V22_Front")
    cd.type = "ORTHO"
    cd.ortho_scale = max(span_x, span_z * (1024 / 607)) * 1.04
    cam = bpy.data.objects.get("CAM_V22_Front")
    if cam is None:
        cam = bpy.data.objects.new("CAM_V22_Front", cd)
        bpy.context.scene.collection.objects.link(cam)
    cam.data = cd
    target = Vector((cx, 0.5 * (min(ys) + max(ys)), cz))
    cam.location = (cx, max(ys) + 5.0, cz)
    cam.rotation_euler = (target - Vector(cam.location)).to_track_quat("-Z", "Z").to_euler()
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


def render_true_front(obj, path_sil, path_clay):
    """Object Rx(90) + top ortho; flip_ud in post if needed."""
    orig = tuple(obj.rotation_euler)
    obj.rotation_euler = (math.radians(90), 0, 0)
    bpy.context.view_layer.update()
    deps = bpy.context.evaluated_depsgraph_get()
    eo = obj.evaluated_get(deps)
    bb = [eo.matrix_world @ Vector(c) for c in eo.bound_box]
    xs, ys, zs = [v.x for v in bb], [v.y for v in bb], [v.z for v in bb]
    cx = 0.5 * (min(xs) + max(xs))
    cy = 0.5 * (min(ys) + max(ys))
    cd = bpy.data.cameras.get("CAM_V22_TrueFront") or bpy.data.cameras.new("CAM_V22_TrueFront")
    cd.type = "ORTHO"
    cd.ortho_scale = max(max(xs) - min(xs), (max(ys) - min(ys)) * (1024 / 607)) * 1.03
    cam = bpy.data.objects.get("CAM_V22_TrueFront")
    if cam is None:
        cam = bpy.data.objects.new("CAM_V22_TrueFront", cd)
        bpy.context.scene.collection.objects.link(cam)
    cam.data = cd
    cam.location = (cx, cy, max(zs) + 5)
    cam.rotation_euler = (0, 0, 0)
    # emission sil
    mat_e = bpy.data.materials.get("MAT_V22_Sil")
    if mat_e is None:
        mat_e = bpy.data.materials.new("MAT_V22_Sil")
        mat_e.use_nodes = True
        nt = mat_e.node_tree
        nt.nodes.clear()
        out = nt.nodes.new("ShaderNodeOutputMaterial")
        em = nt.nodes.new("ShaderNodeEmission")
        em.inputs[0].default_value = (1, 1, 1, 1)
        nt.links.new(em.outputs[0], out.inputs[0])
    mat_e.use_backface_culling = False
    saved = list(obj.data.materials)
    obj.data.materials.clear()
    obj.data.materials.append(mat_e)
    render(cam, path_sil, (1024, 607))
    obj.data.materials.clear()
    obj.data.materials.append(clay_mat())
    render(cam, path_clay, (1024, 607))
    obj.rotation_euler = orig
    bpy.context.view_layer.update()


def orient_front_images():
    """Pick orientation with best IoU vs mask via system Python (Blender has no PIL)."""
    helper = ROOT / "orient_front_helper.py"
    out_json = REVIEW / "silhouette_metrics.json"
    subprocess.check_call(
        [
            "python",
            str(helper),
            str(REVIEW / "front_sil.png"),
            str(REVIEW / "front_clay.png"),
            str(REF),
            str(ROOT / "v2_build" / "sil_mask.png"),
            str(REVIEW),
            str(out_json),
        ]
    )
    return json.loads(out_json.read_text(encoding="utf-8"))


def main() -> int:
    REVIEW.mkdir(parents=True, exist_ok=True)
    EXPORT.mkdir(parents=True, exist_ok=True)

    # Preserve stamps
    stamps = {}
    for p in (V2_BLEND, V2_GLB, V21_BLEND, V21_GLB):
        if p.is_file():
            stamps[str(p)] = p.stat().st_mtime

    data = np.load(NPZ)
    setup_scene()
    mb = build_metaball_masses(data)
    obj = convert_meta_to_mesh(mb)
    voxel_remesh(obj, voxel=0.030)
    fracture_displace(obj, data)
    silhouette_soft_constrain(obj, data, iterations=5)
    info, obj = validate_mesh(obj)

    obj.data.materials.clear()
    obj.data.materials.append(clay_mat())

    render_true_front(obj, REVIEW / "front_sil.png", REVIEW / "front_clay.png")
    metrics = orient_front_images()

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
    r = 3.6
    views = {
        "rear_clay.png": (target.x, target.y - r, target.z + 0.25),
        "left_clay.png": (target.x - r, target.y, target.z + 0.3),
        "right_clay.png": (target.x + r, target.y, target.z + 0.3),
        "three_quarter_a_clay.png": (target.x + r * 0.75, target.y + r * 0.75, target.z + 0.5),
        "three_quarter_b_clay.png": (target.x - r * 0.7, target.y + r * 0.8, target.z + 0.45),
        "top_clay.png": (target.x, target.y - 0.2, target.z + r * 1.1),
        "bottom_clay.png": (target.x, target.y - 0.2, target.z - r * 0.9),
    }
    for fname, loc in views.items():
        render(orbit_cam(f"CAM_{fname}", loc, target), REVIEW / fname, (1280, 720))

    for i in range(12):
        ang = i * (2 * math.pi / 12)
        loc = (target.x + r * math.sin(ang), target.y + r * math.cos(ang), target.z + 0.35)
        render(orbit_cam(f"CAM_TT{i:02d}", loc, target), REVIEW / f"turntable_{i:02d}.png", (960, 540))

    # Export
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
        "diagnosis": str(REVIEW / "V21_DIAGNOSIS.md"),
        "v21_root_cause": (
            "2.5D silhouette occupancy-column extrusion: long Y-axis wall faces + "
            "~34k non-manifold edges; front IoU measured only XZ footprint"
        ),
        "v22_method": (
            "overlapping metaball geological masses → mesh convert → voxel remesh "
            "(closed volume) → normal-space fracture displace → soft XZ silhouette constrain"
        ),
        "previous_v21_iou": 0.8205,
        "previous_v2_iou": 0.3084,
        "silhouette_metrics": metrics,
        "mesh": info,
        "blend": str(OUT_BLEND),
        "glb": str(GLB),
        "glb_bytes": GLB.stat().st_size if GLB.is_file() else 0,
        "v2_preserved": True,
        "v21_preserved": True,
        "materials": "neutral clay only — no mineral veins",
        "limitations": [
            "Sides/rear authored from formation layout + noise, not photogrammetry",
            "Silhouette soft-constrain may leave residual outline error",
            "Metaball base can look rounded until further sculpt pass",
        ],
        "physics": "untouched",
    }
    (REVIEW / "v2_2_report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    (REVIEW / "v2_2_report.txt").write_text(json.dumps(report, indent=2), encoding="utf-8")
    log(f"DONE {json.dumps({k: report[k] for k in ('status','silhouette_metrics','mesh')}, indent=2)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
