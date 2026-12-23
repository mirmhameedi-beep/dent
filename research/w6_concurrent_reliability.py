"""Wave 6 concurrent same-stone load-reliability harness (measurement only).

Primary sample (same as launch_slo concurrent section):
  N=200, 8 workers, warm pool (min_size=max_size=workers)

Reliability window:
  12 consecutive primary samples → min / median / p95 of per-run e2e p95,
  plus fraction of runs with p95 < 15 ms.

Claims:
  Quiet one-shot <15 ms is NEVER MET. Status stays ``SLO NOT MET`` /
  residual ``OPEN`` unless every reliability-window run is <15 ms.

Does not change strike SQL / coalescer / commit path. Not a CI hard assert.
Does not authorise production cutover.

Usage (from repo root, Postgres up)::

  python research/w6_concurrent_reliability.py

Env (DENT_TEST_DSN is required: loopback host, database name ending in _test)::

  DENT_TEST_DSN
  DENT_LAUNCH_SLO_CONCURRENT_N          (default 200)
  DENT_LAUNCH_SLO_CONCURRENT_WORKERS    (default 8)
  DENT_LAUNCH_SLO_WARMUP                (default 20 for this script)
  DENT_LAUNCH_SLO_RELIABILITY_RUNS      (default 12)
  DENT_W6_SKIP_PRIME=1                  (skip extra pool prime stone)
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from persistence.db import close_all_pools, get_pool  # noqa: E402
from persistence.migrate import apply_migrations  # noqa: E402
from persistence.stone_service import StoneCache, StrikeService  # noqa: E402
from persistence.tests.conftest import ASSET_PATH  # noqa: E402
from persistence.tests.db_guard import require_test_dsn  # noqa: E402
from persistence.tests.launch_slo_helpers import (  # noqa: E402
    CHISEL_PHASES,
    LAUNCH_P95_MS,
    concurrent_claim_fields,
    env_report,
    make_req,
    measure_concurrent_same_stone,
    reliability_window_summary,
    sample_counts,
)
from physics.state import load_stone_binary  # noqa: E402
import psycopg  # noqa: E402


def _git_sha() -> str:
    try:
        return (
            subprocess.check_output(
                ["git", "rev-parse", "HEAD"],
                cwd=ROOT,
                stderr=subprocess.DEVNULL,
            )
            .decode()
            .strip()
        )
    except Exception:  # noqa: BLE001
        return "unknown"


def _strike_path_edits() -> bool:
    """True when the tree includes Wave 7+ typed binary COPY on the strike path."""
    path = ROOT / "backend" / "persistence" / "strike_batch.py"
    try:
        return "FORMAT BINARY" in path.read_text(encoding="utf-8")
    except OSError:
        return False


def _campaign_wave() -> int:
    raw = os.environ.get("DENT_CONCURRENT_WAVE", "").strip()
    if raw.isdigit():
        return int(raw)
    return 8 if _strike_path_edits() else 6


def main() -> None:
    counts = sample_counts()
    n = counts["concurrent_n"]
    workers = counts["concurrent_workers"]
    runs = counts["reliability_runs"]
    warmup = int(os.environ.get("DENT_LAUNCH_SLO_WARMUP", "20"))
    dsn = require_test_dsn()

    with psycopg.connect(dsn) as conn:
        apply_migrations(conn, dsn=dsn)
    close_all_pools()
    pool_size = max(workers, 8)
    pool = get_pool(dsn, min_size=pool_size, max_size=pool_size)
    asset = load_stone_binary(ASSET_PATH, verify_connectivity=True)
    svc = StrikeService(
        dsn, asset, ASSET_PATH, cache=StoneCache(), pool=pool, use_pool=True
    )
    from persistence.contracts import AuthenticatedPrincipal

    principal = AuthenticatedPrincipal(principal_id=uuid.uuid4())

    if os.environ.get("DENT_W6_SKIP_PRIME", "").strip() not in ("1", "true", "yes"):
        prime = uuid.uuid4()
        svc.bootstrap_stone(prime)
        for _ in range(3 * pool_size):
            r = svc.process_strike(principal, make_req(prime))
            assert r.outcome_kind == "accepted", r

    per_run: list[dict] = []
    p95s: list[float] = []
    for i in range(runs):
        sample = measure_concurrent_same_stone(
            svc,
            principal,
            n=n,
            workers=workers,
            warmup=warmup,
            pool_size=pool_size,
            phase_keys=CHISEL_PHASES,
        )
        p95 = float(sample["p95_ms"])
        p95s.append(p95)
        per_run.append(
            {
                "run": i + 1,
                "p95_ms": p95,
                "p50_ms": sample["p50_ms"],
                "mean_ms": sample["mean_ms"],
                "max_ms": sample["max_ms"],
                "n": sample["n"],
                "wall_ms": sample["wall_ms"],
                "one_shot_below_15ms": sample["one_shot_below_15ms"],
                "coalesce": sample["coalesce"],
            }
        )
        print(
            f"run {i + 1}/{runs}: p95={p95:.3f} ms "
            f"(below_15={sample['one_shot_below_15ms']})",
            flush=True,
        )

    window = reliability_window_summary(
        p95s, target_ms=LAUNCH_P95_MS, required_runs=runs
    )
    # Belt-and-suspenders: never allow a partial/miswired window to claim MET.
    if not window["reliably_met"]:
        window.update(concurrent_claim_fields(reliably_met=False))

    env = env_report(dsn)
    wave = _campaign_wave()
    report = {
        "wave": wave,
        "harness": "w6_concurrent_reliability",
        "method": (
            "launch_slo_helpers.measure_concurrent_same_stone × "
            f"{runs} consecutive runs; same primary as "
            "test_launch_slo_qualification concurrent section"
        ),
        "git_sha": _git_sha(),
        "baseline_tip": "4983b4e",
        "target_ms": LAUNCH_P95_MS,
        "primary": {
            "n": n,
            "workers": workers,
            "warmup": warmup,
            "pool": f"warm min_size=max_size={pool_size}",
        },
        "environment": env,
        "per_run": per_run,
        "reliability_window": window,
        "concurrent_15ms_status": window["concurrent_15ms_status"],
        "residual": window["residual"],
        "concurrent_15ms_reliably_met": window["reliably_met"],
        "hard_assert_added": False,
        "durability_unchanged": True,
        "launch_slo_per_tool_gate_unchanged": True,
        "production_cutover": "not authorised",
        "strike_path_edits": _strike_path_edits(),
        "harness_metadata_honesty": {
            "git_sha_must_match_running_tree": True,
            "wave7_stale_fields_note": (
                "Wave 7 AFTER JSON kept template git_sha 807c368 and strike_path_edits "
                "false; Wave 8+ captures must record actual HEAD and strike_path_edits."
            ),
        },
        "cython_note": (
            "Prefer Cython _fast_core for before/after comparability with Wave 5. "
            "If cython_available is false, p95s are pure-Python and not directly "
            "comparable to prior Cython quiet samples — status remains SLO NOT MET."
        ),
        "prior_cython_reliability_reference": {
            "source": "research/w5_concurrent_residual_report.json",
            "min_p95_ms": 21.36,
            "median_p95_ms": 45.0,
            "max_p95_ms": 181.27,
            "met_count": 0,
            "note": "Wave 5 Cython-class 12-run window; residual OPEN",
        },
    }

    out = ROOT / "research" / "w6_concurrent_reliability_report.json"
    out.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps({"reliability_window": window}, indent=2))
    print(
        f"STATUS: {window['concurrent_15ms_status']} / residual {window['residual']}"
    )
    print("wrote", out)


if __name__ == "__main__":
    main()
