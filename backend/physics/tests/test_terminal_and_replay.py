"""Tests for terminal disposal separation, binary snapshots, compact deltas,
simulated mid-transaction DB failure rollback, and deterministic replay across
independent runs.
"""
from __future__ import annotations

import hashlib

import pytest

from physics.constants import L0_LIFETIME
from physics.state import StoneState, decode_deltas, encode_deltas

from .conftest import cell_center_fix, ray_from_to_fix, world_to_fix


def test_terminal_disposal_separate_from_ordinary_removal_and_exact_conservation(loaded_asset):
    """Section 5 Test 7: Finishing strike consumes remaining life, performs exact
    terminal disposal separately from ordinary removal, and subsequent strikes
    return reason='completed'.
    """
    # Start near exhaustion: 500 life units remaining
    # Track exact ordinary consumed mass consistent with M0_dfix
    st0 = StoneState.from_asset(loaded_asset, verify_invariants=False)
    # Apply 1 ordinary strike first so consumed_ordinary > 0
    orig, direction = ray_from_to_fix(world_to_fix(0.05, 0.05, 1.45), cell_center_fix(36, 36, 36))
    p_ord = st0.evaluate_strike(orig, direction, 1000)
    assert p_ord.ok
    st0.apply_proposal(p_ord)
    ordinary_before = st0.consumed_ordinary
    mass_before_finish = st0.mass_dfix

    # Construct near-exhaustion state with same mass + consumed_ordinary and life_spent = L0 - 500
    st = StoneState(
        density=st0._density,
        hardness_q8=loaded_asset.hardness_q8,
        L0=L0_LIFETIME,
        M0_dfix=loaded_asset.M0_dfix,
        q_base=loaded_asset.q_base_dfix,
        remainder=loaded_asset.remainder_dfix,
        life_spent=L0_LIFETIME - 500,
        action_count=123_456,
        consumed_ordinary=ordinary_before,
        terminal_disposal=0,
        completed=False,
        state_version=123_456,
        verify_invariants=True,
    )

    # Finishing strike with k=1000 -> k_eff == 500
    prop = st.evaluate_strike(orig, direction, 1000)
    assert prop.ok
    assert prop.reason == "terminal_disposal"
    assert prop.k_req == 1000
    assert prop.k_eff == 500
    assert prop.ordinary_removed_dfix == 0
    assert prop.terminal_disposal_dfix == mass_before_finish
    assert prop.removed_dfix == mass_before_finish
    assert prop.next_life_spent == L0_LIFETIME
    assert prop.next_completed is True

    # Non-mutating check before apply
    assert not st.completed
    assert st.mass_dfix == mass_before_finish

    st.apply_proposal(prop)
    assert st.completed is True
    assert st.life_spent == L0_LIFETIME
    assert st.life_remaining == 0
    assert st.action_count == 123_457
    assert st.mass_dfix == 0
    assert st.occupied_count == 0
    assert st.iso_count == 0
    assert st.consumed_ordinary == ordinary_before
    assert st.terminal_disposal == mass_before_finish
    assert st.consumed_ordinary + st.terminal_disposal == loaded_asset.M0_dfix
    assert st.physical_fingerprint() == hashlib.sha256(b"").hexdigest()
    assert st.verify_full_fingerprint() == st.physical_fingerprint()

    # Subsequent strike MUST return completed with zero mutation
    post = st.evaluate_strike(orig, direction, 1)
    assert not post.ok
    assert post.reason == "completed"
    assert post.k_eff == 0
    assert st.action_count == 123_457


def test_snapshot_and_delta_roundtrip_and_tamper_detection(loaded_asset):
    st = StoneState.from_asset(loaded_asset, verify_invariants=False)
    orig, direction = ray_from_to_fix(world_to_fix(0.05, 0.05, 1.45), cell_center_fix(36, 36, 36))
    prop = st.evaluate_strike(orig, direction, 1000)
    assert prop.ok

    # Compact binary delta round-trip
    raw_deltas = encode_deltas(prop.cell_deltas)
    decoded = decode_deltas(raw_deltas)
    assert decoded == prop.cell_deltas

    st.apply_proposal(prop)
    snap = st.export_snapshot()

    # Valid reload
    restored = StoneState.from_snapshot(snap, loaded_asset.hardness_q8, verify_invariants=True)
    assert restored.physical_fingerprint() == st.physical_fingerprint()
    assert restored.state_version == st.state_version
    assert restored.life_spent == st.life_spent
    assert restored.action_count == st.action_count
    assert restored.consumed_ordinary == st.consumed_ordinary
    assert restored.terminal_disposal == st.terminal_disposal
    assert restored.mass_dfix == st.mass_dfix

    # Tampered snapshot raises ValueError
    bad_snap = bytearray(snap)
    bad_snap[-5] ^= 0xFF
    with pytest.raises(ValueError, match="SHA-256"):
        StoneState.from_snapshot(bytes(bad_snap), loaded_asset.hardness_q8)


def test_deterministic_replay_100_mixed_strikes_and_simulated_commit_failure(
    archived_provisional_asset,
):
    """Section 5 Test 8: 100 mixed strikes (hits + misses + Tier A rejected split)
    with simulated mid-transaction DB failure (evaluate without apply) +
    mid-run snapshot replay -> bit-for-bit identical fingerprints across all runs.
    """
    # Needle-tip Tier A mix remains on the archived Stage 1 provisional rock.
    # (Frozen Tripo bake lacks that researched tip; see ASSET_FREEZE_RECORD.json.)
    loaded_asset = archived_provisional_asset

    # Build deterministic 100-strike mixed workload including:
    #   - 42 neck strikes at (19,42,36) (guarantees hitting real Tier A split reject!)
    #   - hits on central peak, foreground face, deep crevice, side ridge across k=1,100,1000
    #   - genuine misses
    neck_tgt = cell_center_fix(19, 42, 36)
    neck_ray = ray_from_to_fix((neck_tgt[0] - 80_000, neck_tgt[1] - 25_000, neck_tgt[2]), neck_tgt)
    peak_ray = ray_from_to_fix(world_to_fix(0.25, 1.45, 0.25), cell_center_fix(43, 53, 41))
    face_ray = ray_from_to_fix(world_to_fix(0.05, 0.05, 1.45), cell_center_fix(36, 36, 36))
    crev_ray = ray_from_to_fix(world_to_fix(-0.10, 0.15, 1.45), cell_center_fix(32, 40, 36))
    side_ray = ray_from_to_fix(world_to_fix(1.45, 0.05, 0.05), cell_center_fix(48, 36, 36))
    miss_ray = (world_to_fix(0.0, 0.95, 1.45), world_to_fix(0.0, 0.0, -1.0))

    strikes: list[tuple[tuple[int, int, int], tuple[int, int, int], int]] = []
    # 43 neck strikes (reaches real Tier A topology_reject around strike 42)
    for _ in range(43):
        strikes.append((neck_ray[0], neck_ray[1], 1000))
    # 57 mixed strikes across tools and misses -> total 100
    mix_pattern = [
        (peak_ray, 1),
        (face_ray, 100),
        (miss_ray, 1000),
        (crev_ray, 1000),
        (side_ray, 100),
        (face_ray, 1),
    ]
    for i in range(57):
        ray, k = mix_pattern[i % len(mix_pattern)]
        strikes.append((ray[0], ray[1], k))
    assert len(strikes) == 100

    # Run A: full run with mid-run snapshot at index 50 AND a simulated failed DB commit at index 60
    st_a = StoneState.from_asset(loaded_asset, verify_invariants=False)
    snap_50: bytes | None = None
    saw_miss = False
    saw_topo_reject = False
    accepted_log_after_50 = []

    for idx, (orig, direction, k) in enumerate(strikes):
        if idx == 50:
            snap_50 = st_a.export_snapshot()

        if idx == 60:
            # Simulate mid-transaction DB failure: evaluate succeeds, DB fails, DO NOT apply
            fp_before_fail = st_a.physical_fingerprint()
            ver_before_fail = st_a.state_version
            aborted = st_a.evaluate_strike(orig, direction, k)
            assert aborted.ok
            assert st_a.physical_fingerprint() == fp_before_fail
            assert st_a.state_version == ver_before_fail

        prop = st_a.evaluate_strike(orig, direction, k)
        if prop.ok:
            st_a.apply_proposal(prop)
            if idx >= 50:
                accepted_log_after_50.append((orig, direction, k))
        elif prop.reason == "miss":
            saw_miss = True
        elif prop.reason == "topology_reject":
            saw_topo_reject = True

    assert saw_miss and saw_topo_reject
    assert snap_50 is not None
    assert st_a.connectivity_counts() == (1, 1)
    assert st_a.mass_dfix + st_a.consumed_ordinary == st_a.M0_dfix
    assert st_a.verify_full_fingerprint() == st_a.physical_fingerprint()

    # Run B: completely independent full replay from canonical asset
    st_b = StoneState.from_asset(loaded_asset, verify_invariants=False)
    st_b.replay_strikes(strikes)
    assert st_b.physical_fingerprint() == st_a.physical_fingerprint()
    assert st_b.life_spent == st_a.life_spent
    assert st_b.action_count == st_a.action_count
    assert st_b.mass_dfix == st_a.mass_dfix
    assert st_b.consumed_ordinary == st_a.consumed_ordinary

    # Run C: crash recovery from snapshot at strike 50 + replay strikes 50..99
    st_c = StoneState.from_snapshot(snap_50, loaded_asset.hardness_q8, verify_invariants=True)
    st_c.replay_strikes(strikes[50:])
    assert st_c.physical_fingerprint() == st_a.physical_fingerprint()
    assert st_c.state_version == st_a.state_version
    assert st_c.life_spent == st_a.life_spent
    assert st_c.action_count == st_a.action_count
    assert st_c.mass_dfix == st_a.mass_dfix
    assert st_c.verify_full_fingerprint() == st_a.physical_fingerprint()
