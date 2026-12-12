"""Promote approved Tripo→72³ bake to canonical dent_stone_v1.bin (founder freeze).

Does not touch production Railway. Archives are expected to exist under assets/archive/.
"""
from __future__ import annotations

import json
import sys
from array import array
from pathlib import Path

_BACKEND = Path(__file__).resolve().parents[2]
if str(_BACKEND) not in sys.path:
    sys.path.insert(0, str(_BACKEND))

from physics.asset import load_stone_binary, pack_stone_binary  # noqa: E402
from physics.constants import ASSET_FORMAT_VERSION, GRID_N, L0_LIFETIME  # noqa: E402

import importlib.util  # noqa: E402


def _bake_hardness():
    tools = Path(__file__).resolve().parent / "export_provisional_asset.py"
    spec = importlib.util.spec_from_file_location("export_provisional_asset", tools)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod.bake_hardness_q8_lut


def main() -> int:
    assets = Path(__file__).resolve().parents[1] / "assets"
    src = assets / "candidates" / "dent_stone_tripo_v2_bake.bin"
    out_bin = assets / "dent_stone_v1.bin"
    out_man = assets / "dent_stone_v1.manifest.json"
    freeze_rec = assets / "ASSET_FREEZE_RECORD.json"

    loaded = load_stone_binary(src, verify_connectivity=True)
    density = array("I", loaded.density)
    assert len(density) == GRID_N

    bake_hardness_q8_lut = _bake_hardness()
    hardness = bake_hardness_q8_lut(seed=7)

    metadata = {
        "asset_status": "FROZEN_CANONICAL_V1_TRIPO_BAKE",
        "format_version": ASSET_FORMAT_VERSION,
        "asset_approval_boundary": (
            "Founder-frozen canonical genesis asset (2026-12-09). "
            "Tripo H3.5 v2 → 72³ bake with padding refit. "
            "Flatter underside accepted for v1; rocky-underside polish deferred. "
            "L0=1e9 unchanged. Replaces Stage 1 provisional pickle-derived asset "
            "(archived under assets/archive/)."
        ),
        "candidate_name": "tripo_studio_h35_v2_bake_72_frozen",
        "source_artifact": (
            "web-preview/modeling/image_to_3d_pilot/candidates/tripo/raw_v2/"
            "tripo_studio_h35_pbr_meshopt_v2.glb"
        ),
        "hardness_seed": 7,
        "hardness_q8_min": min(hardness),
        "hardness_q8_max": max(hardness),
        "freeze_date": "2026-12-09",
        "underside_policy": "accepted_flatter_resting_face_v1",
    }

    blob, summary = pack_stone_binary(
        density_arr=density,
        hardness_q8_arr=hardness,
        metadata=metadata,
        L0=L0_LIFETIME,
    )
    out_bin.write_bytes(blob)
    verified = load_stone_binary(out_bin, verify_connectivity=True)

    manifest = {
        "asset_status": metadata["asset_status"],
        "asset_approval_boundary": metadata["asset_approval_boundary"],
        "format_version": verified.format_version,
        "binary_filename": out_bin.name,
        "binary_size_bytes": len(blob),
        "binary_file_sha256": verified.binary_file_sha256,
        "payload_sha256": verified.payload_sha256,
        "physical_fingerprint_sha256": verified.physical_fingerprint,
        "provenance": {
            "candidate_name": metadata["candidate_name"],
            "source_artifact": metadata["source_artifact"],
            "hardness_seed": 7,
            "hardness_q8_min": metadata["hardness_q8_min"],
            "hardness_q8_max": metadata["hardness_q8_max"],
            "replaces_stage1_provisional": True,
            "archived_provisional": "assets/archive/dent_stone_v1_stage1_provisional.bin",
            "freeze_date": "2026-12-09",
            "underside_policy": metadata["underside_policy"],
        },
        "verified_metrics": {
            "resolution": f"{verified.L}^3",
            "L": verified.L,
            "dfix": verified.dfix,
            "occupied_cells": verified.occupied_count,
            "iso_visible_cells": verified.iso_count,
            "sub_iso_shell_cells": verified.sub_iso_count,
            "initial_mass_dfix": verified.M0_dfix,
            "lifetime_L0": verified.L0,
            "base_allowance_q_base": verified.q_base_dfix,
            "remainder_dfix": verified.remainder_dfix,
            "c_iso_bodies": 1,
            "c_nz_bodies": 1,
        },
        "pack_summary": summary,
    }
    out_man.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")

    record = {
        "event": "canonical_asset_freeze",
        "frozen_at": "2026-12-09",
        "approved_by": "founder",
        "asset_path": "backend/physics/assets/dent_stone_v1.bin",
        "physical_fingerprint_sha256": verified.physical_fingerprint,
        "binary_file_sha256": verified.binary_file_sha256,
        "verified_metrics": manifest["verified_metrics"],
        "decisions": {
            "tripo_visual": "approved",
            "physics_bake_shape": "approved",
            "underside": "accepted_flatter_for_v1_rocky_polish_deferred",
            "L0": 1_000_000_000,
            "production_cutover": "not_authorised",
            "main_merge": "not_authorised",
        },
        "supersedes": {
            "asset": "assets/archive/dent_stone_v1_stage1_provisional.bin",
            "fingerprint": "aab34781c745876a69b47027ad1fd6778636ea7b54fb36fc753b6d516b023a20",
        },
    }
    freeze_rec.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(record, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
