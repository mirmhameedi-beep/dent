#!/usr/bin/env python3
"""System-Python: rasterize exported mesh XZ faces vs reference mask."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw


def normalize(m: np.ndarray, tw=480, th=320) -> np.ndarray:
    ys, xs = np.where(m)
    if len(xs) == 0:
        return np.zeros((th, tw), dtype=bool)
    crop = m[ys.min() : ys.max() + 1, xs.min() : xs.max() + 1]
    img = Image.fromarray((crop.astype(np.uint8) * 255)).resize((tw, th), Image.Resampling.NEAREST)
    return np.asarray(img) > 128


def moments(m: np.ndarray) -> dict:
    ys, xs = np.where(m)
    h, w = m.shape
    if len(xs) == 0:
        return {}
    top = int(ys.min())
    yb = int(ys.max() - 0.1 * (ys.max() - ys.min() + 1))
    base = xs[ys >= yb]
    return {
        "centroid_x": float(xs.mean() / (w - 1)),
        "peak_x": float(xs[ys == top].mean() / (w - 1)),
        "base_width_frac": float((base.max() - base.min() + 1) / w),
        "fill": float(m.mean()),
        "aspect_wh": float((xs.max() - xs.min() + 1) / (ys.max() - ys.min() + 1)),
    }


def main() -> int:
    faces_json, mask_png, out_dir = map(Path, sys.argv[1:4])
    data = json.loads(faces_json.read_text(encoding="utf-8"))
    world_w = float(data["world_w"])
    world_h = float(data["world_h"])
    faces = data["faces"]

    tw, th = 960, 640
    img = Image.new("L", (tw, th), 0)
    draw = ImageDraw.Draw(img)

    def to_px(x, z):
        px = (x / world_w + 0.5) * (tw - 1)
        py = (1.0 - z / max(world_h, 1e-6)) * (th - 1)
        return (px, py)

    for face in faces:
        pts = [to_px(p[0], p[1]) for p in face]
        if len(pts) >= 3:
            draw.polygon(pts, fill=255)

    model = np.asarray(img) > 128
    ref_img = Image.open(mask_png).convert("L")
    # sil_mask is already the rock silhouette in photo space — resize to tw x th via content bbox? 
    # Better: sil_mask is full-frame 1024x607 binary. Map using same world framing as build:
    # world covers the bbox of the rock in the photo. The NPZ world_w/h correspond to bbox.
    # sil_mask.png is the full image mask — crop to content then place in world grid.
    ref_full = np.asarray(ref_img.resize((tw, th), Image.Resampling.NEAREST)) > 128
    # Use content-aligned world: both should cover same rock bbox if framing matches
    # Actually sil_mask is full photo; model is only bbox world. Normalize both by bbox for IoU.
    a = normalize(model)
    b = normalize(ref_full)
    inter = int((a & b).sum())
    union = int((a | b).sum())
    iou = inter / max(union, 1)

    # Aligned: resize model and ref content to same grid already via normalize
    Image.fromarray((model.astype(np.uint8) * 255)).save(out_dir / "xz_model_silhouette.png")
    Image.fromarray((ref_full.astype(np.uint8) * 255)).save(out_dir / "xz_ref_silhouette.png")
    diff = np.zeros((320, 480, 3), dtype=np.uint8)
    diff[b & ~a] = (220, 40, 40)
    diff[a & ~b] = (40, 200, 80)
    diff[a & b] = (170, 170, 170)
    Image.fromarray(diff).save(out_dir / "xz_contour_difference.png")

    # Side by side normalized
    side = Image.new("RGB", (480 * 2 + 8, 320), (0, 0, 0))
    side.paste(Image.fromarray((b.astype(np.uint8) * 255)), (0, 0))
    side.paste(Image.fromarray((a.astype(np.uint8) * 255)), (488, 0))
    side.save(out_dir / "xz_side_by_side_sil.png")

    report = {
        "iou_bbox_normalized": iou,
        "intersection": inter,
        "union": union,
        "model_moments": moments(a),
        "ref_moments": moments(b),
        "deltas": {k: moments(a).get(k, 0) - moments(b).get(k, 0) for k in moments(b)},
        "faces_rasterized": len(faces),
        "baseline_v2_iou": 0.3084,
    }
    (out_dir / "xz_silhouette_metrics.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps({"iou": iou, "peak_model": report["model_moments"].get("peak_x"), "peak_ref": report["ref_moments"].get("peak_x")}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
