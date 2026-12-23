"""Shared helpers for committed-strike launch SLO measurement and qualification.

Launch requirement (unchanged): end-to-end committed-strike p95 < 15 ms for every
currently supported tool (chisel k=1, hammer k=100, drill k=1000). There is no
chisel-only waiver.

Sample counts are env-tunable for CI time. Reduced N still asserts the same
threshold; smaller samples increase variance and can make a true pass look like a
fail more often — they must not be used to loosen the 15 ms gate.

Concurrent same-stone load (N=200, 8 workers, warm pool) is measured for visibility
and before/after comparison. A quiet one-shot p95 < 15 ms is never enough to claim
MET — use the 12-run reliability window (min / median / p95 of run p95s, fraction
below 15 ms). Until that window proves every run < 15 ms, status is
``SLO NOT MET`` and residual ``OPEN``.
"""
from __future__ import annotations

import os
import platform
import statistics
import sys
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

import psycopg

from persistence.contracts import StrikeRequest
from persistence.tests import launch_slo_trace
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
DEFAULT_RELIABILITY_RUNS = 12

CONCURRENT_SLO_STATUS_MET = "MET"
CONCURRENT_SLO_STATUS_NOT_MET = "SLO NOT MET"
CONCURRENT_RESIDUAL_CLOSED = "CLOSED"
CONCURRENT_RESIDUAL_OPEN = "OPEN"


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
        "reliability_runs": env_int(
            "DENT_LAUNCH_SLO_RELIABILITY_RUNS", DEFAULT_RELIABILITY_RUNS
        ),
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

    trace = launch_slo_trace.active()
    for i in range(n):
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
        if trace is not None:
            trace.strike(tool, i, t0, e2e[-1], probes[-1])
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


def concurrent_claim_fields(*, reliably_met: bool) -> dict:
    """Standard concurrent contention claim labels.

    Quiet one-shot samples must never flip these to MET/CLOSED. Only a full
    reliability window where every run's e2e p95 is < LAUNCH_P95_MS may claim MET.
    """
    if reliably_met:
        return {
            "concurrent_15ms_status": CONCURRENT_SLO_STATUS_MET,
            "residual": CONCURRENT_RESIDUAL_CLOSED,
            "reliably_met": True,
            "claim_note": (
                f"Reliability window: every run e2e p95 < {LAUNCH_P95_MS} ms. "
                "Still not a CI hard assert; production cutover not authorised."
            ),
        }
    return {
        "concurrent_15ms_status": CONCURRENT_SLO_STATUS_NOT_MET,
        "residual": CONCURRENT_RESIDUAL_OPEN,
        "reliably_met": False,
        "claim_note": (
            "Concurrent same-stone p95 < 15 ms is SLO NOT MET / residual OPEN "
            "unless a 12-run reliability window proves every run < 15 ms. "
            "A quiet one-shot below 15 ms does not count as MET."
        ),
    }


def coalesce_stats(phase_rows, *, batches, multi_batches, max_batch_seen) -> dict:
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


def measure_concurrent_same_stone(
    svc,
    principal,
    *,
    n: int = DEFAULT_CONCURRENT_N,
    workers: int = DEFAULT_CONCURRENT_WORKERS,
    warmup: int = 20,
    tool: str = "chisel",
    pool_size: int | None = None,
    phase_keys: tuple[str, ...] = (),
) -> dict:
    """Primary concurrent harness: same stone, N strikes, W workers, warm pool.

    Returns e2e summary plus claim fields. Single-shot results always carry
    ``SLO NOT MET`` / residual ``OPEN`` — use :func:`reliability_window_summary`
    for before/after reliability evidence.
    """
    from persistence.stone_service import LatencyProbe

    if not phase_keys:
        phase_keys = CHISEL_PHASES
    pool_min = pool_size if pool_size is not None else max(workers, DEFAULT_CONCURRENT_WORKERS)

    stone_id = uuid.uuid4()
    svc.bootstrap_stone(stone_id)
    for _ in range(max(1, warmup)):
        r = svc.process_strike(principal, make_req(stone_id, tool=tool))
        if r.outcome_kind != "accepted":
            raise AssertionError(f"concurrent warmup not accepted: {r}")

    conc_ms: list[float] = []
    phase_rows: list[dict] = []
    batches_before = svc._coalesce_batches
    multi_before = svc._coalesce_multi_batches
    lock = __import__("threading").Lock()
    trace = launch_slo_trace.active()

    def worker():
        probe = LatencyProbe()
        svc.bind_thread_probe(probe)
        t0 = time.perf_counter()
        try:
            r = svc.process_strike(principal, make_req(stone_id, tool=tool))
            if r.outcome_kind != "accepted":
                raise AssertionError(f"concurrent strike not accepted: {r}")
            elapsed = (time.perf_counter() - t0) * 1000.0
            with lock:
                conc_ms.append(elapsed)
                phase_rows.append(dict(probe.phases))
                if trace is not None:
                    trace.strike("concurrent", len(conc_ms) - 1, t0, elapsed, phase_rows[-1])
        finally:
            svc.bind_thread_probe(None)

    t_run = time.perf_counter()
    with ThreadPoolExecutor(max_workers=workers) as pool_ex:
        futs = [pool_ex.submit(worker) for _ in range(n)]
        for f in futs:
            f.result(timeout=120)
    wall_ms = (time.perf_counter() - t_run) * 1000.0

    e2e = summary(conc_ms)
    claim = concurrent_claim_fields(reliably_met=False)
    return {
        **e2e,
        "workers": workers,
        "sample_n_requested": n,
        "pool_min_size": pool_min,
        "wall_ms": wall_ms,
        "hard_assert": False,
        "phases_ms": {k: phase_summary(phase_rows, k) for k in phase_keys},
        "reconstructions": sum(1 for row in phase_rows if "reconstruction" in row),
        "coalesce": coalesce_stats(
            phase_rows,
            batches=svc._coalesce_batches - batches_before,
            multi_batches=svc._coalesce_multi_batches - multi_before,
            max_batch_seen=svc._coalesce_max_batch,
        ),
        "one_shot_below_15ms": bool(e2e["n"]) and e2e["p95_ms"] < LAUNCH_P95_MS,
        **claim,
        "note": (
            "Documented separately; not a hard CI assert. "
            "Does not waive chisel/hammer/drill p95 < 15 ms. "
            "Same-stone strikes already waiting in-process share one "
            "synchronous commit. synchronous_commit stays on. "
            "Pooled connections are opened before the sample "
            f"(min_size=max_size={pool_min}). "
            f"{claim['claim_note']}"
        ),
    }


def reliability_window_summary(
    run_p95_ms: list[float],
    *,
    target_ms: float = LAUNCH_P95_MS,
    required_runs: int = DEFAULT_RELIABILITY_RUNS,
) -> dict:
    """Aggregate consecutive concurrent harness runs for load-reliability evidence.

    Reports min / median / p95 (and max) of per-run e2e p95 values, plus the
    fraction of runs with p95 < target. ``reliably_met`` is true only when at
    least ``required_runs`` samples exist and every run is below target.
    """
    if not run_p95_ms:
        claim = concurrent_claim_fields(reliably_met=False)
        return {
            "runs": 0,
            "required_runs": required_runs,
            "target_ms": target_ms,
            "p95_ms_per_run": [],
            "min_p95_ms": float("nan"),
            "median_p95_ms": float("nan"),
            "p95_of_p95_ms": float("nan"),
            "max_p95_ms": float("nan"),
            "fraction_below_target": 0.0,
            "met_count": 0,
            **claim,
        }

    met_flags = [p < target_ms for p in run_p95_ms]
    met_count = sum(1 for ok in met_flags if ok)
    reliably_met = len(run_p95_ms) >= required_runs and all(met_flags)
    claim = concurrent_claim_fields(reliably_met=reliably_met)
    return {
        "runs": len(run_p95_ms),
        "required_runs": required_runs,
        "target_ms": target_ms,
        "p95_ms_per_run": list(run_p95_ms),
        "min_p95_ms": min(run_p95_ms),
        "median_p95_ms": pct(run_p95_ms, 50),
        "p95_of_p95_ms": pct(run_p95_ms, 95),
        "max_p95_ms": max(run_p95_ms),
        "fraction_below_target": met_count / len(run_p95_ms),
        "met_count": met_count,
        **claim,
    }
