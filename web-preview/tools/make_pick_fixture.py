"""Write server hits for a fixed set of camera rays on the frozen rock.

  python web-preview/tools/make_pick_fixture.py

The website and iOS picker tests both read the file, so both pickers are checked
against the server's own raycast. No database, no network.

Format: little-endian float32 rows of (ox, oy, oz, dx, dy, dz, t). ``t`` is the
distance to the server's hit, or -1 when the server misses. Rays are float32 so
the iOS shader gets the same ones. As in play, the direction is made unit length
in double precision and then rounded to fixed point the way staging_api does.
"""
from __future__ import annotations

import math
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))
from physics.asset import load_stone_binary  # noqa: E402
from physics.constants import FIX, GRID_L, ORIGIN_FIX, SPAN_FIX  # noqa: E402
from physics.raycast import resolve_iso_ray  # noqa: E402

OUT = ROOT / "app/Tests/DentTests/fixtures/server_pick_rays.bin"
WIDTH, HEIGHT = 36, 64  # an upright phone screen, as a grid of taps
TAN_HALF_FOV = math.tan(math.radians(16))
# name: azimuth, elevation, distance in rock spans (the website's named views)
VIEWS = {
    "hero": (36, 18, 1.48),
    "close": (28, 8, 1.05 / 1.3),
    "far": (36, 18, 2.45),
    "front": (0, 12, 1.55),
    "rear": (180, 12, 1.55),
    "left": (-90, 12, 1.55),
    "right": (90, 12, 1.55),
    "top": (20, 68, 1.7),
}


def view_rays(azimuth: float, elevation: float, distance: float) -> np.ndarray:
    origin, span = ORIGIN_FIX / FIX, SPAN_FIX / FIX
    target = origin + span * np.array([0.5, 0.38, 0.5])
    az, el = math.radians(azimuth), math.radians(elevation)
    away = np.array([math.sin(az) * math.cos(el), math.sin(el), math.cos(az) * math.cos(el)])
    eye = target + span * distance * away
    right = np.cross(-away, [0.0, 1.0, 0.0])
    right /= np.linalg.norm(right)
    up = np.cross(right, -away)
    x = ((np.arange(WIDTH) + 0.5) / WIDTH * 2 - 1) * WIDTH / HEIGHT * TAN_HALF_FOV
    y = (1 - (np.arange(HEIGHT) + 0.5) / HEIGHT * 2) * TAN_HALF_FOV
    gx, gy = (g.reshape(-1, 1) for g in np.meshgrid(x, y))
    rays = -away + gx * right + gy * up
    rays /= np.linalg.norm(rays, axis=1, keepdims=True)
    return np.hstack([np.broadcast_to(eye, rays.shape), rays]).astype("<f4")


def main() -> None:
    assert len(VIEWS) * WIDTH * HEIGHT == 18432 and GRID_L == 72
    stone = load_stone_binary(ROOT / "backend/physics/assets/dent_stone_v1.bin")
    density = [int(d) for d in stone.density]
    rays = np.vstack([view_rays(*view) for view in VIEWS.values()])
    distances = []
    for ray in rays:
        eye, direction = ray[:3].astype(float), ray[3:].astype(float)
        direction /= np.linalg.norm(direction)
        fix = [int(round(c * FIX)) for c in (*eye, *direction)]
        hit = resolve_iso_ray(density, tuple(fix[:3]), tuple(fix[3:]))
        if hit is None:
            distances.append(-1.0)
        else:
            distances.append(float(np.linalg.norm(np.array(hit.hit_point_fix) / FIX - eye)))
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_bytes(np.column_stack([rays, distances]).astype("<f4").tobytes())
    print(f"{OUT.relative_to(ROOT)}: {len(rays)} rays, {sum(d >= 0 for d in distances)} server hits")


if __name__ == "__main__":
    main()
