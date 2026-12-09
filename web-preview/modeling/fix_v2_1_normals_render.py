#!/usr/bin/env python3
"""Flip/recalc normals so +Y camera sees front faces; remeasure silhouette IoU."""
from __future__ import annotations

import json
import math
import subprocess
from pathlib import Path

import bpy
import bmesh
from mathutils import Vector

ROOT = Path(__file__).resolve().parent
REVIEW = ROOT / "v2_1_review"
REF = ROOT.parent / "references" / "approved-rock-reference.png"
BLEND = ROOT / "Dent_Rock_V2_1_Development.blend"


def log(m: str) -> None:
    print(f"[v2.1n] {m}", flush=True)


def main() -> int:
    bpy.ops.wm.open_mainfile(filepath=str(BLEND))
    obj = bpy.data.objects.get("ROCK_V2_1")
    if obj is None:
        raise RuntimeError("missing rock")

    bpy.context.view_layer.objects.active = obj
    obj.select_set(True)

    # Weld + consistent normals
    bpy.ops.object.mode_set(mode="EDIT")
    bpy.ops.mesh.select_all(action="SELECT")
    bpy.ops.mesh.remove_doubles(threshold=0.0005)
    bpy.ops.mesh.normals_make_consistent(inside=False)
    bpy.ops.object.mode_set(mode="OBJECT")

    # Check average front-face normal (faces with center y near max)
    bm = bmesh.new()
    bm.from_mesh(obj.data)
    bm.normal_update()
    frontish = []
    for f in bm.faces:
        c = f.calc_center_median()
        if c.y > -0.05:
            frontish.append(f.normal.y)
    avg_ny = sum(frontish) / max(len(frontish), 1)
    log(f"avg frontish normal.y={avg_ny:.3f} n={len(frontish)}")
    if avg_ny < 0:
        bpy.ops.object.mode_set(mode="EDIT")
        bpy.ops.mesh.select_all(action="SELECT")
        bpy.ops.mesh.flip_normals()
        bpy.ops.object.mode_set(mode="OBJECT")
        log("flipped normals")
    bm.free()

    # Nonmanifold count
    bm = bmesh.new()
    bm.from_mesh(obj.data)
    nonman = sum(1 for e in bm.edges if not e.is_manifold)
    log(f"verts={len(bm.verts)} faces={len(bm.faces)} nonmanifold={nonman}")
    bm.free()

    # Flat emission mat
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
    # Also disable shadow / ensure visible: use both emission and force single sided off
    mat.use_backface_culling = False
    obj.data.materials.clear()
    obj.data.materials.append(mat)

    for name in ("REF_Front_RenderPlate", "REF_Front_Approved_Rock", "GUIDE_Ground_Plane"):
        o = bpy.data.objects.get(name)
        if o:
            o.hide_render = True
    world = bpy.context.scene.world
    if world and world.node_tree:
        for n in world.node_tree.nodes:
            if n.type == "BACKGROUND":
                n.inputs[0].default_value = (0, 0, 0, 1)
                n.inputs[1].default_value = 0.0

    deps = bpy.context.evaluated_depsgraph_get()
    eo = obj.evaluated_get(deps)
    bb = [eo.matrix_world @ Vector(c) for c in eo.bound_box]
    xs, ys, zs = [v.x for v in bb], [v.y for v in bb], [v.z for v in bb]
    cx = 0.5 * (min(xs) + max(xs))
    cz = 0.5 * (min(zs) + max(zs))
    span_x = max(xs) - min(xs)
    span_z = max(zs) - min(zs)

    cam_data = bpy.data.cameras.get("CAM_V21_Front") or bpy.data.cameras.new("CAM_V21_Front")
    cam_data.type = "ORTHO"
    cam_data.ortho_scale = max(span_x, span_z * (1024 / 607)) * 1.02
    cam = bpy.data.objects.get("CAM_V21_Front")
    if cam is None:
        cam = bpy.data.objects.new("CAM_V21_Front", cam_data)
        bpy.context.scene.collection.objects.link(cam)
    cam.data = cam_data
    cam.location = (cx, max(ys) + 6.0, cz)
    cam.rotation_euler = (math.radians(90), 0, 0)

    sc = bpy.context.scene
    sc.camera = cam
    sc.render.engine = "BLENDER_EEVEE"
    sc.render.resolution_x = 1024
    sc.render.resolution_y = 607
    sc.render.resolution_percentage = 100
    sc.render.film_transparent = False
    sc.render.filepath = str(REVIEW / "front_sil.png")
    bpy.ops.render.render(write_still=True)

    # Compare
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
    m = json.loads((REVIEW / "silhouette_metrics.json").read_text(encoding="utf-8"))
    log(f"IoU after normal fix={m.get('iou')} peak={m.get('model_moments',{}).get('peak_x')}")

    # Clay beauty pass
    clay = bpy.data.materials.get("MAT_V21_Clay")
    if clay is None:
        clay = bpy.data.materials.new("MAT_V21_Clay")
        clay.use_nodes = True
        bsdf = clay.node_tree.nodes.get("Principled BSDF")
        if bsdf:
            bsdf.inputs["Base Color"].default_value = (0.4, 0.4, 0.42, 1)
            bsdf.inputs["Roughness"].default_value = 0.95
    obj.data.materials.clear()
    obj.data.materials.append(clay)
    sc.render.filepath = str(REVIEW / "front_clay.png")
    bpy.ops.render.render(write_still=True)

    # Update report
    report_path = REVIEW / "v2_1_report.json"
    report = json.loads(report_path.read_text(encoding="utf-8")) if report_path.is_file() else {}
    report["render_silhouette"] = m
    report["nonmanifold_after_weld"] = nonman
    report["normal_fix_avg_ny"] = avg_ny
    report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    (REVIEW / "v2_1_report.txt").write_text(json.dumps(report, indent=2), encoding="utf-8")

    bpy.ops.wm.save_mainfile()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
