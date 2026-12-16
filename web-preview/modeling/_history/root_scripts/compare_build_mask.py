#!/usr/bin/env python3
"""Compare occupancy build mask to reference silhouette (geometry intent IoU)."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
from PIL import Image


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
    npz_path, mask_png, out_dir = map(Path, sys.argv[1:4])
    data = np.load(npz_path)
    mask = np.asarray(data["mask"], dtype=bool)
    # mask is (res_z, res_x) with iz=0 = image top
    ref = np.asarray(Image.open(mask_png).convert("L")) > 128
    a = normalize(mask)
    b = normalize(ref)
    inter = int((a & b).sum())
    union = int((a | b).sum())
    iou = inter / max(union, 1)

    Image.fromarray((mask.astype(np.uint8) * 255)).save(out_dir / "build_mask_raw.png")
    Image.fromarray((a.astype(np.uint8) * 255)).save(out_dir / "build_mask_normalized.png")
    Image.fromarray((b.astype(np.uint8) * 255)).save(out_dir / "ref_mask_normalized.png")
    diff = np.zeros((320, 480, 3), dtype=np.uint8)
    diff[b & ~a] = (220, 40, 40)
    diff[a & ~b] = (40, 200, 80)
    diff[a & b] = (170, 170, 170)
    Image.fromarray(diff).save(out_dir / "build_mask_contour_difference.png")

    report = {
        "iou": iou,
        "intersection": inter,
        "union": union,
        "model_moments": moments(a),
        "ref_moments": moments(b),
        "deltas": {k: moments(a).get(k, 0) - moments(b).get(k, 0) for k in moments(b)},
        "baseline_v2_iou": 0.3084,
        "note": "IoU of occupancy grid used to build mesh vs photo silhouette (geometry intent)",
    }
    (out_dir / "build_mask_metrics.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps({"build_mask_iou": iou, "peak_model": report["model_moments"].get("peak_x"), "peak_ref": report["ref_moments"].get("peak_x")}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
