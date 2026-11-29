"""Two-tier topology-rejection tests per STAGE1_ENGINEERING_DESIGN.md Section 5 Test 6:

  - Tier A (Reachable Permitted-Tool Test): Starting from the unmodified canonical
    provisional rock dent_stone_v1.bin (aab34781...20) with ZERO synthetic edits,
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

from array import array

from physics.constants import (
    DFIX,
    EXPECTED_FINGERPRINT_HEX,
    GRID_L,
    ISO_THRESH_DFIX,
    ijk_to_p,
)
from physics.state import StoneState

from .conftest import cell_center_fix, ray_from_to_fix


def test_tier_a_reachable_topology_rejection_permitted_tools_only(loaded_asset):
    """Tier A acceptance test using ONLY permitted tools k in {1, 100, 1000}
    from the canonical initial rock (zero synthetic grid edits).
    """
    st = StoneState.from_asset(loaded_asset, verify_invariants=False)
    assert st.physical_fingerprint() == EXPECTED_FINGERPRINT_HEX

    # Deterministic sequence targeting the natural neck (19, 43, 36) directly
    # beneath the natural 1-neighbor ISO tip (19, 44, 36) from outside (-X, slightly below).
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


def test_tier_b_synthetic_rollback_mechanism_stress_k50000(loaded_asset):
    """TIER B — SYNTHETIC ROLLBACK-MECHANISM TEST ONLY (NON-PERMITTED TOOL k=50,000).

    Explicitly separated from Tier A. Validates rollback mechanics on a synthetic
    1-voxel neck bridge at y=51 using k=50,000 (allow_unpermitted_tool=True).
    """
    dens = array("I", loaded_asset.density)
    hard = array("H", loaded_asset.hardness_q8)

    # Clear y=51 plane except single ISO bridge cell (43, 51, 41) connecting summit
    # cap y>=52 to main body y<=50
    bridge = (43, 51, 41)
    for x in range(GRID_L):
        for z in range(GRID_L):
            if (x, 51, z) != bridge:
                dens[ijk_to_p(x, 51, z)] = 0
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
