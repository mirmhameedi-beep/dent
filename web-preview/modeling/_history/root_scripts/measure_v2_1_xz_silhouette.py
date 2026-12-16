#!/usr/bin/env python3
"""Ground-truth front silhouette: rasterize mesh XZ projection vs photo mask.

Also re-renders with corrected ortho camera (res 100%, Z-up from +Y).
"""
from __future__ import annotations

import json
import math
import subprocess
from pathlib import Path

import bpy
import bmesh
import numpy as np
from mathutils import Vector

ROOT = Path(__file__).resolve().parent
REVIEW = ROOT / "v2_1_review"
REF = ROOT.parent / "references" / "approved-rock-reference.png"
BLEND = ROOT / "Dent_Rock_V2_1_Development.blend"
NPZ = ROOT / "v2_build" / "silhouette_data.npz"


def log(m: str) -> None:
    print(f"[v2.1-xz] {m}", flush=True)


def _fill_triangle(img: np.ndarray, p0, p1, p2) -> None:
    th, tw = img.shape
    xs = [p0[0], p1[0], p2[0]]
    ys = [p0[1], p1[1], p2[1]]
    minx = max(0, int(math.floor(min(xs))))
    maxx = min(tw - 1, int(math.ceil(max(xs))))
    miny = max(0, int(math.floor(min(ys))))
    maxy = min(th - 1, int(math.ceil(max(ys))))
    ax, ay = p0
    bx, by = p1
    cx, cy = p2
    denom = (by - cy) * (ax - cx) + (cx - bx) * (ay - cy)
    if abs(denom) < 1e-12:
        return
    for y in range(miny, maxy + 1):
        for x in range(minx, maxx + 1):
            w1 = ((by - cy) * (x - cx) + (cx - bx) * (y - cy)) / denom
            w2 = ((cy - ay) * (x - cx) + (ax - cx) * (y - cy)) / denom
            w3 = 1.0 - w1 - w2
            if w1 >= -0.02 and w2 >= -0.02 and w3 >= -0.02:
                img[y, x] = True


def rasterize_xz(obj, world_w, world_h, tw=480, th=320) -> np.ndarray:
    """Orthographic silhouette in XZ matching photo framing (x in [-w/2,w/2], z in [0,h])."""
    deps = bpy.context.evaluated_depsgraph_get()
    eo = obj.evaluated_get(deps)
    mesh = eo.to_mesh()
    img = np.zeros((th, tw), dtype=bool)

    def to_px(x, z):
        px = (x / world_w + 0.5) * (tw - 1)
        py = (1.0 - z / max(world_h, 1e-6)) * (th - 1)
        return (px, py)

    # Sample every Nth face for speed, plus all boundary-ish by also marking verts
    step = 1
    for pi, poly in enumerate(mesh.polygons):
        if pi % step != 0:
            continue
        pts = []
        for vi in poly.vertices:
            co = eo.matrix_world @ mesh.vertices[vi].co
            pts.append(to_px(co.x, co.z))
        if len(pts) < 3:
            continue
        for i in range(1, len(pts) - 1):
            _fill_triangle(img, pts[0], pts[i], pts[i + 1])
    eo.to_mesh_clear()
    return img


def normalize_mask(m: np.ndarray, tw=480, th=320) -> np.ndarray:
    ys, xs = np.where(m)
    if len(xs) == 0:
        return np.zeros((th, tw), dtype=bool)
    crop = m[ys.min() : ys.max() + 1, xs.min() : xs.max() + 1]
    # Nearest-neighbor resize without PIL
    ch, cw = crop.shape
    out = np.zeros((th, tw), dtype=bool)
    for y in range(th):
        sy = min(ch - 1, int(y * ch / th))
        for x in range(tw):
            sx = min(cw - 1, int(x * cw / tw))
            out[y, x] = crop[sy, sx]
    return out


def moments(m: np.ndarray) -> dict:
    ys, xs = np.where(m)
    h, w = m.shape
    if len(xs) == 0:
        return {}
    top = int(ys.min())
    return {
        "centroid_x": float(xs.mean() / (w - 1)),
        "peak_x": float(xs[ys == top].mean() / (w - 1)),
        "base_width_frac": float((xs[ys >= int(ys.max() - 0.1 * (ys.max() - ys.min() + 1))].max() - xs[ys >= int(ys.max() - 0.1 * (ys.max() - ys.min() + 1))].min() + 1) / w),
        "fill": float(m.mean()),
        "aspect_wh": float((xs.max() - xs.min() + 1) / (ys.max() - ys.min() + 1)),
    }


def main() -> int:
    bpy.ops.wm.open_mainfile(filepath=str(BLEND))
    obj = bpy.data.objects.get("ROCK_V2_1")
    if obj is None:
        raise RuntimeError("missing ROCK_V2_1")

    data = np.load(NPZ)
    world_w = float(data["world_w"])
    world_h = float(data["world_h"])
    rock = np.asarray(data["rock"], dtype=bool)

    # Faster path: dump verts to NPZ, rasterize in system Python with PIL
    deps = bpy.context.evaluated_depsgraph_get()
    eo = obj.evaluated_get(deps)
    mesh = eo.to_mesh()
    faces = []
    for poly in mesh.polygons:
        coords = []
        for vi in poly.vertices:
            co = eo.matrix_world @ mesh.vertices[vi].co
            coords.append([float(co.x), float(co.z)])
        if len(coords) >= 3:
            faces.append(coords)
    eo.to_mesh_clear()
    dump = REVIEW / "_mesh_xz_faces.npz"
    # store as object array
    np.savez_compressed(dump, world_w=world_w, world_h=world_h, n_faces=len(faces))
    # write faces as JSON for system python (npz faces too awkward with variable len)
    faces_json = REVIEW / "_mesh_xz_faces.json"
    faces_json.write_text(json.dumps({"world_w": world_w, "world_h": world_h, "faces": faces[:8000]}), encoding="utf-8")
    log(f"exported {min(len(faces), 8000)}/{len(faces)} faces for XZ measure")

    subprocess.check_call(
        [
            "python",
            str(ROOT / "rasterize_xz_helper.py"),
            str(faces_json),
            str(ROOT / "v2_build" / "sil_mask.png"),
            str(REVIEW),
        ]
    )
    report = json.loads((REVIEW / "xz_silhouette_metrics.json").read_text(encoding="utf-8"))
    report["verts"] = len(obj.data.vertices)
    report["faces"] = len(obj.data.polygons)
    log(json.dumps({k: report[k] for k in report if k != "faces_sample"}, indent=2))

    # ---- Fix camera render properly ----
    world = bpy.context.scene.world
    if world and world.node_tree:
        for n in world.node_tree.nodes:
            if n.type == "BACKGROUND":
                n.inputs[0].default_value = (0, 0, 0, 1)
                n.inputs[1].default_value = 0.0

    for name in ("REF_Front_RenderPlate", "REF_Front_Approved_Rock", "GUIDE_Ground_Plane"):
        o = bpy.data.objects.get(name)
        if o:
            o.hide_render = True

    clay = bpy.data.materials.get("MAT_V21_Clay")
    if clay is None:
        clay = bpy.data.materials.new("MAT_V21_Clay")
        clay.use_nodes = True
        bsdf = clay.node_tree.nodes.get("Principled BSDF")
        if bsdf:
            bsdf.inputs["Base Color"].default_value = (0.42, 0.42, 0.44, 1)
            bsdf.inputs["Roughness"].default_value = 0.95
    obj.data.materials.clear()
    obj.data.materials.append(clay)

    # Dim lights for silhouette clarity
    for o in bpy.data.objects:
        if o.type == "LIGHT":
            o.hide_render = False
            if o.name.startswith("V21_"):
                o.data.energy = 80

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
    cam_data.ortho_scale = max(span_x, span_z * (1024 / 607)) * 1.02
    cam = bpy.data.objects.get("CAM_V21_Front")
    if cam is None:
        cam = bpy.data.objects.new("CAM_V21_Front", cam_data)
        bpy.context.scene.collection.objects.link(cam)
    cam.data = cam_data
    cam.location = (cx, max(ys) + 5.0, cz)
    # Explicit: look -Y, Z up. Blender Euler XYZ.
    cam.rotation_euler = (math.radians(90), 0, 0)
    # Clear parent/constraints
    cam.parent = None
    cam.constraints.clear()

    scene = bpy.context.scene
    scene.camera = cam
    scene.render.resolution_x = 1024
    scene.render.resolution_y = 607
    scene.render.resolution_percentage = 100
    scene.render.film_transparent = False
    scene.render.engine = "BLENDER_EEVEE"
    scene.render.image_settings.file_format = "PNG"
    scene.render.filepath = str(REVIEW / "front_clay.png")
    bpy.ops.render.render(write_still=True)
    log("rendered front_clay 1024x607")

    # Run image compare
    subprocess.check_call(
        [
            "python",
            str(ROOT / "silhouette_compare_v21.py"),
            str(REVIEW / "front_clay.png"),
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
    img_m = json.loads((REVIEW / "silhouette_metrics.json").read_text(encoding="utf-8"))
    report["render_iou_bbox_normalized"] = img_m.get("iou")
    report["render_metrics"] = img_m
    (REVIEW / "xz_silhouette_metrics.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    log(f"render_iou={img_m.get('iou')}")

    bpy.ops.wm.save_mainfile()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
