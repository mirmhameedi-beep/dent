#!/usr/bin/env python3
"""v2: +25% scale, extra horizontal presence, true rocky underside (no flat slab).

  blender --background --python refine_tripo_scale_bottom_v2.py
"""
from __future__ import annotations

import json
import math
import random
from pathlib import Path

import bpy
import bmesh
from mathutils import Vector, noise

ROOT = Path(__file__).resolve().parent
RAW = ROOT / "candidates" / "tripo" / "raw" / "tripo_studio_h35_pbr_meshopt.glb"
OUT_DIR = ROOT / "candidates" / "tripo" / "refined"
COMPARE = ROOT / "comparisons" / "tripo_studio_v2"
BLEND = OUT_DIR / "Dent_TripoStudio_Refined_ScaleBottom.blend"
GLB_OUT = OUT_DIR / "tripo_studio_h35_pbr_scale125_rockbottom.glb"

SCALE_ALL = 1.25
# Extra horizontal so width/depth grow more than height ("proportionately bigger" horizontally)
SCALE_XY_EXTRA = 1.12
BOTTOM_BAND = 0.28
SEED = 20261209


def log(m: str) -> None:
    print(f"[tripo-refine-v2] {m}", flush=True)


def reset_scene() -> None:
    bpy.ops.wm.read_factory_settings(use_empty=True)
    sc = bpy.context.scene
    sc.render.engine = "CYCLES"
    sc.cycles.samples = 24
    sc.cycles.use_denoising = True
    try:
        sc.cycles.device = "GPU"
    except Exception:
        pass
    world = bpy.data.worlds.new("World")
    sc.world = world
    world.use_nodes = True
    bg = world.node_tree.nodes.get("Background")
    if bg:
        bg.inputs[0].default_value = (0.08, 0.08, 0.09, 1)
        bg.inputs[1].default_value = 0.55


def import_join(path: Path):
    before = set(bpy.data.objects)
    bpy.ops.import_scene.gltf(filepath=str(path))
    meshes = [o for o in bpy.data.objects if o not in before and o.type == "MESH"]
    bpy.ops.object.select_all(action="DESELECT")
    for o in meshes:
        o.select_set(True)
    bpy.context.view_layer.objects.active = meshes[0]
    if len(meshes) > 1:
        bpy.ops.object.join()
    obj = bpy.context.view_layer.objects.active
    obj.name = "ROCK_TRIPO_REFINED"
    bpy.ops.object.parent_clear(type="CLEAR_KEEP_TRANSFORM")
    bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)
    return obj


def axis_center(obj) -> None:
    coords = [obj.matrix_world @ Vector(c) for c in obj.bound_box]
    xs, ys, zs = [v.x for v in coords], [v.y for v in coords], [v.z for v in coords]
    sx, sy, sz = max(xs) - min(xs), max(ys) - min(ys), max(zs) - min(zs)
    if sy > sz * 1.35 and sy > sx * 0.55:
        obj.rotation_euler = (math.radians(-90.0), 0.0, 0.0)
        bpy.ops.object.transform_apply(location=False, rotation=True, scale=False)
        coords = [obj.matrix_world @ Vector(c) for c in obj.bound_box]
        xs, ys, zs = [v.x for v in coords], [v.y for v in coords], [v.z for v in coords]
    cx = 0.5 * (min(xs) + max(xs))
    cy = 0.5 * (min(ys) + max(ys))
    obj.location -= Vector((cx, cy, min(zs)))
    bpy.ops.object.transform_apply(location=True, rotation=False, scale=False)
    coords = [v.co.copy() for v in obj.data.vertices]
    sx = max(v.x for v in coords) - min(v.x for v in coords)
    if sx > 1e-6:
        s = 1.6 / sx
        obj.scale = (s, s, s)
        bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)
    obj.location = (0, 0, 0)
    obj.rotation_euler = (0, 0, 0)
    obj.scale = (1, 1, 1)


def rocky_underside(obj) -> dict:
    """Replace flat slab with a convex jagged belly — rock from below."""
    mesh = obj.data
    bm = bmesh.new()
    bm.from_mesh(mesh)
    bm.verts.ensure_lookup_table()
    bm.normal_update()

    zs = [v.co.z for v in bm.verts]
    zmin, zmax = min(zs), max(zs)
    height = max(zmax - zmin, 1e-6)
    band = zmin + BOTTOM_BAND * height

    xs = [v.co.x for v in bm.verts]
    ys = [v.co.y for v in bm.verts]
    cx = 0.5 * (min(xs) + max(xs))
    cy = 0.5 * (min(ys) + max(ys))

    # Radius of bottom-band footprint
    radii = []
    for v in bm.verts:
        if v.co.z <= band:
            radii.append(math.hypot(v.co.x - cx, v.co.y - cy))
    rmax = max(radii) if radii else 1.0
    rmax = max(rmax, 1e-6)

    # Belly depth comparable to side rock relief (substantial)
    belly = 0.22 * height
    chip = 0.055 * height
    rng = random.Random(SEED)

    touched = 0
    for v in bm.verts:
        if v.co.z > band:
            continue
        # How "bottom" is this vert (1 at zmin)
        t = 1.0 - (v.co.z - zmin) / max(band - zmin, 1e-6)
        t = max(0.0, min(1.0, t))
        down = max(0.0, -v.normal.z)
        # Stronger on downward-facing + lower verts
        w = (0.25 + 0.75 * t) * (0.4 + 0.6 * down)

        dx, dy = v.co.x - cx, v.co.y - cy
        r = math.hypot(dx, dy)
        rn = min(r / rmax, 1.0)
        # Convex belly: deepest at center, zero at rim — then noise breaks the plane
        dome = (1.0 - rn * rn) ** 1.15

        p = v.co
        n1 = noise.noise(Vector((p.x * 2.8, p.y * 2.8, 2.1)))
        n2 = noise.noise(Vector((p.x * 6.5 + 4, p.y * 6.5, 1.0)))
        n3 = noise.noise(Vector((p.x * 13.0, p.y * 13.0 + 2, p.z * 4)))
        jagged = 0.5 * n1 + 0.35 * n2 + 0.15 * n3
        ridge = abs(noise.noise(Vector((p.x * 1.8 + 9, p.y * 1.8, 0)))) * 2 - 1

        # Pull downward to form underside volume
        drop = belly * dome * (0.55 + 0.45 * w) + chip * w * (0.7 * jagged + 0.4 * ridge)
        v.co.z -= drop

        # Flare / chip laterally so silhouette isn't a smooth oval
        if r > 1e-6:
            outward = Vector((dx / r, dy / r, 0))
        else:
            outward = Vector((rng.uniform(-1, 1), rng.uniform(-1, 1), 0)).normalized()
        v.co += outward * (chip * 0.55 * w * (0.5 + n2))
        # Vertical scallops on the rim so side view isn't a straight baseline
        if rn > 0.55:
            v.co.z -= chip * 0.9 * ((rn - 0.55) / 0.45) * abs(n3)
        touched += 1

    # Push strongly downward faces further along their normals
    bm.faces.ensure_lookup_table()
    bm.normal_update()
    fcount = 0
    for f in bm.faces:
        c = f.calc_center_median()
        if c.z > band - 0.05 * height:
            continue
        if f.normal.z > -0.25:
            continue
        push = belly * 0.25 * max(0.0, -f.normal.z)
        for v in f.verts:
            v.co += f.normal.normalized() * push
        fcount += 1

    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    bm.to_mesh(mesh)
    bm.free()
    mesh.update()

    # Re-seat: lowest point = 0 (still touches a ground contact, but shape is rocky)
    zmin = min(v.co.z for v in mesh.vertices)
    for v in mesh.vertices:
        v.co.z -= zmin
    mesh.update()
    return {"bottom_verts": touched, "faces_pushed": fcount, "belly": belly, "chip": chip}


def apply_scales(obj) -> None:
    # Uniform 25%, then extra XY for horizontal presence
    obj.scale = (SCALE_ALL * SCALE_XY_EXTRA, SCALE_ALL * SCALE_XY_EXTRA, SCALE_ALL)
    bpy.ops.object.select_all(action="DESELECT")
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj
    bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)
    zmin = min(v.co.z for v in obj.data.vertices)
    for v in obj.data.vertices:
        v.co.z -= zmin
    obj.data.update()


def ensure_front_cam(obj):
    deps = bpy.context.evaluated_depsgraph_get()
    eo = obj.evaluated_get(deps)
    bb = [eo.matrix_world @ Vector(c) for c in eo.bound_box]
    xs, ys, zs = [v.x for v in bb], [v.y for v in bb], [v.z for v in bb]
    cx = 0.5 * (min(xs) + max(xs))
    cz = 0.5 * (min(zs) + max(zs))
    span_x = max(xs) - min(xs)
    span_z = max(zs) - min(zs)
    cam_data = bpy.data.cameras.get("CAM_Front_Ortho") or bpy.data.cameras.new("CAM_Front_Ortho")
    cam_data.type = "ORTHO"
    cam_data.ortho_scale = max(span_x, span_z * (1024.0 / 607.0)) * 1.06
    cam = bpy.data.objects.get("CAM_Front_Ortho")
    if cam is None:
        cam = bpy.data.objects.new("CAM_Front_Ortho", cam_data)
        bpy.context.scene.collection.objects.link(cam)
    cam.data = cam_data
    cam.location = (cx, max(ys) + 4.5, cz)
    cam.rotation_euler = (math.radians(90.0), 0.0, math.radians(180.0))
    return cam, bb


def clay_mat():
    mat = bpy.data.materials.get("MAT_Clay") or bpy.data.materials.new("MAT_Clay")
    mat.use_nodes = True
    bsdf = mat.node_tree.nodes.get("Principled BSDF")
    if bsdf:
        bsdf.inputs["Base Color"].default_value = (0.40, 0.40, 0.42, 1)
        bsdf.inputs["Roughness"].default_value = 0.93
    return mat


def add_lights():
    for name, energy, loc in (
        ("KEY", 130, (1.5, 2.5, 3.0)),
        ("FILL", 45, (-2.0, 1.0, 2.0)),
        ("RIM", 70, (0.0, -2.8, 1.2)),
        ("UNDER", 35, (0.2, 0.5, -2.0)),
    ):
        ld = bpy.data.lights.new(name, type="AREA")
        ld.energy = energy
        ld.size = 3.0
        o = bpy.data.objects.new(name, ld)
        bpy.context.scene.collection.objects.link(o)
        o.location = loc


def render(cam, path: Path, res=(1024, 607)):
    sc = bpy.context.scene
    sc.camera = cam
    sc.render.resolution_x, sc.render.resolution_y = res
    sc.render.filepath = str(path)
    sc.render.image_settings.file_format = "PNG"
    bpy.ops.render.render(write_still=True)
    log(f"render {path.name}")


def place_cam(name, loc, target, ortho=False, scale=2.0):
    cd = bpy.data.cameras.new(name)
    if ortho:
        cd.type = "ORTHO"
        cd.ortho_scale = scale
    co = bpy.data.objects.new(name, cd)
    bpy.context.scene.collection.objects.link(co)
    co.location = loc
    co.rotation_euler = (Vector(target) - Vector(loc)).to_track_quat("-Z", "Y").to_euler()
    return co


def main() -> int:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    COMPARE.mkdir(parents=True, exist_ok=True)
    reset_scene()
    add_lights()
    log("import…")
    obj = import_join(RAW)
    axis_center(obj)
    log("rocky underside…")
    bottom = rocky_underside(obj)
    log("scale…")
    apply_scales(obj)

    deps = bpy.context.evaluated_depsgraph_get()
    eo = obj.evaluated_get(deps)
    bb = [eo.matrix_world @ Vector(c) for c in eo.bound_box]
    size = [
        max(v.x for v in bb) - min(v.x for v in bb),
        max(v.y for v in bb) - min(v.y for v in bb),
        max(v.z for v in bb) - min(v.z for v in bb),
    ]
    meta = {
        "scale_all": SCALE_ALL,
        "scale_xy_extra": SCALE_XY_EXTRA,
        "effective_scale_xyz": [SCALE_ALL * SCALE_XY_EXTRA, SCALE_ALL * SCALE_XY_EXTRA, SCALE_ALL],
        "bottom": bottom,
        "size_xyz": size,
        "verts": len(obj.data.vertices),
        "faces": len(obj.data.polygons),
    }

    bpy.ops.object.select_all(action="DESELECT")
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj
    bpy.ops.export_scene.gltf(filepath=str(GLB_OUT), use_selection=True, export_format="GLB", export_apply=True)
    log(f"exported {GLB_OUT.name} ({GLB_OUT.stat().st_size})")

    cam, bb = ensure_front_cam(obj)
    mats = list(obj.data.materials)
    obj.data.materials.clear()
    obj.data.materials.append(clay_mat())
    render(cam, COMPARE / "front_clay_TRUE_CAM.png")

    target = Vector(
        (
            0.5 * (min(v.x for v in bb) + max(v.x for v in bb)),
            0.5 * (min(v.y for v in bb) + max(v.y for v in bb)),
            0.5 * (min(v.z for v in bb) + max(v.z for v in bb)),
        )
    )
    span = max(size)
    render(
        place_cam("CAM_Bottom", (target.x, target.y - 0.1 * span, target.z - 1.7 * span), target),
        COMPARE / "bottom_clay.png",
        (1280, 720),
    )
    render(
        place_cam("CAM_Side", (target.x + 1.7 * span, target.y, target.z + 0.1 * span), target, True, span * 1.3),
        COMPARE / "side_clay_TRUE_CAM.png",
    )
    render(
        place_cam("CAM_TQ", (target.x + 1.15 * span, target.y + 1.25 * span, target.z + 0.45 * span), target),
        COMPARE / "three_quarter_clay.png",
        (1280, 720),
    )
    # low side angle to judge baseline jaggedness
    render(
        place_cam("CAM_Low", (target.x + 0.3 * span, target.y + 1.8 * span, target.z + 0.15 * span), target),
        COMPARE / "low_angle_clay.png",
        (1280, 720),
    )

    obj.data.materials.clear()
    for m in mats:
        obj.data.materials.append(m)
    if mats:
        render(cam, COMPARE / "front_textured_TRUE_CAM.png")

    bpy.ops.wm.save_as_mainfile(filepath=str(BLEND))
    (OUT_DIR / "refine_metadata.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    (COMPARE / "refine_metadata.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    log(f"DONE size={size}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
