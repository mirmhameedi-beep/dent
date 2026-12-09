#!/usr/bin/env python3
"""v3: +25% scale, extra horizontal, underside = mirrored rocky top (true all-sides rock).

Deletes the flat slab character by unioning the mesh with its mirror through the base,
then voxel-remeshing into one solid rock. Materials are clay for review (UV lost on remesh);
textured original kept as raw. Refined export is the remeshed rock.

  blender --background --python refine_tripo_scale_bottom_v3.py
"""
from __future__ import annotations

import json
import math
from pathlib import Path

import bpy
import bmesh
from mathutils import Vector

ROOT = Path(__file__).resolve().parent
RAW = ROOT / "candidates" / "tripo" / "raw" / "tripo_studio_h35_pbr_meshopt.glb"
OUT_DIR = ROOT / "candidates" / "tripo" / "refined"
COMPARE = ROOT / "comparisons" / "tripo_studio_v2"
BLEND = OUT_DIR / "Dent_TripoStudio_Refined_ScaleBottom.blend"
GLB_OUT = OUT_DIR / "tripo_studio_h35_pbr_scale125_rockbottom.glb"

SCALE_ALL = 1.25
SCALE_XY_EXTRA = 1.12


def log(m: str) -> None:
    print(f"[tripo-refine-v3] {m}", flush=True)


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
    obj.name = "ROCK_SRC"
    bpy.ops.object.parent_clear(type="CLEAR_KEEP_TRANSFORM")
    bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)
    return obj


def axis_center_normalize(obj) -> None:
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


def decimate(obj, ratio: float) -> None:
    bpy.ops.object.select_all(action="DESELECT")
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj
    mod = obj.modifiers.new("Dec", "DECIMATE")
    mod.ratio = ratio
    bpy.ops.object.modifier_apply(modifier=mod.name)
    log(f"decimated → {len(obj.data.vertices)} verts")


def mirror_through_base_and_remesh(obj) -> dict:
    """Union with Z-mirror through base plane → rocky underside matching the top."""
    zs = [v.co.z for v in obj.data.vertices]
    zmin, zmax = min(zs), max(zs)
    height = zmax - zmin
    # Mirror plane slightly above absolute min so thin slab faces are swallowed
    z_plane = zmin + 0.02 * height

    # Build mirrored mesh in bmesh, join into one object
    bm = bmesh.new()
    bm.from_mesh(obj.data)
    bm.verts.ensure_lookup_table()

    # Duplicate all geometry mirrored
    geom = bm.verts[:] + bm.edges[:] + bm.faces[:]
    ret = bmesh.ops.duplicate(bm, geom=geom)
    verts_map = {v: v for v in ret["geom"] if isinstance(v, bmesh.types.BMVert)}
    # Actually ret["vert_map"] or iterate
    new_verts = [g for g in ret["geom"] if isinstance(g, bmesh.types.BMVert)]
    for v in new_verts:
        v.co.z = 2.0 * z_plane - v.co.z

    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    # Write to a fresh mesh object
    me = bpy.data.meshes.new("ROCK_MIRRORED_COMBINED")
    bm.to_mesh(me)
    bm.free()

    combined = bpy.data.objects.new("ROCK_COMBINED", me)
    bpy.context.scene.collection.objects.link(combined)

    # Hide/remove source from render path
    obj.hide_render = True
    obj.hide_set(True)

    bpy.ops.object.select_all(action="DESELECT")
    combined.select_set(True)
    bpy.context.view_layer.objects.active = combined

    # Voxel remesh → single solid rock body (loses UV; clay review is the goal here)
    # Voxel size relative to height
    vox = max(height * 0.012, 0.01)
    mod = combined.modifiers.new("Voxel", "REMESH")
    mod.mode = "VOXEL"
    mod.voxel_size = vox
    mod.adaptivity = 0.0
    bpy.ops.object.modifier_apply(modifier=mod.name)
    log(f"voxel remesh size={vox:.4f} → {len(combined.data.vertices)} verts")

    # Light displace to restore rock grain lost in remesh
    tex = bpy.data.textures.new("RockGrain", type="CLOUDS")
    tex.noise_scale = 0.35
    tex.noise_depth = 2
    dmod = combined.modifiers.new("Grain", "DISPLACE")
    dmod.texture = tex
    dmod.strength = height * 0.025
    dmod.mid_level = 0.5
    bpy.ops.object.modifier_apply(modifier=dmod.name)

    # Second finer grain
    tex2 = bpy.data.textures.new("RockGrain2", type="CLOUDS")
    tex2.noise_scale = 0.12
    dmod2 = combined.modifiers.new("Grain2", "DISPLACE")
    dmod2.texture = tex2
    dmod2.strength = height * 0.012
    bpy.ops.object.modifier_apply(modifier=dmod2.name)

    combined.name = "ROCK_TRIPO_REFINED"

    # Re-center / ground
    deps = bpy.context.evaluated_depsgraph_get()
    eo = combined.evaluated_get(deps)
    bb = [eo.matrix_world @ Vector(c) for c in eo.bound_box]
    cx = 0.5 * (min(v.x for v in bb) + max(v.x for v in bb))
    cy = 0.5 * (min(v.y for v in bb) + max(v.y for v in bb))
    zmin = min(v.z for v in bb)
    combined.location -= Vector((cx, cy, zmin))
    bpy.ops.object.transform_apply(location=True, rotation=False, scale=False)

    return {
        "z_plane": z_plane,
        "voxel_size": vox,
        "verts": len(combined.data.vertices),
        "faces": len(combined.data.polygons),
    }, combined


def apply_scales(obj) -> None:
    obj.scale = (SCALE_ALL * SCALE_XY_EXTRA, SCALE_ALL * SCALE_XY_EXTRA, SCALE_ALL)
    bpy.ops.object.select_all(action="DESELECT")
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj
    bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)
    zmin = min(v.co.z for v in obj.data.vertices)
    for v in obj.data.vertices:
        v.co.z -= zmin
    obj.data.update()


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
        ("UNDER", 55, (0.2, 0.5, -2.2)),
    ):
        ld = bpy.data.lights.new(name, type="AREA")
        ld.energy = energy
        ld.size = 3.0
        o = bpy.data.objects.new(name, ld)
        bpy.context.scene.collection.objects.link(o)
        o.location = loc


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


def render(cam, path: Path, res=(1024, 607)):
    sc = bpy.context.scene
    sc.camera = cam
    sc.render.resolution_x, sc.render.resolution_y = res
    sc.render.filepath = str(path)
    sc.render.image_settings.file_format = "PNG"
    bpy.ops.render.render(write_still=True)
    log(f"render {path.name}")


def main() -> int:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    COMPARE.mkdir(parents=True, exist_ok=True)
    reset_scene()
    add_lights()

    log("import…")
    obj = import_join(RAW)
    axis_center_normalize(obj)

    # Decimate so mirror+voxel is tractable (keep enough detail)
    log("decimate for remesh…")
    decimate(obj, 0.12)

    log("mirror base + voxel remesh…")
    bottom_meta, rock = mirror_through_base_and_remesh(obj)

    log("scale…")
    apply_scales(rock)

    deps = bpy.context.evaluated_depsgraph_get()
    eo = rock.evaluated_get(deps)
    bb = [eo.matrix_world @ Vector(c) for c in eo.bound_box]
    size = [
        max(v.x for v in bb) - min(v.x for v in bb),
        max(v.y for v in bb) - min(v.y for v in bb),
        max(v.z for v in bb) - min(v.z for v in bb),
    ]
    meta = {
        "method": "mirror_through_base_plus_voxel_remesh",
        "scale_all": SCALE_ALL,
        "scale_xy_extra": SCALE_XY_EXTRA,
        "effective_scale_xyz": [SCALE_ALL * SCALE_XY_EXTRA, SCALE_ALL * SCALE_XY_EXTRA, SCALE_ALL],
        "bottom": bottom_meta,
        "size_xyz": size,
        "note": "Remesh drops Tripo UVs; use for shape approval. Raw textured GLB preserved.",
    }

    rock.data.materials.clear()
    rock.data.materials.append(clay_mat())

    bpy.ops.object.select_all(action="DESELECT")
    rock.select_set(True)
    bpy.context.view_layer.objects.active = rock
    bpy.ops.export_scene.gltf(filepath=str(GLB_OUT), use_selection=True, export_format="GLB", export_apply=True)
    log(f"exported {GLB_OUT.name} ({GLB_OUT.stat().st_size})")

    cam, bb = ensure_front_cam(rock)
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
        place_cam("CAM_Bottom", (target.x, target.y - 0.05 * span, target.z - 1.6 * span), target),
        COMPARE / "bottom_clay.png",
        (1280, 720),
    )
    render(
        place_cam("CAM_Side", (target.x + 1.7 * span, target.y, target.z), target, True, span * 1.25),
        COMPARE / "side_clay_TRUE_CAM.png",
    )
    render(
        place_cam("CAM_TQ", (target.x + 1.1 * span, target.y + 1.2 * span, target.z + 0.4 * span), target),
        COMPARE / "three_quarter_clay.png",
        (1280, 720),
    )
    render(
        place_cam("CAM_Low", (target.x + 0.2 * span, target.y + 1.7 * span, target.z + 0.1 * span), target),
        COMPARE / "low_angle_clay.png",
        (1280, 720),
    )

    bpy.ops.wm.save_as_mainfile(filepath=str(BLEND))
    (OUT_DIR / "refine_metadata.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    (COMPARE / "refine_metadata.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    log(f"DONE size={size}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
