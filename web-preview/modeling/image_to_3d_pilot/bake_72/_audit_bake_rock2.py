import json, sys
from pathlib import Path
import numpy as np

BACKEND = Path(r"c:\Users\DELL\Documents\dent\dent-preview-physical-rock-web\backend")
sys.path.insert(0, str(BACKEND))
OUT = Path(r"c:\Users\DELL\Documents\dent\dent-preview-physical-rock-web\web-preview\modeling\image_to_3d_pilot\bake_72\out_rock2")

from physics.asset import load_stone_binary, compute_physical_fingerprint
from physics.constants import DFIX, GRID_L, L0_LIFETIME, EXPECTED_FINGERPRINT_HEX, ijk_to_p, PERMITTED_TOOLS
from physics.state import StoneState
import inspect

bake_bin = OUT / "dent_stone_tripo_rock2_bake.bin"
manifest = json.loads((OUT / "dent_stone_tripo_rock2_bake.manifest.json").read_text(encoding="utf-8"))
asset = load_stone_binary(bake_bin, verify_connectivity=True)
st = StoneState.from_asset(asset, verify_invariants=True)

checks = {}
checks["file_exists"] = bake_bin.is_file()
checks["npy_exists"] = (OUT / "dens_legacy_u8.npy").is_file()
checks["front_png"] = (OUT / "VIEW_bake_front.png").is_file() and (OUT / "VIEW_bake_front.png").stat().st_size > 1000
checks["oblique_png"] = (OUT / "VIEW_bake_oblique.png").is_file() and (OUT / "VIEW_bake_oblique.png").stat().st_size > 1000
checks["bake_metrics"] = (OUT / "bake_metrics.json").is_file()
checks["L"] = asset.L == GRID_L
checks["L0"] = (asset.L0 == L0_LIFETIME == 1_000_000_000)
checks["accounting_identity"] = (asset.q_base_dfix * asset.L0 + asset.remainder_dfix == asset.M0_dfix)
checks["fingerprint_matches_manifest"] = asset.physical_fingerprint == manifest["physical_fingerprint_sha256"]
checks["fingerprint_matches_recompute"] = asset.physical_fingerprint == compute_physical_fingerprint(asset.density)
checks["not_same_as_v1_fp"] = asset.physical_fingerprint != EXPECTED_FINGERPRINT_HEX
checks["iso_count_header"] = asset.iso_count == manifest["verified_metrics"]["iso_visible_cells"]
checks["occupied_header"] = asset.occupied_count == manifest["verified_metrics"]["occupied_cells"]
checks["c_iso_bodies_manifest"] = manifest["verified_metrics"]["c_iso_bodies"] == 1
checks["c_nz_bodies_manifest"] = manifest["verified_metrics"]["c_nz_bodies"] == 1
mx = max(asset.density)
nonzero = [d for d in asset.density if d]
checks["max_density_legacy"] = mx // DFIX
checks["min_nonzero_legacy"] = min(nonzero) // DFIX
checks["all_hardness_positive"] = all(h > 0 for h in asset.hardness_q8)
checks["max_density_ok"] = (mx // DFIX) <= 240
checks["min_nonzero_ok"] = (min(nonzero) // DFIX) >= 30
dens = np.load(OUT / "dens_legacy_u8.npy")
ii, jj, kk = np.where(dens > 0)
pad = {"i_min": int(ii.min()), "i_max": int(ii.max()), "j_min": int(jj.min()), "j_max": int(jj.max()), "k_min": int(kk.min()), "k_max": int(kk.max())}
checks["padding"] = pad
checks["padding_ok_4"] = pad["i_min"] >= 4 and pad["i_max"] <= 67 and pad["j_min"] >= 4 and pad["j_max"] <= 67 and pad["k_min"] >= 4 and pad["k_max"] <= 67
checks["padding_ok_1_no_wall"] = pad["i_min"] >= 1 and pad["i_max"] <= 70 and pad["j_min"] >= 1 and pad["j_max"] <= 70 and pad["k_min"] >= 1 and pad["k_max"] <= 70
v1 = Path(r"c:\Users\DELL\Documents\dent\dent-preview-physical-rock-web\backend\physics\assets\dent_stone_v1.bin")
v1_asset = load_stone_binary(v1, verify_connectivity=True)
checks["v1_fp_unchanged"] = v1_asset.physical_fingerprint == EXPECTED_FINGERPRINT_HEX
mismatch = 0
for i in range(GRID_L):
    for j in range(GRID_L):
        for k in range(GRID_L):
            if int(dens[i, j, k]) * DFIX != asset.density[ijk_to_p(i, j, k)]:
                mismatch += 1
checks["npy_bin_mismatches"] = mismatch
checks["npy_bin_identical"] = mismatch == 0
checks["bake_iso"] = asset.iso_count
checks["bake_occupied"] = asset.occupied_count
checks["bake_q_base"] = asset.q_base_dfix
checks["v1_iso"] = v1_asset.iso_count
checks["v1_q_base"] = v1_asset.q_base_dfix
checks["mass_ratio_vs_v1"] = round(asset.M0_dfix / v1_asset.M0_dfix, 4)
checks["state_fp_ok"] = st.physical_fingerprint() == asset.physical_fingerprint
checks["status"] = manifest["asset_status"]
checks["replaces_v1"] = manifest["provenance"].get("replaces_dent_stone_v1")
checks["tools_locked"] = list(PERMITTED_TOOLS)
sig = str(inspect.signature(StoneState.evaluate_strike))
checks["evaluate_strike_sig"] = sig

# smoke strike with correct signature
try:
    # try common patterns from tests
    import physics.state as stmod
    src = inspect.getsource(StoneState.evaluate_strike)
    checks["evaluate_strike_src_head"] = "\n".join(src.splitlines()[:15])
except Exception as e:
    checks["evaluate_strike_src_err"] = str(e)

failed = [k for k, v in checks.items() if v is False]
print(json.dumps({"PASS_FLAGS_OK": len(failed) == 0, "failed_false_flags": failed, "checks": checks}, indent=2, default=str))
