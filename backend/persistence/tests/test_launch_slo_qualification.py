"""Launch SLO hard gate — all permitted tools must meet e2e committed-strike p95 < 15 ms.

CI job: `launch-slo` (required hard gate for chisel k=1, hammer k=100, drill k=1000).
No continue-on-error. No chisel-only waiver. Do not weaken
TX durability, idempotency, or accounting to chase latency.

Sample counts may be reduced via DENT_LAUNCH_SLO_N_* for PR CI time; the threshold
stays 15 ms. Reduced N increases variance — document only, never loosen the gate.

Concurrent multi-worker load is reported for visibility but is not hard-asserted
here (too flaky under shared CI runners). Concurrent concern is separate from the
per-tool launch SLO and does not authorize claiming overall SLO met. Single-shot
concurrent p95 is always labeled SLO NOT MET / residual OPEN — reliability requires
the 12-run window (N=200 / 8 workers / warm pool) in
research/w6_concurrent_reliability.py. Concurrent campaign is PARKED; residual stays
OPEN / SLO NOT MET until that window is honestly MET. Quiet one-shot <15 ms is never
MET. MET still requires every run in a 12-run window under 15 ms. Historical Wave 7
AFTER median ~16.43 ms, met_count 3. Historical Wave 8 remasure median ~20.06 ms,
met_count 1. Accepted 091a800 remasure: met_count 0 of 12; window min 29.893 /
median 40.061 / p95 62.752 / max 143.491 ms — residual OPEN / SLO NOT MET.
PARKED does not authorise production cutover.
"""
from __future__ import annotations

import json
import uuid
from pathlib import Path

import pytest

from persistence.db import close_all_pools, get_pool
from persistence.stone_service import StoneCache, StrikeService
from persistence.tests.conftest import ASSET_PATH
from persistence.tests.launch_slo_helpers import (
    CHISEL_PHASES,
    LAUNCH_P95_MS,
    env_report,
    make_req,
    measure_accepted,
    measure_concurrent_same_stone,
    phase_summary,
    sample_counts,
    summary,
)

pytestmark = [pytest.mark.launch_slo]


def test_launch_slo_all_permitted_tools_p95(clean_db, asset, principal, tmp_path):
    """Hard gate: chisel, hammer, and drill each committed-strike p95 < 15 ms (concurrent documented only; Wave 8 residual OPEN)."""
    counts = sample_counts()
    close_all_pools()
    # One connection per in-flight strike. A smaller cold pool queues checkouts
    # (psycopg grows one connection at a time) and inflates same-stone p95.
    pool_size = max(8, counts["concurrent_workers"])
    pool = get_pool(clean_db, min_size=pool_size, max_size=pool_size)
    svc = StrikeService(
        clean_db, asset, ASSET_PATH, cache=StoneCache(), pool=pool, use_pool=True
    )
    prime_id = uuid.uuid4()
    svc.bootstrap_stone(prime_id)
    for _ in range(3 * pool_size):
        primed = svc.process_strike(principal, make_req(prime_id))
        assert primed.outcome_kind == "accepted", primed

    results: dict[str, dict] = {}
    failures: list[str] = []

    for tool, key, n, warmup_n in (
        ("chisel", "chisel_k1", counts["n_chisel"], counts["warmup"]),
        ("hammer", "hammer_k100", counts["n_hammer"], min(20, counts["warmup"])),
        ("drill", "drill_k1000", counts["n_drill"], min(10, counts["warmup"])),
    ):
        stone_id = uuid.uuid4()
        svc.bootstrap_stone(stone_id)
        for _ in range(warmup_n):
            r = svc.process_strike(principal, make_req(stone_id, tool=tool))
            assert r.outcome_kind == "accepted", (tool, r)

        e2e, probes = measure_accepted(svc, principal, stone_id, n=n, tool=tool)
        min_ok = int(0.95 * n)
        assert len(e2e) >= min_ok, (
            f"{tool}: too many non-accepted/errors: got {len(e2e)} / {n} "
            f"(need ≥ {min_ok})"
        )
        stats = summary(e2e)
        met = stats["p95_ms"] < LAUNCH_P95_MS
        results[key] = {
            "tool": tool,
            "e2e": stats,
            "target_ms": LAUNCH_P95_MS,
            "met": met,
            "sample_n_requested": n,
            "phases_ms": {k: phase_summary(probes, k) for k in CHISEL_PHASES},
        }
        if not met:
            failures.append(
                f"{tool}: p95={stats['p95_ms']:.3f}ms ≥ {LAUNCH_P95_MS}ms "
                f"(n={stats['n']})"
            )

    # Concurrent: measure + document only (not part of hard assert).
    # Claim labels always SLO NOT MET / residual OPEN on this one-shot path.
    # Concurrent campaign PARKED; residual OPEN / SLO NOT MET; do not hard-assert concurrent p95.
    concurrent = measure_concurrent_same_stone(
        svc,
        principal,
        n=counts["concurrent_n"],
        workers=counts["concurrent_workers"],
        warmup=min(20, counts["warmup"]),
        pool_size=pool_size,
        phase_keys=CHISEL_PHASES,
    )

    overall_met = not failures
    report = {
        "environment": env_report(clean_db),
        "launch_p95_target_ms": LAUNCH_P95_MS,
        "sample_counts": counts,
        "sample_count_note": (
            "Reduced DENT_LAUNCH_SLO_N_* increases variance; threshold stays "
            f"{LAUNCH_P95_MS} ms. Do not loosen the gate."
        ),
        "tools": results,
        "concurrent_strikes_documented_only": concurrent,
        "overall_supported_tools_launch_slo": {
            "met": overall_met,
            "waiver": "none — no chisel-only waiver",
            "failures": failures,
        },
    }

    out = Path(tmp_path) / "launch_slo_qualification_report.json"
    out.write_text(json.dumps(report, indent=2), encoding="utf-8")
    cite = (
        Path(__file__).resolve().parents[3]
        / "research"
        / "launch_slo_qualification_report.json"
    )
    try:
        cite.parent.mkdir(parents=True, exist_ok=True)
        cite.write_text(json.dumps(report, indent=2), encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass

    print("\n=== Launch SLO qualification (hard assert) ===")
    print(json.dumps(report["overall_supported_tools_launch_slo"], indent=2))
    for key, block in results.items():
        print(f"{key}:", json.dumps(block["e2e"], indent=2))
    print("concurrent (documented only; Wave 8 residual OPEN):", json.dumps(concurrent, indent=2))
    print(
        "concurrent_claim:",
        concurrent.get("concurrent_15ms_status"),
        "/",
        "residual",
        concurrent.get("residual"),
    )
    print("report_path:", out)

    assert overall_met, (
        "Launch SLO unmet — e2e committed-strike p95 must be < "
        f"{LAUNCH_P95_MS} ms for chisel k=1, hammer k=100, and drill k=1000. "
        f"Failures: {'; '.join(failures)}. "
        "No chisel-only waiver. Do not weaken TX/idempotency to chase latency. "
        f"Report: {out}"
    )
