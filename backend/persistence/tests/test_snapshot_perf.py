"""Gate 2.2.8 — committed-strike performance qualification (honest &lt;15 ms reporting)."""
from __future__ import annotations

import json
import os
import platform
import statistics
import sys
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import psycopg

from persistence.contracts import StrikeRequest
from persistence.db import close_all_pools, get_pool
from persistence.object_storage_memory import InMemoryObjectStorage
from persistence.snapshot_recovery import recover_stone_state
from persistence.stone_service import LatencyProbe, StoneCache, StrikeService
from persistence.tests.conftest import ASSET_PATH, face_ray, miss_ray
from persistence.tests.test_snapshot_recovery import _accept_n, _clear_cache, _publish_at

LAUNCH_P95_MS = 15.0
WARMUP = 50
# Target ≥1000 measured accepted ops for chisel; document actual n for heavier tools.
N_CHISEL = 1000
N_HAMMER = 500
N_DRILL = 300


def _pct(xs: list[float], p: float) -> float:
    xs = sorted(xs)
    if not xs:
        return float("nan")
    i = min(len(xs) - 1, int(round((p / 100.0) * (len(xs) - 1))))
    return xs[i]


def _summary(xs: list[float]) -> dict:
    return {
        "n": len(xs),
        "p50_ms": _pct(xs, 50),
        "p95_ms": _pct(xs, 95),
        "p99_ms": _pct(xs, 99),
        "mean_ms": statistics.fmean(xs) if xs else float("nan"),
        "max_ms": max(xs) if xs else float("nan"),
        "min_ms": min(xs) if xs else float("nan"),
    }


def _req(stone_id, *, tool: str = "chisel", miss: bool = False, cuid=None) -> StrikeRequest:
    o, d = miss_ray() if miss else face_ray()
    return StrikeRequest(
        stone_id=stone_id,
        client_strike_uuid=cuid or uuid.uuid4(),
        origin_fix=o,
        dir_fix=d,
        tool_class=tool,
    )


def _env_report(dsn: str) -> dict:
    with psycopg.connect(dsn) as conn:
        pg = conn.execute("SHOW server_version").fetchone()[0]
    cython = False
    try:
        import physics._fast_core  # type: ignore  # noqa: F401

        cython = True
    except Exception:  # noqa: BLE001
        cython = False
    return {
        "os": platform.platform(),
        "python": sys.version.split()[0],
        "cpu_count": os.cpu_count(),
        "postgresql": pg,
        "cython_available": cython,
        "dsn_host": "127.0.0.1 (local disposable)",
        "network_contribution": "none (local loopback)",
    }


def _measure_accepted(svc, principal, stone_id, *, n: int, tool: str) -> tuple[list[float], list[dict]]:
    e2e: list[float] = []
    probes: list[dict] = []
    errors = 0
    for _ in range(n):
        probe = LatencyProbe()
        svc.latency_probe = probe
        t0 = time.perf_counter()
        try:
            r = svc.process_strike(principal, _req(stone_id, tool=tool))
            if r.outcome_kind != "accepted":
                errors += 1
                continue
        except Exception:  # noqa: BLE001
            errors += 1
            continue
        e2e.append((time.perf_counter() - t0) * 1000.0)
        probes.append(dict(probe.phases))
    if errors:
        # Do not silently drop — report via assertion message context.
        probes.append({"_errors": errors})
    return e2e, probes


def _phase_summary(probes: list[dict], key: str) -> dict | None:
    vals = [p[key] for p in probes if key in p]
    if not vals:
        return None
    return _summary(vals)


def test_committed_strike_performance_qualification(
    clean_db, asset, principal, tmp_path
):
    """Honest launch-path measurement. Does not waive the &lt;15 ms p95 target."""
    close_all_pools()
    pool = get_pool(clean_db, min_size=2, max_size=16)
    stone_id = uuid.uuid4()
    svc = StrikeService(
        clean_db, asset, ASSET_PATH, cache=StoneCache(), pool=pool, use_pool=True
    )
    svc.bootstrap_stone(stone_id)

    # Warmup (discarded).
    for _ in range(WARMUP):
        r = svc.process_strike(principal, _req(stone_id))
        assert r.outcome_kind == "accepted"

    env = _env_report(clean_db)
    report: dict = {"environment": env, "launch_p95_target_ms": LAUNCH_P95_MS}

    # --- k=1 chisel ---
    e2e_c, probes_c = _measure_accepted(
        svc, principal, stone_id, n=N_CHISEL, tool="chisel"
    )
    assert len(e2e_c) >= int(0.98 * N_CHISEL), (
        f"too many non-accepted/errors: got {len(e2e_c)} / {N_CHISEL}"
    )
    report["chisel_k1"] = {
        "e2e": _summary(e2e_c),
        "phases_ms": {
            k: _phase_summary(probes_c, k)
            for k in (
                "pool_acquire",
                "row_lock",
                "idempotency_lookup",
                "physics_evaluate",
                "sql_writes",
                "commit",
                "memory_apply",
                "reconstruction",
            )
        },
    }

    # --- idempotent retry ---
    cuid = uuid.uuid4()
    req = _req(stone_id, cuid=cuid)
    assert svc.process_strike(principal, req).outcome_kind == "accepted"
    dup_ms = []
    for _ in range(200):
        t0 = time.perf_counter()
        r = svc.process_strike(principal, req)
        dup_ms.append((time.perf_counter() - t0) * 1000.0)
        assert r.idempotent_replay
    report["idempotent_retry"] = _summary(dup_ms)

    # --- rejected / miss ---
    miss_ms = []
    for _ in range(200):
        t0 = time.perf_counter()
        r = svc.process_strike(principal, _req(stone_id, miss=True))
        miss_ms.append((time.perf_counter() - t0) * 1000.0)
        assert r.outcome_kind in {
            "miss",
            "topology_reject",
            "insufficient_local_capacity",
        }
    report["rejected_or_miss"] = _summary(miss_ms)

    # --- k=100 hammer ---
    stone_h = uuid.uuid4()
    svc.bootstrap_stone(stone_h)
    for _ in range(20):
        svc.process_strike(principal, _req(stone_h, tool="hammer"))
    e2e_h, probes_h = _measure_accepted(
        svc, principal, stone_h, n=N_HAMMER, tool="hammer"
    )
    report["hammer_k100"] = {
        "e2e": _summary(e2e_h),
        "phases_ms": {
            k: _phase_summary(probes_h, k)
            for k in ("physics_evaluate", "sql_writes", "commit", "pool_acquire")
        },
        "note": f"sample_n={len(e2e_h)} (target {N_HAMMER})",
    }

    # --- k=1000 drill ---
    stone_d = uuid.uuid4()
    svc.bootstrap_stone(stone_d)
    for _ in range(10):
        svc.process_strike(principal, _req(stone_d, tool="drill"))
    e2e_d, probes_d = _measure_accepted(
        svc, principal, stone_d, n=N_DRILL, tool="drill"
    )
    report["drill_k1000"] = {
        "e2e": _summary(e2e_d),
        "phases_ms": {
            k: _phase_summary(probes_d, k)
            for k in ("physics_evaluate", "sql_writes", "commit", "pool_acquire")
        },
        "note": f"sample_n={len(e2e_d)} (target {N_DRILL})",
    }

    # --- concurrent strikes ---
    stone_c = uuid.uuid4()
    svc.bootstrap_stone(stone_c)
    conc_ms: list[float] = []

    def worker():
        t0 = time.perf_counter()
        r = svc.process_strike(principal, _req(stone_c))
        assert r.outcome_kind == "accepted"
        conc_ms.append((time.perf_counter() - t0) * 1000.0)

    with ThreadPoolExecutor(max_workers=8) as pool_ex:
        futs = [pool_ex.submit(worker) for _ in range(200)]
        for f in futs:
            f.result(timeout=120)
    report["concurrent_strikes_8workers"] = _summary(conc_ms)

    # --- interleaved snapshot activity impact ---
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
        r = svc.process_strike(principal, _req(stone_s))
        under_load.append((time.perf_counter() - t0) * 1000.0)
        assert r.outcome_kind == "accepted"
    report["strikes_under_snapshot_activity"] = _summary(under_load)

    chisel_p95 = report["chisel_k1"]["e2e"]["p95_ms"]
    phases = report["chisel_k1"]["phases_ms"]
    # Identify bottleneck from largest p95 phase.
    phase_p95 = {
        k: v["p95_ms"]
        for k, v in phases.items()
        if v is not None
    }
    bottleneck = max(phase_p95, key=phase_p95.get) if phase_p95 else "unknown"
    met = chisel_p95 < LAUNCH_P95_MS
    report["launch_qualification"] = {
        "committed_strike_p95_ms": chisel_p95,
        "target_ms": LAUNCH_P95_MS,
        "met": met,
        "primary_bottleneck_phase": bottleneck,
        "bottleneck_p95_ms": phase_p95.get(bottleneck),
        "smallest_follow_up_proposal": (
            "No change required."
            if met
            else (
                "Keep durability invariants; next candidates are (1) reduce "
                f"per-strike cost dominated by '{bottleneck}', (2) ensure "
                "pooled connections stay warm, (3) avoid reconstruction on the "
                "hot path. Do not weaken accounting/idempotency/locks."
            )
        ),
    }

    out = Path(tmp_path) / "gate_228_perf_report.json"
    out.write_text(json.dumps(report, indent=2), encoding="utf-8")
    # Also write under repo research path for docs citation if disposable.
    cite = Path(__file__).resolve().parents[3] / "research" / "gate_228_perf_report.json"
    try:
        cite.parent.mkdir(parents=True, exist_ok=True)
        cite.write_text(json.dumps(report, indent=2), encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass

    # Persist summary for human/docs via pytest stdout.
    print("\n=== Gate 2.2.8 performance report ===")
    print(json.dumps(report["launch_qualification"], indent=2))
    print("chisel e2e:", json.dumps(report["chisel_k1"]["e2e"], indent=2))
    print("report_path:", out)

    # Measurement harness validity only — do NOT assert p95 < 15 ms.
    assert report["chisel_k1"]["e2e"]["n"] >= int(0.98 * N_CHISEL)
    assert "met" in report["launch_qualification"]
    # Record unmet status without failing correctness of the measurement test.
    if not met:
        print(
            f"LAUNCH_P95_UNMET p95={chisel_p95:.3f}ms target={LAUNCH_P95_MS}ms "
            f"bottleneck={bottleneck}"
        )
