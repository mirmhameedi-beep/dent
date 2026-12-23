"""Opt-in per-strike trace for launch-slo latency-tail diagnosis.

Off unless ``DENT_LAUNCH_SLO_TRACE`` names an output file. The ``launch-slo`` CI
job sets it. When it is unset the qualification run does no extra timing,
registers no GC callback and writes nothing. The trace never drops, trims or re-times a
sample: it only records what the harness already measured, plus Python GC pauses.

Times are ``time.perf_counter()`` seconds. On Linux that is CLOCK_MONOTONIC, so
another process on the same host can share the clock. ``clock`` holds paired
wall-clock readings for lining up PostgreSQL log lines.

A single strike writes its event, tip update and idempotency row in one
statement (``sql_writes``). ``copy`` and ``tip_update`` exist only for
multi-strike batches, where they are separate commands inside ``sql_writes``.
"""
from __future__ import annotations

import atexit
import gc
import json
import os
import sys
import time
from pathlib import Path

TRACE_ENV = "DENT_LAUNCH_SLO_TRACE"
SLOW_MS = 15.0

# Client phases that do not overlap for a solo strike. ``critical_section`` and
# ``coalesce_wait`` span several of these; ``copy``/``tip_update`` sit inside
# ``sql_writes``. None of those may be added again.
DISJOINT_PHASES = (
    "pool_acquire",
    "row_lock",
    "idempotency_lookup",
    "reconstruction",
    "physics_evaluate",
    "pre_write_cpu",
    "sql_writes",
    "commit",
    "memory_apply",
)


def unattributed_ms(e2e_ms: float, phases: dict[str, float]) -> float:
    return e2e_ms - sum(phases.get(k, 0.0) for k in DISJOINT_PHASES)


def _clock_pair() -> dict[str, float]:
    return {"perf_s": time.perf_counter(), "unix_s": time.time()}


class Trace:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.strikes: list[tuple] = []
        self.gc_events: list[tuple[int, float, float]] = []
        self._gc_started = 0.0
        self._clock_start = _clock_pair()
        gc.callbacks.append(self._on_gc)

    def _on_gc(self, phase: str, info: dict) -> None:
        now = time.perf_counter()
        if phase == "start":
            self._gc_started = now
        else:
            self.gc_events.append((info["generation"], self._gc_started, now))

    def strike(
        self, tool: str, index: int, t0: float, e2e_ms: float, phases: dict[str, float]
    ) -> None:
        """Record one accepted strike. Called after its timed window has closed."""
        self.strikes.append((tool, index, t0, e2e_ms, phases))

    def _gc_overlap_ms(self, start: float, end: float) -> float:
        return 1000.0 * sum(
            max(0.0, min(end, g1) - max(start, g0)) for _, g0, g1 in self.gc_events
        )

    def report(self) -> dict:
        rows = []
        for tool, index, t0, e2e_ms, phases in self.strikes:
            row = {
                "tool": tool,
                "index": index,
                "t0": t0,
                "e2e_ms": e2e_ms,
                "phases_ms": phases,
                "gc_overlap_ms": self._gc_overlap_ms(t0, t0 + e2e_ms / 1000.0),
            }
            # A concurrent follower waits on its leader, so its phases do not add up.
            if tool != "concurrent":
                row["unattributed_ms"] = unattributed_ms(e2e_ms, phases)
            rows.append(row)
        return {
            "clock": [self._clock_start, _clock_pair()],
            "strikes": rows,
            "gc": [
                {"generation": g, "t0": a, "ms": (b - a) * 1000.0}
                for g, a, b in self.gc_events
            ],
        }

    def close(self) -> None:
        if self._on_gc in gc.callbacks:
            gc.callbacks.remove(self._on_gc)

    def write(self) -> None:
        self.close()
        self.path.write_text(json.dumps(self.report()), encoding="utf-8")


_active: Trace | None = None


def active() -> Trace | None:
    """The process trace, or ``None`` when tracing was not requested."""
    global _active
    if _active is None:
        raw = os.environ.get(TRACE_ENV, "").strip()
        if raw:
            _active = Trace(Path(raw))
            atexit.register(_active.write)
    return _active


def slow_strike_summary(report: dict) -> dict:
    """Slow single-worker strikes, and whether COMMIT took at least half of each one.

    Concurrent strikes are left out: the gate does not assert them.
    """
    slow = [
        {
            "tool": s["tool"],
            "index": s["index"],
            "e2e_ms": s["e2e_ms"],
            "commit_ms": s["phases_ms"].get("commit", 0.0),
        }
        for s in report["strikes"]
        if s["tool"] != "concurrent" and s["e2e_ms"] >= SLOW_MS
    ]
    return {
        "slow_strikes": slow,
        "commit_dominated": bool(slow)
        and all(s["commit_ms"] >= 0.5 * s["e2e_ms"] for s in slow),
    }


if __name__ == "__main__":
    print(json.dumps(slow_strike_summary(json.loads(Path(sys.argv[1]).read_text("utf-8"))), indent=1))
