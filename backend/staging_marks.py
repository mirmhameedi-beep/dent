"""Shared display scars for staging: one authoritative mark list every viewer syncs.

Visible holes are amplified feedback (real wear is sub-pixel), but they are product state:
every accepted strike appends/upgrades a mark here so all clients paint the same scars.
Matches web-preview/static/js/dents.js live stamp rules (sameSpot, tool size ladder, cap).
"""
from __future__ import annotations

import math
import threading
from dataclasses import dataclass, field

from physics.constants import FIX, GRID_L, ORIGIN_FIX, SPAN_FIX

MAX_MARKS = 256
SAME_SPOT = 0.55
CURVE = 0.6
RD0 = 0.14
RD1 = 0.65


def _tool_rd(k_eff: int) -> float:
    t = 0.95 if k_eff >= 1000 else 0.42 if k_eff >= 100 else 0.08
    return RD0 + (RD1 - RD0) * (t**CURVE)


def _tool_str(k_eff: int) -> float:
    if k_eff >= 1000:
        return 1e-1
    if k_eff >= 100:
        return 1e-2
    return 1e-3


def voxel_from_hit_fix(hit_point_fix: tuple[int, int, int] | list[int]) -> tuple[float, float, float]:
    """World fixed-point hit → continuous voxel coords (same as dents.js addMarkAtWorld)."""
    ox = ORIGIN_FIX / float(FIX)
    oy = ORIGIN_FIX / float(FIX)
    oz = ORIGIN_FIX / float(FIX)
    sx = SPAN_FIX / float(FIX)
    sy = SPAN_FIX / float(FIX)
    sz = SPAN_FIX / float(FIX)
    wx = hit_point_fix[0] / float(FIX)
    wy = hit_point_fix[1] / float(FIX)
    wz = hit_point_fix[2] / float(FIX)
    return (
        ((wx - ox) / sx) * GRID_L - 0.5,
        ((wy - oy) / sy) * GRID_L - 0.5,
        ((wz - oz) / sz) * GRID_L - 0.5,
    )


@dataclass
class Mark:
    x: float
    y: float
    z: float
    rd: float
    str: float = 0.0

    def as_public(self) -> dict[str, float]:
        return {
            "x": float(self.x),
            "y": float(self.y),
            "z": float(self.z),
            "rd": float(self.rd),
        }


@dataclass
class MarkLog:
    """Process-local shared scar list for one staging timeline (cleared on reset)."""

    _lock: threading.Lock = field(default_factory=threading.Lock)
    _epoch: str | None = None
    _version: int = 0
    _marks: list[Mark] = field(default_factory=list)

    def reset(self, epoch: str | None = None) -> None:
        with self._lock:
            self._epoch = epoch
            self._version = 0
            self._marks.clear()

    def record_hit(
        self,
        *,
        hit_point_fix: tuple[int, int, int] | list[int] | None,
        k_eff: int,
        state_version: int,
        epoch: str,
    ) -> list[dict[str, float]]:
        """Append or upgrade a scar from an accepted strike. Returns the public tip list."""
        if hit_point_fix is None or len(hit_point_fix) != 3:
            return self.snapshot(epoch=epoch)["marks"]
        if not math.isfinite(float(k_eff)) or int(k_eff) <= 0:
            return self.snapshot(epoch=epoch)["marks"]
        x, y, z = voxel_from_hit_fix(hit_point_fix)
        if not all(math.isfinite(c) for c in (x, y, z)):
            return self.snapshot(epoch=epoch)["marks"]
        rd = _tool_rd(int(k_eff))
        strength = _tool_str(int(k_eff))
        with self._lock:
            if self._epoch is not None and epoch != self._epoch:
                return [m.as_public() for m in self._marks]
            self._epoch = epoch
            self._version = max(self._version, int(state_version))
            self._add_locked(Mark(x=x, y=y, z=z, rd=rd, str=strength))
            return [m.as_public() for m in self._marks]

    def _add_locked(self, m: Mark) -> None:
        same2 = SAME_SPOT * SAME_SPOT
        for o in self._marks:
            dx = o.x - m.x
            dy = o.y - m.y
            dz = o.z - m.z
            if dx * dx + dy * dy + dz * dz <= same2:
                if m.rd > o.rd:
                    o.rd = min(RD1, o.rd + (m.rd - o.rd) * 0.4)
                if m.str > o.str:
                    o.str = m.str
                return
        if len(self._marks) >= MAX_MARKS:
            return
        self._marks.append(m)

    def snapshot(self, *, epoch: str | None = None) -> dict:
        with self._lock:
            if epoch is not None and self._epoch is not None and epoch != self._epoch:
                return {
                    "ok": True,
                    "epoch": self._epoch,
                    "version": self._version,
                    "marks": [],
                    "stale_epoch": True,
                }
            return {
                "ok": True,
                "epoch": self._epoch,
                "version": self._version,
                "marks": [m.as_public() for m in self._marks],
                "stale_epoch": False,
            }
