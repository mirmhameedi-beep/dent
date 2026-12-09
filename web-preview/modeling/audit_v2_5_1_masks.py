#!/usr/bin/env python3
"""V2.5.1 — system-Python mask registration diagnostics (no Blender)."""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont, ImageOps

ROOT = Path(__file__).resolve().parent
REF = ROOT.parent / "references" / "approved-rock-reference.png"
MASK = ROOT / "v2_build" / "sil_mask.png"
REVIEW = ROOT / "v2_5_review"
OUT = REVIEW / "v2_5_1_audit"
HIST_METRICS = REVIEW / "silhouette_metrics.json"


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


def compare(model_path: Path, label: str) -> dict:
    ref = Image.open(REF).convert("RGB").resize((1024, 607), Image.Resampling.LANCZOS)
    rend = Image.open(model_path).convert("RGB")
    if rend.size != (1024, 607):
        rend = rend.resize((1024, 607), Image.Resampling.LANCZOS)
    sil_m = sil_from_rgb(np.asarray(rend, dtype=np.float32) / 255.0)
    sil_r = np.asarray(Image.open(MASK).convert("L").resize((1024, 607), Image.Resampling.NEAREST)) > 128

    abs_diff = np.zeros((607, 1024, 3), dtype=np.uint8)
    abs_diff[sil_r & ~sil_m] = (220, 40, 40)
    abs_diff[sil_m & ~sil_r] = (40, 200, 80)
    abs_diff[sil_r & sil_m] = (170, 170, 170)
    Image.fromarray(abs_diff).save(OUT / f"diff_absolute_{label}.png")

    base = np.asarray(ref, dtype=np.float32) / 255.0
    ov = base.copy()
    ov[edges(sil_r)] = (1.0, 0.25, 0.15)
    ov[edges(sil_m)] = (0.2, 1.0, 0.35)
    Image.fromarray((np.clip(ov, 0, 1) * 255).astype(np.uint8)).save(OUT / f"overlay_absolute_{label}.png")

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
        "model_content_bbox_yx": list(content_bbox(sil_m)),
        "ref_content_bbox_yx": list(content_bbox(sil_r)),
    }


def make_sheet():
    font = load_font(15)
    font_t = load_font(20)
    W, H = 1600, 1200
    sheet = Image.new("RGB", (W, H), (12, 12, 14))
    draw = ImageDraw.Draw(sheet)
    draw.text((24, 16), "V2.5.1 Forensic diagnostic sheet (read-only)", fill=(235, 235, 240), font=font_t)
    draw.text(
        (24, 44),
        "Red=reference · Green=model · Absolute frame registration ≠ bbox-normalized IoU",
        fill=(160, 160, 170),
        font=font,
    )
    ref = Image.open(REF).convert("RGB").resize((480, 284))
    ref_sil = Image.open(OUT / "reference_sil.png").convert("L").resize((480, 284))
    mod_true = Image.open(OUT / "model_sil_true_cam.png").convert("L").resize((480, 284))
    mod_lr = Image.open(OUT / "model_sil_lr.png").convert("L").resize((480, 284))
    ov_abs = Image.open(OUT / "overlay_absolute_lr.png").convert("RGB").resize((480, 284))
    diff = Image.open(OUT / "diff_absolute_lr.png").convert("RGB").resize((480, 284))
    clay_t = Image.open(OUT / "front_clay_TRUE_CAM.png").convert("RGB").resize((480, 284))
    clay_l = Image.open(OUT / "front_clay_LR.png").convert("RGB").resize((480, 284))
    cells = [
        (24, 80, ref, "1. Original reference"),
        (520, 80, Image.merge("RGB", (ref_sil, ref_sil, ref_sil)), "2. Reference binary silhouette"),
        (1016, 80, Image.merge("RGB", (mod_true, mod_true, mod_true)), "3a. Model sil TRUE CAM (X mirrored)"),
        (24, 400, Image.merge("RGB", (mod_lr, mod_lr, mod_lr)), "3b. Model sil LR (handedness fix)"),
        (520, 400, ov_abs, "4. Absolute overlay ref+LR model"),
        (1016, 400, diff, "5. Absolute difference (red=ref, green=model)"),
        (24, 720, clay_t, "6. TRUE CAM_Front_Ortho clay"),
        (520, 720, clay_l, "7. LR clay (matches overwritten front_clay.png)"),
        (1016, 720, Image.open(OUT / "diff_bbox_norm_lr.png").convert("RGB").resize((480, 284)), "8. BBox-normalized diff (IoU)"),
    ]
    for x, y, im, title in cells:
        sheet.paste(im.convert("RGB"), (x, y))
        draw.rectangle([x, y, x + 480, y + 284], outline=(60, 60, 70), width=1)
        draw.text((x + 4, y + 4), title, fill=(240, 220, 120), font=font)
    draw.text((24, 1040), "Absolute overlay can look misregistered even when bbox IoU is moderate.", fill=(180, 180, 190), font=font)
    draw.text((24, 1064), "Historical front_clay.png was overwritten by orient_front_helper (LR). TRUE CAM preserved here only.", fill=(180, 180, 190), font=font)
    sheet.save(OUT / "diagnostic_sheet.png")


def main() -> int:
    hist_mt = HIST_METRICS.stat().st_mtime if HIST_METRICS.is_file() else None
    front_mt = (REVIEW / "front_clay.png").stat().st_mtime if (REVIEW / "front_clay.png").is_file() else None
    blend_mt = (ROOT / "Dent_Rock_V2_5_Development.blend").stat().st_mtime

    true_sil = OUT / "front_sil_TRUE_CAM.png"
    ImageOps.mirror(Image.open(true_sil)).save(OUT / "front_sil_LR.png")
    ImageOps.mirror(Image.open(OUT / "front_clay_TRUE_CAM.png")).save(OUT / "front_clay_LR.png")

    m_true = compare(true_sil, "true_cam")
    m_lr = compare(OUT / "front_sil_LR.png", "lr")
    make_sheet()

    hist = json.loads(HIST_METRICS.read_text(encoding="utf-8")) if HIST_METRICS.is_file() else {}
    hist_front = REVIEW / "front_clay.png"
    hist_note = None
    if hist_front.is_file():
        a = np.asarray(Image.open(hist_front).convert("L").resize((256, 152)), dtype=float)
        t = np.asarray(Image.open(OUT / "front_clay_TRUE_CAM.png").convert("L").resize((256, 152)), dtype=float)
        l = np.asarray(Image.open(OUT / "front_clay_LR.png").convert("L").resize((256, 152)), dtype=float)
        d_true = float(np.mean(np.abs(a - t)))
        d_lr = float(np.mean(np.abs(a - l)))
        hist_note = {
            "mean_abs_diff_vs_TRUE_CAM": d_true,
            "mean_abs_diff_vs_LR": d_lr,
            "likely_orientation_on_disk": "lr" if d_lr < d_true else "true_cam",
            "cause": "orient_front_helper.py overwrites front_sil.png / front_clay.png with best-IoU orientation",
        }

    probe = json.loads((OUT / "mesh_camera_probe.json").read_text(encoding="utf-8"))
    corrected = {
        "status": "forensic_audit_only_NOT_approved",
        "geometry_modified": False,
        "blend_saved": False,
        "historical_metrics_file_preserved": True,
        "historical_reported": {
            "iou": hist.get("reported_iou"),
            "peak": hist.get("reported_peak"),
            "orientation_used": hist.get("orientation_used_for_report"),
        },
        "front_disk_contamination": hist_note,
        "mesh": probe["mesh"],
        "camera": probe["camera"],
        "corrected_silhouette_measurements": {
            "true_cam_no_image_flip": m_true,
            "lr_model_only_for_handedness": m_lr,
            "note": (
                "CAM Rz=180 mirrors X. LR of MODEL restores photo handedness. "
                "Reference never flipped. bbox IoU = historical method; absolute IoU = same-canvas registration."
            ),
        },
    }
    (OUT / "corrected_metrics.json").write_text(json.dumps(corrected, indent=2), encoding="utf-8")

    assert abs((ROOT / "Dent_Rock_V2_5_Development.blend").stat().st_mtime - blend_mt) < 0.05
    if hist_mt is not None:
        assert abs(HIST_METRICS.stat().st_mtime - hist_mt) < 0.05
    if front_mt is not None:
        assert abs((REVIEW / "front_clay.png").stat().st_mtime - front_mt) < 0.05

    print(json.dumps({
        "true_bbox_iou": m_true["iou_bbox_normalized"],
        "lr_bbox_iou": m_lr["iou_bbox_normalized"],
        "true_abs_iou": m_true["iou_absolute_same_frame"],
        "lr_abs_iou": m_lr["iou_absolute_same_frame"],
        "disk_front": None if hist_note is None else hist_note["likely_orientation_on_disk"],
    }, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
