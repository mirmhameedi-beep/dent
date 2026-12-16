#!/usr/bin/env python3
"""Diagnose V2 front silhouette mismatch vs approved reference."""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent
REF = ROOT.parent / "references" / "approved-rock-reference.png"
MASK = ROOT / "v2_build" / "sil_mask.png"
V2_CLAY = ROOT / "v2_review" / "final_front_clay.png"
OUT = ROOT / "v2_1_review"
OUT.mkdir(parents=True, exist_ok=True)


def sil_from_rgb(arr: np.ndarray, thr: float = 0.05) -> np.ndarray:
    lum = 0.2126 * arr[:, :, 0] + 0.7152 * arr[:, :, 1] + 0.0722 * arr[:, :, 2]
    return lum > thr


def content_bbox(m: np.ndarray):
    ys, xs = np.where(m)
    return ys.min(), ys.max() + 1, xs.min(), xs.max() + 1


def normalize(m: np.ndarray, tw=480, th=320) -> np.ndarray:
    y0, y1, x0, x1 = content_bbox(m)
    crop = m[y0:y1, x0:x1]
    img = Image.fromarray((crop.astype(np.uint8) * 255)).resize((tw, th), Image.Resampling.NEAREST)
    return np.asarray(img) > 128


def moments(m: np.ndarray):
    ys, xs = np.where(m)
    h, w = m.shape
    cx = xs.mean() / (w - 1)
    # peak = topmost row mean x
    top = ys.min()
    peak_x = xs[ys == top].mean() / (w - 1)
    # base width at bottom 10%
    yb = int(ys.max() - 0.1 * (ys.max() - ys.min() + 1))
    base_xs = xs[ys >= yb]
    base_w = (base_xs.max() - base_xs.min() + 1) / w
    aspect = (xs.max() - xs.min() + 1) / (ys.max() - ys.min() + 1)
    return {
        "centroid_x": float(cx),
        "peak_x": float(peak_x),
        "base_width_frac": float(base_w),
        "aspect_wh": float(aspect),
        "fill": float(m.mean()),
    }


def main() -> None:
    ref_mask = np.asarray(Image.open(MASK).convert("L").resize((1024, 607), Image.Resampling.NEAREST)) > 128
    v2 = Image.open(V2_CLAY).convert("RGB")
    v2 = v2.resize((1024, int(v2.height * 1024 / v2.width)), Image.Resampling.LANCZOS)
    canvas = Image.new("RGB", (1024, 607), (0, 0, 0))
    canvas.paste(v2, (0, max(0, (607 - v2.height) // 2)))
    v2_mask = sil_from_rgb(np.asarray(canvas, dtype=np.float32) / 255.0)

    a = normalize(v2_mask)
    b = normalize(ref_mask)
    inter = int((a & b).sum())
    union = int((a | b).sum())
    iou = inter / max(union, 1)

    # Contour difference image
    diff = np.zeros((320, 480, 3), dtype=np.uint8)
    diff[b & ~a] = (220, 40, 40)  # ref only = red (missing in model)
    diff[a & ~b] = (40, 200, 80)  # model only = green (extra)
    diff[a & b] = (180, 180, 180)
    Image.fromarray(diff).save(OUT / "diagnose_contour_difference.png")

    # Overlay on reference
    ref = np.asarray(Image.open(REF).convert("RGB").resize((1024, 607)), dtype=np.float32) / 255.0
    # Upsample normalized masks to 1024x607 via bbox placement approx: draw edges
    ov = ref.copy()
    # Put edge maps of full-res masks
    def edges(m):
        return m ^ np.pad(m, ((0, 0), (1, 0)), mode="edge")[:, :-1]

    ov[edges(ref_mask)] = (1.0, 0.2, 0.15)
    ov[edges(v2_mask)] = (0.2, 1.0, 0.35)
    Image.fromarray((ov * 255).astype(np.uint8)).save(OUT / "diagnose_v2_vs_ref_overlay.png")

    report = {
        "baseline_iou_bbox_normalized": iou,
        "intersection": inter,
        "union": union,
        "ref_moments": moments(normalize(ref_mask)),
        "v2_moments": moments(normalize(v2_mask)),
        "root_causes": [
            "Voxel remesh after silhouette extrude rounded/destroyed jagged outline teeth",
            "Boolean fracture cutters fragmented and reshaped the outer mass beyond the photo silhouette",
            "Photo-guided displace and angular noise expanded/warped the front outline",
            "Resulting front mass reads as a stylised elongated blob rather than interlocking angular formations",
            "Peak/shoulder placement drifted vs photo (see moment deltas)",
        ],
    }
    # deltas
    report["deltas"] = {
        k: report["v2_moments"][k] - report["ref_moments"][k] for k in report["ref_moments"]
    }
    (OUT / "diagnose_v2.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
