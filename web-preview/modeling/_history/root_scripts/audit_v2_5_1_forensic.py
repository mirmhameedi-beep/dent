#!/usr/bin/env python3
"""V2.5.1 read-only forensic audit — diagnostic renders + mask registration.

Does NOT modify or save Dent_Rock_V2_5_Development.blend.
Does NOT overwrite historical v2_5_review silhouette_metrics.json.
Writes only under v2_5_review/v2_5_1_audit/.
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
from PIL import Image, ImageDraw, ImageFont, ImageOps

ROOT = Path(__file__).resolve().parent
BLEND = ROOT / "Dent_Rock_V2_5_Development.blend"
REF = ROOT.parent / "references" / "approved-rock-reference.png"
MASK = ROOT / "v2_build" / "sil_mask.png"
REVIEW = ROOT / "v2_5_review"
OUT = REVIEW / "v2_5_1_audit"
HIST_METRICS = REVIEW / "silhouette_metrics.json"


def log(m: str) -> None:
    print(f"[v2.5.1] {m}", flush=True)


def load_font(size: int):
    for name in ("C:/Windows/Fonts/segoeui.ttf", "C:/Windows/Fonts/arial.ttf"):
        p = Path(name)
        if p.is_file():
            return ImageFont.truetype(str(p), size=size)
    return ImageFont.load_default()


def sil_from_rgb(arr: np.ndarray, thr: float = 0.05) -> np.ndarray:
    lum = 0.2126 * arr[:, :, 0] + 0.7152 * arr[:, :, 1] + 0.0722 * arr[:, :, 2]
    return lum > thr


def content_bbox(m: np.ndarray):
    ys, xs = np.where(m)
    if len(xs) == 0:
        return 0, m.shape[0], 0, m.shape[1]
    return int(ys.min()), int(ys.max() + 1), int(xs.min()), int(xs.max() + 1)


def normalize_bbox(m: np.ndarray, tw=480, th=320) -> np.ndarray:
    y0, y1, x0, x1 = content_bbox(m)
    crop = m[y0:y1, x0:x1]
    img = Image.fromarray((crop.astype(np.uint8) * 255)).resize((tw, th), Image.Resampling.NEAREST)
    return np.asarray(img) > 128


def edges(m: np.ndarray) -> np.ndarray:
    return m ^ np.pad(m, ((0, 0), (1, 0)), mode="edge")[:, :-1]


def moments(m: np.ndarray) -> dict:
    ys, xs = np.where(m)
    h, w = m.shape
    if len(xs) == 0:
        return {"centroid_x": 0.5, "peak_x": 0.5, "base_width_frac": 0.0, "aspect_wh": 1.0, "fill": 0.0}
    top = int(ys.min())
    peak_x = float(xs[ys == top].mean() / (w - 1))
    yb = int(ys.max() - 0.1 * (ys.max() - ys.min() + 1))
    base_xs = xs[ys >= yb]
    base_w = float((base_xs.max() - base_xs.min() + 1) / w)
    aspect = float((xs.max() - xs.min() + 1) / (ys.max() - ys.min() + 1))
    return {
        "centroid_x": float(xs.mean() / (w - 1)),
        "peak_x": peak_x,
        "base_width_frac": base_w,
        "aspect_wh": aspect,
        "fill": float(m.mean()),
    }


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
    cam_data.shift_x = 0.0
    cam_data.shift_y = 0.0
    cam = bpy.data.objects.get("CAM_Front_Ortho")
    if cam is None:
        cam = bpy.data.objects.new("CAM_Front_Ortho", cam_data)
        bpy.context.scene.collection.objects.link(cam)
    cam.data = cam_data
    cam.parent = None
    cam.constraints.clear()
    cam.location = (cx, max(ys) + 4.5, cz)
    cam.rotation_euler = (math.radians(90.0), 0.0, math.radians(180.0))
    bpy.context.view_layer.update()
    return cam


def render(cam, path, res=(1024, 607)):
    sc = bpy.context.scene
    sc.camera = cam
    sc.render.resolution_x, sc.render.resolution_y = res
    sc.render.resolution_percentage = 100
    sc.render.film_transparent = False
    sc.render.image_settings.file_format = "PNG"
    sc.render.filepath = str(path)
    bpy.ops.render.render(write_still=True)
    log(f"render {path.name}")


def clay_mat():
    mat = bpy.data.materials.get("MAT_V25_Clay")
    if mat is None:
        mat = bpy.data.materials.new("MAT_V25_Clay")
        mat.use_nodes = True
        bsdf = mat.node_tree.nodes.get("Principled BSDF")
        if bsdf:
            bsdf.inputs["Base Color"].default_value = (0.40, 0.40, 0.42, 1)
            bsdf.inputs["Roughness"].default_value = 0.93
    return mat


def sil_mat():
    mat = bpy.data.materials.get("MAT_V25_Sil")
    if mat is None:
        mat = bpy.data.materials.new("MAT_V25_Sil")
        mat.use_nodes = True
        nt = mat.node_tree
        nt.nodes.clear()
        out = nt.nodes.new("ShaderNodeOutputMaterial")
        em = nt.nodes.new("ShaderNodeEmission")
        em.inputs[0].default_value = (1, 1, 1, 1)
        nt.links.new(em.outputs[0], out.inputs[0])
    return mat


def analyze_mesh(obj) -> dict:
    bm = bmesh.new()
    bm.from_mesh(obj.data)
    bm.normal_update()
    coords = np.array([list(v.co) for v in bm.verts], dtype=np.float64)
    c = coords.mean(axis=0)
    X = coords - c
    cov = X.T @ X / max(len(X) - 1, 1)
    eigvals, eigvecs = np.linalg.eigh(cov)
    order = eigvals.argsort()[::-1]
    a0 = eigvecs[:, order[0]]
    # Underside: faces with normal mostly -Z and low z
    zmin = float(coords[:, 2].min())
    zmax = float(coords[:, 2].max())
    underside = 0
    underside_area = 0.0
    large_planar = 0
    for f in bm.faces:
        n = f.normal.normalized()
        a = f.calc_area()
        zc = sum(v.co.z for v in f.verts) / len(f.verts)
        if n.z < -0.85 and zc < zmin + 0.18 * (zmax - zmin) and a > 0.0005:
            underside += 1
            underside_area += a
        if a > 0.0015 and abs(n.y) > 0.75:
            large_planar += 1
    angles = []
    sharp = soft = 0
    for e in bm.edges:
        if len(e.link_faces) != 2:
            continue
        ang = e.calc_face_angle()
        angles.append(ang)
        if ang > math.radians(35):
            sharp += 1
        if ang < math.radians(15):
            soft += 1
    bm.free()
    deps = bpy.context.evaluated_depsgraph_get()
    eo = obj.evaluated_get(deps)
    bb = [eo.matrix_world @ Vector(c) for c in eo.bound_box]
    xs, ys, zs = [v.x for v in bb], [v.y for v in bb], [v.z for v in bb]
    return {
        "name": obj.name,
        "location": list(obj.location),
        "rotation_euler_deg": [math.degrees(a) for a in obj.rotation_euler],
        "scale": list(obj.scale),
        "matrix_world_is_identity": all(
            abs(obj.matrix_world[i][j] - (1.0 if i == j else 0.0)) < 1e-5 for i in range(4) for j in range(4)
        ),
        "size_xyz": [max(xs) - min(xs), max(ys) - min(ys), max(zs) - min(zs)],
        "bounds": {"x": [min(xs), max(xs)], "y": [min(ys), max(ys)], "z": [min(zs), max(zs)]},
        "pca_eigenvalues": eigvals[order].tolist(),
        "principal_axis": a0.tolist(),
        "principal_xz_angle_deg": float(math.degrees(math.atan2(a0[2], a0[0]))),
        "underside_downward_faces": underside,
        "underside_area": underside_area,
        "large_frontish_planar_faces": large_planar,
        "edge_angle_mean_deg": float(math.degrees(sum(angles) / max(len(angles), 1))),
        "sharp_ratio": sharp / max(len(angles), 1),
        "soft_edges_lt15": soft,
        "verts": len(obj.data.vertices),
        "faces": len(obj.data.polygons),
    }


def compare_masks(model_sil_path: Path, label: str) -> dict:
    ref = Image.open(REF).convert("RGB").resize((1024, 607), Image.Resampling.LANCZOS)
    rend = Image.open(model_sil_path).convert("RGB")
    if rend.size != (1024, 607):
        rend = rend.resize((1024, 607), Image.Resampling.LANCZOS)
    arr = np.asarray(rend, dtype=np.float32) / 255.0
    sil_m = sil_from_rgb(arr)
    sil_r = np.asarray(Image.open(MASK).convert("L").resize((1024, 607), Image.Resampling.NEAREST)) > 128

    # Absolute-frame difference (same canvas — shows registration)
    abs_diff = np.zeros((607, 1024, 3), dtype=np.uint8)
    abs_diff[sil_r & ~sil_m] = (220, 40, 40)
    abs_diff[sil_m & ~sil_r] = (40, 200, 80)
    abs_diff[sil_r & sil_m] = (170, 170, 170)
    Image.fromarray(abs_diff).save(OUT / f"diff_absolute_{label}.png")

    # Absolute overlay on photo
    base = np.asarray(ref, dtype=np.float32) / 255.0
    ov = base.copy()
    ov[edges(sil_r)] = (1.0, 0.25, 0.15)
    ov[edges(sil_m)] = (0.2, 1.0, 0.35)
    Image.fromarray((np.clip(ov, 0, 1) * 255).astype(np.uint8)).save(OUT / f"overlay_absolute_{label}.png")

    # BBox-normalized IoU (historical method)
    a = normalize_bbox(sil_m)
    b = normalize_bbox(sil_r)
    inter = int((a & b).sum())
    union = int((a | b).sum())
    iou_bbox = inter / max(union, 1)
    diff_bbox = np.zeros((320, 480, 3), dtype=np.uint8)
    diff_bbox[b & ~a] = (220, 40, 40)
    diff_bbox[a & ~b] = (40, 200, 80)
    diff_bbox[a & b] = (170, 170, 170)
    Image.fromarray(diff_bbox).save(OUT / f"diff_bbox_norm_{label}.png")

    # Absolute IoU (same frame, no independent crop)
    inter_a = int((sil_m & sil_r).sum())
    union_a = int((sil_m | sil_r).sum())
    iou_abs = inter_a / max(union_a, 1)

    Image.fromarray((sil_m.astype(np.uint8) * 255)).save(OUT / f"model_sil_{label}.png")
    Image.fromarray((sil_r.astype(np.uint8) * 255)).save(OUT / "reference_sil.png")

    return {
        "label": label,
        "iou_bbox_normalized": iou_bbox,
        "iou_absolute_same_frame": iou_abs,
        "model_moments_bbox": moments(a),
        "ref_moments_bbox": moments(b),
        "model_peak_x_raw_image": moments(normalize_bbox(sil_m))["peak_x"],
        "model_content_bbox_yx": content_bbox(sil_m),
        "ref_content_bbox_yx": content_bbox(sil_r),
    }


def make_diagnostic_sheet(true_clay: Path, lr_clay: Path):
    font = load_font(16)
    font_t = load_font(20)
    W, H = 1600, 1200
    sheet = Image.new("RGB", (W, H), (12, 12, 14))
    draw = ImageDraw.Draw(sheet)
    draw.text((24, 16), "V2.5.1 Forensic diagnostic sheet (read-only)", fill=(235, 235, 240), font=font_t)
    draw.text(
        (24, 44),
        "Red=reference silhouette · Green=model silhouette · Absolute frame ≠ bbox-normalized IoU",
        fill=(160, 160, 170),
        font=font,
    )

    ref = Image.open(REF).convert("RGB").resize((480, 284))
    ref_sil = Image.open(OUT / "reference_sil.png").convert("L").resize((480, 284))
    mod_true = Image.open(OUT / "model_sil_true_cam.png").convert("L").resize((480, 284))
    mod_lr = Image.open(OUT / "model_sil_lr.png").convert("L").resize((480, 284))
    ov_abs = Image.open(OUT / "overlay_absolute_lr.png").convert("RGB").resize((480, 284))
    diff = Image.open(OUT / "diff_absolute_lr.png").convert("RGB").resize((480, 284))
    clay_t = Image.open(true_clay).convert("RGB").resize((480, 284))
    clay_l = Image.open(lr_clay).convert("RGB").resize((480, 284))

    cells = [
        (24, 80, ref, "1. Original reference"),
        (520, 80, Image.merge("RGB", (ref_sil, ref_sil, ref_sil)), "2. Reference binary silhouette"),
        (1016, 80, Image.merge("RGB", (mod_true, mod_true, mod_true)), "3a. Model sil TRUE CAM (X mirrored by Rz180)"),
        (24, 400, Image.merge("RGB", (mod_lr, mod_lr, mod_lr)), "3b. Model sil after LR (camera-correct handedness)"),
        (520, 400, ov_abs, "4. Absolute overlay (ref+LR model) — framing mismatch visible"),
        (1016, 400, diff, "5. Absolute difference (red=ref only, green=model only)"),
        (24, 720, clay_t, "6. True CAM_Front_Ortho clay (not overwritten)"),
        (520, 720, clay_l, "7. LR clay (what orient_front_helper wrote to front_clay.png)"),
        (1016, 720, Image.open(OUT / "diff_bbox_norm_lr.png").convert("RGB").resize((480, 284)), "8. BBox-normalized difference (IoU method)"),
    ]
    for x, y, im, title in cells:
        sheet.paste(im.convert("RGB"), (x, y))
        draw.rectangle([x, y, x + 480, y + 284], outline=(60, 60, 70), width=1)
        draw.text((x + 4, y + 4), title, fill=(240, 220, 120), font=font)

    draw.text((24, 1040), "Legend: absolute overlay uses photo canvas; IoU crops each silhouette independently then resizes.", fill=(180, 180, 190), font=font)
    draw.text((24, 1064), "Do not treat absolute-overlay misalignment as pure geometry error; do not treat bbox IoU as absolute registration.", fill=(180, 180, 190), font=font)
    sheet.save(OUT / "diagnostic_sheet.png")
    log("wrote diagnostic_sheet.png")


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    stamps = {}
    for p in (BLEND, HIST_METRICS, REVIEW / "front_clay.png", REVIEW / "v2_5_report.json"):
        if p.is_file():
            stamps[str(p)] = p.stat().st_mtime

    bpy.ops.wm.open_mainfile(filepath=str(BLEND))
    obj = bpy.data.objects.get("ROCK_V2_5")
    if obj is None:
        meshes = [o for o in bpy.data.objects if o.type == "MESH"]
        obj = max(meshes, key=lambda o: len(o.data.vertices))

    mesh_info = analyze_mesh(obj)
    cam = ensure_front_cam(obj)
    bpy.context.view_layer.update()
    look = cam.matrix_world.to_quaternion() @ Vector((0, 0, -1))
    up = cam.matrix_world.to_quaternion() @ Vector((0, 1, 0))
    right = cam.matrix_world.to_quaternion() @ Vector((1, 0, 0))
    cam_info = {
        "location": list(cam.location),
        "rotation_euler_deg": [math.degrees(a) for a in cam.rotation_euler],
        "ortho_scale": float(cam.data.ortho_scale),
        "look": list(look),
        "up": list(up),
        "right": list(right),
        "note": "right≈(-1,0,0) ⇒ image X is mirrored vs world +X / photo handedness",
    }

    # Hide non-rock for clean sil
    for o in bpy.data.objects:
        if o.type == "MESH" and o != obj:
            o.hide_render = True
        if o.name.startswith("REF_") or o.name.startswith("GUIDE_"):
            o.hide_render = True

    obj.data.materials.clear()
    obj.data.materials.append(sil_mat())
    render(cam, OUT / "front_sil_TRUE_CAM.png", (1024, 607))
    obj.data.materials.clear()
    obj.data.materials.append(clay_mat())
    render(cam, OUT / "front_clay_TRUE_CAM.png", (1024, 607))

    # Also render a three-quarter diagnostic (read-only)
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
    cd = bpy.data.cameras.new("CAM_V251_3Q")
    c3 = bpy.data.objects.new("CAM_V251_3Q", cd)
    bpy.context.scene.collection.objects.link(c3)
    loc = (target.x + 2.7, target.y + 2.7, target.z + 1.2)
    c3.location = loc
    c3.rotation_euler = (target - Vector(loc)).to_track_quat("-Z", "Y").to_euler()
    render(c3, OUT / "three_quarter_diagnostic.png", (1280, 720))

    # Do NOT save blend
    true_sil = OUT / "front_sil_TRUE_CAM.png"
    lr_sil = OUT / "front_sil_LR.png"
    ImageOps.mirror(Image.open(true_sil)).save(lr_sil)
    ImageOps.mirror(Image.open(OUT / "front_clay_TRUE_CAM.png")).save(OUT / "front_clay_LR.png")

    # Copy true sil naming for compare helper
    Image.open(true_sil).save(OUT / "model_sil_true_cam.png")  # rgb later overwritten as L in compare

    m_true = compare_masks(true_sil, "true_cam")
    # rename model sil from compare
    if (OUT / "model_sil_true_cam.png").is_file():
        pass
    m_lr = compare_masks(lr_sil, "lr")
    # ensure names for sheet
    Image.open(OUT / "model_sil_true_cam.png").save(OUT / "model_sil_true_cam.png")
    Image.open(OUT / "model_sil_lr.png").save(OUT / "model_sil_lr.png")

    make_diagnostic_sheet(OUT / "front_clay_TRUE_CAM.png", OUT / "front_clay_LR.png")

    # Historical contamination check
    hist = json.loads(HIST_METRICS.read_text(encoding="utf-8")) if HIST_METRICS.is_file() else {}
    hist_front = REVIEW / "front_clay.png"
    hist_note = None
    if hist_front.is_file():
        # compare hist front to true vs lr
        a = np.asarray(Image.open(hist_front).convert("L").resize((256, 152)))
        t = np.asarray(Image.open(OUT / "front_clay_TRUE_CAM.png").convert("L").resize((256, 152)))
        l = np.asarray(Image.open(OUT / "front_clay_LR.png").convert("L").resize((256, 152)))
        d_true = float(np.mean(np.abs(a.astype(float) - t.astype(float))))
        d_lr = float(np.mean(np.abs(a.astype(float) - l.astype(float))))
        hist_note = {
            "mean_abs_diff_vs_TRUE_CAM": d_true,
            "mean_abs_diff_vs_LR": d_lr,
            "likely_orientation_on_disk": "lr" if d_lr < d_true else "true_cam",
            "cause": "orient_front_helper.py overwrites front_sil.png/front_clay.png with best-IoU orientation",
        }

    corrected = {
        "status": "forensic_audit_only_NOT_approved",
        "geometry_modified": False,
        "blend_saved": False,
        "historical_metrics_preserved": True,
        "historical_reported": {
            "iou": hist.get("reported_iou"),
            "peak": hist.get("reported_peak"),
            "orientation_used": hist.get("orientation_used_for_report"),
        },
        "mesh": mesh_info,
        "camera": cam_info,
        "front_disk_contamination": hist_note,
        "corrected_silhouette_measurements": {
            "true_cam_no_image_flip": m_true,
            "lr_model_only_for_handedness": m_lr,
            "interpretation": (
                "CAM_Front_Ortho Rz=180 mirrors X (right=-X). "
                "LR of the MODEL render restores photo handedness for comparison. "
                "Reference image is never flipped. "
                "iou_bbox_normalized matches historical method; "
                "iou_absolute_same_frame shows absolute canvas registration (usually much lower)."
            ),
        },
        "overlay_integrity": {
            "historical_overlay": "silhouette_overlay.png uses model edges on photo canvas after LR",
            "framing": (
                "Model ortho is fitted to mesh bbox (ortho_scale≈mesh span*1.06); "
                "reference mask is the photo rock bbox. Absolute positions differ even when shapes match."
            ),
            "iou_method": "Independent content-bbox crop + resize to 480x320 per mask — ignores absolute registration",
        },
    }
    (OUT / "corrected_metrics.json").write_text(json.dumps(corrected, indent=2), encoding="utf-8")

    # Preserve checks
    for p, mt in stamps.items():
        assert abs(Path(p).stat().st_mtime - mt) < 0.05, f"Modified preserved file: {p}"

    log(f"TRUE iou_bbox={m_true['iou_bbox_normalized']:.4f} abs={m_true['iou_absolute_same_frame']:.4f}")
    log(f"LR   iou_bbox={m_lr['iou_bbox_normalized']:.4f} abs={m_lr['iou_absolute_same_frame']:.4f}")
    log(f"sharp_ratio={mesh_info['sharp_ratio']:.4f} pca_xz={mesh_info['principal_xz_angle_deg']:.1f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
