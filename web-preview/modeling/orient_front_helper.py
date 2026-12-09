#!/usr/bin/env python3
"""Orient front sil/clay for max IoU; write compare package."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from PIL import Image, ImageOps


def main() -> int:
    sil_path, clay_path, ref, mask, review, out_json = map(Path, sys.argv[1:7])
    helper = Path(__file__).resolve().parent / "silhouette_compare_v21.py"
    front = Image.open(sil_path)
    clay = Image.open(clay_path)
    variants = {
        "id": (front, clay),
        "ud": (ImageOps.flip(front), ImageOps.flip(clay)),
        "lr": (ImageOps.mirror(front), ImageOps.mirror(clay)),
        "both": (
            ImageOps.flip(ImageOps.mirror(front)),
            ImageOps.flip(ImageOps.mirror(clay)),
        ),
    }
    best_iou, best_name, best_m = -1.0, "id", {}
    for name, (sil_im, clay_im) in variants.items():
        p = review / f"_sil_{name}.png"
        sil_im.save(p)
        met = review / f"_met_{name}.json"
        subprocess.check_call(
            [
                sys.executable,
                str(helper),
                str(p),
                str(ref),
                str(mask),
                str(review / f"_ov_{name}.png"),
                str(review / f"_side_{name}.png"),
                str(review / f"_ctr_{name}.png"),
                str(review / f"_ref_{name}.png"),
                str(review / f"_mod_{name}.png"),
                str(met),
            ]
        )
        m = json.loads(met.read_text(encoding="utf-8"))
        print(json.dumps({"orient": name, "iou": m.get("iou")}))
        if m.get("iou", 0) > best_iou:
            best_iou, best_name, best_m = m["iou"], name, m

    sil_b, clay_b = variants[best_name]
    sil_b.save(sil_path)
    clay_b.save(clay_path)
    for a, b in (
        (f"_ov_{best_name}.png", "silhouette_overlay.png"),
        (f"_ctr_{best_name}.png", "contour_difference.png"),
        (f"_ref_{best_name}.png", "reference_silhouette.png"),
        (f"_mod_{best_name}.png", "model_silhouette.png"),
    ):
        src, dst = review / a, review / b
        if src.is_file():
            dst.write_bytes(src.read_bytes())

    ref_im = Image.open(ref).convert("RGB").resize((1024, 607))
    side = Image.new("RGB", (1024 * 2 + 16, 607), (10, 10, 12))
    side.paste(ref_im, (0, 0))
    side.paste(clay_b.convert("RGB").resize((1024, 607)), (1040, 0))
    side.save(review / "side_by_side_front.png")

    best_m["orientation"] = best_name
    out_json.write_text(json.dumps(best_m, indent=2), encoding="utf-8")
    print(json.dumps({"best": best_name, "iou": best_iou}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
