"""Concurrent same-stone phase profile (Wave 5). Not a CI gate.

Wave 6 standardizes load-reliability on the same primary harness via
``research/w6_concurrent_reliability.py`` (12 consecutive runs). A quiet
one-shot ``p95 < 15`` here is still ``SLO NOT MET`` / residual ``OPEN``.
"""
from __future__ import annotations

import json
import os
import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from persistence.db import close_all_pools, get_pool  # noqa: E402
from persistence.stone_service import StoneCache, StrikeService  # noqa: E402
from persistence.tests.conftest import ASSET_PATH  # noqa: E402
from persistence.tests.db_guard import require_test_dsn  # noqa: E402
from persistence.tests.launch_slo_helpers import (  # noqa: E402
    CHISEL_PHASES,
    concurrent_claim_fields,
    make_req,
    measure_concurrent_same_stone,
)
from physics.state import load_stone_binary  # noqa: E402
from persistence.migrate import apply_migrations  # noqa: E402
import psycopg  # noqa: E402


def main() -> None:
    n = int(os.environ.get("DENT_LAUNCH_SLO_CONCURRENT_N", "200"))
    workers = int(os.environ.get("DENT_LAUNCH_SLO_CONCURRENT_WORKERS", "8"))
    warmup = int(os.environ.get("DENT_LAUNCH_SLO_WARMUP", "20"))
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

    # warm pool further
    prime = uuid.uuid4()
    svc.bootstrap_stone(prime)
    for _ in range(3 * workers):
        svc.process_strike(principal, make_req(prime))

    sample = measure_concurrent_same_stone(
        svc,
        principal,
        n=n,
        workers=workers,
        warmup=warmup,
        pool_size=workers,
        phase_keys=CHISEL_PHASES,
    )
    claim = concurrent_claim_fields(reliably_met=False)
    report = {
        "e2e": {
            "n": sample["n"],
            "p50_ms": sample["p50_ms"],
            "p95_ms": sample["p95_ms"],
            "p99_ms": sample["p99_ms"],
            "mean_ms": sample["mean_ms"],
            "max_ms": sample["max_ms"],
            "min_ms": sample["min_ms"],
        },
        "workers": workers,
        "n": n,
        "wall_ms": sample["wall_ms"],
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
            for k, v in sample["phases_ms"].items()
        },
        "coalesce": {
            "batches": sample["coalesce"]["batches_during_sample"],
            "multi_batches": sample["coalesce"]["multi_batches_during_sample"],
            "max_batch": sample["coalesce"]["max_batch_seen"],
        },
        # Legacy field: one-shot below target only — NOT a reliability claim.
        "met_15ms": bool(sample["one_shot_below_15ms"]),
        "one_shot_below_15ms": sample["one_shot_below_15ms"],
        "concurrent_15ms_status": claim["concurrent_15ms_status"],
        "residual": claim["residual"],
        "claim_note": claim["claim_note"],
        "reliability_harness": "research/w6_concurrent_reliability.py",
    }
    out = ROOT / "research" / "w5_concurrent_profile_report.json"
    out.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2))
    print(
        f"STATUS: {claim['concurrent_15ms_status']} / residual {claim['residual']}"
    )
    print("wrote", out)


if __name__ == "__main__":
    main()
