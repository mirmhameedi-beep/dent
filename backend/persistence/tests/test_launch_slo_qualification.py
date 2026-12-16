"""Launch SLO hard gate — all permitted tools must meet e2e committed-strike p95 < 15 ms.

CI job: `launch-slo` (required hard gate for chisel k=1, hammer k=100, drill k=1000).
No continue-on-error. No chisel-only waiver. Do not weaken
TX durability, idempotency, or accounting to chase latency.

Sample counts may be reduced via DENT_LAUNCH_SLO_N_* for PR CI time; the threshold
stays 15 ms. Reduced N increases variance — document only, never loosen the gate.

Concurrent multi-worker load is reported for visibility but is not hard-asserted
here (too flaky under shared CI runners). Concurrent concern is separate from the
per-tool launch SLO and does not authorize claiming overall SLO met.
"""
from __future__ import annotations

import json
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from persistence.db import close_all_pools, get_pool
from persistence.stone_service import LatencyProbe, StoneCache, StrikeService
from persistence.tests.conftest import ASSET_PATH
from persistence.tests.launch_slo_helpers import (
    CHISEL_PHASES,
    LAUNCH_P95_MS,
    env_report,
    make_req,
    measure_accepted,
    phase_summary,
    sample_counts,
    summary,
)

pytestmark = [pytest.mark.launch_slo]


def _coalesce_stats(phase_rows, *, batches, multi_batches, max_batch_seen):
    sizes = [row["__batch_size"] for row in phase_rows if "__batch_size" in row]
    stats = summary(sizes) if sizes else {}
    return {
        "batches_during_sample": batches,
        "multi_batches_during_sample": multi_batches,
        "max_batch_seen": max_batch_seen,
        "sample_batch_size": {
            "n": stats.get("n", 0),
            "p50": stats.get("p50_ms"),
            "p95": stats.get("p95_ms"),
            "max": stats.get("max_ms"),
        },
    }


def test_launch_slo_all_permitted_tools_p95(clean_db, asset, principal, tmp_path):
    """Hard gate: chisel, hammer, and drill each committed-strike p95 < 15 ms (concurrent documented only)."""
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
    stone_c = uuid.uuid4()
    svc.bootstrap_stone(stone_c)
    for _ in range(min(20, counts["warmup"])):
        svc.process_strike(principal, make_req(stone_c))
    conc_ms: list[float] = []
    phase_rows: list[dict] = []
    workers = counts["concurrent_workers"]
    conc_n = counts["concurrent_n"]
    batches_before = svc._coalesce_batches
    multi_before = svc._coalesce_multi_batches

    def worker():
        probe = LatencyProbe()
        svc.bind_thread_probe(probe)
        t0 = time.perf_counter()
        try:
            r = svc.process_strike(principal, make_req(stone_c))
            assert r.outcome_kind == "accepted"
            conc_ms.append((time.perf_counter() - t0) * 1000.0)
            phase_rows.append(dict(probe.phases))
        finally:
            svc.bind_thread_probe(None)

    with ThreadPoolExecutor(max_workers=workers) as pool_ex:
        futs = [pool_ex.submit(worker) for _ in range(conc_n)]
        for f in futs:
            f.result(timeout=120)

    concurrent = {
        **summary(conc_ms),
        "workers": workers,
        "pool_min_size": pool_size,
        "hard_assert": False,
        "phases_ms": {k: phase_summary(phase_rows, k) for k in CHISEL_PHASES},
        "note": (
            "Documented separately; not a hard CI assert. "
            "Does not waive chisel/hammer/drill p95 < 15 ms. "
            "Same-stone strikes already waiting in-process share one "
            "synchronous commit. synchronous_commit stays on. "
            "Pooled connections are opened before the sample "
            f"(min_size=max_size={pool_size})."
        ),
        "reconstructions": sum(1 for row in phase_rows if "reconstruction" in row),
        "coalesce": _coalesce_stats(
            phase_rows,
            batches=svc._coalesce_batches - batches_before,
            multi_batches=svc._coalesce_multi_batches - multi_before,
            max_batch_seen=svc._coalesce_max_batch,
        ),
    }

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
    print("concurrent (documented only):", json.dumps(concurrent, indent=2))
    print("report_path:", out)

    assert overall_met, (
        "Launch SLO unmet — e2e committed-strike p95 must be < "
        f"{LAUNCH_P95_MS} ms for chisel k=1, hammer k=100, and drill k=1000. "
        f"Failures: {'; '.join(failures)}. "
        "No chisel-only waiver. Do not weaken TX/idempotency to chase latency. "
        f"Report: {out}"
    )
