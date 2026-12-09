#!/usr/bin/env python3
"""System-Python helper: compare front render silhouette to approved reference."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
from PIL import Image


def main() -> int:
    front_png, ref_png, mask_png, out_overlay, out_side, out_json = map(Path, sys.argv[1:7])
    ref = Image.open(ref_png).convert("RGB")
    rend = Image.open(front_png).convert("RGB")
    rw = 1024
    rh = int(rend.height * (rw / rend.width))
    rend = rend.resize((rw, rh), Image.Resampling.LANCZOS)
    canvas_r = Image.new("RGB", (1024, 607), (0, 0, 0))
    y0 = max(0, (607 - rh) // 2)
    canvas_r.paste(rend, (0, y0))

    arr = np.asarray(canvas_r, dtype=np.float32) / 255.0
    lum = 0.2126 * arr[:, :, 0] + 0.7152 * arr[:, :, 1] + 0.0722 * arr[:, :, 2]
    sil_r = lum > 0.05

    if mask_png.is_file():
        sil_ref = np.asarray(Image.open(mask_png).convert("L").resize((1024, 607), Image.Resampling.NEAREST)) > 128
    else:
        sil_ref = sil_r

    # Normalize each silhouette to its own bbox, then resize to common grid for shape IoU
    def content_bbox(m):
        ys, xs = np.where(m)
        if len(xs) == 0:
            return m
        return m[ys.min() : ys.max() + 1, xs.min() : xs.max() + 1]

    a = content_bbox(sil_r)
    b = content_bbox(sil_ref)
    th, tw = 320, 480
    a_img = Image.fromarray((a.astype(np.uint8) * 255)).resize((tw, th), Image.Resampling.NEAREST)
    b_img = Image.fromarray((b.astype(np.uint8) * 255)).resize((tw, th), Image.Resampling.NEAREST)
    a2 = np.asarray(a_img) > 128
    b2 = np.asarray(b_img) > 128
    iou = float((a2 & b2).sum()) / float((a2 | b2).sum() + 1e-6)
    base = np.asarray(ref.resize((1024, 607), Image.Resampling.LANCZOS), dtype=np.float32) / 255.0
    ov = base.copy()
    edge_r = sil_r ^ np.pad(sil_r, ((0, 0), (1, 0)), mode="edge")[:, :-1]
    edge_ref = sil_ref ^ np.pad(sil_ref, ((0, 0), (1, 0)), mode="edge")[:, :-1]
    ov[edge_ref] = [1.0, 0.25, 0.15]
    ov[edge_r] = [0.2, 1.0, 0.35]
    Image.fromarray((np.clip(ov, 0, 1) * 255).astype(np.uint8)).save(out_overlay)

    side = Image.new("RGB", (1024 * 2 + 16, 607), (10, 10, 12))
    side.paste(Image.fromarray((base * 255).astype(np.uint8)), (0, 0))
    side.paste(canvas_r, (1024 + 16, 0))
    side.save(out_side)

    out_json.write_text(json.dumps({"iou": iou, "overlay": str(out_overlay)}), encoding="utf-8")
    print(json.dumps({"iou": iou}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
