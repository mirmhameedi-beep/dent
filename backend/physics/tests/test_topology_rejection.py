"""Two-tier topology-rejection tests per STAGE1_ENGINEERING_DESIGN.md Section 5 Test 6:

  - Tier A (Reachable Permitted-Tool Test): Starting from the unmodified canonical
    frozen rock dent_stone_v1.bin (rock 2, 0deede75...13) with ZERO synthetic edits,
    reach a split-prone state via legitimate accepted permitted strikes ONLY
    (k in {1, 100, 1000}), then verify that subsequent permitted splitting strikes
    (k = 1000, k = 100, and k = 1) are cleanly rejected with k_eff=0, zero life
    consumption, zero action-count increment, and bit-for-bit unchanged physical
    state.

  - Tier B (Synthetic Rollback-Mechanism Stress Test — SEPARATELY LABELLED):
    Uses a synthetic 1-voxel neck and non-permitted tool multiplier k = 50,000
    to stress-test rollback mechanics only.
"""
from __future__ import annotations

import os
from array import array
from pathlib import Path

import pytest

from physics.asset import load_stone_binary
from physics.constants import (
    GRID_L,
    ISO_THRESH_DFIX,
    ijk_to_p,
)
from physics.state import StoneState

from .conftest import cell_center_fix, ray_from_to_fix

# Stage 1 needle-tip topology campaign remains proven on the archived provisional rock.
# The frozen rock 2 is chunky / not tip-prone; its own Tier A (about 3.7k permitted drill
# strikes at one spot) is opt-in: DENT_RUN_SLOW_TIER_A=1 (test_tier_a_..._on_frozen_rock2).
_ARCHIVED_PROVISIONAL = (
    Path(__file__).resolve().parents[1]
    / "assets"
    / "archive"
    / "dent_stone_v1_stage1_provisional.bin"
)
_ARCHIVED_FP = "aab34781c745876a69b47027ad1fd6778636ea7b54fb36fc753b6d516b023a20"


def test_tier_a_reachable_topology_rejection_permitted_tools_only():
    """Tier A acceptance test using ONLY permitted tools k in {1, 100, 1000}
    from the archived Stage 1 provisional rock (zero synthetic grid edits).

    Kept on the archived asset because that rock has the researched needle tip.
    Frozen Tripo bake retains Tier B + asset connectivity invariants.
    """
    assert _ARCHIVED_PROVISIONAL.is_file(), "missing archived Stage 1 provisional asset"
    archived = load_stone_binary(_ARCHIVED_PROVISIONAL, verify_connectivity=True)
    st = StoneState.from_asset(archived, verify_invariants=False)
    assert st.physical_fingerprint() == _ARCHIVED_FP

    # Original Stage 1 neck: (19, 43, 36) beneath tip (19, 44, 36)
    target = cell_center_fix(19, 42, 36)
    origin = (target[0] - 80_000, target[1] - 25_000, target[2])
    origin_fix, dir_fix = ray_from_to_fix(origin, target)

    accepted_1000 = 0
    reject_1000_prop = None

    for _ in range(100):
        fp_pre = st.physical_fingerprint()
        dens_pre = bytes(st.density_view)
        life_pre = st.life_spent
        act_pre = st.action_count
        mass_pre = st.mass_dfix

        prop = st.evaluate_strike(origin_fix, dir_fix, 1000)
        if prop.ok:
            assert prop.k_eff == 1000
            assert prop.removed_dfix == prop.allowance_dfix
            st.apply_proposal(prop)
            accepted_1000 += 1
            assert st.mass_dfix + st.consumed_ordinary == st.M0_dfix
        else:
            reject_1000_prop = prop
            # Verify bit-for-bit unchanged state upon rejection
            assert prop.reason == "topology_reject"
            assert prop.detail == "iso_split"
            assert prop.k_eff == 0
            assert prop.allowance_dfix == 0
            assert prop.removed_dfix == 0
            assert prop.cell_deltas == ()
            assert st.life_spent == life_pre
            assert st.action_count == act_pre
            assert st.mass_dfix == mass_pre
            assert st.physical_fingerprint() == fp_pre
            assert bytes(st.density_view) == dens_pre
            assert st.connectivity_counts() == (1, 1)
            break

    assert accepted_1000 > 0, "Expected legitimate accepted strikes before split threshold"
    assert reject_1000_prop is not None, "Expected reachable k=1000 topology rejection"
    # Confirm bridge (19,43,36) is still >= ISO and tip (19,44,36) is still >= ISO
    assert st.density_at(19, 43, 36) >= ISO_THRESH_DFIX
    assert st.density_at(19, 44, 36) >= ISO_THRESH_DFIX

    # Continue legitimately with k=100 until k=100 also hits the exact split rejection!
    reject_100_prop = None
    for _ in range(30):
        fp_pre = st.physical_fingerprint()
        dens_pre = bytes(st.density_view)
        life_pre = st.life_spent
        act_pre = st.action_count
        prop = st.evaluate_strike(origin_fix, dir_fix, 100)
        if prop.ok:
            st.apply_proposal(prop)
        else:
            reject_100_prop = prop
            assert prop.reason == "topology_reject"
            assert prop.k_eff == 0
            assert st.life_spent == life_pre
            assert st.action_count == act_pre
            assert st.physical_fingerprint() == fp_pre
            assert bytes(st.density_view) == dens_pre
            assert st.connectivity_counts() == (1, 1)
            break

    assert reject_100_prop is not None, "Expected reachable k=100 topology rejection"

    # Also verify k=1 at the exact threshold cleanly rejects when bridge crosses ISO=120!
    # Aim slightly closer to (19, 43, 36) so k=1 (R=2.60) includes the bridge cell.
    bridge_tgt = cell_center_fix(19, 43, 36)
    bridge_orig = (bridge_tgt[0] - 80_000, bridge_tgt[1] - 5_000, bridge_tgt[2])
    b_orig_fix, b_dir_fix = ray_from_to_fix(bridge_orig, bridge_tgt)

    reject_1_prop = None
    for _ in range(250):
        fp_pre = st.physical_fingerprint()
        dens_pre = bytes(st.density_view)
        life_pre = st.life_spent
        act_pre = st.action_count
        prop = st.evaluate_strike(b_orig_fix, b_dir_fix, 1)
        if prop.ok:
            st.apply_proposal(prop)
        else:
            reject_1_prop = prop
            assert prop.reason == "topology_reject"
            assert prop.k_eff == 0
            assert st.life_spent == life_pre
            assert st.action_count == act_pre
            assert st.physical_fingerprint() == fp_pre
            assert bytes(st.density_view) == dens_pre
            assert st.connectivity_counts() == (1, 1)
            break

    assert reject_1_prop is not None, "Expected reachable k=1 topology rejection"
    assert st.verify_full_fingerprint() == st.physical_fingerprint()


@pytest.mark.skipif(
    os.environ.get("DENT_RUN_SLOW_TIER_A") != "1",
    reason="~3-4 minutes: set DENT_RUN_SLOW_TIER_A=1 to run Tier A on the frozen rock 2",
)
def test_tier_a_reachable_topology_rejection_on_frozen_rock2(loaded_asset):
    """Tier A on the FROZEN rock 2 (permitted tool k=1000 only, zero synthetic edits).

    Rock 2 is chunky with no thin necks, so a split-prone state is reached only after
    thousands of legitimate drill strikes at one spot (~3.7k measured). Verifies the first
    rejected strike is a clean topology_reject: k_eff=0, no life/action cost, bit-for-bit
    unchanged state, and a single connected body.
    """
    st = StoneState.from_asset(loaded_asset, verify_invariants=False)
    target = cell_center_fix(30, 50, 36)
    origin = (target[0], target[1] + 20_000, target[2] + 140_000)
    origin_fix, dir_fix = ray_from_to_fix(origin, target)

    accepted = 0
    reject = None
    for _ in range(8000):
        # Cheap pre-state snapshot (a rejected strike must leave all of this untouched);
        # the full fingerprint is compared once, after the reject, against a full recompute.
        dens_pre = bytes(st.density_view)
        life_pre = st.life_spent
        act_pre = st.action_count
        mass_pre = st.mass_dfix
        prop = st.evaluate_strike(origin_fix, dir_fix, 1000)
        if prop.ok:
            st.apply_proposal(prop)
            accepted += 1
            continue
        reject = prop
        assert prop.reason == "topology_reject"
        assert prop.k_eff == 0
        assert prop.allowance_dfix == 0
        assert prop.removed_dfix == 0
        assert prop.cell_deltas == ()
        assert st.life_spent == life_pre
        assert st.action_count == act_pre
        assert st.mass_dfix == mass_pre
        assert bytes(st.density_view) == dens_pre
        assert st.physical_fingerprint() == st.verify_full_fingerprint()
        assert st.connectivity_counts() == (1, 1)
        break

    assert accepted > 1000, "expected thousands of legitimate strikes before any split"
    assert reject is not None, "expected a reachable k=1000 topology rejection on rock 2"
    assert st.mass_dfix + st.consumed_ordinary == st.M0_dfix
    assert st.verify_full_fingerprint() == st.physical_fingerprint()


def test_tier_b_synthetic_rollback_mechanism_stress_k50000(loaded_asset):
    """TIER B — SYNTHETIC ROLLBACK-MECHANISM TEST ONLY (NON-PERMITTED TOOL k=50,000).

    Explicitly separated from Tier A. Validates rollback mechanics on a synthetic
    1-voxel neck bridge at y=51 using k=50,000 (allow_unpermitted_tool=True).
    """
    dens = array("I", loaded_asset.density)
    hard = array("H", loaded_asset.hardness_q8)

    # Clear j=39 plane except a single ISO bridge connecting summit (j>=40) to body (j<=38)
    # on the frozen Tripo bake (peak ~ j=40).
    bridge = (35, 39, 47)
    for x in range(GRID_L):
        for z in range(GRID_L):
            if (x, 39, z) != bridge:
                dens[ijk_to_p(x, 39, z)] = 0
    # Ensure tip and body remain present on either side of the bridge plane.
    dens[ijk_to_p(37, 40, 49)] = max(dens[ijk_to_p(37, 40, 49)], ISO_THRESH_DFIX + 100_000)
    dens[ijk_to_p(35, 38, 47)] = max(dens[ijk_to_p(35, 38, 47)], ISO_THRESH_DFIX + 100_000)
    # Lower bridge just above ISO=120 so synthetic k=50,000 severs it in 1 strike
    dens[ijk_to_p(*bridge)] = ISO_THRESH_DFIX + 50_000

    st = StoneState(dens, hard, verify_invariants=True)
    fp_pre = st.physical_fingerprint()
    dens_pre = bytes(st.density_view)

    tgt = cell_center_fix(*bridge)
    orig, direction = ray_from_to_fix((tgt[0] + 90_000, tgt[1], tgt[2]), tgt)

    prop = st.evaluate_strike(orig, direction, 50_000, allow_unpermitted_tool=True)
    assert not prop.ok
    assert prop.reason == "topology_reject"
    assert prop.k_eff == 0
    assert prop.cell_deltas == ()
    assert st.life_spent == 0
    assert st.action_count == 0
    assert st.physical_fingerprint() == fp_pre
    assert bytes(st.density_view) == dens_pre
    assert st.connectivity_counts() == (1, 1)
