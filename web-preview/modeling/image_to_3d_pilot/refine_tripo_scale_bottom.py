#!/usr/bin/env python3
"""Refine Tripo Studio rock: +25% uniform scale, break flat underside into rock.

Preserves raw GLB. Writes refined GLB + TRUE-CAM review under comparisons/tripo_studio_v2/.

  blender --background --python refine_tripo_scale_bottom.py
"""
from __future__ import annotations

import json
import math
import random
import shutil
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
SCALE = 1.25
BOTTOM_BAND = 0.22  # fraction of height treated as underside
SEED = 20261209


def log(m: str) -> None:
    print(f"[tripo-refine] {m}", flush=True)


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
    if not meshes:
        raise RuntimeError("no mesh")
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


def axis_center(obj) -> dict:
    coords = [obj.matrix_world @ Vector(c) for c in obj.bound_box]
    xs, ys, zs = [v.x for v in coords], [v.y for v in coords], [v.z for v in coords]
    sx, sy, sz = max(xs) - min(xs), max(ys) - min(ys), max(zs) - min(zs)
    note = "identity"
    if sy > sz * 1.35 and sy > sx * 0.55:
        obj.rotation_euler = (math.radians(-90.0), 0.0, 0.0)
        bpy.ops.object.transform_apply(location=False, rotation=True, scale=False)
        note = "Rx-90"
        coords = [obj.matrix_world @ Vector(c) for c in obj.bound_box]
        xs, ys, zs = [v.x for v in coords], [v.y for v in coords], [v.z for v in coords]
    cx = 0.5 * (min(xs) + max(xs))
    cy = 0.5 * (min(ys) + max(ys))
    obj.location -= Vector((cx, cy, min(zs)))
    bpy.ops.object.transform_apply(location=True, rotation=False, scale=False)
    # normalize width ~1.6 like review, then apply founder +25% later
    coords = [v.co.copy() for v in obj.data.vertices]
    sx = max(v.x for v in coords) - min(v.x for v in coords)
    if sx > 1e-6:
        s = 1.6 / sx
        obj.scale = (s, s, s)
        bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)
    obj.location = obj.rotation_euler = (0, 0, 0)
    obj.scale = (1, 1, 1)
    return {"axis": note}


def break_flat_bottom(obj) -> dict:
    """Push underside into jagged rock, matching side roughness character."""
    mesh = obj.data
    bm = bmesh.new()
    bm.from_mesh(mesh)
    bm.verts.ensure_lookup_table()
    bm.faces.ensure_lookup_table()
    bm.normal_update()

    zs = [v.co.z for v in bm.verts]
    zmin, zmax = min(zs), max(zs)
    height = max(zmax - zmin, 1e-6)
    band = zmin + BOTTOM_BAND * height
    # Characteristic side displacement amplitude from mid-band verts
    mid_lo = zmin + 0.35 * height
    mid_hi = zmin + 0.75 * height
    side_deltas = []
    for v in bm.verts:
        if mid_lo <= v.co.z <= mid_hi:
            # local curvature proxy: distance to face centroid variance skipped; use neighbor span
            side_deltas.append(abs(v.normal.z))
    # Amplitude ~ few % of height, stronger than a slab
    amp = 0.045 * height
    lateral = 0.028 * height

    rng = random.Random(SEED)
    touched = 0
    for v in bm.verts:
        if v.co.z > band:
            continue
        # 0 at band top → 1 at absolute bottom
        t = 1.0 - (v.co.z - zmin) / max(band - zmin, 1e-6)
        t = max(0.0, min(1.0, t))
        # Prefer verts whose normals face down / out
        down = max(0.0, -v.normal.z)
        weight = (0.35 + 0.65 * down) * (0.25 + 0.75 * t)

        p = v.co
        # Multi-scale rock noise (Blender noise.noise is Perlin-like)
        n1 = noise.noise(Vector((p.x * 3.1, p.y * 3.1, p.z * 3.1 + 1.7)))
        n2 = noise.noise(Vector((p.x * 7.4 + 10, p.y * 7.4, p.z * 7.4)))
        n3 = noise.noise(Vector((p.x * 14.0, p.y * 14.0 + 3, p.z * 14.0)))
        vor = noise.noise(Vector((p.x * 2.2 + 2, p.y * 2.2, 5.0)))
        jagged = 0.55 * n1 + 0.30 * n2 + 0.15 * n3
        # Crack-like ridges
        ridge = abs(vor) * 2.0 - 1.0

        # Push mostly downward + slight outward from XY center
        outward = Vector((p.x, p.y, 0.0))
        if outward.length > 1e-6:
            outward.normalize()
        else:
            outward = Vector((rng.uniform(-1, 1), rng.uniform(-1, 1), 0)).normalized()

        delta = Vector((0, 0, 0))
        delta.z -= amp * weight * (0.65 + 0.55 * jagged + 0.35 * ridge)
        delta += outward * (lateral * weight * (0.4 + 0.8 * n2))
        # Small random chip
        delta += Vector((rng.uniform(-1, 1), rng.uniform(-1, 1), rng.uniform(-0.3, 0.1))) * (
            0.008 * height * weight
        )
        v.co += delta
        touched += 1

    # Extra: faces that are strongly downward in the band get center push
    bm.faces.ensure_lookup_table()
    face_touch = 0
    for f in bm.faces:
        c = f.calc_center_median()
        if c.z > band:
            continue
        if f.normal.z > -0.35:
            continue
        t = 1.0 - (c.z - zmin) / max(band - zmin, 1e-6)
        push = amp * 0.55 * t
        n = f.normal.normalized()
        for v in f.verts:
            v.co += n * (-push * 0.35)  # along inward? want out from volume = -down normal = up into rock? 
            # Face normal points out. Downward face normal ≈ (0,0,-1). To carve a crevice into the rock,
            # move verts along +Z (into mass) and also flare sideways — already did vert noise.
            # To create hanging chunks, move along face normal (further down):
            v.co += n * (push * 0.85)
        face_touch += 1

    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    bm.to_mesh(mesh)
    bm.free()
    mesh.update()

    # Re-seat on Z=0
    zs = [v.co.z for v in mesh.vertices]
    zmin = min(zs)
    for v in mesh.vertices:
        v.co.z -= zmin
    mesh.update()

    return {
        "bottom_verts_displaced": touched,
        "bottom_faces_pushed": face_touch,
        "amp": amp,
        "lateral": lateral,
        "band_fraction": BOTTOM_BAND,
    }


def apply_scale(obj, scale: float) -> None:
    obj.scale = (scale, scale, scale)
    bpy.ops.object.select_all(action="DESELECT")
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj
    bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)
    # keep on ground
    zs = [v.co.z for v in obj.data.vertices]
    zmin = min(zs)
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
    return cam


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
        ("KEY", 120, (1.5, 2.5, 3.0)),
        ("FILL", 40, (-2.0, 1.0, 2.0)),
        ("RIM", 55, (0.0, -2.5, 1.5)),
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
    sc.render.film_transparent = False
    sc.render.image_settings.file_format = "PNG"
    sc.render.filepath = str(path)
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
    if not RAW.is_file():
        log(f"missing {RAW}")
        return 1
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    COMPARE.mkdir(parents=True, exist_ok=True)

    reset_scene()
    add_lights()
    log("import raw…")
    obj = import_join(RAW)
    meta = {"source_raw": str(RAW), "scale": SCALE}
    meta["axis"] = axis_center(obj)
    log("break flat bottom…")
    meta["bottom"] = break_flat_bottom(obj)
    log(f"scale ×{SCALE}…")
    apply_scale(obj, SCALE)

    # spans after
    deps = bpy.context.evaluated_depsgraph_get()
    eo = obj.evaluated_get(deps)
    bb = [eo.matrix_world @ Vector(c) for c in eo.bound_box]
    meta["size_xyz"] = [
        max(v.x for v in bb) - min(v.x for v in bb),
        max(v.y for v in bb) - min(v.y for v in bb),
        max(v.z for v in bb) - min(v.z for v in bb),
    ]
    meta["verts"] = len(obj.data.vertices)
    meta["faces"] = len(obj.data.polygons)

    # Export refined GLB (keep materials)
    bpy.ops.object.select_all(action="DESELECT")
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj
    bpy.ops.export_scene.gltf(
        filepath=str(GLB_OUT),
        use_selection=True,
        export_format="GLB",
        export_apply=True,
    )
    log(f"exported {GLB_OUT.name} ({GLB_OUT.stat().st_size} bytes)")

    cam = ensure_front_cam(obj)
    original_mats = list(obj.data.materials)

    obj.data.materials.clear()
    obj.data.materials.append(clay_mat())
    render(cam, COMPARE / "front_clay_TRUE_CAM.png")

    # bottom view (important for this request)
    target = Vector(
        (
            0.5 * (min(v.x for v in bb) + max(v.x for v in bb)),
            0.5 * (min(v.y for v in bb) + max(v.y for v in bb)),
            0.5 * (min(v.z for v in bb) + max(v.z for v in bb)),
        )
    )
    span = max(meta["size_xyz"])
    bot = place_cam(
        "CAM_Bottom",
        (target.x, target.y - 0.15 * span, target.z - 1.8 * span),
        target,
        ortho=False,
    )
    render(bot, COMPARE / "bottom_clay.png", res=(1280, 720))

    side = place_cam(
        "CAM_Side",
        (target.x + 1.6 * span, target.y, target.z + 0.15 * span),
        target,
        ortho=True,
        scale=span * 1.25,
    )
    render(side, COMPARE / "side_clay_TRUE_CAM.png")

    tq = place_cam(
        "CAM_TQ",
        (target.x + 1.1 * span, target.y + 1.3 * span, target.z + 0.5 * span),
        target,
    )
    render(tq, COMPARE / "three_quarter_clay.png", res=(1280, 720))

    # textured front if materials exist
    obj.data.materials.clear()
    for m in original_mats:
        obj.data.materials.append(m)
    if original_mats:
        render(cam, COMPARE / "front_textured_TRUE_CAM.png")
    else:
        obj.data.materials.append(clay_mat())

    bpy.ops.wm.save_as_mainfile(filepath=str(BLEND))
    (OUT_DIR / "refine_metadata.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    (COMPARE / "refine_metadata.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    log(f"saved {BLEND.name}")
    log(f"DONE size={meta['size_xyz']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
