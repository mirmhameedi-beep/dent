#!/usr/bin/env python3
"""Probe camera orientations until front XZ silhouette is captured."""
from __future__ import annotations

import json
import math
import subprocess
from pathlib import Path

import bpy
from mathutils import Vector, Matrix, Euler

ROOT = Path(__file__).resolve().parent
REVIEW = ROOT / "v2_1_review"
REF = ROOT.parent / "references" / "approved-rock-reference.png"
BLEND = ROOT / "Dent_Rock_V2_1_Development.blend"


def log(m: str) -> None:
    print(f"[probe] {m}", flush=True)


def main() -> int:
    bpy.ops.wm.open_mainfile(filepath=str(BLEND))
    obj = bpy.data.objects.get("ROCK_V2_1")
    mat = bpy.data.materials.get("MAT_V21_SilFlat")
    if mat is None:
        mat = bpy.data.materials.new("MAT_V21_SilFlat")
        mat.use_nodes = True
        nt = mat.node_tree
        nt.nodes.clear()
        out = nt.nodes.new("ShaderNodeOutputMaterial")
        em = nt.nodes.new("ShaderNodeEmission")
        em.inputs[0].default_value = (1, 1, 1, 1)
        em.inputs[1].default_value = 3.0
        nt.links.new(em.outputs[0], out.inputs[0])
    mat.use_backface_culling = False
    obj.data.materials.clear()
    obj.data.materials.append(mat)

    for name in ("REF_Front_RenderPlate", "REF_Front_Approved_Rock", "GUIDE_Ground_Plane"):
        o = bpy.data.objects.get(name)
        if o:
            o.hide_render = True
    if bpy.context.scene.world and bpy.context.scene.world.node_tree:
        for n in bpy.context.scene.world.node_tree.nodes:
            if n.type == "BACKGROUND":
                n.inputs[0].default_value = (0, 0, 0, 1)
                n.inputs[1].default_value = 0.0

    deps = bpy.context.evaluated_depsgraph_get()
    eo = obj.evaluated_get(deps)
    bb = [eo.matrix_world @ Vector(c) for c in eo.bound_box]
    xs, ys, zs = [v.x for v in bb], [v.y for v in bb], [v.z for v in bb]
    cx, cz = 0.5 * (min(xs) + max(xs)), 0.5 * (min(zs) + max(zs))
    cy = 0.5 * (min(ys) + max(ys))
    span_x, span_z = max(xs) - min(xs), max(zs) - min(zs)
    log(f"bounds x={min(xs):.3f}..{max(xs):.3f} y={min(ys):.3f}..{max(ys):.3f} z={min(zs):.3f}..{max(zs):.3f}")

    cam_data = bpy.data.cameras.get("CAM_V21_Front") or bpy.data.cameras.new("CAM_V21_Front")
    cam_data.type = "ORTHO"
    cam_data.ortho_scale = max(span_x, span_z * (1024 / 607)) * 1.02
    cam = bpy.data.objects.get("CAM_V21_Front")
    if cam is None:
        cam = bpy.data.objects.new("CAM_V21_Front", cam_data)
        bpy.context.scene.collection.objects.link(cam)
    cam.data = cam_data
    target = Vector((cx, cy, cz))

    probes = []
    # A: +Y loc, track to target with Z up
    probes.append(("plusY_trackZ", Vector((cx, max(ys) + 5, cz)), "trackZ"))
    # B: -Y loc, track to target with Z up (Blender front)
    probes.append(("minusY_trackZ", Vector((cx, min(ys) - 5, cz)), "trackZ"))
    # C: +Y, euler -90,0,0
    probes.append(("plusY_ex-90", Vector((cx, max(ys) + 5, cz)), Euler((math.radians(-90), 0, 0), "XYZ")))
    # D: +Y, euler 90,0,0
    probes.append(("plusY_ex90", Vector((cx, max(ys) + 5, cz)), Euler((math.radians(90), 0, 0), "XYZ")))
    # E: -Y, euler 90,0,0
    probes.append(("minusY_ex90", Vector((cx, min(ys) - 5, cz)), Euler((math.radians(90), 0, 0), "XYZ")))
    # F: +Z top view
    probes.append(("plusZ_trackY", Vector((cx, cy, max(zs) + 5)), "trackY"))
    # G: +X side
    probes.append(("plusX_trackZ", Vector((max(xs) + 5, cy, cz)), "trackZ"))

    sc = bpy.context.scene
    sc.camera = cam
    sc.render.engine = "BLENDER_EEVEE"
    sc.render.resolution_x = 1024
    sc.render.resolution_y = 607
    sc.render.resolution_percentage = 100
    sc.render.film_transparent = False

    results = []
    for name, loc, rot in probes:
        cam.location = loc
        if rot == "trackZ":
            cam.rotation_euler = (target - loc).to_track_quat("-Z", "Z").to_euler()
        elif rot == "trackY":
            cam.rotation_euler = (target - loc).to_track_quat("-Z", "Y").to_euler()
        else:
            cam.rotation_euler = rot
        # look direction
        look = cam.matrix_world.to_quaternion() @ Vector((0, 0, -1))
        path = REVIEW / f"probe_{name}.png"
        sc.render.filepath = str(path)
        bpy.ops.render.render(write_still=True)
        # quick rgb mean via blender image
        img = bpy.data.images.load(str(path))
        pixels = list(img.pixels)  # rgba float
        bpy.data.images.remove(img)
        # mean of rgb
        n = len(pixels) // 4
        s = 0.0
        mx = 0.0
        for i in range(n):
            v = (pixels[4 * i] + pixels[4 * i + 1] + pixels[4 * i + 2]) / 3
            s += v
            if v > mx:
                mx = v
        mean = s / n
        entry = {
            "name": name,
            "loc": list(loc),
            "look": list(look),
            "rgb_mean": mean,
            "rgb_max": mx,
            "euler": list(cam.rotation_euler),
        }
        results.append(entry)
        log(f"{name} mean={mean:.4f} max={mx:.4f} look={look}")

    # Pick best by rgb_mean and run IoU
    best = max(results, key=lambda e: e["rgb_mean"])
    log(f"BEST {best['name']}")
    # restore best cam
    for name, loc, rot in probes:
        if name == best["name"]:
            cam.location = loc
            if rot == "trackZ":
                cam.rotation_euler = (target - loc).to_track_quat("-Z", "Z").to_euler()
            elif rot == "trackY":
                cam.rotation_euler = (target - loc).to_track_quat("-Z", "Y").to_euler()
            else:
                cam.rotation_euler = rot
            break
    sc.render.filepath = str(REVIEW / "front_sil.png")
    bpy.ops.render.render(write_still=True)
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
    out = {"probes": results, "best": best, "metrics": metrics}
    (REVIEW / "camera_probe.json").write_text(json.dumps(out, indent=2), encoding="utf-8")
    log(f"IoU={metrics.get('iou')} peak={metrics.get('model_moments',{}).get('peak_x')}")

    # clay with best cam
    clay = bpy.data.materials.get("MAT_V21_Clay")
    if clay:
        obj.data.materials.clear()
        obj.data.materials.append(clay)
        sc.render.filepath = str(REVIEW / "front_clay.png")
        bpy.ops.render.render(write_still=True)

    bpy.ops.wm.save_mainfile()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
