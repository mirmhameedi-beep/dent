"""Unit tests for shared display-scar math (must match dents.js live stamps)."""
from __future__ import annotations

import math
import sys
import tempfile
import uuid
from pathlib import Path

_BACKEND = Path(__file__).resolve().parents[1]
if str(_BACKEND) not in sys.path:
    sys.path.insert(0, str(_BACKEND))

from physics.constants import FIX, GRID_L, ORIGIN_FIX, SPAN_FIX
from staging_mark_store import FileMarkStore, MarkTip, _sanitize_records
from staging_marks import MarkLog, SAME_SPOT, _tool_rd, voxel_from_hit_fix


def test_voxel_from_hit_matches_js_addMarkAtWorld_identity_box():
    # World center of voxel (i+0.5) with origin/span from constants.
    i, j, k = 40, 36, 50
    ox = ORIGIN_FIX / float(FIX)
    sx = SPAN_FIX / float(FIX)
    wx = ox + ((i + 0.5) / GRID_L) * sx
    wy = ox + ((j + 0.5) / GRID_L) * sx
    wz = ox + ((k + 0.5) / GRID_L) * sx
    hit = (int(round(wx * FIX)), int(round(wy * FIX)), int(round(wz * FIX)))
    x, y, z = voxel_from_hit_fix(hit)
    assert abs(x - i) < 0.02
    assert abs(y - j) < 0.02
    assert abs(z - k) < 0.02


def test_tool_rd_ladder_matches_js():
    assert _tool_rd(1) < _tool_rd(100) < _tool_rd(1000)
    # Chisel speck ~ rd0 + (rd1-rd0)*0.08^0.6 ≈ 0.252
    assert 0.14 < _tool_rd(1) < 0.30
    assert 0.30 < _tool_rd(100) < 0.50
    assert 0.55 < _tool_rd(1000) <= 0.65


def test_mark_log_same_spot_upgrade_and_cap():
    log = MarkLog()
    log.reset("abc")
    tip = log.record_hit(
        hit_point_fix=(0, 0, 0),
        k_eff=1,
        state_version=1,
        epoch="abc",
    )
    assert len(tip) == 1
    tip2 = log.record_hit(
        hit_point_fix=(0, 0, 0),
        k_eff=1000,
        state_version=2,
        epoch="abc",
    )
    assert len(tip2) == 1
    assert tip2[0]["rd"] > tip[0]["rd"]

    # Far corner hit adds a second mark (center was the first strike's voxel).
    far = (int(ORIGIN_FIX + SPAN_FIX * 0.1), int(ORIGIN_FIX + SPAN_FIX * 0.1), int(ORIGIN_FIX + SPAN_FIX * 0.1))
    tip3 = log.record_hit(hit_point_fix=far, k_eff=1, state_version=3, epoch="abc")
    assert len(tip3) == 2

    snap_a = log.snapshot(epoch="abc")["marks"]
    snap_b = log.snapshot(epoch="abc")["marks"]
    assert snap_a == snap_b

    log.reset("def")
    assert log.snapshot(epoch="def")["marks"] == []


def test_nearby_hits_within_same_spot_do_not_duplicate():
    log = MarkLog()
    log.reset("e1")
    # Two hits that map to voxels ~0.3 apart (< sameSpot 0.55).
    ox = ORIGIN_FIX / float(FIX)
    sx = SPAN_FIX / float(FIX)

    def hit_at(voxel: float) -> tuple[int, int, int]:
        w = ox + ((voxel + 0.5) / GRID_L) * sx
        f = int(round(w * FIX))
        return (f, f, f)

    log.record_hit(hit_point_fix=hit_at(20.0), k_eff=1, state_version=1, epoch="e1")
    log.record_hit(
        hit_point_fix=hit_at(20.0 + SAME_SPOT * 0.5),
        k_eff=1,
        state_version=2,
        epoch="e1",
    )
    assert len(log.snapshot(epoch="e1")["marks"]) == 1
    assert math.isfinite(log.snapshot(epoch="e1")["marks"][0]["rd"])


def test_mark_tip_survives_file_store_restart_and_reset_clears():
    """Simulated process restart: new MarkLog reloads tip from file; reset wipes store."""
    root = Path(tempfile.mkdtemp(prefix="dent_mark_store_"))
    store = FileMarkStore(root)
    stone_id = uuid.uuid4()

    log = MarkLog()
    log.reset("boot1")
    tip = log.record_hit(
        hit_point_fix=(0, 0, 0),
        k_eff=100,
        state_version=3,
        epoch="boot1",
    )
    assert len(tip) == 1
    assert {"x", "y", "z", "rd"} <= set(tip[0].keys())
    store.save(
        stone_id,
        MarkTip(marks=log.export_records(), state_version=3),
    )

    # New process: empty MarkLog, hydrate from store under a fresh epoch.
    again = MarkLog()
    loaded = store.load(stone_id)
    assert loaded is not None
    assert len(loaded.marks) == 1
    again.load(loaded.marks, epoch="boot2", version=loaded.state_version)
    snap = again.snapshot(epoch="boot2")
    assert snap["stale_epoch"] is False
    assert snap["marks"] == tip
    assert snap["version"] == 3
    # Public shape only — no internal `str` on the API tip.
    assert set(snap["marks"][0].keys()) == {"x", "y", "z", "rd"}

    store.clear(stone_id)
    assert store.load(stone_id) is None
    again.reset("boot3")
    assert again.snapshot(epoch="boot3")["marks"] == []


def test_sanitize_records_drops_garbage_keeps_public_shape():
    cleaned = _sanitize_records(
        [
            {"x": 1.0, "y": 2.0, "z": 3.0, "rd": 0.4, "str": 0.01, "extra": "nope"},
            {"x": "bad"},
            "skip",
            {"x": 0.0, "y": 0.0, "z": 0.0, "rd": 0.2},
        ]
    )
    assert len(cleaned) == 2
    assert cleaned[0]["rd"] == 0.4
    assert cleaned[0]["str"] == 0.01
    assert "extra" not in cleaned[0]
