#!/usr/bin/env python3
"""CLI: generate the physical-rock GLB from the provisional canonical asset."""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dent_preview.generate import generate_physical_rock_mesh  # noqa: E402


def main() -> int:
    result = generate_physical_rock_mesh()
    print(json.dumps(
        {
            "ok": result["report"]["ok"],
            "fingerprint": result["identity"]["physical_fingerprint_sha256"],
            "display_method": result["identity"]["display_method"],
            "volume": result["identity"]["volume_filename"],
            "volume_sha256": result["identity"]["volume_sha256"],
            "iso_level": result["identity"]["volume_iso_level"],
            "L0": result["identity"]["L0_lifetime"],
            "checks": result["report"]["checks"],
        },
        indent=2,
    ))
    return 0 if result["report"]["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
