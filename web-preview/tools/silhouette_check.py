#!/usr/bin/env python3
"""Fast silhouette / bounds check of exported density vs approved research frames."""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parents[1]
MESH = ROOT / "static" / "mesh"
OUT = ROOT / "review"
APPROVED = Path(
    r"c:\Users\DELL\Documents\dent\dent\research\v1-decision-baseline"
    r"\approved_rock_v2_final_check\individual"
)


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    meta = json.loads((MESH / "volume_meta.json").read_text(encoding="utf-8"))
    L = int(meta["grid_l"])
    raw = np.frombuffer((MESH / meta["filename"]).read_bytes(), dtype="<f4")
    dens = raw.reshape((L, L, L)).transpose(2, 1, 0)  # dens[i,j,k]
    iso = float(meta["iso_level"])
    mask = dens >= iso
    print("iso_count", int(mask.sum()))
    ii, jj, kk = np.where(mask)
    print("index bounds i", ii.min(), ii.max(), "j", jj.min(), jj.max(), "k", kk.min(), kk.max())
    print("extents", ii.max() - ii.min() + 1, jj.max() - jj.min() + 1, kk.max() - kk.min() + 1)

    # Orthographic silhouettes: front (looking -Z), side (+X), top (-Y)
    views = {
        "sil_front_ik": mask.max(axis=1),  # collapse j → image (k,i) with i horizontal, k as depth… use i-x k-y flipped
        "sil_side_jk": mask.max(axis=0),
        "sil_top_ik": mask.max(axis=1),
    }
    # Front: x=i horizontal, y=j vertical (flip j for image)
    front = np.flipud(mask.max(axis=2).T)  # shape (j,i) then flipud
    side = np.flipud(mask.max(axis=0).T)  # (j,k)
    top = mask.max(axis=1).T  # (k,i)

    def save_sil(arr, name):
        img = (arr.astype(np.float32) * 220).astype(np.uint8)
        rgb = np.stack([img, img, img], axis=-1)
        # upscale nearest for visibility
        pil = Image.fromarray(rgb).resize((arr.shape[1] * 8, arr.shape[0] * 8), Image.Resampling.NEAREST)
        path = OUT / name
        pil.save(path)
        print("wrote", path, arr.shape)

    save_sil(front, "sil_front_ij.png")
    save_sil(side, "sil_side_jk.png")
    save_sil(top, "sil_top_ik.png")

    # Composite with approved front material for shape comparison strip
    approved = APPROVED / "front__optA_geometry_only.png"
    if approved.exists():
        a = Image.open(approved).convert("RGB")
        s = Image.open(OUT / "sil_front_ij.png").convert("RGB")
        h = 420
        a = a.resize((int(a.width * h / a.height), h), Image.Resampling.LANCZOS)
        s = s.resize((int(s.width * h / s.height), h), Image.Resampling.NEAREST)
        canvas = Image.new("RGB", (a.width + s.width + 32, h + 40), (10, 10, 12))
        canvas.paste(a, (8, 32))
        canvas.paste(s, (a.width + 24, 32))
        draw = ImageDraw.Draw(canvas)
        draw.text((12, 8), "Approved research geometry-only (front)", fill=(210, 208, 200))
        draw.text((a.width + 28, 8), "Exported density ISO silhouette (i×j)", fill=(210, 208, 200))
        out = OUT / "compare_silhouette_front.png"
        canvas.save(out)
        print("wrote", out)


if __name__ == "__main__":
    main()
