"""Pack dens_legacy_u8.npy into a provisional Dent stone binary (does NOT overwrite v1)."""
from __future__ import annotations

import argparse
import json
import sys
from array import array
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "out"
BACKEND = ROOT.parents[3] / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from physics.asset import load_stone_binary, pack_stone_binary  # noqa: E402
from physics.constants import DFIX, GRID_L, GRID_N, L0_LIFETIME, ijk_to_p  # noqa: E402

import importlib.util  # noqa: E402

_tools = BACKEND / "physics" / "tools" / "export_provisional_asset.py"
_spec = importlib.util.spec_from_file_location("export_provisional_asset", _tools)
_mod = importlib.util.module_from_spec(_spec)
assert _spec.loader is not None
_spec.loader.exec_module(_mod)
bake_hardness_q8_lut = _mod.bake_hardness_q8_lut


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--npy", type=Path, default=OUT / "dens_legacy_u8.npy")
    parser.add_argument(
        "--output-bin",
        type=Path,
        default=OUT / "dent_stone_tripo_v2_bake.bin",
    )
    parser.add_argument(
        "--manifest-json",
        type=Path,
        default=OUT / "dent_stone_tripo_v2_bake.manifest.json",
    )
    args = parser.parse_args()

    dens_u8 = np.load(args.npy)
    if dens_u8.shape != (GRID_L, GRID_L, GRID_L):
        raise SystemExit(f"bad shape {dens_u8.shape}")

    density = array("I", [0]) * GRID_N
    for i in range(GRID_L):
        for j in range(GRID_L):
            for k in range(GRID_L):
                d = int(dens_u8[i, j, k])
                if d:
                    density[ijk_to_p(i, j, k)] = d * DFIX

    hardness = bake_hardness_q8_lut(seed=7)
    bake_metrics = {}
    metrics_path = OUT / "bake_metrics.json"
    if metrics_path.is_file():
        bake_metrics = json.loads(metrics_path.read_text(encoding="utf-8"))

    metadata = {
        "asset_status": "PROVISIONAL_TRIPO_V2_BAKE_NOT_FROZEN",
        "asset_approval_boundary": (
            "Provisional Tripo->72^3 bake for founder visual comparison only. "
            "Does NOT replace dent_stone_v1.bin and is NOT a canonical freeze."
        ),
        "candidate_name": "tripo_studio_h35_v2_bake_72",
        "source_artifact": bake_metrics.get(
            "source_glb",
            "web-preview/modeling/image_to_3d_pilot/candidates/tripo/raw_v2/"
            "tripo_studio_h35_pbr_meshopt_v2.glb",
        ),
        "hardness_seed": 7,
        "hardness_q8_min": min(hardness),
        "hardness_q8_max": max(hardness),
        "bake_metrics": bake_metrics,
    }

    blob, summary = pack_stone_binary(
        density_arr=density,
        hardness_q8_arr=hardness,
        metadata=metadata,
        L0=L0_LIFETIME,
    )
    args.output_bin.parent.mkdir(parents=True, exist_ok=True)
    args.output_bin.write_bytes(blob)

    loaded = load_stone_binary(args.output_bin, verify_connectivity=True)
    manifest = {
        "asset_status": metadata["asset_status"],
        "asset_approval_boundary": metadata["asset_approval_boundary"],
        "format_version": loaded.format_version,
        "binary_filename": args.output_bin.name,
        "binary_size_bytes": len(blob),
        "binary_file_sha256": loaded.binary_file_sha256,
        "payload_sha256": loaded.payload_sha256,
        "physical_fingerprint_sha256": loaded.physical_fingerprint,
        "provenance": {
            "candidate_name": metadata["candidate_name"],
            "source_artifact": metadata["source_artifact"],
            "hardness_seed": 7,
            "hardness_q8_min": metadata["hardness_q8_min"],
            "hardness_q8_max": metadata["hardness_q8_max"],
            "replaces_dent_stone_v1": False,
        },
        "verified_metrics": {
            "resolution": f"{loaded.L}^3",
            "L": loaded.L,
            "dfix": loaded.dfix,
            "occupied_cells": loaded.occupied_count,
            "iso_visible_cells": loaded.iso_count,
            "sub_iso_shell_cells": loaded.sub_iso_count,
            "initial_mass_dfix": loaded.M0_dfix,
            "lifetime_L0": loaded.L0,
            "base_allowance_q_base": loaded.q_base_dfix,
            "remainder_dfix": loaded.remainder_dfix,
            "c_iso_bodies": 1,
            "c_nz_bodies": 1,
        },
        "pack_summary": summary,
        "bake_metrics": bake_metrics,
    }
    args.manifest_json.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(manifest, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
