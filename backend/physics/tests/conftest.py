"""Shared fixtures and helpers for Dent Stage 1 physics core tests."""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

# Ensure backend/ is importable without touching backend/main.py
_BACKEND_DIR = Path(__file__).resolve().parents[2]
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from physics.asset import LoadedStoneAsset, load_stone_binary  # noqa: E402
from physics.constants import FIX, GRID_L, ORIGIN_FIX, SPAN_FIX  # noqa: E402
from physics.state import StoneState  # noqa: E402

ASSET_BIN_PATH = Path(__file__).resolve().parents[1] / "assets" / "dent_stone_v1.bin"
ASSET_MANIFEST_PATH = (
    Path(__file__).resolve().parents[1] / "assets" / "dent_stone_v1.manifest.json"
)
ARCHIVED_PROVISIONAL_BIN_PATH = (
    Path(__file__).resolve().parents[1]
    / "assets"
    / "archive"
    / "dent_stone_v1_stage1_provisional.bin"
)


def cell_center_fix(i: int, j: int, k: int) -> tuple[int, int, int]:
    """Exact world fixed-point coordinate near the center of voxel (i, j, k)."""
    return (
        ORIGIN_FIX + ((2 * i + 1) * SPAN_FIX) // (2 * GRID_L),
        ORIGIN_FIX + ((2 * j + 1) * SPAN_FIX) // (2 * GRID_L),
        ORIGIN_FIX + ((2 * k + 1) * SPAN_FIX) // (2 * GRID_L),
    )


def world_to_fix(x: float, y: float, z: float) -> tuple[int, int, int]:
    return (int(round(x * FIX)), int(round(y * FIX)), int(round(z * FIX)))


def ray_from_to_fix(
    origin_fix: tuple[int, int, int],
    target_fix: tuple[int, int, int],
) -> tuple[tuple[int, int, int], tuple[int, int, int]]:
    return (
        origin_fix,
        (
            target_fix[0] - origin_fix[0],
            target_fix[1] - origin_fix[1],
            target_fix[2] - origin_fix[2],
        ),
    )


@pytest.fixture(scope="session")
def loaded_asset() -> LoadedStoneAsset:
    return load_stone_binary(ASSET_BIN_PATH, verify_connectivity=True)


@pytest.fixture(scope="session")
def archived_provisional_asset() -> LoadedStoneAsset:
    """Stage 1 provisional rock with researched needle tip (pre-Tripo freeze)."""
    assert ARCHIVED_PROVISIONAL_BIN_PATH.is_file(), ARCHIVED_PROVISIONAL_BIN_PATH
    return load_stone_binary(ARCHIVED_PROVISIONAL_BIN_PATH, verify_connectivity=True)


@pytest.fixture
def fresh_stone(loaded_asset: LoadedStoneAsset) -> StoneState:
    return StoneState.from_asset(loaded_asset, verify_invariants=False)
