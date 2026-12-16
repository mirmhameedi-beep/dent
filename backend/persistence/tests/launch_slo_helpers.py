"""Shared helpers for committed-strike launch SLO measurement and qualification.

Launch requirement (unchanged): end-to-end committed-strike p95 < 15 ms for every
currently supported tool (chisel k=1, hammer k=100, drill k=1000). There is no
chisel-only waiver.

Sample counts are env-tunable for CI time. Reduced N still asserts the same
threshold; smaller samples increase variance and can make a true pass look like a
fail more often — they must not be used to loosen the 15 ms gate.
"""
from __future__ import annotations

import os
import platform
import statistics
import sys
import time
import uuid

import psycopg

from persistence.contracts import StrikeRequest
from persistence.tests.conftest import face_ray, miss_ray

LAUNCH_P95_MS = 15.0

# Full qualification defaults (Gate 2.2.8 methodology). Override via env for CI.
DEFAULT_WARMUP = 50
DEFAULT_N_CHISEL = 1000
DEFAULT_N_HAMMER = 500
DEFAULT_N_DRILL = 300

# Concurrent load is measured for visibility but is too noisy for a hard assert
# in the launch qualification job (documented separately; not a waiver of tool SLO).
DEFAULT_CONCURRENT_WORKERS = 8
DEFAULT_CONCURRENT_N = 200


def env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    return max(1, int(raw))


def sample_counts() -> dict[str, int]:
    return {
        "warmup": env_int("DENT_LAUNCH_SLO_WARMUP", DEFAULT_WARMUP),
        "n_chisel": env_int("DENT_LAUNCH_SLO_N_CHISEL", DEFAULT_N_CHISEL),
        "n_hammer": env_int("DENT_LAUNCH_SLO_N_HAMMER", DEFAULT_N_HAMMER),
        "n_drill": env_int("DENT_LAUNCH_SLO_N_DRILL", DEFAULT_N_DRILL),
        "concurrent_workers": env_int(
            "DENT_LAUNCH_SLO_CONCURRENT_WORKERS", DEFAULT_CONCURRENT_WORKERS
        ),
        "concurrent_n": env_int("DENT_LAUNCH_SLO_CONCURRENT_N", DEFAULT_CONCURRENT_N),
    }


def pct(xs: list[float], p: float) -> float:
    xs = sorted(xs)
    if not xs:
        return float("nan")
    i = min(len(xs) - 1, int(round((p / 100.0) * (len(xs) - 1))))
    return xs[i]


def summary(xs: list[float]) -> dict:
    return {
        "n": len(xs),
        "p50_ms": pct(xs, 50),
        "p95_ms": pct(xs, 95),
        "p99_ms": pct(xs, 99),
        "mean_ms": statistics.fmean(xs) if xs else float("nan"),
        "max_ms": max(xs) if xs else float("nan"),
        "min_ms": min(xs) if xs else float("nan"),
    }


def make_req(stone_id, *, tool: str = "chisel", miss: bool = False, cuid=None) -> StrikeRequest:
    o, d = miss_ray() if miss else face_ray()
    return StrikeRequest(
        stone_id=stone_id,
        client_strike_uuid=cuid or uuid.uuid4(),
        origin_fix=o,
        dir_fix=d,
        tool_class=tool,
    )


def env_report(dsn: str) -> dict:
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


def measure_accepted(svc, principal, stone_id, *, n: int, tool: str) -> tuple[list[float], list[dict]]:
    e2e: list[float] = []
    probes: list[dict] = []
    errors = 0
    from persistence.stone_service import LatencyProbe

    for _ in range(n):
        probe = LatencyProbe()
        svc.latency_probe = probe
        t0 = time.perf_counter()
        try:
            r = svc.process_strike(principal, make_req(stone_id, tool=tool))
            if r.outcome_kind != "accepted":
                errors += 1
                continue
        except Exception:  # noqa: BLE001
            errors += 1
            continue
        e2e.append((time.perf_counter() - t0) * 1000.0)
        probes.append(dict(probe.phases))
    if errors:
        probes.append({"_errors": errors})
    return e2e, probes


def phase_summary(probes: list[dict], key: str) -> dict | None:
    vals = [p[key] for p in probes if key in p]
    if not vals:
        return None
    return summary(vals)


def tool_block(e2e: list[float], probes: list[dict], *, target_n: int, phase_keys: tuple[str, ...]) -> dict:
    return {
        "e2e": summary(e2e),
        "phases_ms": {k: phase_summary(probes, k) for k in phase_keys},
        "note": f"sample_n={len(e2e)} (target {target_n})",
        "p95_met": bool(e2e) and summary(e2e)["p95_ms"] < LAUNCH_P95_MS,
    }


CHISEL_PHASES = (
    "pool_acquire",
    "row_lock",
    "idempotency_lookup",
    "physics_evaluate",
    "pre_write_cpu",
    "sql_writes",
    "commit",
    "critical_section",
    "memory_apply",
    "reconstruction",
    "coalesce_wait",
)

HEAVY_PHASES = ("physics_evaluate", "sql_writes", "commit", "pool_acquire")
