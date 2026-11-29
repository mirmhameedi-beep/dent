"""Tests for two-phase integer water-filling, monotonic radial weight decay,
strict zero-weight exclusion (NO max(1)), AA-shell anti-starvation, and
strict local capacity (no arbitrary spreading).
"""
from __future__ import annotations

from array import array

import pytest

from physics.carving import CandidateCell, build_candidate_kernel, waterfill_allocate
from physics.constants import (
    CELL_SCALED,
    DFIX,
    GRID_L,
    GRID_N,
    ISO_THRESH_DFIX,
    ORIGIN_FIX,
    R_IMPACT_Q16,
    SPAN_FIX,
    ijk_to_p,
)
from physics.fixed_math import tool_scale_q16
from physics.state import StoneState

from .conftest import cell_center_fix, ray_from_to_fix, world_to_fix


def test_radial_weight_monotonic_and_zero_weight_excluded():
    """Verify distance weight is highest at impact, decreases monotonically to 0
    at the kernel boundary, and cells with W[c] == 0 are strictly excluded
    (never given a minimum positive weight via max(1)).
    """
    density = array("I", [0]) * GRID_N
    hardness = array("H", [256]) * GRID_N  # uniform 1.0 hardness

    ci, cj, ck = 36, 36, 36
    # Populate a line of cells along +X from impact cell (36, 36, 36)
    for dx in range(0, 6):
        density[ijk_to_p(ci + dx, cj, ck)] = ISO_THRESH_DFIX

    hit_fix = cell_center_fix(ci, cj, ck)
    cands = build_candidate_kernel(density, hardness, hit_fix, k_eff=1)
    by_p = {c.p: c.weight for c in cands}

    # For k=1, R_cell = 2.60 cells: dx=0,1,2 are strictly inside; dx=3,4,5 outside
    assert ijk_to_p(ci, cj, ck) in by_p
    assert ijk_to_p(ci + 1, cj, ck) in by_p
    assert ijk_to_p(ci + 2, cj, ck) in by_p
    assert ijk_to_p(ci + 3, cj, ck) not in by_p
    assert ijk_to_p(ci + 4, cj, ck) not in by_p

    # Strictly monotonically decreasing with distance
    w0 = by_p[ijk_to_p(ci, cj, ck)]
    w1 = by_p[ijk_to_p(ci + 1, cj, ck)]
    w2 = by_p[ijk_to_p(ci + 2, cj, ck)]
    assert w0 > w1 > w2 > 0

    # Explicit boundary zero-weight test: place a cell at dist ~ 0.999 * rc
    # where smoothstep u^2(3-2u) is tiny so (wgt_q16 << 8) // hardness_q8 == 0!
    # With k=1, rc = 2.60 cells. Shift hit_fix slightly in -X so cell (ci+3) sits
    # at distance 2.595 cells (< 2.60) where u = 0.0019 -> u^2*3 = 1e-5 -> wgt_q16 == 0!
    # Even with hardness = 448, W[c] == 0 -> MUST be excluded, NOT promoted to 1!
    hardness[ijk_to_p(ci + 3, cj, ck)] = 448
    # Move hit_fix +0.405 cells in +X so distance to ci+3 is 2.595 cells (< 2.60)
    cell_w_fix = SPAN_FIX / GRID_L
    shifted_hit = (int(round(hit_fix[0] + 0.405 * cell_w_fix)), hit_fix[1], hit_fix[2])
    cands_boundary = build_candidate_kernel(density, hardness, shifted_hit, k_eff=1)
    assert all(c.weight > 0 for c in cands_boundary)
    assert ijk_to_p(ci + 3, cj, ck) not in {c.p for c in cands_boundary}


def test_waterfill_phase_a_saturation_and_phase_b_tiebreak():
    """Low-density cell saturates cleanly to 0; surplus flows to remaining cells;
    remainder +1 dfix units distribute deterministically by (-r, -w, spec_idx).
    """
    cands = [
        CandidateCell(p=10, spec_idx=100, weight=50, density=20),   # will saturate!
        CandidateCell(p=11, spec_idx=200, weight=50, density=1000),
        CandidateCell(p=12, spec_idx=150, weight=50, density=1000), # lower spec_idx than p=11
    ]
    # Allowance = 101:
    # Phase A: cell 10 share = (101*50)//150 = 33 >= 20 -> saturates at 20, budget=81
    # Phase B: remaining cells 11 (spec 200) and 12 (spec 150) each have weight 50, W_sum=100
    #   q = (81*50)//100 = 40, r = 50 for both; leftover = 1
    #   Tie-break by (-r, -w, spec_idx) -> spec_idx=150 (p=12) gets +1!
    take = waterfill_allocate(cands, allowance=101)
    assert take == {10: 20, 11: 40, 12: 41}
    assert sum(take.values()) == 101

    # Insufficient local capacity returns None (never overshoots or fakes allocation)
    assert waterfill_allocate(cands, allowance=2021) is None


@pytest.mark.parametrize(
    "zone,origin_w,target_ijk",
    [
        ("central_peak", (0.25, 1.45, 0.25), (43, 53, 41)),
        ("foreground_face", (0.05, 0.05, 1.45), (36, 36, 36)),
        ("deep_crevice", (-0.10, 0.15, 1.45), (32, 40, 36)),
        ("side_ridge", (1.45, 0.05, 0.05), (48, 36, 36)),
    ],
)
@pytest.mark.parametrize("k_tool", [1, 100, 1000])
def test_canonical_12_strikes_local_effect_and_anti_starvation(
    loaded_asset,
    zone: str,
    origin_w: tuple[float, float, float],
    target_ijk: tuple[int, int, int],
    k_tool: int,
):
    """Section 5 Test 2: 12 strikes (4 zones x 3 permitted tools) on fresh copies."""
    st = StoneState.from_asset(loaded_asset, verify_invariants=False)
    origin_fix, dir_fix = ray_from_to_fix(world_to_fix(*origin_w), cell_center_fix(*target_ijk))

    prop = st.evaluate_strike(origin_fix, dir_fix, k_tool)
    assert prop.ok, f"{zone} k={k_tool} failed: {prop.reason}/{prop.detail}"
    assert prop.k_eff == k_tool
    assert prop.removed_dfix == prop.allowance_dfix
    assert prop.ordinary_removed_dfix == prop.allowance_dfix
    assert prop.terminal_disposal_dfix == 0

    # Verify every changed cell lies strictly inside K(hit, k_eff)
    assert prop.hit_point_fix is not None
    cands = build_candidate_kernel(st.density_view, st.hardness_q8_view, prop.hit_point_fix, k_tool)
    cand_p = {c.p for c in cands}
    for d in prop.cell_deltas:
        assert d.p in cand_p, f"Damage leaked outside K(hit, k_eff) at p={d.p}"

    # Anti-starvation gate: distributed across local kernel, no single AA-shell cell > 15%
    min_changed = 30 if k_tool == 1 else min(500, len(cands))
    assert prop.changed_cells >= min_changed, (
        f"{zone} k={k_tool}: changed_cells={prop.changed_cells} < {min_changed}"
    )
    for d in prop.cell_deltas:
        if d.old_density < ISO_THRESH_DFIX:
            share = (d.old_density - d.new_density) / prop.allowance_dfix
            assert share <= 0.15, (
                f"{zone} k={k_tool}: AA-shell cell p={d.p} absorbed {share:.1%} (>15%)!"
            )

    # Apply and verify post-commit invariants
    st.apply_proposal(prop)
    assert st.life_spent == k_tool
    assert st.action_count == 1
    assert st.mass_dfix + st.consumed_ordinary + st.terminal_disposal == st.M0_dfix
    assert st.connectivity_counts() == (1, 1)
    assert st.fingerprint_dirty is True
    assert st.verify_full_fingerprint() == st.physical_fingerprint()
    # Zero invalid cells: all remaining occupied cells have density >= 1
    assert all(d == 0 or d >= 1 for d in st.density_view)


def test_insufficient_local_capacity_rejects_without_spreading():
    """Section 5 Test 4: When M_local < allowance on a non-finishing strike,
    reject cleanly with reason='insufficient_local_capacity', zero mutation,
    and NEVER spread damage outside K(hit, k_eff).
    """
    density = array("I", [0]) * GRID_N
    hardness = array("H", [256]) * GRID_N

    # Build a small connected stone: a dense core far away (x=20..25) connected
    # by a narrow bar to a single ISO cell tip at (45, 36, 36).
    for i in range(20, 26):
        for j in range(34, 39):
            for k in range(34, 39):
                density[ijk_to_p(i, j, k)] = 240 * DFIX
    # Connecting 1-cell bar from x=26..45 just above ISO=120 so it has real surface thickness
    for i in range(26, 46):
        density[ijk_to_p(i, 36, 36)] = 121 * DFIX

    # Set L0 small enough that a single k=1 strike has allowance > M_local around x=45
    # Local kernel around (45, 36, 36) for k=1 (R=2.6) contains at most 3 cells (~2.36e7 dfix).
    # Total mass M0 ~ 6*5*5*240*dfix + 20*120*dfix ~ 2.52e9 dfix.
    # Choose L0 = 50 -> q_base ~ 5.04e7 dfix > M_local (~2.36e7 dfix)!
    st = StoneState(density, hardness, L0=50, verify_invariants=True)
    fp_pre = st.physical_fingerprint()
    mass_pre = st.mass_dfix

    target = cell_center_fix(45, 36, 36)
    origin, direction = ray_from_to_fix((target[0] + 60_000, target[1], target[2]), target)
    prop = st.evaluate_strike(origin, direction, tool_k=1)

    assert not prop.ok
    assert prop.reason == "insufficient_local_capacity"
    assert prop.k_eff == 0
    assert prop.cell_deltas == ()
    assert st.life_spent == 0
    assert st.action_count == 0
    assert st.mass_dfix == mass_pre
    assert st.physical_fingerprint() == fp_pre
