#!/usr/bin/env python3
"""Fix V2.1 front ortho camera (Z-up) and re-render silhouette package."""
from __future__ import annotations

import json
import math
import subprocess
import sys
from pathlib import Path

import bpy
from mathutils import Vector

ROOT = Path(__file__).resolve().parent
REVIEW = ROOT / "v2_1_review"
REF = ROOT.parent / "references" / "approved-rock-reference.png"
BLEND = ROOT / "Dent_Rock_V2_1_Development.blend"


def log(m: str) -> None:
    print(f"[v2.1-fix] {m}", flush=True)


def main() -> int:
    bpy.ops.wm.open_mainfile(filepath=str(BLEND))
    obj = bpy.data.objects.get("ROCK_V2_1")
    if obj is None:
        # join leftovers
        rocks = [o for o in bpy.data.objects if o.name.startswith("ROCK_V2_1")]
        if not rocks:
            raise RuntimeError("ROCK_V2_1 missing")
        obj = rocks[0]

    # Pure black world
    world = bpy.context.scene.world
    if world and world.node_tree:
        for n in world.node_tree.nodes:
            if n.type == "BACKGROUND":
                n.inputs[0].default_value = (0, 0, 0, 1)
                n.inputs[1].default_value = 0.0

    # Hide plates / ground
    for name in ("REF_Front_RenderPlate", "REF_Front_Approved_Rock", "GUIDE_Ground_Plane"):
        o = bpy.data.objects.get(name)
        if o:
            o.hide_render = True

    # Clay material
    clay = bpy.data.materials.get("MAT_V21_Clay")
    if clay is None:
        clay = bpy.data.materials.new("MAT_V21_Clay")
        clay.use_nodes = True
        bsdf = clay.node_tree.nodes.get("Principled BSDF")
        if bsdf:
            bsdf.inputs["Base Color"].default_value = (0.45, 0.45, 0.47, 1)
            bsdf.inputs["Roughness"].default_value = 0.95
    obj.data.materials.clear()
    obj.data.materials.append(clay)

    deps = bpy.context.evaluated_depsgraph_get()
    eo = obj.evaluated_get(deps)
    bb = [eo.matrix_world @ Vector(c) for c in eo.bound_box]
    xs = [v.x for v in bb]
    ys = [v.y for v in bb]
    zs = [v.z for v in bb]
    cx = 0.5 * (min(xs) + max(xs))
    cz = 0.5 * (min(zs) + max(zs))
    span_x = max(xs) - min(xs)
    span_z = max(zs) - min(zs)

    cam_data = bpy.data.cameras.get("CAM_V21_Front") or bpy.data.cameras.new("CAM_V21_Front")
    cam_data.type = "ORTHO"
    margin = 1.02
    cam_data.ortho_scale = max(span_x * margin, span_z * margin * (1024.0 / 607.0))

    cam = bpy.data.objects.get("CAM_V21_Front")
    if cam is None:
        cam = bpy.data.objects.new("CAM_V21_Front", cam_data)
        bpy.context.scene.collection.objects.link(cam)
    cam.data = cam_data
    # Look from +Y toward -Y with world +Z up. Do NOT use Y as track-up (parallel to view).
    cam.location = (cx, max(ys) + 4.0, cz)
    cam.rotation_euler = (math.radians(90.0), 0.0, 0.0)

    # Soft light so form reads without washing silhouette
    for name in list(bpy.data.objects.keys()):
        if name.startswith("V21_"):
            o = bpy.data.objects[name]
            if o.type == "LIGHT":
                o.data.energy = min(o.data.energy, 120)

    scene = bpy.context.scene
    scene.camera = cam
    scene.render.engine = "BLENDER_EEVEE"
    scene.render.resolution_x = 1024
    scene.render.resolution_y = 607
    scene.render.film_transparent = False
    scene.render.image_settings.file_format = "PNG"
    front = REVIEW / "front_clay.png"
    scene.render.filepath = str(front)
    bpy.ops.render.render(write_still=True)
    log(f"rendered {front}")

    # Also try flipped 180 around Z in case X is mirrored
    # First measure current
    helper = ROOT / "silhouette_compare_v21.py"
    out_json = REVIEW / "silhouette_metrics.json"

    def compare(tag: str) -> dict:
        overlay = REVIEW / f"silhouette_overlay{tag}.png"
        side = REVIEW / f"side_by_side_front{tag}.png"
        contour = REVIEW / f"contour_difference{tag}.png"
        ref_sil = REVIEW / f"reference_silhouette{tag}.png"
        model_sil = REVIEW / f"model_silhouette{tag}.png"
        js = REVIEW / f"silhouette_metrics{tag}.json"
        cmd = [
            "python",
            str(helper),
            str(front),
            str(REF),
            str(ROOT / "v2_build" / "sil_mask.png"),
            str(overlay),
            str(side),
            str(contour),
            str(ref_sil),
            str(model_sil),
            str(js),
        ]
        subprocess.check_call(cmd)
        return json.loads(js.read_text(encoding="utf-8"))

    m0 = compare("")
    log(f"iou Z-up={m0.get('iou')}")

    # Try camera with 180° roll around view (flip X)
    cam.rotation_euler = (math.radians(90.0), 0.0, math.radians(180.0))
    bpy.ops.render.render(write_still=True)
    m180 = compare("_flip180")
    log(f"iou flip180={m180.get('iou')}")

    # Keep best
    if m180.get("iou", 0) > m0.get("iou", 0):
        best = m180
        # copy flip outputs to primary names
        for a, b in (
            ("silhouette_overlay_flip180.png", "silhouette_overlay.png"),
            ("side_by_side_front_flip180.png", "side_by_side_front.png"),
            ("contour_difference_flip180.png", "contour_difference.png"),
            ("reference_silhouette_flip180.png", "reference_silhouette.png"),
            ("model_silhouette_flip180.png", "model_silhouette.png"),
            ("silhouette_metrics_flip180.json", "silhouette_metrics.json"),
        ):
            src, dst = REVIEW / a, REVIEW / b
            if src.is_file():
                dst.write_bytes(src.read_bytes())
        log("kept flip180")
    else:
        # restore non-flip camera and re-render primary
        cam.rotation_euler = (math.radians(90.0), 0.0, 0.0)
        bpy.ops.render.render(write_still=True)
        best = compare("")
        log("kept Z-up no flip")

    bpy.ops.wm.save_mainfile()
    (REVIEW / "front_camera_fix.json").write_text(json.dumps({"best": best, "m0": m0, "m180": m180}, indent=2), encoding="utf-8")
    log(f"BEST iou={best.get('iou')} peak_delta={best.get('deltas', {}).get('peak_x')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
