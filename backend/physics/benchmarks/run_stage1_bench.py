"""Stage 1 Physics Core Performance & Reliability Benchmark Suite.

Clear benchmark boundary (Section 3 & Section 6):
  - Physics execution includes evaluation and application of the strike
    (`evaluate_strike(compute_fingerprint=False)` + `apply_proposal`), without
    full-grid SHA-256 physical-state fingerprint calculation.
  - Physical-state fingerprint generation (`compute_physical_fingerprint`) is
    measured and published separately.
  - Asset startup measures the COMPLETE aggregate operation: file read,
    SHA-256 payload check, canonical physical-state fingerprint verification,
    global C_iso and C_nz connectivity checks, and StoneState hydration.
  - End-to-end PostgreSQL commit latency is NOT measured here (Stage 2).

Usage:
  python backend/physics/benchmarks/run_stage1_bench.py --strikes 500 --mode auto
"""
from __future__ import annotations

import argparse
import json
import platform
import statistics
import sys
import time
from pathlib import Path

_BACKEND_DIR = Path(__file__).resolve().parents[2]
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from physics.asset import compute_physical_fingerprint, load_stone_binary  # noqa: E402
from physics.carving import HAS_FAST_CORE  # noqa: E402
from physics.constants import FIX, GRID_L, ORIGIN_FIX, SPAN_FIX  # noqa: E402
from physics.state import StoneState, decode_deltas, encode_deltas  # noqa: E402

ASSET_PATH = Path(__file__).resolve().parents[1] / "assets" / "dent_stone_v1.bin"
# Needle-tip Tier A (neck 19,42,36 / tip 19,44,36) stays on the archived Stage 1
# provisional rock. Frozen Tripo rock 2 is chunky and does not split there.
ARCHIVED_PROVISIONAL_PATH = (
    Path(__file__).resolve().parents[1]
    / "assets"
    / "archive"
    / "dent_stone_v1_stage1_provisional.bin"
)
_ARCHIVED_PROVISIONAL_FP = (
    "aab34781c745876a69b47027ad1fd6778636ea7b54fb36fc753b6d516b023a20"
)


def _cell_center_fix(i: int, j: int, k: int) -> tuple[int, int, int]:
    return (
        ORIGIN_FIX + ((2 * i + 1) * SPAN_FIX) // (2 * GRID_L),
        ORIGIN_FIX + ((2 * j + 1) * SPAN_FIX) // (2 * GRID_L),
        ORIGIN_FIX + ((2 * k + 1) * SPAN_FIX) // (2 * GRID_L),
    )


def _world_to_fix(x: float, y: float, z: float) -> tuple[int, int, int]:
    return (int(round(x * FIX)), int(round(y * FIX)), int(round(z * FIX)))


def _ray(origin_fix, target_fix):
    return (
        origin_fix,
        (
            target_fix[0] - origin_fix[0],
            target_fix[1] - origin_fix[1],
            target_fix[2] - origin_fix[2],
        ),
    )


def _pct(samples_ms: list[float], p: float) -> float:
    s = sorted(samples_ms)
    if not s:
        return 0.0
    idx = (len(s) - 1) * (p / 100.0)
    lo = int(idx)
    hi = min(len(s) - 1, lo + 1)
    frac = idx - lo
    return round(s[lo] + (s[hi] - s[lo]) * frac, 3)


def _summarize(samples_ms: list[float]) -> dict[str, float]:
    return {
        "n": len(samples_ms),
        "p50_ms": _pct(samples_ms, 50),
        "p95_ms": _pct(samples_ms, 95),
        "p99_ms": _pct(samples_ms, 99),
        "mean_ms": round(statistics.mean(samples_ms), 3),
        "min_ms": round(min(samples_ms), 3),
        "max_ms": round(max(samples_ms), 3),
    }


def _build_mixed_rays() -> list[tuple[tuple[int, int, int], tuple[int, int, int]]]:
    """Deterministic diverse ray schedule across all faces, peak, crevice, plus ~8% misses."""
    hit_rays = [
        _ray(_world_to_fix(0.25, 1.45, 0.25), _cell_center_fix(43, 53, 41)),
        _ray(_world_to_fix(0.05, 0.05, 1.45), _cell_center_fix(36, 36, 36)),
        _ray(_world_to_fix(-0.10, 0.15, 1.45), _cell_center_fix(32, 40, 36)),
        _ray(_world_to_fix(1.45, 0.05, 0.05), _cell_center_fix(48, 36, 36)),
        _ray(_world_to_fix(0.0, 0.0, -1.45), _cell_center_fix(36, 36, 36)),
        _ray(_world_to_fix(-1.45, 0.0, 0.05), _cell_center_fix(24, 36, 36)),
        _ray(_world_to_fix(0.15, -1.45, 0.10), _cell_center_fix(38, 22, 36)),
        _ray(_world_to_fix(0.85, 0.85, 0.85), _cell_center_fix(40, 42, 40)),
        _ray(_world_to_fix(-0.85, 0.70, 0.85), _cell_center_fix(30, 42, 38)),
        _ray(_world_to_fix(0.75, -0.75, -0.85), _cell_center_fix(40, 30, 32)),
        _ray(_world_to_fix(-0.75, -0.60, -0.85), _cell_center_fix(30, 30, 32)),
    ]
    miss_ray = (_world_to_fix(0.0, 0.95, 1.45), _world_to_fix(0.0, 0.0, -1.0))
    # 11 hit rays + 1 miss ray = 12-slot cycle (91.7% strikes hitting stone, 8.3% genuine misses)
    return hit_rays + [miss_ray]


def run_benchmarks(n_strikes_per_tool: int = 500, use_fast_core: bool | None = None) -> dict:
    use_fast = HAS_FAST_CORE if use_fast_core is None else bool(use_fast_core)
    if use_fast and not HAS_FAST_CORE:
        raise RuntimeError("Cython _fast_core requested but not available")

    report: dict = {
        "environment": {
            "python_version": sys.version.split()[0],
            "platform": platform.platform(),
            "machine": platform.machine(),
            "has_fast_core": HAS_FAST_CORE,
            "using_fast_core": use_fast,
            "strikes_per_tool": n_strikes_per_tool,
        },
        "targets_ms": {
            "physics_p50_lt": 5.0,
            "physics_p95_lt": 10.0,
            "global_connectivity_fallback_lt": 80.0,
            "full_asset_startup_lt": 250.0,
            "pg_commit_p95_lt": "Stage 2 only (not measured in Stage 1)",
        },
    }

    # ------------------------------------------------------------------
    # 1. Complete Aggregate Asset Startup (load + SHA-256 + canonical FP
    #    + global C_iso & C_nz connectivity + StoneState hydration)
    # ------------------------------------------------------------------
    complete_startup_ms: list[float] = []
    load_verify_ms: list[float] = []
    hydrate_ms: list[float] = []
    asset = None

    # Warm-up 1 pass
    _ = StoneState.from_binary_file(ASSET_PATH, verify_invariants=True, use_fast_core=use_fast)

    for _ in range(10):
        t0 = time.perf_counter()
        _st_boot = StoneState.from_binary_file(
            ASSET_PATH, verify_invariants=True, use_fast_core=use_fast
        )
        t1 = time.perf_counter()
        complete_startup_ms.append((t1 - t0) * 1000.0)

    # Also measure breakdown components (strictly supplemental)
    for _ in range(10):
        t0 = time.perf_counter()
        asset = load_stone_binary(ASSET_PATH, verify_connectivity=True, use_fast_core=use_fast)
        t1 = time.perf_counter()
        _ = StoneState.from_asset(asset, verify_invariants=False, use_fast_core=use_fast)
        t2 = time.perf_counter()
        load_verify_ms.append((t1 - t0) * 1000.0)
        hydrate_ms.append((t2 - t1) * 1000.0)

    assert asset is not None
    report["startup_asset_load"] = {
        "complete_aggregate_startup": _summarize(complete_startup_ms),
        "breakdown_load_verify_binary": _summarize(load_verify_ms),
        "breakdown_hydrate_stone_state": _summarize(hydrate_ms),
    }

    # ------------------------------------------------------------------
    # 2. Mixed Strikes per Tool (k = 1, 100, 1000): Physics Execution
    #    (evaluate_strike(compute_fingerprint=False) + apply_proposal)
    # ------------------------------------------------------------------
    mixed_rays = _build_mixed_rays()
    strike_results: dict = {}

    for k_tool in (1, 100, 1000):
        st = StoneState.from_asset(asset, verify_invariants=False, use_fast_core=use_fast)
        all_strike_ms: list[float] = []
        accepted_ms: list[float] = []
        miss_ms: list[float] = []
        reject_ms: list[float] = []
        changed_counts: list[int] = []
        n_accepted = 0
        n_miss = 0
        n_reject = 0
        n_global_fb = 0

        for idx in range(n_strikes_per_tool):
            orig, d = mixed_rays[idx % len(mixed_rays)]
            t0 = time.perf_counter()
            prop = st.evaluate_strike(orig, d, k_tool, compute_fingerprint=False)
            if prop.ok:
                st.apply_proposal(prop)
            t1 = time.perf_counter()
            dt = (t1 - t0) * 1000.0
            all_strike_ms.append(dt)
            if prop.used_global_connectivity_fallback:
                n_global_fb += 1
            if prop.ok:
                n_accepted += 1
                accepted_ms.append(dt)
                changed_counts.append(prop.changed_cells)
            elif prop.reason == "miss":
                n_miss += 1
                miss_ms.append(dt)
            else:
                n_reject += 1
                reject_ms.append(dt)

        # Verify final physical-state fingerprint explicitly after benchmark
        final_fp, final_ver = st.physical_fingerprint_with_version()

        strike_results[f"k_{k_tool}"] = {
            "physics_all_mixed": _summarize(all_strike_ms),
            "physics_accepted_only": _summarize(accepted_ms) if accepted_ms else None,
            "physics_misses_only": _summarize(miss_ms) if miss_ms else None,
            "counts": {
                "total": n_strikes_per_tool,
                "accepted": n_accepted,
                "miss": n_miss,
                "topology_reject": n_reject,
                "global_connectivity_fallbacks": n_global_fb,
            },
            "mean_changed_cells": round(statistics.mean(changed_counts), 1) if changed_counts else 0.0,
            "final_state_version": final_ver,
            "final_physical_fingerprint": final_fp,
        }

    report["strike_latency_physics_only"] = strike_results

    # ------------------------------------------------------------------
    # 3. Physical-State Fingerprint Generation (Measured Separately)
    # ------------------------------------------------------------------
    fp_samples_ms: list[float] = []
    fp_ref = asset.physical_fingerprint
    for _ in range(30):
        t0 = time.perf_counter()
        fp_now = compute_physical_fingerprint(asset.density, use_fast_core=use_fast)
        t1 = time.perf_counter()
        assert fp_now == fp_ref
        fp_samples_ms.append((t1 - t0) * 1000.0)

    report["physical_state_fingerprint_separate"] = _summarize(fp_samples_ms)

    # ------------------------------------------------------------------
    # 4. Global Connectivity Fallback (Reachable Tier A split & forced BFS)
    #    Tip-prone coordinates are researched on the archived provisional rock.
    #    Frozen Tripo rock 2 accepts this neck ray as an ordinary carve, so the
    #    topology_reject check below would be a geometry mismatch, not a physics bug.
    # ------------------------------------------------------------------
    provisional = load_stone_binary(
        ARCHIVED_PROVISIONAL_PATH, verify_connectivity=True, use_fast_core=use_fast
    )
    assert provisional.physical_fingerprint == _ARCHIVED_PROVISIONAL_FP, (
        "archived provisional asset fingerprint drifted; "
        "neck/tip coordinates are pinned to this rock"
    )
    st_split = StoneState.from_asset(
        provisional, verify_invariants=False, use_fast_core=use_fast
    )
    neck_tgt = _cell_center_fix(19, 42, 36)
    neck_orig = (neck_tgt[0] - 80_000, neck_tgt[1] - 25_000, neck_tgt[2])
    neck_ray = _ray(neck_orig, neck_tgt)
    for _ in range(41):
        p = st_split.evaluate_strike(neck_ray[0], neck_ray[1], 1000)
        assert p.ok
        st_split.apply_proposal(p)

    global_reject_ms: list[float] = []
    for _ in range(25):
        t0 = time.perf_counter()
        p = st_split.evaluate_strike(neck_ray[0], neck_ray[1], 1000)
        t1 = time.perf_counter()
        assert not p.ok and p.reason == "topology_reject" and p.used_global_connectivity_fallback
        global_reject_ms.append((t1 - t0) * 1000.0)

    tip_tgt = _cell_center_fix(19, 44, 36)
    tip_ray = _ray((tip_tgt[0] - 20_000, tip_tgt[1] + 80_000, tip_tgt[2]), tip_tgt)
    st_iso = StoneState.from_asset(
        provisional, verify_invariants=False, use_fast_core=use_fast
    )
    local_iso_cross_ms: list[float] = []
    forced_global_iso_cross_ms: list[float] = []
    for _ in range(80):
        p_check = st_iso.evaluate_strike(tip_ray[0], tip_ray[1], 1000)
        if any(d.old_density >= 120 * 65536 and d.new_density < 120 * 65536 for d in p_check.cell_deltas):
            for _ in range(25):
                t0 = time.perf_counter()
                p_loc = st_iso.evaluate_strike(
                    tip_ray[0], tip_ray[1], 1000, force_global_connectivity=False
                )
                t1 = time.perf_counter()
                p_glb = st_iso.evaluate_strike(
                    tip_ray[0], tip_ray[1], 1000, force_global_connectivity=True
                )
                t2 = time.perf_counter()
                assert p_loc.ok and not p_loc.used_global_connectivity_fallback
                assert p_glb.ok and p_glb.used_global_connectivity_fallback
                local_iso_cross_ms.append((t1 - t0) * 1000.0)
                forced_global_iso_cross_ms.append((t2 - t1) * 1000.0)
            break
        assert p_check.ok, f"archived tip strike failed before ISO cross: {p_check.reason}"
        st_iso.apply_proposal(p_check)

    assert global_reject_ms, "expected reachable topology_reject samples on archived needle"
    assert local_iso_cross_ms, "expected a reachable ISO crossing on the archived needle tip"
    assert forced_global_iso_cross_ms, "expected forced global connectivity samples"

    report["connectivity_performance"] = {
        "reachable_split_global_fallback_reject": _summarize(global_reject_ms),
        "iso_crossing_local_fast_path": _summarize(local_iso_cross_ms),
        "iso_crossing_forced_global_fallback": _summarize(forced_global_iso_cross_ms),
    }

    # ------------------------------------------------------------------
    # 5. Snapshot Export/Load, Delta Encode/Decode, 100-Strike Replay
    # ------------------------------------------------------------------
    snap_gen_ms: list[float] = []
    snap_load_ms: list[float] = []
    snap_bytes = b""
    for _ in range(10):
        st_split._fp_dirty = True  # force real canonical fingerprint calculation on export
        t0 = time.perf_counter()
        snap_bytes = st_split.export_snapshot()
        t1 = time.perf_counter()
        restored = StoneState.from_snapshot(
            snap_bytes, provisional.hardness_q8, verify_invariants=True, use_fast_core=use_fast
        )
        t2 = time.perf_counter()
        assert restored.physical_fingerprint() == st_split.physical_fingerprint()
        snap_gen_ms.append((t1 - t0) * 1000.0)
        snap_load_ms.append((t2 - t1) * 1000.0)

    sample_prop = st_split.evaluate_strike(mixed_rays[1][0], mixed_rays[1][1], 1000)
    delta_rt_ms: list[float] = []
    delta_bytes_len = 0
    for _ in range(100):
        t0 = time.perf_counter()
        raw_d = encode_deltas(sample_prop.cell_deltas)
        dec_d = decode_deltas(raw_d)
        t1 = time.perf_counter()
        assert len(dec_d) == len(sample_prop.cell_deltas)
        delta_bytes_len = len(raw_d)
        delta_rt_ms.append((t1 - t0) * 1000.0)

    replay_workload = [
        (mixed_rays[i % len(mixed_rays)][0], mixed_rays[i % len(mixed_rays)][1], (1, 100, 1000)[i % 3])
        for i in range(100)
    ]
    replay_ms: list[float] = []
    fp_replay_ref = None
    for _ in range(5):
        st_r = StoneState.from_snapshot(
            snap_bytes, provisional.hardness_q8, verify_invariants=False, use_fast_core=use_fast
        )
        t0 = time.perf_counter()
        st_r.replay_strikes(replay_workload, compute_fingerprint=False)
        fp_r, _ = st_r.physical_fingerprint_with_version()
        t1 = time.perf_counter()
        if fp_replay_ref is None:
            fp_replay_ref = fp_r
        else:
            assert fp_r == fp_replay_ref
        replay_ms.append((t1 - t0) * 1000.0)

    report["snapshots_and_replay"] = {
        "snapshot_compressed_bytes": len(snap_bytes),
        "snapshot_export_with_canonical_fp": _summarize(snap_gen_ms),
        "snapshot_load_and_full_verify": _summarize(snap_load_ms),
        "delta_size_bytes_k1000": delta_bytes_len,
        "delta_encode_decode_k1000": _summarize(delta_rt_ms),
        "replay_100_mixed_strikes_plus_final_fp": _summarize(replay_ms),
    }

    return report


def main() -> None:
    parser = argparse.ArgumentParser(description="Dent Stage 1 Physics Core Benchmark")
    parser.add_argument("--strikes", type=int, default=500, help="Mixed strikes per tool (default 500)")
    parser.add_argument(
        "--mode",
        choices=("auto", "cython", "python"),
        default="auto",
        help="Execution backend (auto, cython, python)",
    )
    args = parser.parse_args()
    use_fast = None if args.mode == "auto" else (args.mode == "cython")
    results = run_benchmarks(n_strikes_per_tool=args.strikes, use_fast_core=use_fast)
    print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
