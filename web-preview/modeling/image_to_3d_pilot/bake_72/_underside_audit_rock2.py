import json
from pathlib import Path

import numpy as np

OUT = Path(__file__).resolve().parent / "out_rock2"
dens = np.load(OUT / "dens_legacy_u8.npy")
ISO = 120
iso = dens >= ISO
jj = np.where(iso)[1]
j_min, j_max = int(jj.min()), int(jj.max())
print("j_range", j_min, j_max)
for j in range(j_min, min(j_min + 6, j_max + 1)):
    slab = iso[:, j, :]
    count = int(slab.sum())
    if j == 0:
        bottom_faces = count
    else:
        below = dens[:, j - 1, :] < ISO
        bottom_faces = int((slab & below).sum())
    ys, xs = np.where(slab)
    bbox = (
        (int(xs.min()), int(xs.max()), int(ys.min()), int(ys.max()))
        if len(xs)
        else None
    )
    print(f"j={j} iso={count} bottom_exposed={bottom_faces} ik_bbox={bbox}")

underside = []
L = 72
for i in range(L):
    for k in range(L):
        col = np.where(iso[i, :, k])[0]
        if len(col):
            underside.append(int(col.min()))
underside = np.array(underside, dtype=np.int32)
print(
    "underside_j",
    {
        "min": int(underside.min()),
        "max": int(underside.max()),
        "mean": float(underside.mean()),
        "std": float(underside.std()),
        "unique": int(len(np.unique(underside))),
        "range_cells": int(underside.max() - underside.min()),
    },
)
print("frac_at_absolute_floor", round(float(np.mean(underside == underside.min())), 4))
# how much of underside is within 1 cell of floor
print(
    "frac_within_1_of_floor",
    round(float(np.mean(underside <= underside.min() + 1)), 4),
)
