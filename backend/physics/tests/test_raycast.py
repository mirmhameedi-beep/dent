"""Tests for authoritative pure-integer trilinear ISO=120 raycasting,
genuine misses, non-mutating evaluation, and strict state-version fencing.
"""
from __future__ import annotations

import math

import pytest

from physics.constants import (
    DENS_ISO,
    DFIX,
    FIX,
    GRID_L,
    ISO_THRESH_DFIX,
    ORIGIN_FIX,
    SPAN_FIX,
)
from physics.raycast import resolve_iso_ray
from physics.state import StoneState

from .conftest import cell_center_fix, ray_from_to_fix, world_to_fix


def _ref_trilerp_legacy(stone: StoneState, wx: float, wy: float, wz: float) -> float:
    """Independent floating-point reference trilinear density evaluator."""
    org = ORIGIN_FIX / FIX
    cs = (SPAN_FIX / FIX) / GRID_L
    gx = (wx - org) / cs - 0.5
    gy = (wy - org) / cs - 0.5
    gz = (wz - org) / cs - 0.5
    i0 = math.floor(gx)
    j0 = math.floor(gy)
    k0 = math.floor(gz)
    fx = gx - i0
    fy = gy - j0
    fz = gz - k0

    def get(i: int, j: int, k: int) -> float:
        if 0 <= i < GRID_L and 0 <= j < GRID_L and 0 <= k < GRID_L:
            return stone.density_at(i, j, k) / DFIX
        return 0.0

    acc = 0.0
    for dx in (0, 1):
        wx_ = fx if dx else (1.0 - fx)
        for dy in (0, 1):
            wxy = wx_ * (fy if dy else (1.0 - fy))
            for dz in (0, 1):
                w = wxy * (fz if dz else (1.0 - fz))
                acc += w * get(i0 + dx, j0 + dy, k0 + dz)
    return acc


@pytest.mark.parametrize(
    "label,origin_w,target_ijk",
    [
        # Retargeted to frozen Tripo→72³ bake (founder freeze 2026-12-09).
        ("central_peak", (0.05, 1.45, 0.35), (37, 40, 49)),
        ("foreground_face", (0.0, 0.0, 1.45), (34, 17, 56)),
        ("mid_body", (-0.10, 0.10, 1.45), (34, 17, 36)),
        ("side_ridge", (1.45, 0.05, 0.05), (54, 17, 36)),
        ("back_face", (0.0, 0.0, -1.45), (34, 17, 16)),
        ("base_upward", (0.0, -1.45, 0.0), (34, 6, 36)),
    ],
)
def test_raycast_matches_independent_trilinear_reference(
    fresh_stone: StoneState,
    label: str,
    origin_w: tuple[float, float, float],
    target_ijk: tuple[int, int, int],
):
    orig = world_to_fix(*origin_w)
    tgt = cell_center_fix(*target_ijk)
    origin_fix, dir_fix = ray_from_to_fix(orig, tgt)

    hit = resolve_iso_ray(fresh_stone.density_view, origin_fix, dir_fix)
    assert hit is not None, f"Expected hit for {label}"

    # Verify independent reference trilinear field crosses ISO=120 at t_hit
    t_hit = hit.t_num / hit.t_den
    dx_w, dy_w, dz_w = dir_fix[0] / FIX, dir_fix[1] / FIX, dir_fix[2] / FIX
    ox_w, oy_w, oz_w = origin_fix[0] / FIX, origin_fix[1] / FIX, origin_fix[2] / FIX
    ray_len = math.sqrt(dx_w * dx_w + dy_w * dy_w + dz_w * dz_w)

    # Just past hit (+0.0005 world) must be >= ISO (or at hit >= ISO - tiny tol)
    dt_eps = 0.0005 / ray_len
    d_at = _ref_trilerp_legacy(
        fresh_stone,
        ox_w + dx_w * t_hit,
        oy_w + dy_w * t_hit,
        oz_w + dz_w * t_hit,
    )
    d_before = _ref_trilerp_legacy(
        fresh_stone,
        ox_w + dx_w * max(0.0, t_hit - dt_eps),
        oy_w + dy_w * max(0.0, t_hit - dt_eps),
        oz_w + dz_w * max(0.0, t_hit - dt_eps),
    )
    assert d_at >= DENS_ISO - 0.05, f"{label}: d_at={d_at} < ISO"
    assert d_before < DENS_ISO + 0.05, f"{label}: d_before={d_before} already >= ISO (missed earlier crossing!)"

    # Fine-step independent scan prior to t_hit - 3*dt_eps must NEVER cross ISO
    n_samples = 400
    t_check_max = max(0.0, t_hit - 3.0 * dt_eps)
    for s in range(n_samples):
        ts = t_check_max * (s / n_samples)
        val = _ref_trilerp_legacy(fresh_stone, ox_w + dx_w * ts, oy_w + dy_w * ts, oz_w + dz_w * ts)
        assert val < DENS_ISO, f"{label}: missed earlier crossing at t={ts:.6f} (val={val:.2f})"


@pytest.mark.parametrize(
    "label,origin_w,dir_w",
    [
        ("above_peak", (0.0, 0.95, 1.45), (0.0, 0.0, -1.0)),
        ("upper_left_sky", (-0.95, 0.85, 1.45), (0.0, 0.0, -1.0)),
        ("upper_right_sky", (0.95, 0.85, 1.45), (0.0, 0.0, -1.0)),
        ("under_base", (0.0, -0.95, 1.45), (0.0, 0.0, -1.0)),
        ("zero_dir", (0.0, 0.0, 1.45), (0.0, 0.0, 0.0)),
    ],
)
def test_genuine_misses_zero_life_zero_action_zero_mutation(
    fresh_stone: StoneState,
    label: str,
    origin_w: tuple[float, float, float],
    dir_w: tuple[float, float, float],
):
    fp_pre = fresh_stone.physical_fingerprint()
    mass_pre = fresh_stone.mass_dfix
    prop = fresh_stone.evaluate_strike(world_to_fix(*origin_w), world_to_fix(*dir_w), 1000)

    assert not prop.ok, f"{label} unexpectedly hit"
    assert prop.reason == "miss"
    assert prop.k_eff == 0
    assert prop.allowance_dfix == 0
    assert prop.removed_dfix == 0
    assert prop.cell_deltas == ()
    assert fresh_stone.life_spent == 0
    assert fresh_stone.action_count == 0
    assert fresh_stone.mass_dfix == mass_pre
    assert fresh_stone.physical_fingerprint() == fp_pre


def test_non_mutating_evaluation_and_version_fencing(fresh_stone: StoneState):
    fp0 = fresh_stone.physical_fingerprint()
    mass0 = fresh_stone.mass_dfix
    origin, direction = ray_from_to_fix(world_to_fix(0.05, 0.05, 1.45), cell_center_fix(36, 36, 36))

    # Evaluate accepted strike — MUST NOT mutate StoneState
    prop1 = fresh_stone.evaluate_strike(origin, direction, 1000)
    assert prop1.ok
    assert prop1.base_state_version == 0
    assert prop1.next_state_version == 1
    assert fresh_stone.state_version == 0
    assert fresh_stone.life_spent == 0
    assert fresh_stone.action_count == 0
    assert fresh_stone.mass_dfix == mass0
    assert fresh_stone.physical_fingerprint() == fp0

    # Evaluate a second proposal against the same base_state_version == 0
    prop2 = fresh_stone.evaluate_strike(origin, direction, 100)
    assert prop2.ok and prop2.base_state_version == 0

    # Apply prop1 -> advances state_version to 1 and marks fingerprint dirty
    fresh_stone.apply_proposal(prop1)
    assert fresh_stone.state_version == 1
    assert fresh_stone.life_spent == 1000
    assert fresh_stone.action_count == 1
    assert prop1.fingerprint_after is None
    assert fresh_stone.fingerprint_dirty is True
    fp1_lazy, ver1 = fresh_stone.physical_fingerprint_with_version()
    assert ver1 == 1
    assert fresh_stone.fingerprint_dirty is False
    assert fresh_stone.verify_full_fingerprint() == fp1_lazy

    # Applying stale prop2 (base_state_version == 0 != 1) MUST fail cleanly
    fp1 = fresh_stone.physical_fingerprint()
    with pytest.raises(ValueError, match="Stale StrikeProposal"):
        fresh_stone.apply_proposal(prop2)
    assert fresh_stone.state_version == 1
    assert fresh_stone.physical_fingerprint() == fp1

    # Applying a rejected proposal MUST fail cleanly
    miss_prop = fresh_stone.evaluate_strike(world_to_fix(0.0, 0.95, 1.45), world_to_fix(0.0, 0.0, -1.0), 1000)
    assert not miss_prop.ok
    with pytest.raises(ValueError, match="Cannot apply rejected"):
        fresh_stone.apply_proposal(miss_prop)
