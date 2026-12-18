"""Pure unit coverage for concurrent reliability claim labeling (no Postgres)."""
from __future__ import annotations

from persistence.tests.launch_slo_helpers import (
    CONCURRENT_RESIDUAL_CLOSED,
    CONCURRENT_RESIDUAL_OPEN,
    CONCURRENT_SLO_STATUS_MET,
    CONCURRENT_SLO_STATUS_NOT_MET,
    concurrent_claim_fields,
    reliability_window_summary,
)


def test_one_shot_never_claims_met():
    claim = concurrent_claim_fields(reliably_met=False)
    assert claim["concurrent_15ms_status"] == CONCURRENT_SLO_STATUS_NOT_MET
    assert claim["residual"] == CONCURRENT_RESIDUAL_OPEN
    assert claim["reliably_met"] is False


def test_reliability_window_open_when_any_run_above_target():
    # Eleven quiet runs + one load spike — must stay SLO NOT MET / residual OPEN.
    runs = [10.0] * 11 + [21.0]
    window = reliability_window_summary(runs, required_runs=12)
    assert window["runs"] == 12
    assert window["min_p95_ms"] == 10.0
    assert window["median_p95_ms"] == 10.0
    assert window["max_p95_ms"] == 21.0
    assert window["met_count"] == 11
    assert abs(window["fraction_below_target"] - 11 / 12) < 1e-9
    assert window["concurrent_15ms_status"] == CONCURRENT_SLO_STATUS_NOT_MET
    assert window["residual"] == CONCURRENT_RESIDUAL_OPEN
    assert window["reliably_met"] is False


def test_reliability_window_met_only_when_all_twelve_below():
    runs = [9.5 + (i * 0.1) for i in range(12)]
    window = reliability_window_summary(runs, required_runs=12)
    assert max(runs) < 15.0
    assert window["fraction_below_target"] == 1.0
    assert window["concurrent_15ms_status"] == CONCURRENT_SLO_STATUS_MET
    assert window["residual"] == CONCURRENT_RESIDUAL_CLOSED
    assert window["reliably_met"] is True


def test_short_window_cannot_claim_met():
    runs = [8.0] * 5
    window = reliability_window_summary(runs, required_runs=12)
    assert window["fraction_below_target"] == 1.0
    assert window["concurrent_15ms_status"] == CONCURRENT_SLO_STATUS_NOT_MET
    assert window["residual"] == CONCURRENT_RESIDUAL_OPEN
    assert window["reliably_met"] is False
