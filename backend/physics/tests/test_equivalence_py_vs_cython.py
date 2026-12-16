"""Cross-implementation bit-for-bit equivalence tests: Pure Python vs Cython _fast_core.

Verifies exact equality of:
  - StrikeProposal fields (ok, reason, detail, k_req, k_eff, allowance, removed,
    ordinary_removed, terminal_disposal, hit_point_fix, normal_fix, candidate_count,
    detached_swept_p, used_global_connectivity_fallback)
  - Cell deltas (exact p, old_density, new_density in identical order)
  - Life & mass accounting (life_spent, action_count, mass_dfix, consumed_ordinary,
    terminal_disposal, occupied_count, iso_count)
  - Rejection reasons & bit-for-bit unchanged state
  - Canonical physical-state SHA-256 fingerprints when explicitly calculated

Covers:
  - k = 1, 100, 1,000 across canonical target zones
  - Genuine misses
  - Tier A (reachable permitted tools) & Tier B (synthetic k=50,000) topology rejections
  - AA-shell erosion & water-filling
  - Detached sub-ISO Case A & Case B
  - Terminal disposal
  - Deterministic 100-strike mixed replay + snapshot round-trip
  - Dirty/versioned fingerprint caching consistency
"""
from __future__ import annotations

from array import array

import pytest

from physics.asset import compute_physical_fingerprint, load_stone_binary
from physics.carving import HAS_FAST_CORE
from physics.constants import (
    DFIX,
    GRID_L,
    GRID_N,
    ISO_THRESH_DFIX,
    L0_LIFETIME,
    ijk_to_p,
)
from physics.state import StoneState, StrikeProposal

from .conftest import ASSET_BIN_PATH, cell_center_fix, ray_from_to_fix, world_to_fix

pytestmark = pytest.mark.skipif(
    not HAS_FAST_CORE,
    reason="Cython _fast_core extension not compiled in this environment",
)


def _assert_proposals_identical(p_py: StrikeProposal, p_cy: StrikeProposal) -> None:
    assert p_cy.ok == p_py.ok
    assert p_cy.reason == p_py.reason
    assert p_cy.detail == p_py.detail
    assert p_cy.k_req == p_py.k_req
    assert p_cy.k_eff == p_py.k_eff
    assert p_cy.allowance_dfix == p_py.allowance_dfix
    assert p_cy.removed_dfix == p_py.removed_dfix
    assert p_cy.ordinary_removed_dfix == p_py.ordinary_removed_dfix
    assert p_cy.terminal_disposal_dfix == p_py.terminal_disposal_dfix
    assert p_cy.base_state_version == p_py.base_state_version
    assert p_cy.next_state_version == p_py.next_state_version
    assert p_cy.next_life_spent == p_py.next_life_spent
    assert p_cy.next_action_count == p_py.next_action_count
    assert p_cy.next_completed == p_py.next_completed
    assert p_cy.hit_point_fix == p_py.hit_point_fix
    assert p_cy.normal_fix == p_py.normal_fix
    assert p_cy.hit_node_cell == p_py.hit_node_cell
    assert p_cy.detached_swept_p == p_py.detached_swept_p
    assert p_cy.candidate_count == p_py.candidate_count
    assert p_cy.used_global_connectivity_fallback == p_py.used_global_connectivity_fallback
    assert p_cy.cell_deltas == p_py.cell_deltas
    assert p_cy.fingerprint_after == p_py.fingerprint_after
    assert p_cy.fingerprint_version == p_py.fingerprint_version


def _assert_states_identical(s_py: StoneState, s_cy: StoneState) -> None:
    assert s_cy.state_version == s_py.state_version
    assert s_cy.life_spent == s_py.life_spent
    assert s_cy.action_count == s_py.action_count
    assert s_cy.mass_dfix == s_py.mass_dfix
    assert s_cy.consumed_ordinary == s_py.consumed_ordinary
    assert s_cy.terminal_disposal == s_py.terminal_disposal
    assert s_cy.occupied_count == s_py.occupied_count
    assert s_cy.iso_count == s_py.iso_count
    assert s_cy.completed == s_py.completed
    assert bytes(s_cy.density_view) == bytes(s_py.density_view)
    fp_py, v_py = s_py.physical_fingerprint_with_version()
    fp_cy, v_cy = s_cy.physical_fingerprint_with_version()
    assert v_cy == v_py == s_cy.state_version
    assert fp_cy == fp_py
    assert s_cy.verify_full_fingerprint() == fp_py


def test_asset_load_and_fingerprint_equivalence():
    a_py = load_stone_binary(ASSET_BIN_PATH, verify_connectivity=True, use_fast_core=False)
    a_cy = load_stone_binary(ASSET_BIN_PATH, verify_connectivity=True, use_fast_core=True)

    assert a_cy.physical_fingerprint == a_py.physical_fingerprint
    assert a_cy.payload_sha256 == a_py.payload_sha256
    assert a_cy.binary_file_sha256 == a_py.binary_file_sha256
    assert a_cy.M0_dfix == a_py.M0_dfix
    assert a_cy.occupied_count == a_py.occupied_count
    assert a_cy.iso_count == a_py.iso_count
    assert bytes(a_cy.density) == bytes(a_py.density)
    assert bytes(a_cy.hardness_q8) == bytes(a_py.hardness_q8)
    assert compute_physical_fingerprint(a_cy.density, use_fast_core=True) == (
        compute_physical_fingerprint(a_py.density, use_fast_core=False)
    )


@pytest.mark.parametrize("k_tool", [1, 100, 1000])
def test_normal_strikes_and_aa_shell_equivalence(loaded_asset, k_tool: int):
    s_py = StoneState.from_asset(loaded_asset, verify_invariants=False, use_fast_core=False)
    s_cy = StoneState.from_asset(loaded_asset, verify_invariants=False, use_fast_core=True)
    assert not s_py.using_fast_core
    assert s_cy.using_fast_core

    rays = [
        ray_from_to_fix(world_to_fix(0.05, 1.45, 0.35), cell_center_fix(37, 40, 49)),
        ray_from_to_fix(world_to_fix(0.05, 0.05, 1.45), cell_center_fix(36, 36, 36)),
        ray_from_to_fix(world_to_fix(0.0, 0.10, 1.45), cell_center_fix(34, 17, 36)),
        ray_from_to_fix(world_to_fix(1.45, 0.05, 0.05), cell_center_fix(54, 17, 36)),
    ]
    for orig, direction in rays:
        p_py = s_py.evaluate_strike(orig, direction, k_tool, compute_fingerprint=False)
        p_cy = s_cy.evaluate_strike(orig, direction, k_tool, compute_fingerprint=False)
        _assert_proposals_identical(p_py, p_cy)
        assert p_py.ok
        s_py.apply_proposal(p_py)
        s_cy.apply_proposal(p_cy)
        assert s_py.fingerprint_dirty and s_cy.fingerprint_dirty

    _assert_states_identical(s_py, s_cy)


def test_misses_equivalence(loaded_asset):
    s_py = StoneState.from_asset(loaded_asset, verify_invariants=False, use_fast_core=False)
    s_cy = StoneState.from_asset(loaded_asset, verify_invariants=False, use_fast_core=True)
    misses = [
        (world_to_fix(0.0, 0.95, 1.45), world_to_fix(0.0, 0.0, -1.0)),
        (world_to_fix(-0.95, 0.85, 1.45), world_to_fix(0.0, 0.0, -1.0)),
        (world_to_fix(0.0, -0.95, 1.45), world_to_fix(0.0, 0.0, -1.0)),
    ]
    for orig, d in misses:
        p_py = s_py.evaluate_strike(orig, d, 1000)
        p_cy = s_cy.evaluate_strike(orig, d, 1000)
        _assert_proposals_identical(p_py, p_cy)
        assert not p_py.ok and p_py.reason == "miss"
    _assert_states_identical(s_py, s_cy)


def test_tier_a_and_tier_b_topology_rejection_equivalence(
    archived_provisional_asset, loaded_asset
):
    # Tier A: reachable permitted-tool split on the archived Stage 1 needle tip.
    # Frozen Tripo rock 2 is chunky / not tip-prone (see test_topology_rejection.py);
    # coordinates (19,42,36) are researched against the archived provisional asset.
    s_py = StoneState.from_asset(
        archived_provisional_asset, verify_invariants=False, use_fast_core=False
    )
    s_cy = StoneState.from_asset(
        archived_provisional_asset, verify_invariants=False, use_fast_core=True
    )

    target = cell_center_fix(19, 42, 36)
    orig, d = ray_from_to_fix((target[0] - 80_000, target[1] - 25_000, target[2]), target)

    rejected = False
    for _ in range(100):
        p_py = s_py.evaluate_strike(orig, d, 1000)
        p_cy = s_cy.evaluate_strike(orig, d, 1000)
        _assert_proposals_identical(p_py, p_cy)
        if p_py.ok:
            s_py.apply_proposal(p_py)
            s_cy.apply_proposal(p_cy)
        else:
            assert p_py.reason == "topology_reject"
            rejected = True
            break
    assert rejected
    _assert_states_identical(s_py, s_cy)

    # Tier B: synthetic k=50,000 rollback on frozen Tripo rock 2 (same neck as
    # test_topology_rejection.test_tier_b_synthetic_rollback_mechanism_stress_k50000).
    dens = array("I", loaded_asset.density)
    hard = array("H", loaded_asset.hardness_q8)
    bridge = (35, 39, 47)
    for x in range(GRID_L):
        for z in range(GRID_L):
            if (x, 39, z) != bridge:
                dens[ijk_to_p(x, 39, z)] = 0
    dens[ijk_to_p(37, 40, 49)] = max(dens[ijk_to_p(37, 40, 49)], ISO_THRESH_DFIX + 100_000)
    dens[ijk_to_p(35, 38, 47)] = max(dens[ijk_to_p(35, 38, 47)], ISO_THRESH_DFIX + 100_000)
    dens[ijk_to_p(*bridge)] = ISO_THRESH_DFIX + 50_000

    b_py = StoneState(dens, hard, verify_invariants=True, use_fast_core=False)
    b_cy = StoneState(dens, hard, verify_invariants=True, use_fast_core=True)
    bt = cell_center_fix(*bridge)
    bo, bd = ray_from_to_fix((bt[0] + 90_000, bt[1], bt[2]), bt)
    pb_py = b_py.evaluate_strike(bo, bd, 50_000, allow_unpermitted_tool=True)
    pb_cy = b_cy.evaluate_strike(bo, bd, 50_000, allow_unpermitted_tool=True)
    _assert_proposals_identical(pb_py, pb_cy)
    assert not pb_py.ok and pb_py.reason == "topology_reject"
    _assert_states_identical(b_py, b_cy)


@pytest.mark.parametrize(
    "case_label,whisker_dens,expect_ok",
    [
        ("case_a_sweep", [1_000, 1_500, 2_000], True),
        ("case_b_reject", [1_000_000, 1_000_000, 1_000_000, 1_000_000], False),
    ],
)
def test_detached_sub_iso_case_a_and_case_b_equivalence(
    case_label: str,
    whisker_dens: list[int],
    expect_ok: bool,
):
    density = array("I", [0]) * GRID_N
    hardness = array("H", [256]) * GRID_N
    for i in range(33, 40):
        for j in range(33, 40):
            for k in range(33, 40):
                density[ijk_to_p(i, j, k)] = 160 * DFIX
    density[ijk_to_p(36, 36, 40)] = 500
    for idx, wd in enumerate(whisker_dens):
        density[ijk_to_p(36, 36, 41 + idx)] = wd
    density[ijk_to_p(36, 36, 32)] = 50_000

    s_py = StoneState(density, hardness, L0=10_000, verify_invariants=True, use_fast_core=False)
    s_cy = StoneState(density, hardness, L0=10_000, verify_invariants=True, use_fast_core=True)

    tgt = cell_center_fix(36, 36, 39)
    orig, d = ray_from_to_fix((tgt[0], tgt[1], tgt[2] + 90_000), tgt)

    p_py = s_py.evaluate_strike(orig, d, 1)
    p_cy = s_cy.evaluate_strike(orig, d, 1)
    _assert_proposals_identical(p_py, p_cy)
    assert p_py.ok is expect_ok
    if expect_ok:
        assert len(p_py.detached_swept_p) >= 1
        s_py.apply_proposal(p_py)
        s_cy.apply_proposal(p_cy)
    _assert_states_identical(s_py, s_cy)


def test_terminal_disposal_equivalence(loaded_asset):
    s_py = StoneState(
        density=loaded_asset.density,
        hardness_q8=loaded_asset.hardness_q8,
        L0=L0_LIFETIME,
        M0_dfix=loaded_asset.M0_dfix,
        q_base=loaded_asset.q_base_dfix,
        remainder=loaded_asset.remainder_dfix,
        life_spent=L0_LIFETIME - 500,
        action_count=100,
        consumed_ordinary=0,
        terminal_disposal=0,
        completed=False,
        state_version=100,
        verify_invariants=False,
        use_fast_core=False,
    )
    s_cy = StoneState(
        density=loaded_asset.density,
        hardness_q8=loaded_asset.hardness_q8,
        L0=L0_LIFETIME,
        M0_dfix=loaded_asset.M0_dfix,
        q_base=loaded_asset.q_base_dfix,
        remainder=loaded_asset.remainder_dfix,
        life_spent=L0_LIFETIME - 500,
        action_count=100,
        consumed_ordinary=0,
        terminal_disposal=0,
        completed=False,
        state_version=100,
        verify_invariants=False,
        use_fast_core=True,
    )
    orig, d = ray_from_to_fix(world_to_fix(0.05, 0.05, 1.45), cell_center_fix(36, 36, 36))
    p_py = s_py.evaluate_strike(orig, d, 1000, compute_fingerprint=True)
    p_cy = s_cy.evaluate_strike(orig, d, 1000, compute_fingerprint=True)
    _assert_proposals_identical(p_py, p_cy)
    assert p_py.ok and p_py.reason == "terminal_disposal"
    s_py.apply_proposal(p_py)
    s_cy.apply_proposal(p_cy)
    _assert_states_identical(s_py, s_cy)


def test_deterministic_100_strike_replay_equivalence(loaded_asset):
    neck_tgt = cell_center_fix(19, 42, 36)
    neck_ray = ray_from_to_fix((neck_tgt[0] - 80_000, neck_tgt[1] - 25_000, neck_tgt[2]), neck_tgt)
    peak_ray = ray_from_to_fix(world_to_fix(0.05, 1.45, 0.35), cell_center_fix(37, 40, 49))
    face_ray = ray_from_to_fix(world_to_fix(0.05, 0.05, 1.45), cell_center_fix(36, 36, 36))
    crev_ray = ray_from_to_fix(world_to_fix(0.0, 0.10, 1.45), cell_center_fix(34, 17, 36))
    side_ray = ray_from_to_fix(world_to_fix(1.45, 0.05, 0.05), cell_center_fix(54, 17, 36))
    miss_ray = (world_to_fix(0.0, 0.95, 1.45), world_to_fix(0.0, 0.0, -1.0))

    strikes = [(neck_ray[0], neck_ray[1], 1000) for _ in range(43)]
    mix = [
        (peak_ray, 1),
        (face_ray, 100),
        (miss_ray, 1000),
        (crev_ray, 1000),
        (side_ray, 100),
        (face_ray, 1),
    ]
    for i in range(57):
        r, k = mix[i % len(mix)]
        strikes.append((r[0], r[1], k))
    assert len(strikes) == 100

    s_py = StoneState.from_asset(loaded_asset, verify_invariants=False, use_fast_core=False)
    s_cy = StoneState.from_asset(loaded_asset, verify_invariants=False, use_fast_core=True)

    props_py = s_py.replay_strikes(strikes, compute_fingerprint=False)
    props_cy = s_cy.replay_strikes(strikes, compute_fingerprint=False)
    assert len(props_py) == len(props_cy) == 100
    for p_py, p_cy in zip(props_py, props_cy):
        _assert_proposals_identical(p_py, p_cy)

    _assert_states_identical(s_py, s_cy)

    # Snapshot cross-load equivalence (export from Cython, load in Python and vice versa)
    snap_cy = s_cy.export_snapshot()
    snap_py = s_py.export_snapshot()
    assert snap_cy == snap_py
    restored_py = StoneState.from_snapshot(snap_cy, loaded_asset.hardness_q8, use_fast_core=False)
    restored_cy = StoneState.from_snapshot(snap_py, loaded_asset.hardness_q8, use_fast_core=True)
    _assert_states_identical(restored_py, restored_cy)
