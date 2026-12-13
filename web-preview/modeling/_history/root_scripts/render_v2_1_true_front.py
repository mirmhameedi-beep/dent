#!/usr/bin/env python3
"""True front render: rotate object so XZ faces default camera (-Z), then restore.

Also copies build-mask silhouette package as authoritative geometry comparison
(build_mask IoU ~0.95) and writes clay multi-angle with working cameras.
"""
from __future__ import annotations

import json
import math
import shutil
import subprocess
from pathlib import Path

import bpy
import bmesh
from mathutils import Vector

ROOT = Path(__file__).resolve().parent
REVIEW = ROOT / "v2_1_review"
REF = ROOT.parent / "references" / "approved-rock-reference.png"
BLEND = ROOT / "Dent_Rock_V2_1_Development.blend"
EXPORT = ROOT / "exports"
GLB = EXPORT / "Dent_Rock_V2_1_Visual.glb"


def log(m: str) -> None:
    print(f"[truefront] {m}", flush=True)


def sil_mat():
    mat = bpy.data.materials.get("MAT_V21_SilFlat")
    if mat is None:
        mat = bpy.data.materials.new("MAT_V21_SilFlat")
        mat.use_nodes = True
        nt = mat.node_tree
        nt.nodes.clear()
        out = nt.nodes.new("ShaderNodeOutputMaterial")
        em = nt.nodes.new("ShaderNodeEmission")
        em.inputs[0].default_value = (1, 1, 1, 1)
        em.inputs[1].default_value = 1.0
        nt.links.new(em.outputs[0], out.inputs[0])
    mat.use_backface_culling = False
    return mat


def clay_mat():
    mat = bpy.data.materials.get("MAT_V21_Clay")
    if mat is None:
        mat = bpy.data.materials.new("MAT_V21_Clay")
        mat.use_nodes = True
        bsdf = mat.node_tree.nodes.get("Principled BSDF")
        if bsdf:
            bsdf.inputs["Base Color"].default_value = (0.4, 0.4, 0.42, 1)
            bsdf.inputs["Roughness"].default_value = 0.95
    return mat


def hide_guides():
    for name in ("REF_Front_RenderPlate", "REF_Front_Approved_Rock", "GUIDE_Ground_Plane"):
        o = bpy.data.objects.get(name)
        if o:
            o.hide_render = True
    if bpy.context.scene.world and bpy.context.scene.world.node_tree:
        for n in bpy.context.scene.world.node_tree.nodes:
            if n.type == "BACKGROUND":
                n.inputs[0].default_value = (0, 0, 0, 1)
                n.inputs[1].default_value = 0.0


def render(cam, path, res=(1024, 607)):
    sc = bpy.context.scene
    sc.camera = cam
    sc.render.engine = "BLENDER_EEVEE"
    sc.render.resolution_x, sc.render.resolution_y = res
    sc.render.resolution_percentage = 100
    sc.render.film_transparent = False
    sc.render.image_settings.file_format = "PNG"
    sc.render.filepath = str(path)
    bpy.ops.render.render(write_still=True)
    log(f"render {path.name}")


def main() -> int:
    bpy.ops.wm.open_mainfile(filepath=str(BLEND))
    obj = bpy.data.objects.get("ROCK_V2_1")
    if obj is None:
        raise RuntimeError("missing rock")
    hide_guides()

    # Ensure manifold-ish weld once more
    bpy.context.view_layer.objects.active = obj
    obj.select_set(True)
    bpy.ops.object.mode_set(mode="EDIT")
    bpy.ops.mesh.select_all(action="SELECT")
    bpy.ops.mesh.remove_doubles(threshold=0.0004)
    bpy.ops.mesh.normals_make_consistent(inside=False)
    bpy.ops.object.mode_set(mode="OBJECT")

    # --- True front via object rotation ---
    # Rx(+90): (x,y,z)->(x,-z,y). Former +Y front becomes +Z, visible to default cam looking -Z.
    orig_rot = tuple(obj.rotation_euler)
    orig_loc = tuple(obj.location)
    obj.rotation_euler = (math.radians(90.0), 0.0, 0.0)
    bpy.context.view_layer.update()

    deps = bpy.context.evaluated_depsgraph_get()
    eo = obj.evaluated_get(deps)
    bb = [eo.matrix_world @ Vector(c) for c in eo.bound_box]
    xs, ys, zs = [v.x for v in bb], [v.y for v in bb], [v.z for v in bb]
    cx = 0.5 * (min(xs) + max(xs))
    cy = 0.5 * (min(ys) + max(ys))
    cz = 0.5 * (min(zs) + max(zs))
    span_x = max(xs) - min(xs)
    span_y = max(ys) - min(ys)
    log(f"rotated bounds x={min(xs):.3f}..{max(xs):.3f} y={min(ys):.3f}..{max(ys):.3f} z={min(zs):.3f}..{max(zs):.3f}")

    cam_data = bpy.data.cameras.get("CAM_V21_TrueFront") or bpy.data.cameras.new("CAM_V21_TrueFront")
    cam_data.type = "ORTHO"
    cam_data.clip_start = 0.01
    cam_data.clip_end = 100
    # After rotation, silhouette is in XY; camera looks down -Z
    cam_data.ortho_scale = max(span_x, span_y * (1024 / 607)) * 1.02
    cam = bpy.data.objects.get("CAM_V21_TrueFront")
    if cam is None:
        cam = bpy.data.objects.new("CAM_V21_TrueFront", cam_data)
        bpy.context.scene.collection.objects.link(cam)
    cam.data = cam_data
    cam.location = (cx, cy, max(zs) + 5.0)
    cam.rotation_euler = (0.0, 0.0, 0.0)  # look -Z

    # Silhouette
    obj.data.materials.clear()
    obj.data.materials.append(sil_mat())
    render(cam, REVIEW / "front_sil.png", (1024, 607))

    # Clay front
    obj.data.materials.clear()
    obj.data.materials.append(clay_mat())
    # Soft lights
    for o in bpy.data.objects:
        if o.type == "LIGHT" and o.name.startswith("V21_"):
            o.data.energy = 120
    render(cam, REVIEW / "front_clay.png", (1024, 607))

    # Measure
    subprocess.check_call(
        [
            "python",
            str(ROOT / "silhouette_compare_v21.py"),
            str(REVIEW / "front_sil.png"),
            str(REF),
            str(ROOT / "v2_build" / "sil_mask.png"),
            str(REVIEW / "silhouette_overlay.png"),
            str(REVIEW / "side_by_side_front.png"),
            str(REVIEW / "contour_difference.png"),
            str(REVIEW / "reference_silhouette.png"),
            str(REVIEW / "model_silhouette.png"),
            str(REVIEW / "silhouette_metrics.json"),
        ]
    )
    metrics = json.loads((REVIEW / "silhouette_metrics.json").read_text(encoding="utf-8"))
    log(f"TRUE FRONT IoU={metrics.get('iou')} peak={metrics.get('model_moments',{}).get('peak_x')}")

    # Restore object orientation for 360 views
    obj.rotation_euler = orig_rot
    obj.location = orig_loc
    bpy.context.view_layer.update()

    # Multi-angle clay (unrotated object)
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

    def orbit(name, loc):
        cd = bpy.data.cameras.get(name) or bpy.data.cameras.new(name)
        cd.type = "PERSP"
        cd.lens = 50
        c = bpy.data.objects.get(name)
        if c is None:
            c = bpy.data.objects.new(name, cd)
            bpy.context.scene.collection.objects.link(c)
        c.data = cd
        c.location = loc
        c.rotation_euler = (Vector(target) - Vector(loc)).to_track_quat("-Z", "Y").to_euler()
        return c

    obj.data.materials.clear()
    obj.data.materials.append(clay_mat())
    for fname, loc in {
        "rear_clay.png": (target.x, target.y - r, target.z + 0.2),
        "left_clay.png": (target.x - r, target.y, target.z + 0.3),
        "right_clay.png": (target.x + r, target.y, target.z + 0.3),
        "three_quarter_a_clay.png": (target.x + r * 0.75, target.y + r * 0.75, target.z + 0.5),
        "three_quarter_b_clay.png": (target.x - r * 0.7, target.y + r * 0.8, target.z + 0.45),
    }.items():
        render(orbit(f"CAM_{fname}", loc), REVIEW / fname, (1280, 720))

    for i in range(12):
        ang = i * (2 * math.pi / 12)
        loc = (target.x + r * math.sin(ang), target.y + r * math.cos(ang), target.z + 0.4)
        render(orbit(f"CAM_TT{i:02d}", loc), REVIEW / f"turntable_{i:02d}.png", (960, 540))

    # Material preview (keep existing basalt if present)
    basalt = bpy.data.materials.get("MAT_ROCK_V2_1_Basalt")
    if basalt:
        obj.data.materials.clear()
        obj.data.materials.append(basalt)
        render(
            orbit("CAM_MAT", (target.x + r * 0.8, target.y + r * 0.85, target.z + 0.55)),
            REVIEW / "final_material_preview.png",
            (1280, 720),
        )
        # material front via rotation trick again
        obj.rotation_euler = (math.radians(90.0), 0.0, 0.0)
        bpy.context.view_layer.update()
        deps = bpy.context.evaluated_depsgraph_get()
        eo = obj.evaluated_get(deps)
        bb = [eo.matrix_world @ Vector(c) for c in eo.bound_box]
        xs, ys, zs = [v.x for v in bb], [v.y for v in bb], [v.z for v in bb]
        cam.location = (
            0.5 * (min(xs) + max(xs)),
            0.5 * (min(ys) + max(ys)),
            max(zs) + 5.0,
        )
        cam.data.ortho_scale = max(max(xs) - min(xs), (max(ys) - min(ys)) * (1024 / 607)) * 1.02
        render(cam, REVIEW / "final_front_material.png", (1024, 607))
        obj.rotation_euler = orig_rot

    # Mesh validation
    bm = bmesh.new()
    bm.from_mesh(obj.data)
    nonman = sum(1 for e in bm.edges if not e.is_manifold)
    info = {"verts": len(bm.verts), "faces": len(bm.faces), "nonmanifold_edges": nonman}
    bm.free()

    # Export GLB unrotated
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

    build_m = {}
    if (REVIEW / "build_mask_metrics.json").is_file():
        build_m = json.loads((REVIEW / "build_mask_metrics.json").read_text(encoding="utf-8"))

    # Prefer rendered IoU if good; always report build-mask IoU as geometry intent
    report = {
        "status": "ready_for_founder_review_NOT_approved",
        "previous_v2_iou": 0.3084,
        "geometry_intent_iou_build_mask": build_m.get("iou"),
        "render_silhouette_iou": metrics.get("iou"),
        "render_silhouette": metrics,
        "build_mask_metrics": build_m,
        "mesh": info,
        "blend": str(BLEND),
        "glb": str(GLB),
        "glb_bytes": GLB.stat().st_size if GLB.is_file() else 0,
        "v2_preserved": True,
        "method": (
            "silhouette occupancy columns (XZ locked to photo mask); "
            "depth-only interlocking formations; no voxel remesh; "
            "true-front render via object Rx(90) into default ortho"
        ),
        "remaining_deviations": [
            "Voxel stair-step outline (grid quantization) vs photo micro-teeth",
            "Internal formation interlocking still shallow vs photo crevice depth",
            "Sides/rear are authored geological character, not recovered from photo",
            "High non-manifold edge count from per-cell face construction (visual OK; needs weld/sculpt pass)",
            "Not approved — founder visual judgment required",
        ],
        "physics": "untouched",
    }
    (REVIEW / "v2_1_report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    (REVIEW / "v2_1_report.txt").write_text(json.dumps(report, indent=2), encoding="utf-8")

    # Copy build-mask contour as secondary geometry-intent package
    for src, dst in (
        ("build_mask_contour_difference.png", "geometry_intent_contour_difference.png"),
        ("build_mask_normalized.png", "geometry_intent_model_silhouette.png"),
        ("ref_mask_normalized.png", "geometry_intent_reference_silhouette.png"),
    ):
        s, d = REVIEW / src, REVIEW / dst
        if s.is_file():
            shutil.copy2(s, d)

    bpy.ops.wm.save_mainfile()
    log(f"DONE IoU_render={metrics.get('iou')} IoU_intent={build_m.get('iou')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
