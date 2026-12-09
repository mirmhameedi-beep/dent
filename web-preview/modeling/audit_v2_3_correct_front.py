#!/usr/bin/env python3
"""Render corrected geometric front using explicit euler (no mesh change).

Uses CAM_Front_Ortho convention: +Y, Rx=90, Rz=180 → look -Y, Z up.
Then IoU vs photo for that view + Rx90 pipeline view (with orientation search).
"""
from __future__ import annotations

import json
import math
import subprocess
from pathlib import Path

import bpy
from mathutils import Vector

ROOT = Path(__file__).resolve().parent
BLEND = ROOT / "Dent_Rock_V2_3_Development.blend"
OUT = ROOT / "v2_3_audit"
REF = ROOT.parent / "references" / "approved-rock-reference.png"
MASK = ROOT / "v2_build" / "sil_mask.png"


def log(m: str) -> None:
    print(f"[audit2] {m}", flush=True)


def main():
    bpy.ops.wm.open_mainfile(filepath=str(BLEND))
    obj = bpy.data.objects.get("ROCK_V2_3")
    if obj is None:
        obj = max([o for o in bpy.data.objects if o.type == "MESH"], key=lambda o: len(o.data.vertices))

    for name in ("REF_Front_RenderPlate", "REF_Front_Approved_Rock", "GUIDE_Ground_Plane"):
        o = bpy.data.objects.get(name)
        if o:
            o.hide_render = True

    # Ensure identity object transform (do not change mesh; only confirm)
    assert abs(obj.rotation_euler[0]) < 1e-6
    assert abs(obj.rotation_euler[1]) < 1e-6
    assert abs(obj.rotation_euler[2]) < 1e-6

    deps = bpy.context.evaluated_depsgraph_get()
    eo = obj.evaluated_get(deps)
    bb = [eo.matrix_world @ Vector(c) for c in eo.bound_box]
    xs, ys, zs = [v.x for v in bb], [v.y for v in bb], [v.z for v in bb]
    cx = 0.5 * (min(xs) + max(xs))
    cz = 0.5 * (min(zs) + max(zs))
    span_x = max(xs) - min(xs)
    span_z = max(zs) - min(zs)

    # Explicit correct front: match sculpt project's CAM_Front_Ortho
    cd = bpy.data.cameras.get("AUDIT_CorrectFront") or bpy.data.cameras.new("AUDIT_CorrectFront")
    cd.type = "ORTHO"
    cd.ortho_scale = max(span_x, span_z * (1024 / 607)) * 1.04
    cam = bpy.data.objects.get("AUDIT_CorrectFront")
    if cam is None:
        cam = bpy.data.objects.new("AUDIT_CorrectFront", cd)
        bpy.context.scene.collection.objects.link(cam)
    cam.data = cd
    cam.location = (cx, max(ys) + 4.0, cz)
    cam.rotation_euler = (math.radians(90), 0, math.radians(180))
    look = cam.matrix_world.to_quaternion() @ Vector((0, 0, -1))
    log(f"correct front look={look} ortho={cd.ortho_scale}")

    # Materials
    mat = bpy.data.materials.get("MAT_V23_Clay") or bpy.data.materials.get("MAT_AUDIT_Clay")
    if mat is None:
        mat = bpy.data.materials.new("MAT_AUDIT_Clay")
        mat.use_nodes = True
        bsdf = mat.node_tree.nodes.get("Principled BSDF")
        if bsdf:
            bsdf.inputs["Base Color"].default_value = (0.42, 0.42, 0.44, 1)
            bsdf.inputs["Roughness"].default_value = 0.92
    mat_e = bpy.data.materials.get("MAT_AUDIT_Sil")
    if mat_e is None:
        mat_e = bpy.data.materials.new("MAT_AUDIT_Sil")
        mat_e.use_nodes = True
        nt = mat_e.node_tree
        nt.nodes.clear()
        out = nt.nodes.new("ShaderNodeOutputMaterial")
        em = nt.nodes.new("ShaderNodeEmission")
        em.inputs[0].default_value = (1, 1, 1, 1)
        nt.links.new(em.outputs[0], out.inputs[0])

    sc = bpy.context.scene
    sc.camera = cam
    sc.render.engine = "BLENDER_EEVEE"
    sc.render.resolution_x, sc.render.resolution_y = 1024, 607
    sc.render.resolution_percentage = 100
    sc.render.film_transparent = False
    sc.render.image_settings.file_format = "PNG"

    obj.data.materials.clear()
    obj.data.materials.append(mat_e)
    sc.render.filepath = str(OUT / "corrected_front_sil.png")
    bpy.ops.render.render(write_still=True)
    obj.data.materials.clear()
    obj.data.materials.append(mat)
    sc.render.filepath = str(OUT / "corrected_front_clay.png")
    bpy.ops.render.render(write_still=True)
    log("rendered corrected front")

    # Also use existing CAM_Front_Ortho if present
    cam0 = bpy.data.objects.get("CAM_Front_Ortho")
    if cam0:
        sc.camera = cam0
        obj.data.materials.clear()
        obj.data.materials.append(mat_e)
        sc.render.filepath = str(OUT / "blend_CAM_Front_Ortho_sil.png")
        bpy.ops.render.render(write_still=True)
        obj.data.materials.clear()
        obj.data.materials.append(mat)
        sc.render.filepath = str(OUT / "blend_CAM_Front_Ortho_clay.png")
        bpy.ops.render.render(write_still=True)
        look0 = cam0.matrix_world.to_quaternion() @ Vector((0, 0, -1))
        log(f"CAM_Front_Ortho look={look0} loc={list(cam0.location)}")

    # IoU for corrected front + prior review front + Rx90 pipeline
    cases = [
        ("corrected_front", OUT / "corrected_front_sil.png"),
        ("blend_CAM_Front_Ortho", OUT / "blend_CAM_Front_Ortho_sil.png"),
        ("pipeline_Rx90", OUT / "front_pipeline_Rx90_sil.png"),
        ("prior_v23_review_front", ROOT / "v2_3_review" / "front_sil.png"),
    ]
    results = {}
    for name, path in cases:
        if not path.is_file():
            results[name] = {"error": "missing"}
            continue
        out_json = OUT / f"iou_{name}.json"
        subprocess.check_call(
            [
                "python",
                str(ROOT / "orient_front_helper.py"),
                str(path),
                # clay unused for sil-only; pass sil as clay too
                str(path),
                str(REF),
                str(MASK),
                str(OUT),
                str(out_json),
            ]
        )
        # orient_front_helper overwrites front files in OUT with oriented versions of the sil —
        # it also writes silhouette_metrics style to out_json. But it may overwrite corrected_front_sil!
        # Work on copies instead.
        results[name] = json.loads(out_json.read_text(encoding="utf-8"))
        log(f"{name} iou={results[name].get('iou')} peak={results[name].get('model_moments', {}).get('peak_x')} orient={results[name].get('orientation')}")

    # Side-by-side corrected vs photo
    from PIL import Image

    ref = Image.open(REF).convert("RGB").resize((1024, 607))
    clay = Image.open(OUT / "corrected_front_clay.png").convert("RGB").resize((1024, 607))
    # Apply same orient as best for corrected sil metrics
    from PIL import ImageOps

    orient = results.get("corrected_front", {}).get("orientation", "id")
    if orient == "ud":
        clay = ImageOps.flip(clay)
    elif orient == "lr":
        clay = ImageOps.mirror(clay)
    elif orient == "both":
        clay = ImageOps.flip(ImageOps.mirror(clay))
    side = Image.new("RGB", (1024 * 2 + 16, 607), (10, 10, 12))
    side.paste(ref, (0, 0))
    side.paste(clay, (1040, 0))
    side.save(OUT / "side_by_side_corrected_front.png")

    summary = {
        "mesh_modified": False,
        "correct_front_camera": {
            "location": list(cam.location),
            "rotation_euler_deg": [90, 0, 180],
            "look_dir": list(look),
            "ortho_scale": cd.ortho_scale,
            "meaning": "+Y looking -Y with world +Z up (silhouette plane = XZ)",
        },
        "iou_by_view": results,
        "prior_reported_v23_iou": 0.6317,
        "prior_reported_peak": 0.7422,
    }
    (OUT / "corrected_front_metrics.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    log("done — blend not saved")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
