"""Unit tests for the strike delta log (pure logic, tiny grid, no HTTP)."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

np = pytest.importorskip("numpy")

_BACKEND = Path(__file__).resolve().parents[1]
if str(_BACKEND) not in sys.path:
    sys.path.insert(0, str(_BACKEND))

import staging_delta as sd  # noqa: E402

L = 4
DFIX = 65536


def snap(cells: dict[int, int] | None = None) -> bytes:
    a = np.zeros(L**3, dtype=np.uint32)
    for p, v in (cells or {}).items():
        a[p] = v
    return a.tobytes()


def tex(p: int) -> int:
    i, j, k = p // (L * L), (p // L) % L, p % L
    return i + j * L + k * L * L


def test_delta_returns_changed_cells_in_texture_order_with_float_values():
    log = sd.DeltaLog(L, DFIX)
    log.publish(snap(), 0, "e1")
    log.publish(snap({5: DFIX // 2, 63: DFIX}), 1, "e1")
    d = log.delta_since(0, "e1")
    assert d.version == 1 and d.count == 2
    got = dict(zip(d.tex_index.tolist(), d.values.tolist()))
    assert got == {tex(5): 0.5, tex(63): 1.0}
    assert len(d.encode()) == 16


def test_same_unknown_and_foreign_epoch():
    log = sd.DeltaLog(L, DFIX)
    assert log.delta_since(0, "e1") is None  # nothing published yet
    log.publish(snap(), 3, "e1")
    assert log.delta_since(3, "e1") == sd.SAME
    assert log.delta_since(2, "e1") is None  # older than the baseline
    assert log.delta_since(4, "e1") is None  # from the future
    assert log.delta_since(3, "other") is None
    log.publish(snap({1: 7}), 9, "other")  # another timeline cannot hijack this one
    assert log.version == 3


def test_coalesced_publish_answers_a_viewer_inside_the_range():
    log = sd.DeltaLog(L, DFIX)
    log.publish(snap(), 0, "e")
    log.publish(snap({1: 10, 2: 20}), 2, "e")  # versions 1 and 2 coalesced
    d = log.delta_since(1, "e")  # a viewer that is at version 1
    assert d is not None and d.count == 2  # superset is fine: values are absolute


def test_last_value_wins_and_stale_snapshots_are_ignored():
    log = sd.DeltaLog(L, DFIX)
    log.publish(snap(), 0, "e")
    log.publish(snap({1: 10}), 1, "e")
    log.publish(snap({1: 0}), 2, "e")  # the same cell changed back
    log.publish(snap({1: 99}), 1, "e")  # slow request with an older snapshot
    assert log.version == 2
    d = log.delta_since(0, "e")
    assert d.count == 1 and float(d.values[0]) == 0.0


def test_reset_with_epoch_drops_history_and_ignores_pre_reset_snapshots():
    log = sd.DeltaLog(L, DFIX)
    log.publish(snap(), 0, "old")
    log.publish(snap({1: 5}), 1, "old")
    log.reset("new")
    assert log.delta_since(0, "old") is None
    log.publish(snap({1: 5}), 7, "old")  # in-flight request from before the reset
    assert log.version is None
    log.publish(snap(), 0, "new")
    assert log.version == 0 and log.epoch == "new"


def test_ring_trims_old_entries_and_far_behind_viewers_resync(monkeypatch):
    monkeypatch.setattr(sd, "MAX_ENTRIES", 3)
    log = sd.DeltaLog(L, DFIX)
    log.publish(snap(), 0, "e")
    for v in range(1, 7):
        log.publish(snap({v: v}), v, "e")
    assert log.delta_since(0, "e") is None  # trimmed away
    assert log.delta_since(3, "e") is not None  # still covered
    assert log.delta_since(6, "e") == sd.SAME


def test_oversized_change_falls_back_to_full_download(monkeypatch):
    monkeypatch.setattr(sd, "MAX_DELTA_CELLS", 2)
    log = sd.DeltaLog(L, DFIX)
    log.publish(snap(), 0, "e")
    log.publish(snap({1: 1, 2: 1, 3: 1}), 1, "e")
    assert log.delta_since(0, "e") is None
