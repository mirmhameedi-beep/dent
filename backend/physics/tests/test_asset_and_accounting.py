"""Tests for provisional binary asset integrity, no-pickle runtime guard,
accounting constants, and permitted tool validation.
"""
from __future__ import annotations

import ast
import json
from pathlib import Path

import pytest

from physics.asset import AssetIntegrityError, load_stone_binary
from physics.constants import (
    ASSET_FORMAT_VERSION,
    ASSET_HEADER_SIZE,
    EXPECTED_FINGERPRINT_HEX,
    EXPECTED_ISO_COUNT,
    EXPECTED_M0_DFIX,
    EXPECTED_OCCUPIED_COUNT,
    EXPECTED_Q_BASE_DFIX,
    EXPECTED_REMAINDER_DFIX,
    EXPECTED_SUB_ISO_COUNT,
    GRID_L,
    L0_LIFETIME,
    PERMITTED_TOOLS,
)
from physics.fixed_math import compute_allowance_dfix
from physics.state import StoneState

from .conftest import ASSET_BIN_PATH, ASSET_MANIFEST_PATH, cell_center_fix, ray_from_to_fix


def test_provisional_binary_asset_verification(loaded_asset):
    assert loaded_asset.format_version == ASSET_FORMAT_VERSION
    assert loaded_asset.L == GRID_L
    assert loaded_asset.occupied_count == EXPECTED_OCCUPIED_COUNT
    assert loaded_asset.iso_count == EXPECTED_ISO_COUNT
    assert loaded_asset.sub_iso_count == EXPECTED_SUB_ISO_COUNT
    assert loaded_asset.M0_dfix == EXPECTED_M0_DFIX
    assert loaded_asset.L0 == L0_LIFETIME
    assert loaded_asset.q_base_dfix == EXPECTED_Q_BASE_DFIX
    assert loaded_asset.remainder_dfix == EXPECTED_REMAINDER_DFIX
    assert loaded_asset.q_base_dfix * loaded_asset.L0 + loaded_asset.remainder_dfix == loaded_asset.M0_dfix
    assert loaded_asset.physical_fingerprint == EXPECTED_FINGERPRINT_HEX

    # Binary file SHA-256 is distinct from physical-state fingerprint and matches manifest
    manifest = json.loads(ASSET_MANIFEST_PATH.read_text(encoding="utf-8"))
    assert loaded_asset.binary_file_sha256 == manifest["binary_file_sha256"]
    assert loaded_asset.binary_file_sha256 != loaded_asset.physical_fingerprint
    assert loaded_asset.payload_sha256 == manifest["payload_sha256"]

    # Provenance and provisional approval boundary metadata recorded inside binary
    assert loaded_asset.metadata["asset_status"] == "PROVISIONAL_STAGE1_TEST_ASSET_NOT_FROZEN"
    assert loaded_asset.metadata["format_version"] == ASSET_FORMAT_VERSION
    assert loaded_asset.metadata["candidate_name"] == "approved_original_rock_v2_final_check_72"

    # Full hydration + topology check
    st = StoneState.from_asset(loaded_asset, verify_invariants=True)
    assert st.physical_fingerprint() == EXPECTED_FINGERPRINT_HEX
    assert st.verify_full_fingerprint() == EXPECTED_FINGERPRINT_HEX
    assert st.connectivity_counts() == (1, 1)


def test_binary_asset_tamper_detection(tmp_path: Path):
    original = ASSET_BIN_PATH.read_bytes()

    # Flip 1 byte in magic header
    bad_magic = bytearray(original)
    bad_magic[0] ^= 0x01
    p1 = tmp_path / "bad_magic.bin"
    p1.write_bytes(bad_magic)
    with pytest.raises(AssetIntegrityError):
        load_stone_binary(p1)

    # Flip 1 byte in Payload 1 (density)
    bad_p1 = bytearray(original)
    bad_p1[ASSET_HEADER_SIZE + 100] ^= 0x01
    p2 = tmp_path / "bad_p1.bin"
    p2.write_bytes(bad_p1)
    with pytest.raises(AssetIntegrityError):
        load_stone_binary(p2)

    # Flip 1 byte in Payload 2 (hardness LUT)
    bad_p2 = bytearray(original)
    bad_p2[ASSET_HEADER_SIZE + EXPECTED_OCCUPIED_COUNT * 8 + 50] ^= 0x01
    p3 = tmp_path / "bad_p2.bin"
    p3.write_bytes(bad_p2)
    with pytest.raises(AssetIntegrityError):
        load_stone_binary(p3)

    # Flip 1 byte in trailing provenance metadata
    bad_meta = bytearray(original)
    bad_meta[-2] ^= 0x01
    p4 = tmp_path / "bad_meta.bin"
    p4.write_bytes(bad_meta)
    with pytest.raises(AssetIntegrityError):
        load_stone_binary(p4)


def test_runtime_never_imports_pickle():
    physics_dir = Path(__file__).resolve().parents[1]
    runtime_files = [
        p for p in physics_dir.glob("*.py")
    ]
    assert len(runtime_files) >= 7
    for py_file in runtime_files:
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name != "pickle", f"Runtime module {py_file.name} imports pickle!"
            elif isinstance(node, ast.ImportFrom):
                assert node.module != "pickle", f"Runtime module {py_file.name} imports from pickle!"


def test_euclidean_allowance_boundary_exact():
    q = EXPECTED_Q_BASE_DFIX
    rem = EXPECTED_REMAINDER_DFIX
    L0 = L0_LIFETIME

    # Before remainder boundary: +1 dfix per unit
    assert compute_allowance_dfix(0, 1, q, rem) == q + 1
    assert compute_allowance_dfix(0, 1000, q, rem) == 1000 * (q + 1)

    # Straddling remainder boundary: exact split
    assert compute_allowance_dfix(rem - 3, 10, q, rem) == 10 * q + 3

    # After remainder boundary: q_base per unit
    assert compute_allowance_dfix(rem, 1, q, rem) == q
    assert compute_allowance_dfix(rem, 1000, q, rem) == 1000 * q

    # Total across entire L0 == M0 exactly
    total = compute_allowance_dfix(0, rem, q, rem) + compute_allowance_dfix(rem, L0 - rem, q, rem)
    assert total == EXPECTED_M0_DFIX


@pytest.mark.parametrize("bad_k", [-10, 0, 2, 10, 50, 999, 1001, 50_000])
def test_unpermitted_tools_rejected_cleanly(fresh_stone: StoneState, bad_k: int):
    fp0 = fresh_stone.physical_fingerprint()
    target = cell_center_fix(36, 36, 36)
    origin, direction = ray_from_to_fix((target[0], target[1], target[2] + 120_000), target)
    prop = fresh_stone.evaluate_strike(origin, direction, bad_k)
    assert not prop.ok
    assert prop.reason == "invalid_tool"
    assert prop.k_eff == 0
    assert fresh_stone.life_spent == 0
    assert fresh_stone.action_count == 0
    assert fresh_stone.physical_fingerprint() == fp0
    assert PERMITTED_TOOLS == (1, 100, 1000)
