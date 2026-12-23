#!/usr/bin/env python3
"""Capture the real carves of one Chisel, Hammer and Drill strike on the frozen rock.

    python web-preview/tools/make_dent_fixtures.py

Writes backend/tests/web/fixtures/dent_carves.json: for each tool the changed texture indices and the
exact new density values, from the real engine in memory mode (never touches a database). The node test
`dents.test.mjs` replays them on the genesis density, so the viewer's dent tuning is checked against what
the physics really does. Re-run it (and re-tune web-preview/static/js/dents.js) if the rock asset changes.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import numpy as np

# This strikes and resets a stone. With a DSN in the environment the staging API
# would do that to the named database instead of staying in memory.
for _name in ("DENT_STAGING_DSN", "DENT_STAGE21_DSN"):
    os.environ.pop(_name, None)

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))
from fastapi.testclient import TestClient  # noqa: E402

import staging_api  # noqa: E402

L = 72
AIMS = {"chisel": (1, (0.50, 0.45, 0.55)), "hammer": (100, (0.50, 0.45, 0.55)), "drill": (1000, (0.50, 0.45, 0.55))}


def density(client) -> np.ndarray:
    return np.frombuffer(client.get("/staging/density").content, dtype="<f4").copy()


def main() -> int:
    out: dict[str, dict] = {}
    with TestClient(staging_api.app) as client:
        for name, (k, (u, v, w)) in AIMS.items():
            client.post("/staging/reset")
            before = density(client)
            res = client.post(
                "/staging/strike_aim",
                json={
                    "u": u,
                    "v": v,
                    "w": w,
                    "tool_k": k,
                    "contributor_id": "11111111-1111-4111-8111-111111111111",
                },
            ).json()
            after = density(client)
            idx = np.flatnonzero(before != after)
            out[name] = {
                "tool_k": k,
                "applied": bool(res.get("applied")),
                "indices": idx.tolist(),
                "values": [float(x) for x in after[idx]],
            }
        client.post("/staging/reset")
    dest = ROOT / "backend" / "tests" / "web" / "fixtures" / "dent_carves.json"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(json.dumps({"grid_l": L, "carves": out}, separators=(",", ":")), encoding="utf-8")
    print(dest, {n: len(c["indices"]) for n, c in out.items()}, f"{dest.stat().st_size / 1024:.0f} KB")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
