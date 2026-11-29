"""Tests for dirty/versioned physical-state fingerprint caching and pure-Python fallback.

These tests run both with and without the compiled Cython _fast_core extension.
"""
from __future__ import annotations

import pytest

from physics.asset import compute_physical_fingerprint
from physics.state import StoneState

from .conftest import cell_center_fix, ray_from_to_fix, world_to_fix


def test_dirty_versioned_fingerprint_lifecycle(loaded_asset):
    st = StoneState.from_asset(loaded_asset, verify_invariants=False)
    assert st.fingerprint_dirty is False
    fp0, v0 = st.physical_fingerprint_with_version()
    assert v0 == 0
    assert fp0 == loaded_asset.physical_fingerprint

    # Miss leaves dirty flag False and state_version 0
    miss_o, miss_d = world_to_fix(0.0, 0.95, 1.45), world_to_fix(0.0, 0.0, -1.0)
    pmiss = st.evaluate_strike(miss_o, miss_d, 1000)
    assert not pmiss.ok and pmiss.reason == "miss"
    assert st.fingerprint_dirty is False
    assert st.state_version == 0

    # Accepted strike with default compute_fingerprint=False defers full-grid SHA-256
    orig, direction = ray_from_to_fix(world_to_fix(0.05, 0.05, 1.45), cell_center_fix(36, 36, 36))
    p1 = st.evaluate_strike(orig, direction, 1000)
    assert p1.ok
    assert p1.fingerprint_after is None
    assert p1.fingerprint_version is None

    st.apply_proposal(p1)
    assert st.state_version == 1
    assert st.fingerprint_dirty is True

    # Explicit fingerprint request calculates exact canonical SHA-256 at state_version=1
    fp1, v1 = st.physical_fingerprint_with_version()
    assert v1 == 1
    assert st.fingerprint_dirty is False
    assert fp1 == compute_physical_fingerprint(st.density_view, use_fast_core=False)
    assert fp1 != fp0

    # Cached call returns identical value without recomputing
    fp1_cached, v1_cached = st.physical_fingerprint_with_version()
    assert (fp1_cached, v1_cached) == (fp1, 1)

    # Explicit compute_fingerprint=True on evaluate_strike populates cache cleanly on apply
    p2 = st.evaluate_strike(orig, direction, 100, compute_fingerprint=True)
    assert p2.ok
    assert p2.fingerprint_version == 2
    assert p2.fingerprint_after is not None
    st.apply_proposal(p2)
    assert st.state_version == 2
    assert st.fingerprint_dirty is False
    assert st.physical_fingerprint() == p2.fingerprint_after
    assert st.verify_full_fingerprint() == p2.fingerprint_after


def test_snapshot_always_verifies_canonical_fingerprint_even_when_dirty(loaded_asset):
    st = StoneState.from_asset(loaded_asset, verify_invariants=False)
    orig, direction = ray_from_to_fix(world_to_fix(0.25, 1.45, 0.25), cell_center_fix(43, 53, 41))
    p1 = st.evaluate_strike(orig, direction, 100)
    st.apply_proposal(p1)
    assert st.fingerprint_dirty is True

    # export_snapshot must compute the exact canonical physical-state SHA-256
    snap_bytes = st.export_snapshot()
    assert isinstance(snap_bytes, bytes)
    assert st.fingerprint_dirty is False
    expected_fp = compute_physical_fingerprint(st.density_view, use_fast_core=False)
    assert st.physical_fingerprint() == expected_fp

    # Restoring from snapshot verifies full physical-state fingerprint
    restored = StoneState.from_snapshot(snap_bytes, loaded_asset.hardness_q8, verify_invariants=True)
    assert restored.state_version == 1
    assert restored.fingerprint_dirty is False
    assert restored.physical_fingerprint() == expected_fp

    # Corrupted snapshot payload must be rejected
    tampered = bytearray(snap_bytes)
    tampered[-1] ^= 0xFF
    with pytest.raises(ValueError):
        StoneState.from_snapshot(bytes(tampered), loaded_asset.hardness_q8, verify_invariants=True)


def test_pure_python_fallback_explicit(loaded_asset):
    st_py = StoneState.from_asset(loaded_asset, verify_invariants=False, use_fast_core=False)
    assert st_py.using_fast_core is False
    orig, direction = ray_from_to_fix(world_to_fix(0.05, 0.05, 1.45), cell_center_fix(36, 36, 36))
    prop = st_py.evaluate_strike(orig, direction, 1000)
    assert prop.ok
    st_py.apply_proposal(prop)
    fp, ver = st_py.physical_fingerprint_with_version()
    assert ver == 1
    assert fp == st_py.verify_full_fingerprint()
