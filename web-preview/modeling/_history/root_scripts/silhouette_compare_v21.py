#!/usr/bin/env python3
"""V2.1 silhouette metrics: IoU, ratios, peak, overlays, contour difference."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
from PIL import Image


def sil_from_rgb(arr: np.ndarray, thr: float = 0.05) -> np.ndarray:
    lum = 0.2126 * arr[:, :, 0] + 0.7152 * arr[:, :, 1] + 0.0722 * arr[:, :, 2]
    return lum > thr


def content_bbox(m: np.ndarray):
    ys, xs = np.where(m)
    if len(xs) == 0:
        return 0, m.shape[0], 0, m.shape[1]
    return int(ys.min()), int(ys.max() + 1), int(xs.min()), int(xs.max() + 1)


def normalize(m: np.ndarray, tw=480, th=320) -> np.ndarray:
    y0, y1, x0, x1 = content_bbox(m)
    crop = m[y0:y1, x0:x1]
    img = Image.fromarray((crop.astype(np.uint8) * 255)).resize((tw, th), Image.Resampling.NEAREST)
    return np.asarray(img) > 128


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


def edges(m: np.ndarray) -> np.ndarray:
    return m ^ np.pad(m, ((0, 0), (1, 0)), mode="edge")[:, :-1]


def main() -> int:
    (
        front_png,
        ref_png,
        mask_png,
        out_overlay,
        out_side,
        out_contour,
        out_ref_sil,
        out_model_sil,
        out_json,
    ) = map(Path, sys.argv[1:10])

    ref = Image.open(ref_png).convert("RGB")
    rend = Image.open(front_png).convert("RGB")
    # Place render on 1024x607 canvas
    rw = 1024
    rh = int(rend.height * (rw / rend.width))
    rend_r = rend.resize((rw, rh), Image.Resampling.LANCZOS)
    canvas = Image.new("RGB", (1024, 607), (0, 0, 0))
    y0 = max(0, (607 - rh) // 2)
    # If render already 1024x607, paste at 0
    if rend.size == (1024, 607):
        canvas = rend.convert("RGB")
    else:
        canvas.paste(rend_r, (0, y0))

    arr = np.asarray(canvas, dtype=np.float32) / 255.0
    sil_r = sil_from_rgb(arr)
    sil_ref = np.asarray(Image.open(mask_png).convert("L").resize((1024, 607), Image.Resampling.NEAREST)) > 128

    Image.fromarray((sil_ref.astype(np.uint8) * 255)).save(out_ref_sil)
    Image.fromarray((sil_r.astype(np.uint8) * 255)).save(out_model_sil)

    a = normalize(sil_r)
    b = normalize(sil_ref)
    inter = int((a & b).sum())
    union = int((a | b).sum())
    iou = inter / max(union, 1)

    # Contour / region difference
    diff = np.zeros((320, 480, 3), dtype=np.uint8)
    diff[b & ~a] = (220, 40, 40)  # ref only — missing in model
    diff[a & ~b] = (40, 200, 80)  # model only — extra
    diff[a & b] = (170, 170, 170)
    Image.fromarray(diff).save(out_contour)

    # Overlay edges on photo
    base = np.asarray(ref.resize((1024, 607), Image.Resampling.LANCZOS), dtype=np.float32) / 255.0
    ov = base.copy()
    ov[edges(sil_ref)] = (1.0, 0.25, 0.15)
    ov[edges(sil_r)] = (0.2, 1.0, 0.35)
    Image.fromarray((np.clip(ov, 0, 1) * 255).astype(np.uint8)).save(out_overlay)

    # Side-by-side
    side = Image.new("RGB", (1024 * 2 + 16, 607), (10, 10, 12))
    side.paste(Image.fromarray((base * 255).astype(np.uint8)), (0, 0))
    side.paste(canvas, (1024 + 16, 0))
    side.save(out_side)

    ref_m = moments(b)
    model_m = moments(a)
    report = {
        "iou": iou,
        "intersection": inter,
        "union": union,
        "ref_moments": ref_m,
        "model_moments": model_m,
        "deltas": {k: model_m[k] - ref_m[k] for k in ref_m},
        "baseline_v2_iou": 0.3084,
        "improvement": iou - 0.3084,
    }
    out_json.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps({"iou": iou, "intersection": inter, "union": union}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
