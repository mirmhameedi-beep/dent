"""Gate 2.2.8 — committed-strike performance *measurement* (honest reporting).

This module MEASURES e2e latency and writes a report. It does NOT assert the
launch SLO. A green result here only means the harness collected valid samples.

Overall launch qualification (all permitted tools p95 < 15 ms) lives in
`test_launch_slo_qualification.py` and the CI job `launch-slo`. Do not treat
`chisel_k1_local_p95_met` as overall SLO pass — hammer/drill remain in scope.
"""
from __future__ import annotations

import json
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from persistence.db import close_all_pools, get_pool
from persistence.object_storage_memory import InMemoryObjectStorage
from persistence.snapshot_recovery import recover_stone_state
from persistence.stone_service import StoneCache, StrikeService
from persistence.tests.conftest import ASSET_PATH
from persistence.tests.test_snapshot_recovery import (
    _accept_n,
    _clear_cache,
    _publish_at,
)
from persistence.tests.launch_slo_helpers import (
    CHISEL_PHASES,
    HEAVY_PHASES,
    LAUNCH_P95_MS,
    env_report,
    make_req,
    measure_accepted,
    sample_counts,
    summary,
    tool_block,
)

pytestmark = [pytest.mark.slow, pytest.mark.perf]


def test_committed_strike_performance_measurement(clean_db, asset, principal, tmp_path):
    """Honest launch-path measurement. Does not waive or assert p95 < 15 ms."""
    counts = sample_counts()
    close_all_pools()
    pool = get_pool(clean_db, min_size=2, max_size=16)
    stone_id = uuid.uuid4()
    svc = StrikeService(
        clean_db, asset, ASSET_PATH, cache=StoneCache(), pool=pool, use_pool=True
    )
    svc.bootstrap_stone(stone_id)

    for _ in range(counts["warmup"]):
        r = svc.process_strike(principal, make_req(stone_id))
        assert r.outcome_kind == "accepted"

    env = env_report(clean_db)
    report: dict = {
        "environment": env,
        "launch_p95_target_ms": LAUNCH_P95_MS,
        "sample_counts": counts,
        "harness": "measurement_only",
        "slo_assert_location": (
            "persistence/tests/test_launch_slo_qualification.py "
            "(CI job launch-slo); this test never asserts the SLO"
        ),
    }

    n_chisel = counts["n_chisel"]
    e2e_c, probes_c = measure_accepted(
        svc, principal, stone_id, n=n_chisel, tool="chisel"
    )
    assert len(e2e_c) >= int(0.98 * n_chisel), (
        f"too many non-accepted/errors: got {len(e2e_c)} / {n_chisel}"
    )
    report["chisel_k1"] = tool_block(
        e2e_c, probes_c, target_n=n_chisel, phase_keys=CHISEL_PHASES
    )

    cuid = uuid.uuid4()
    req = make_req(stone_id, cuid=cuid)
    assert svc.process_strike(principal, req).outcome_kind == "accepted"
    dup_ms = []
    for _ in range(200):
        t0 = time.perf_counter()
        r = svc.process_strike(principal, req)
        dup_ms.append((time.perf_counter() - t0) * 1000.0)
        assert r.idempotent_replay
    report["idempotent_retry"] = summary(dup_ms)

    miss_ms = []
    for _ in range(200):
        t0 = time.perf_counter()
        r = svc.process_strike(principal, make_req(stone_id, miss=True))
        miss_ms.append((time.perf_counter() - t0) * 1000.0)
        assert r.outcome_kind in {
            "miss",
            "topology_reject",
            "insufficient_local_capacity",
        }
    report["rejected_or_miss"] = summary(miss_ms)

    n_hammer = counts["n_hammer"]
    stone_h = uuid.uuid4()
    svc.bootstrap_stone(stone_h)
    for _ in range(min(20, counts["warmup"])):
        svc.process_strike(principal, make_req(stone_h, tool="hammer"))
    e2e_h, probes_h = measure_accepted(
        svc, principal, stone_h, n=n_hammer, tool="hammer"
    )
    report["hammer_k100"] = tool_block(
        e2e_h, probes_h, target_n=n_hammer, phase_keys=HEAVY_PHASES
    )

    n_drill = counts["n_drill"]
    stone_d = uuid.uuid4()
    svc.bootstrap_stone(stone_d)
    for _ in range(min(10, counts["warmup"])):
        svc.process_strike(principal, make_req(stone_d, tool="drill"))
    e2e_d, probes_d = measure_accepted(
        svc, principal, stone_d, n=n_drill, tool="drill"
    )
    report["drill_k1000"] = tool_block(
        e2e_d, probes_d, target_n=n_drill, phase_keys=HEAVY_PHASES
    )

    stone_c = uuid.uuid4()
    svc.bootstrap_stone(stone_c)
    conc_ms: list[float] = []
    workers = counts["concurrent_workers"]
    conc_n = counts["concurrent_n"]

    def worker():
        t0 = time.perf_counter()
        r = svc.process_strike(principal, make_req(stone_c))
        assert r.outcome_kind == "accepted"
        conc_ms.append((time.perf_counter() - t0) * 1000.0)

    with ThreadPoolExecutor(max_workers=workers) as pool_ex:
        futs = [pool_ex.submit(worker) for _ in range(conc_n)]
        for f in futs:
            f.result(timeout=120)
    report["concurrent_strikes"] = {
        **summary(conc_ms),
        "workers": workers,
        "note": (
            "Concurrent load is documented separately; not a hard launch assert "
            "(noisy under CI). Does not waive per-tool p95 < 15 ms."
        ),
    }

    # In-process recovery + capture interleave. Not Class C OS-kill recovery.
    stone_s = uuid.uuid4()
    svc.bootstrap_stone(stone_s)
    storage = InMemoryObjectStorage()
    _accept_n(svc, stone_s, principal, 5)
    _publish_at(svc, storage, asset, stone_s, 5)
    under_load = []
    for i in range(100):
        if i % 20 == 0:
            _clear_cache(svc)
            recover_stone_state(
                dsn=clean_db,
                storage=storage,
                asset=asset,
                stone_id=stone_s,
                cache=svc.cache,
                use_fast_core=False,
            )
        if i % 25 == 0:
            try:
                svc.capture_pinned_state(stone_s, use_fast_core=False)
            except Exception:  # noqa: BLE001
                pass
        t0 = time.perf_counter()
        r = svc.process_strike(principal, make_req(stone_s))
        under_load.append((time.perf_counter() - t0) * 1000.0)
        assert r.outcome_kind == "accepted"
    report["strikes_under_snapshot_activity"] = {
        **summary(under_load),
        "note": (
            "In-process recover_stone_state plus capture interleave on the "
            "in-memory adapter. Not Class C OS-kill recovery. Not a launch SLO claim."
        ),
    }

    chisel_p95 = report["chisel_k1"]["e2e"]["p95_ms"]
    hammer_p95 = report["hammer_k100"]["e2e"]["p95_ms"]
    drill_p95 = report["drill_k1000"]["e2e"]["p95_ms"]
    phases = report["chisel_k1"]["phases_ms"]
    phase_p95 = {k: v["p95_ms"] for k, v in phases.items() if v is not None}
    bottleneck = max(phase_p95, key=phase_p95.get) if phase_p95 else "unknown"

    chisel_local_met = chisel_p95 < LAUNCH_P95_MS
    hammer_met = hammer_p95 < LAUNCH_P95_MS
    drill_met = drill_p95 < LAUNCH_P95_MS
    overall_tools_met = chisel_local_met and hammer_met and drill_met

    # Explicit naming: chisel-only local met must NEVER be read as overall SLO.
    report["chisel_k1_local_p95"] = {
        "committed_strike_p95_ms": chisel_p95,
        "target_ms": LAUNCH_P95_MS,
        "chisel_k1_local_p95_met": chisel_local_met,
        "primary_bottleneck_phase": bottleneck,
        "bottleneck_p95_ms": phase_p95.get(bottleneck),
        "interpretation": (
            "Chisel-only local loopback result. NOT overall launch SLO. "
            "Overall requires hammer k=100 and drill k=1000 as well."
        ),
    }
    report["overall_supported_tools_launch_slo"] = {
        "target_ms": LAUNCH_P95_MS,
        "tools": {
            "chisel_k1": {"p95_ms": chisel_p95, "met": chisel_local_met},
            "hammer_k100": {"p95_ms": hammer_p95, "met": hammer_met},
            "drill_k1000": {"p95_ms": drill_p95, "met": drill_met},
        },
        "overall_met": overall_tools_met,
        "waiver": "none — no chisel-only waiver",
        "hard_assert": "test_launch_slo_qualification.py / CI job launch-slo",
        "smallest_follow_up_proposal": (
            "No change required."
            if overall_tools_met
            else (
                "Keep durability invariants; remediate hammer/drill (and any unmet "
                f"tool) without weakening TX / idempotency / locks. Dominant chisel "
                f"phase on this run: '{bottleneck}'."
            )
        ),
    }

    out = Path(tmp_path) / "gate_228_perf_report.json"
    out.write_text(json.dumps(report, indent=2), encoding="utf-8")
    cite = Path(__file__).resolve().parents[3] / "research" / "gate_228_perf_report.json"
    try:
        cite.parent.mkdir(parents=True, exist_ok=True)
        cite.write_text(json.dumps(report, indent=2), encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass

    print("\n=== Gate 2.2.8 performance measurement report ===")
    print(json.dumps(report["chisel_k1_local_p95"], indent=2))
    print(json.dumps(report["overall_supported_tools_launch_slo"], indent=2))
    print("chisel e2e:", json.dumps(report["chisel_k1"]["e2e"], indent=2))
    print("report_path:", out)

    # Measurement harness validity only — do NOT assert p95 < 15 ms.
    assert report["chisel_k1"]["e2e"]["n"] >= int(0.98 * n_chisel)
    assert "chisel_k1_local_p95_met" in report["chisel_k1_local_p95"]
    assert report["overall_supported_tools_launch_slo"]["waiver"] == (
        "none — no chisel-only waiver"
    )
    if not overall_tools_met:
        print(
            f"OVERALL_LAUNCH_SLO_UNMET chisel_p95={chisel_p95:.3f} "
            f"hammer_p95={hammer_p95:.3f} drill_p95={drill_p95:.3f} "
            f"target={LAUNCH_P95_MS}ms (measurement test still passes)"
        )
