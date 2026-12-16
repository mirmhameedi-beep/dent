"""Tests for sub-ISO shell lifecycle (crossing ISO=120 -> 0), strictly causal
detached sub-ISO disposal (Case A & Case B), conservation invariants, and
protection of unrelated/pre-existing material.
"""
from __future__ import annotations

from array import array

from physics.constants import (
    DFIX,
    GRID_N,
    ISO_THRESH_DFIX,
    L0_LIFETIME,
    ijk_to_p,
)
from physics.state import StoneState

from .conftest import cell_center_fix, ray_from_to_fix, world_to_fix


def _make_cube_with_whisker(
    bridge_density: int,
    whisker_densities: list[int],
    *,
    L0: int = 10_000,
) -> tuple[StoneState, list[int], int]:
    """Create a clean 7x7x7 ISO cube centered at (36,36,36) with:
      - a sub-ISO bridge cell at (36, 36, 40) (adjacent to cube face z=39),
      - a sub-ISO whisker extending along +Z at z=41, 42, ...,
      - an unrelated attached sub-ISO lobe on the opposite face at (36, 36, 32).
    """
    density = array("I", [0]) * GRID_N
    hardness = array("H", [256]) * GRID_N

    # Solid 7x7x7 ISO cube: x,y,z in [33..39]
    for i in range(33, 40):
        for j in range(33, 40):
            for k in range(33, 40):
                density[ijk_to_p(i, j, k)] = 160 * DFIX

    # Bridge cell adjacent to z=39 face (within k=1 kernel of hitting z=39 face!)
    bridge_p = ijk_to_p(36, 36, 40)
    density[bridge_p] = bridge_density

    # Whisker cells along +Z beyond z=40 (at z=41, 42, ...)
    whisker_ps: list[int] = []
    for idx, wd in enumerate(whisker_densities):
        p = ijk_to_p(36, 36, 41 + idx)
        density[p] = wd
        whisker_ps.append(p)

    # Unrelated attached sub-ISO cell on opposite side (z=32)
    unrelated_p = ijk_to_p(36, 36, 32)
    density[unrelated_p] = 50_000

    st = StoneState(density, hardness, L0=L0, verify_invariants=True)
    return st, whisker_ps, unrelated_p


def test_sub_iso_lifecycle_crosses_iso_and_reaches_zero_exact_conservation():
    """Verify exact material conservation, C_iso == 1, and C_nz == 1 as cells
    erode smoothly across ISO=120 into the sub-ISO shell and eventually hit 0.
    """
    density = array("I", [0]) * GRID_N
    hardness = array("H", [256]) * GRID_N

    # 7x7x7 solid block at max density 240*DFIX; place outer tip (36,36,40) just
    # above ISO=120 so as it crosses ISO -> sub-ISO, the hit rests on z=39 (240*DFIX)
    # within 1 cell of (36,36,40) and erodes (36,36,40) cleanly all the way to 0.
    for i in range(33, 40):
        for j in range(33, 40):
            for k in range(33, 40):
                density[ijk_to_p(i, j, k)] = 240 * DFIX
    tip_p = ijk_to_p(36, 36, 40)
    density[tip_p] = ISO_THRESH_DFIX + 50_000  # just above ISO=120

    st = StoneState(density, hardness, L0=2_000, verify_invariants=True)

    target = cell_center_fix(36, 36, 40)
    origin, direction = ray_from_to_fix((target[0], target[1], target[2] + 80_000), target)

    saw_iso = True
    saw_sub_iso = False
    saw_zero = False

    for step in range(150):
        prop = st.evaluate_strike(origin, direction, 1)
        assert prop.ok, f"Unexpected reject at step {step}: {prop.reason}/{prop.detail}"
        assert prop.removed_dfix == prop.allowance_dfix
        st.apply_proposal(prop)

        assert st.mass_dfix + st.consumed_ordinary + st.terminal_disposal == st.M0_dfix
        assert st.connectivity_counts() == (1, 1)
        assert st.verify_full_fingerprint() == st.physical_fingerprint()

        d_tip = st.density_at(36, 36, 40)
        if 0 < d_tip < ISO_THRESH_DFIX:
            saw_sub_iso = True
        elif d_tip == 0:
            saw_zero = True
            break

    assert saw_iso and saw_sub_iso and saw_zero, (
        f"Lifecycle incomplete: saw_sub_iso={saw_sub_iso}, saw_zero={saw_zero}, final={st.density_at(36,36,40)}"
    )


def test_canonical_rock_multi_strike_sub_iso_and_conservation(archived_provisional_asset):
    """Run multi-strike k=1000 sequence on the archived Stage 1 provisional tip
    until at least one cell crosses ISO=120 downward; assert invariants every strike.

    Needle tip (19, 44, 36) exists on the archived provisional rock, not on frozen rock 2.
    """
    st = StoneState.from_asset(archived_provisional_asset, verify_invariants=False)
    # Aim straight at the sharp tip (19, 44, 36) from above (+Y) so the tip itself
    # erodes cleanly downward from 125.0 across ISO=120 into the sub-ISO shell!
    target = cell_center_fix(19, 44, 36)
    origin, direction = ray_from_to_fix((target[0] - 20_000, target[1] + 80_000, target[2]), target)

    iso_before = st.iso_count
    crossed_iso = False
    for step in range(80):
        prop = st.evaluate_strike(origin, direction, 1000)
        assert prop.ok, f"Step {step} failed: {prop.reason}/{prop.detail}"
        assert prop.removed_dfix == prop.allowance_dfix
        st.apply_proposal(prop)
        assert st.mass_dfix + st.consumed_ordinary + st.terminal_disposal == st.M0_dfix
        assert st.connectivity_counts() == (1, 1)
        if st.iso_count < iso_before:
            crossed_iso = True
            break

    assert crossed_iso, "Expected at least one cell to cross ISO=120 into sub-ISO shell"
    assert st.verify_full_fingerprint() == st.physical_fingerprint()


def test_causal_detached_sub_iso_case_a_charged_to_same_allowance():
    """Section 3.3 Case A: When the current strike causally detaches a small
    sub-ISO whisker (M_det_pre <= allowance), ONLY the causally newly detached
    cells are swept to 0, charged strictly to the same strike allowance, while
    unrelated attached material remains completely untouched.
    """
    # Place whisker at z=41, 42, 43 (z=42, 43 lie strictly outside k=1 R=2.60 kernel
    # from the z=39 face hit!). Bridge z=40 has tiny density 500 dfix so it depletes
    # to 0 in Pass 1, causally detaching z=41..43.
    whisker_dens = [1_000, 1_500, 2_000]  # total M_det_pre = 4,500 << allowance (~360,000)
    st, whisker_ps, unrelated_p = _make_cube_with_whisker(
        bridge_density=500,
        whisker_densities=whisker_dens,
        L0=10_000,
    )
    unrelated_pre = st.density_view[unrelated_p]

    # Strike z=39 face at (36, 36, 39) with k=1 (R=2.60 cells, reaches z=40 & z=41, NOT z=42,43)
    target = cell_center_fix(36, 36, 39)
    origin, direction = ray_from_to_fix((target[0], target[1], target[2] + 90_000), target)

    prop = st.evaluate_strike(origin, direction, 1)
    assert prop.ok, f"Expected Case A accept, got {prop.reason}/{prop.detail}"
    assert prop.removed_dfix == prop.allowance_dfix
    assert prop.ordinary_removed_dfix == prop.allowance_dfix
    assert prop.terminal_disposal_dfix == 0
    assert len(prop.detached_swept_p) >= 1
    assert set(prop.detached_swept_p).issubset(set(whisker_ps))
    # Unrelated cell on opposite side MUST NOT be in deltas or detached_swept
    assert unrelated_p not in {d.p for d in prop.cell_deltas}

    st.apply_proposal(prop)
    # Every whisker cell swept cleanly to 0; unrelated material untouched
    for wp in whisker_ps:
        assert st.density_view[wp] == 0
    assert st.density_view[unrelated_p] == unrelated_pre
    assert st.connectivity_counts() == (1, 1)
    assert st.mass_dfix + st.consumed_ordinary == st.M0_dfix
    assert st.verify_full_fingerprint() == st.physical_fingerprint()


def test_causal_detached_sub_iso_case_b_insufficient_allowance_rejects():
    """Section 3.3 Case B: When causally newly detached sub-ISO mass exceeds
    the strike allowance (M_det_pre > allowance), reject cleanly with
    reason='topology_reject', k_eff=0, and bit-for-bit unchanged state.
    """
    # Whisker cells at z=41..44 total 4,000,000 dfix >> k=1 allowance (~360,000 dfix)
    whisker_dens = [1_000_000, 1_000_000, 1_000_000, 1_000_000]
    st, whisker_ps, unrelated_p = _make_cube_with_whisker(
        bridge_density=500,
        whisker_densities=whisker_dens,
        L0=10_000,
    )
    fp_pre = st.physical_fingerprint()
    mass_pre = st.mass_dfix

    target = cell_center_fix(36, 36, 39)
    origin, direction = ray_from_to_fix((target[0], target[1], target[2] + 90_000), target)

    prop = st.evaluate_strike(origin, direction, 1)
    assert not prop.ok
    assert prop.reason == "topology_reject"
    assert prop.detail == "detached_sub_iso_shell"
    assert prop.k_eff == 0
    assert prop.cell_deltas == ()
    assert st.life_spent == 0
    assert st.action_count == 0
    assert st.mass_dfix == mass_pre
    assert st.physical_fingerprint() == fp_pre
    assert st.connectivity_counts() == (1, 1)


def test_preexisting_unrelated_island_never_removed_by_current_strike():
    """Strict causality negative test: even if a corrupt/synthetic pre-strike
    state contained a pre-existing disconnected sub-ISO island far outside the
    current strike's causal effects, the engine MUST NOT silently sweep it!
    """
    density = array("I", [0]) * GRID_N
    hardness = array("H", [256]) * GRID_N

    for i in range(33, 40):
        for j in range(33, 40):
            for k in range(33, 40):
                density[ijk_to_p(i, j, k)] = 160 * DFIX
    # Low-density bridge cell at (36,36,40) that depletes to 0 on strike
    density[ijk_to_p(36, 36, 40)] = 500
    # Pre-existing UNRELATED disconnected island far away at (10, 10, 10)
    island_p = ijk_to_p(10, 10, 10)
    density[island_p] = 1_000

    st = StoneState(density, hardness, L0=10_000, verify_invariants=False)
    fp_pre = st.physical_fingerprint()

    target = cell_center_fix(36, 36, 39)
    origin, direction = ray_from_to_fix((target[0], target[1], target[2] + 90_000), target)

    # Force global connectivity check so the pre-existing island is inspected
    prop = st.evaluate_strike(origin, direction, 1, force_global_connectivity=True)
    assert not prop.ok
    assert prop.reason == "topology_reject"
    assert prop.detail == "non_causal_detached_invariant"
    assert prop.k_eff == 0
    assert st.density_view[island_p] == 1_000
    assert st.physical_fingerprint() == fp_pre
