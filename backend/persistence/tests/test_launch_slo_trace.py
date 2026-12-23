"""The launch-slo trace is opt-in and only records (no Postgres)."""
from __future__ import annotations

import gc
import json
import time

import pytest

from persistence.tests import launch_slo_trace


@pytest.fixture(autouse=True)
def _no_active_trace(monkeypatch):
    monkeypatch.setattr(launch_slo_trace, "_active", None)


def test_off_by_default_adds_no_gc_callback(monkeypatch):
    monkeypatch.delenv(launch_slo_trace.TRACE_ENV, raising=False)
    before = list(gc.callbacks)
    assert launch_slo_trace.active() is None
    assert gc.callbacks == before


def test_records_strike_gc_and_unattributed_time(tmp_path):
    out = tmp_path / "trace.json"
    trace = launch_slo_trace.Trace(out)
    try:
        t0 = time.perf_counter()
        gc.collect()
        e2e = (time.perf_counter() - t0) * 1000.0
        # critical_section spans other phases, so it must not be subtracted.
        phases = {"commit": e2e / 2, "critical_section": e2e}
        trace.strike("chisel", 7, t0, e2e, phases)
    finally:
        trace.write()

    data = json.loads(out.read_text(encoding="utf-8"))
    (row,) = data["strikes"]
    assert (row["tool"], row["index"], row["e2e_ms"]) == ("chisel", 7, e2e)
    assert row["unattributed_ms"] == pytest.approx(e2e / 2)
    assert any(g["generation"] == 2 for g in data["gc"])
    assert 0.0 < row["gc_overlap_ms"] <= e2e
    assert trace._on_gc not in gc.callbacks


def test_gc_outside_a_strike_is_not_charged_to_it(tmp_path):
    trace = launch_slo_trace.Trace(tmp_path / "trace.json")
    trace.close()
    trace.gc_events = [(2, 10.000, 10.040)]
    assert trace._gc_overlap_ms(10.050, 10.060) == 0.0
    assert trace._gc_overlap_ms(10.030, 10.060) == pytest.approx(10.0)


def _strike(tool, e2e, commit):
    return {"tool": tool, "index": 0, "e2e_ms": e2e, "phases_ms": {"commit": commit}}


@pytest.mark.parametrize(
    "strikes, slow, dominated",
    [
        ([_strike("drill", 80.0, 78.0), _strike("chisel", 2.0, 1.0)], 1, True),
        # One slow strike with another cause is enough to refuse a rerun.
        ([_strike("drill", 80.0, 78.0), _strike("hammer", 20.0, 3.0)], 2, False),
        ([_strike("chisel", 2.0, 1.0)], 0, False),
        ([_strike("concurrent", 80.0, 78.0)], 0, False),
    ],
)
def test_slow_strike_summary(strikes, slow, dominated):
    result = launch_slo_trace.slow_strike_summary({"strikes": strikes})
    assert len(result["slow_strikes"]) == slow
    assert result["commit_dominated"] is dominated
