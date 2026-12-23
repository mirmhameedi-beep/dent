"""Wave 6 under-load concurrent profile + preplan validity counters.

Consumes the same N=200 / 8-worker shape as the qualification harness.
Not a CI gate. Not a private win metric.
"""
from __future__ import annotations

import json
import os
import statistics
import sys
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from persistence.db import close_all_pools, get_pool  # noqa: E402
from persistence.migrate import apply_migrations  # noqa: E402
from persistence.stone_service import LatencyProbe, StoneCache, StrikeService  # noqa: E402
from persistence.tests.conftest import ASSET_PATH  # noqa: E402
from persistence.tests.db_guard import require_test_dsn  # noqa: E402
from persistence.tests.launch_slo_helpers import (  # noqa: E402
    CHISEL_PHASES,
    make_req,
    phase_summary,
    summary,
)
from physics.state import load_stone_binary  # noqa: E402
import psycopg  # noqa: E402


def one_run(*, label: str, n: int, workers: int, warmup: int) -> dict:
    dsn = require_test_dsn()
    with psycopg.connect(dsn) as conn:
        apply_migrations(conn, dsn=dsn)
    close_all_pools()
    pool = get_pool(dsn, min_size=workers, max_size=workers)
    asset = load_stone_binary(ASSET_PATH, verify_connectivity=True)
    svc = StrikeService(
        dsn, asset, ASSET_PATH, cache=StoneCache(), pool=pool, use_pool=True
    )
    from persistence.contracts import AuthenticatedPrincipal

    principal = AuthenticatedPrincipal(principal_id=uuid.uuid4())
    stone_id = uuid.uuid4()
    svc.bootstrap_stone(stone_id)
    for _ in range(warmup):
        r = svc.process_strike(principal, make_req(stone_id))
        assert r.outcome_kind == "accepted", r

    prime = uuid.uuid4()
    svc.bootstrap_stone(prime)
    for _ in range(3 * workers):
        svc.process_strike(principal, make_req(prime))

    conc_ms: list[float] = []
    phase_rows: list[dict] = []
    batches_before = svc._coalesce_batches
    multi_before = svc._coalesce_multi_batches
    lock = __import__("threading").Lock()

    def worker():
        probe = LatencyProbe()
        svc.bind_thread_probe(probe)
        t0 = time.perf_counter()
        try:
            r = svc.process_strike(principal, make_req(stone_id))
            assert r.outcome_kind == "accepted", r
            elapsed = (time.perf_counter() - t0) * 1000.0
            with lock:
                conc_ms.append(elapsed)
                phase_rows.append(dict(probe.phases))
        finally:
            svc.bind_thread_probe(None)

    t_run = time.perf_counter()
    with ThreadPoolExecutor(max_workers=workers) as pool_ex:
        futs = [pool_ex.submit(worker) for _ in range(n)]
        for f in futs:
            f.result(timeout=120)
    wall_ms = (time.perf_counter() - t_run) * 1000.0

    e2e = summary(conc_ms)
    phases = {k: phase_summary(phase_rows, k) for k in CHISEL_PHASES}
    report = {
        "label": label,
        "e2e": e2e,
        "workers": workers,
        "n": n,
        "wall_ms": wall_ms,
        "phases_ms": {
            k: (
                None
                if v is None
                else {
                    "p50_ms": v["p50_ms"],
                    "p95_ms": v["p95_ms"],
                    "mean_ms": v["mean_ms"],
                    "n": v["n"],
                }
            )
            for k, v in phases.items()
        },
        "coalesce": {
            "batches": svc._coalesce_batches - batches_before,
            "multi_batches": svc._coalesce_multi_batches - multi_before,
            "max_batch": svc._coalesce_max_batch,
        },
        "met_15ms": e2e["p95_ms"] < 15.0,
    }
    close_all_pools()
    return report


def main() -> None:
    n = int(os.environ.get("DENT_LAUNCH_SLO_CONCURRENT_N", "200"))
    workers = int(os.environ.get("DENT_LAUNCH_SLO_CONCURRENT_WORKERS", "8"))
    warmup = int(os.environ.get("DENT_LAUNCH_SLO_WARMUP", "20"))
    runs = int(os.environ.get("DENT_W6_RUNS", "3"))
    label = os.environ.get("DENT_W6_LABEL", "baseline_w5")

    results = []
    for i in range(runs):
        r = one_run(label=f"{label}_run{i+1}", n=n, workers=workers, warmup=warmup)
        results.append(r)
        print(
            json.dumps(
                {
                    "run": i + 1,
                    "p95_ms": r["e2e"]["p95_ms"],
                    "p50_ms": r["e2e"]["p50_ms"],
                    "met": r["met_15ms"],
                    "phases_p95": {
                        k: (v["p95_ms"] if v else None)
                        for k, v in r["phases_ms"].items()
                        if k
                        in (
                            "row_lock",
                            "sql_writes",
                            "commit",
                            "critical_section",
                            "coalesce_wait",
                            "reconstruction",
                            "physics_evaluate",
                        )
                    },
                },
                indent=2,
            )
        )

    p95s = [r["e2e"]["p95_ms"] for r in results]
    out = {
        "label": label,
        "n": n,
        "workers": workers,
        "runs": runs,
        "p95_ms": p95s,
        "min_p95_ms": min(p95s),
        "median_p95_ms": statistics.median(p95s),
        "max_p95_ms": max(p95s),
        "met_count": sum(1 for p in p95s if p < 15.0),
        "results": results,
    }
    path = ROOT / "research" / f"w6_load_profile_{label}.json"
    path.write_text(json.dumps(out, indent=2), encoding="utf-8")
    print("SUMMARY", json.dumps({k: out[k] for k in out if k != "results"}, indent=2))
    print("wrote", path)


if __name__ == "__main__":
    main()
