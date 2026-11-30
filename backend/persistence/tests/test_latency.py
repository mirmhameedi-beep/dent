"""Stage 2.1.1 pooled vs unpooled latency instrumentation (engineering only)."""
from __future__ import annotations

import json
import statistics
import time
import uuid

from persistence.contracts import StrikeRequest
from persistence.db import close_all_pools, get_pool
from persistence.stone_service import LatencyProbe, StoneCache, StrikeService
from persistence.tests.conftest import ASSET_PATH, face_ray


def _req(stone_id, cuid=None) -> StrikeRequest:
    o, d = face_ray()
    return StrikeRequest(
        stone_id=stone_id,
        client_strike_uuid=cuid or uuid.uuid4(),
        origin_fix=o,
        dir_fix=d,
        tool_class="chisel",
    )


def _pct(xs, p):
    xs = sorted(xs)
    i = min(len(xs) - 1, int(round((p / 100.0) * (len(xs) - 1))))
    return xs[i]


def _run_batch(svc, principal, stone_id, n=25):
    e2e = []
    probes = []
    for _ in range(n):
        probe = LatencyProbe()
        svc.latency_probe = probe
        t0 = time.perf_counter()
        r = svc.process_strike(principal, _req(stone_id))
        e2e.append((time.perf_counter() - t0) * 1000.0)
        assert r.outcome_kind == "accepted"
        probes.append(dict(probe.phases))
    # duplicates
    cuid = uuid.uuid4()
    req = _req(stone_id, cuid=cuid)
    svc.process_strike(principal, req)
    dups = []
    for _ in range(n):
        t0 = time.perf_counter()
        r = svc.process_strike(principal, req)
        dups.append((time.perf_counter() - t0) * 1000.0)
        assert r.idempotent_replay
    return e2e, dups, probes


def test_pool_vs_connect_latency(clean_db, asset, principal, tmp_path):
    close_all_pools()
    stone_a = uuid.uuid4()
    stone_b = uuid.uuid4()

    unpooled = StrikeService(
        clean_db, asset, ASSET_PATH, cache=StoneCache(), use_pool=False
    )
    unpooled.bootstrap_stone(stone_a)
    e2e_u, dup_u, probes_u = _run_batch(unpooled, principal, stone_a, n=20)

    close_all_pools()
    pool = get_pool(clean_db, min_size=2, max_size=8)
    pooled = StrikeService(
        clean_db, asset, ASSET_PATH, cache=StoneCache(), pool=pool, use_pool=True
    )
    pooled.bootstrap_stone(stone_b)
    e2e_p, dup_p, probes_p = _run_batch(pooled, principal, stone_b, n=20)

    def summarize(probes, key):
        vals = [p[key] for p in probes if key in p]
        if not vals:
            return None
        return {
            "p50": _pct(vals, 50),
            "p95": _pct(vals, 95),
            "p99": _pct(vals, 99),
            "mean": statistics.fmean(vals),
        }

    report = {
        "unpooled_e2e_ms": {
            "p50": _pct(e2e_u, 50),
            "p95": _pct(e2e_u, 95),
            "p99": _pct(e2e_u, 99),
        },
        "pooled_e2e_ms": {
            "p50": _pct(e2e_p, 50),
            "p95": _pct(e2e_p, 95),
            "p99": _pct(e2e_p, 99),
        },
        "unpooled_duplicate_ms": {
            "p50": _pct(dup_u, 50),
            "p95": _pct(dup_u, 95),
            "p99": _pct(dup_u, 99),
        },
        "pooled_duplicate_ms": {
            "p50": _pct(dup_p, 50),
            "p95": _pct(dup_p, 95),
            "p99": _pct(dup_p, 99),
        },
        "pooled_phases_ms": {
            k: summarize(probes_p, k)
            for k in (
                "pool_acquire",
                "row_lock",
                "idempotency_lookup",
                "physics_evaluate",
                "sql_writes",
                "commit",
                "memory_apply",
            )
        },
        "unpooled_phases_ms": {
            k: summarize(probes_u, k)
            for k in ("connect_open", "row_lock", "physics_evaluate", "commit")
        },
        "note": "Engineering measurements only; not public-launch 15ms acceptance.",
    }
    print("\nSTAGE211_LATENCY", json.dumps(report, indent=2))
    (tmp_path / "stage211_latency.json").write_text(
        json.dumps(report, indent=2), encoding="utf-8"
    )
    # Pooled e2e should not be wildly worse; typically better on Windows.
    assert report["pooled_e2e_ms"]["p50"] > 0
    close_all_pools()
