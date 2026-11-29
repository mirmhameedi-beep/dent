"""Offline provisional binary asset converter for Stage 1 testing.

NOTE: This offline conversion tool is the ONLY script that reads the research
pickle input. The production runtime under backend/physics/ NEVER imports pickle.

Outputs:
  - backend/physics/assets/dent_stone_v1.bin (provisional Stage 1 test asset)
  - backend/physics/assets/dent_stone_v1.manifest.json (provenance & hashes)
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import pickle
import sys
from array import array
from pathlib import Path

# Allow running directly as a script from repo root or tools/
_BACKEND_DIR = Path(__file__).resolve().parents[2]
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from physics.asset import load_stone_binary, pack_stone_binary  # noqa: E402
from physics.constants import (  # noqa: E402
    ASSET_FORMAT_VERSION,
    DFIX,
    EXPECTED_FINGERPRINT_HEX,
    EXPECTED_ISO_COUNT,
    EXPECTED_M0_DFIX,
    EXPECTED_OCCUPIED_COUNT,
    EXPECTED_Q_BASE_DFIX,
    EXPECTED_REMAINDER_DFIX,
    EXPECTED_SUB_ISO_COUNT,
    GRID_L,
    GRID_N,
    L0_LIFETIME,
    ijk_to_p,
)


class _MaterialFieldStub:
    """Stub class so pickle can deserialize MaterialField without importing research/."""


class _SafeResearchUnpickler(pickle.Unpickler):
    def find_class(self, module: str, name: str):
        if module == "modelA_stage03" and name == "MaterialField":
            return _MaterialFieldStub
        return super().find_class(module, name)


# Exact vnoise3 + MaterialField(seed=7).hardness(i, j, k) from research/model-a-prime/src
def _ihash3(x: int, y: int, z: int, seed: int) -> float:
    h = (x * 374761393 + y * 668265263 + z * 2147483647 + seed * 97) & 0xFFFFFFFF
    h = ((h ^ (h >> 13)) * 1274126177) & 0xFFFFFFFF
    return ((h ^ (h >> 16)) & 0xFFFFFFFF) / 0xFFFFFFFF


def _vnoise3(x: float, y: float, z: float, seed: int = 0) -> float:
    xi, yi, zi = math.floor(x), math.floor(y), math.floor(z)
    fx, fy, fz = x - xi, y - yi, z - zi
    sx = fx * fx * (3.0 - 2.0 * fx)
    sy = fy * fy * (3.0 - 2.0 * fy)
    sz = fz * fz * (3.0 - 2.0 * fz)
    acc = 0.0
    for dx in (0, 1):
        wx = sx if dx else 1.0 - sx
        for dy in (0, 1):
            wxy = wx * (sy if dy else 1.0 - sy)
            for dz in (0, 1):
                w = wxy * (sz if dz else 1.0 - sz)
                acc += w * _ihash3(xi + dx, yi + dy, zi + dz, seed)
    return acc


def bake_hardness_q8_lut(seed: int = 7) -> array:
    """Pre-bake uint16[72^3] Q8.8 fixed-point hardness LUT matching
    MaterialField(seed=7).hardness(i, j, k).
    """
    lut = array("H", [0]) * GRID_N
    for i in range(GRID_L):
        for j in range(GRID_L):
            for k in range(GRID_L):
                n = _vnoise3(i * 0.055, j * 0.055, k * 0.055, seed)
                n2 = _vnoise3(i * 0.25, j * 0.25, k * 0.25, seed + 101)
                h_float = 0.7 + 0.8 * n + 0.25 * n2
                h_q8 = int(round(h_float * 256.0))
                if h_q8 <= 0 or h_q8 > 65535:
                    raise ValueError(f"Out-of-range hardness_q8={h_q8} at ({i},{j},{k})")
                lut[ijk_to_p(i, j, k)] = h_q8
    return lut


def convert_pickle_to_binary(
    input_pkl: Path,
    output_bin: Path,
    manifest_json: Path,
    source_label: str = "research/v1-decision-baseline/approved_rock_v2_final_check/approved_rock_v2_final_72.pkl",
) -> dict:
    raw_pkl = input_pkl.read_bytes()
    source_pkl_sha256 = hashlib.sha256(raw_pkl).hexdigest()

    with input_pkl.open("rb") as fh:
        data = _SafeResearchUnpickler(fh).load()

    if int(data["L"]) != GRID_L:
        raise ValueError(f"Source L={data['L']} != {GRID_L}")
    if int(data["dfix"]) != DFIX:
        raise ValueError(f"Source dfix={data['dfix']} != {DFIX}")

    mat_obj = data.get("mat")
    seed = int(getattr(mat_obj, "seed", 7))

    density = array("I", [0]) * GRID_N
    for (i, j, k), d in data["density"].items():
        density[ijk_to_p(int(i), int(j), int(k))] = int(d)

    hardness_q8 = bake_hardness_q8_lut(seed=seed)
    h_min = min(hardness_q8)
    h_max = max(hardness_q8)

    metadata = {
        "asset_status": "PROVISIONAL_STAGE1_TEST_ASSET_NOT_FROZEN",
        "asset_approval_boundary": (
            "Provisional Stage 1 test asset only; NOT a final canonical freeze. "
            "Any later change requires explicit founder review and recalculation "
            "of all dependent material-accounting constants."
        ),
        "format_version": ASSET_FORMAT_VERSION,
        "candidate_name": "approved_original_rock_v2_final_check_72",
        "source_artifact": source_label,
        "source_pickle_sha256": source_pkl_sha256,
        "hardness_seed": seed,
        "hardness_q8_min": h_min,
        "hardness_q8_max": h_max,
    }

    blob, summary = pack_stone_binary(
        density_arr=density,
        hardness_q8_arr=hardness_q8,
        metadata=metadata,
        L0=L0_LIFETIME,
    )

    output_bin.parent.mkdir(parents=True, exist_ok=True)
    output_bin.write_bytes(blob)

    # Round-trip cryptographic + topological verification via production loader
    loaded = load_stone_binary(output_bin, verify_connectivity=True)

    assert loaded.physical_fingerprint == EXPECTED_FINGERPRINT_HEX, (
        f"Fingerprint mismatch: {loaded.physical_fingerprint} != {EXPECTED_FINGERPRINT_HEX}"
    )
    assert loaded.L == GRID_L
    assert loaded.occupied_count == EXPECTED_OCCUPIED_COUNT
    assert loaded.iso_count == EXPECTED_ISO_COUNT
    assert loaded.sub_iso_count == EXPECTED_SUB_ISO_COUNT
    assert loaded.M0_dfix == EXPECTED_M0_DFIX
    assert loaded.L0 == L0_LIFETIME
    assert loaded.q_base_dfix == EXPECTED_Q_BASE_DFIX
    assert loaded.remainder_dfix == EXPECTED_REMAINDER_DFIX
    assert loaded.q_base_dfix * loaded.L0 + loaded.remainder_dfix == loaded.M0_dfix

    manifest = {
        "asset_status": metadata["asset_status"],
        "asset_approval_boundary": metadata["asset_approval_boundary"],
        "format_version": loaded.format_version,
        "binary_filename": output_bin.name,
        "binary_size_bytes": len(blob),
        "binary_file_sha256": loaded.binary_file_sha256,
        "payload_sha256": loaded.payload_sha256,
        "physical_fingerprint_sha256": loaded.physical_fingerprint,
        "provenance": {
            "candidate_name": metadata["candidate_name"],
            "source_artifact": source_label,
            "source_pickle_sha256": source_pkl_sha256,
            "hardness_seed": seed,
            "hardness_q8_min": h_min,
            "hardness_q8_max": h_max,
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
    }
    manifest_json.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest


def main() -> None:
    parser = argparse.ArgumentParser(description="Convert provisional rock pickle to dent_stone_v1.bin")
    parser.add_argument("--input-pkl", required=True, type=Path)
    parser.add_argument(
        "--output-bin",
        type=Path,
        default=Path(__file__).resolve().parents[1] / "assets" / "dent_stone_v1.bin",
    )
    parser.add_argument(
        "--manifest-json",
        type=Path,
        default=Path(__file__).resolve().parents[1] / "assets" / "dent_stone_v1.manifest.json",
    )
    args = parser.parse_args()
    manifest = convert_pickle_to_binary(args.input_pkl, args.output_bin, args.manifest_json)
    print(json.dumps(manifest, indent=2))


if __name__ == "__main__":
    main()
