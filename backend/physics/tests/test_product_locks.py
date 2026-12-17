"""Fail-closed tests for founder product locks D3–D8.

If any lock is flipped in ``physics/product_locks.py`` (or a parallel default
is introduced that disagrees), these tests fail. That is intentional.
"""
from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

from persistence.contracts import PERMANENT_UUID_RETENTION
from physics.constants import GRID_L, L0_LIFETIME
from physics.fixed_math import production_mass_cap_dfix
from physics.product_locks import (
    D3_PERMANENT_UUID_RETENTION,
    D4_GRID_L,
    D5_GRAINED_LATTICE_ENABLED,
    D6_CAP_SAFETY_MARGIN_PERCENT,
    D7_FRAGMENT_VANISH_ONLY_AT_ZERO_MASS,
    D7_FRAGMENTS_HITTABLE,
    D8_ADAPTIVE_TARGETING_ENABLED,
    apply_cap_safety_margin,
)
from physics.state import StoneState

from .conftest import cell_center_fix, ray_from_to_fix, world_to_fix

PHYSICS_DIR = Path(__file__).resolve().parents[1]
BACKEND_DIR = PHYSICS_DIR.parent
PERSISTENCE_DIR = BACKEND_DIR / "persistence"


def test_d3_permanent_uuid_retention_locked_on():
    assert D3_PERMANENT_UUID_RETENTION is True
    assert PERMANENT_UUID_RETENTION is True
    assert PERMANENT_UUID_RETENTION is D3_PERMANENT_UUID_RETENTION


def test_d3_product_path_never_deletes_idempotency_rows():
    """D3: compact may tombstone; product code must not DELETE strike_idempotency.

    Staging-only reset (``staging_api._delete_durable_stone``) may wipe a
    disposable staging stone when ``DENT_STAGING_ALLOW_RESET=1``. That file is
    allowlisted below and must never be enabled for production cutover.
    ``backend/persistence/`` has no DELETE allowlist.
    """
    literal = re.compile(r"DELETE\s+FROM\s+strike_idempotency", re.IGNORECASE)
    # Staging-only escape hatch (not the production durable store path).
    allowlisted_backend_files = {"staging_api.py"}
    offenders: list[str] = []

    # Persistence package: zero tolerance (literal or dynamic table DELETE).
    for py in PERSISTENCE_DIR.rglob("*.py"):
        if "tests" in py.parts:
            continue
        text = py.read_text(encoding="utf-8")
        if literal.search(text):
            offenders.append(str(py.relative_to(BACKEND_DIR)))
            continue
        if "strike_idempotency" in text and re.search(
            r"DELETE\s+FROM", text, flags=re.IGNORECASE
        ):
            # Dynamic ``DELETE FROM {table}`` that can target strike_idempotency.
            if "strike_idempotency" in text and "DELETE FROM" in text:
                # Only flag if the name appears in a deletion table list / f-string loop.
                if re.search(
                    r"strike_idempotency[\s\S]{0,240}?DELETE\s+FROM|DELETE\s+FROM[\s\S]{0,240}?strike_idempotency",
                    text,
                    flags=re.IGNORECASE,
                ):
                    offenders.append(str(py.relative_to(BACKEND_DIR)))

    # Rest of backend: literal DELETE forbidden except allowlisted staging reset.
    for py in BACKEND_DIR.rglob("*.py"):
        if "tests" in py.parts or PERSISTENCE_DIR in py.parents:
            continue
        if py.name in allowlisted_backend_files and py.parent == BACKEND_DIR:
            continue
        text = py.read_text(encoding="utf-8")
        if literal.search(text):
            offenders.append(str(py.relative_to(BACKEND_DIR)))
    assert offenders == [], f"D3 lock: forbidden DELETE on strike_idempotency in {offenders}"


def test_d4_grid_l_locked_to_72(loaded_asset):
    assert D4_GRID_L == 72
    assert GRID_L == 72
    assert GRID_L == D4_GRID_L
    assert loaded_asset.L == 72
    st = StoneState.from_asset(loaded_asset, verify_invariants=True)
    assert st.L == 72


def test_d5_grained_lattice_locked_off():
    assert D5_GRAINED_LATTICE_ENABLED is False
    banned = ("grain_factor", "grain_id", "grained_lattice", "GRAINED_LATTICE_ENABLED = True")
    offenders: list[str] = []
    for py in PHYSICS_DIR.glob("*.py"):
        if py.name == "product_locks.py":
            continue
        text = py.read_text(encoding="utf-8")
        for token in banned:
            if token in text:
                offenders.append(f"{py.name}:{token}")
    assert offenders == [], f"D5 lock: grain lattice tokens in product physics: {offenders}"


def test_d6_cap_safety_margin_locked_12_percent():
    assert D6_CAP_SAFETY_MARGIN_PERCENT == 12
    # floor(10000 * 100 / 112) == 8928
    assert apply_cap_safety_margin(10_000) == 8928
    assert production_mass_cap_dfix(10_000) == 8928
    assert apply_cap_safety_margin(112) == 100
    # Margin must shrink the budget (never amplify).
    for nominal in (1, 17, 1_000, 1_000_000):
        capped = apply_cap_safety_margin(nominal)
        assert 0 <= capped <= nominal
        assert capped == (nominal * 100) // (100 + 12)


def test_d7_fragments_hittable_vanish_only_at_zero_mass():
    assert D7_FRAGMENTS_HITTABLE is True
    assert D7_FRAGMENT_VANISH_ONLY_AT_ZERO_MASS is True
    banned = (
        "fragment_ttl",
        "despawn_timeout",
        "magic_despawn",
        "auto_despawn",
        "FRAGMENT_VANISH_ONLY_AT_ZERO_MASS = False",
        "FRAGMENTS_HITTABLE = False",
    )
    offenders: list[str] = []
    for py in PHYSICS_DIR.glob("*.py"):
        if py.name == "product_locks.py":
            continue
        text = py.read_text(encoding="utf-8")
        for token in banned:
            if token in text:
                offenders.append(f"{py.name}:{token}")
    assert offenders == [], f"D7 lock: forbidden despawn / flip tokens: {offenders}"


def test_d7_iso_mass_in_field_is_ray_hittable(fresh_stone: StoneState):
    """D7: ISO mass in the density field accepts a direct aim (no adaptive retarget)."""
    origin, direction = ray_from_to_fix(
        world_to_fix(0.05, 0.05, 1.45), cell_center_fix(36, 36, 36)
    )
    prop = fresh_stone.evaluate_strike(origin, direction, 1)
    assert prop.reason != "adaptive_retarget"
    assert prop.ok, f"expected hittable ISO surface, got {prop.reason}/{prop.detail}"
    assert prop.hit_point_fix is not None


def test_d8_adaptive_targeting_locked_off():
    assert D8_ADAPTIVE_TARGETING_ENABLED is False
    raycast = (PHYSICS_DIR / "raycast.py").read_text(encoding="utf-8")
    assert "zero hit redirection" in raycast
    assert "ADAPTIVE_TARGETING_ENABLED = True" not in raycast
    banned = ("adaptive_retarget", "retarget_miss", "fake_accept", "nearest_surface_snap")
    offenders: list[str] = []
    for py in list(PHYSICS_DIR.glob("*.py")) + [BACKEND_DIR / "staging_api.py"]:
        if not py.exists() or py.name == "product_locks.py":
            continue
        text = py.read_text(encoding="utf-8")
        for token in banned:
            if token in text:
                offenders.append(f"{py.name}:{token}")
    assert offenders == [], f"D8 lock: adaptive-targeting tokens in product path: {offenders}"


def test_product_locks_module_is_import_safe():
    """Sanity: locks module has no runtime side effects beyond constants."""
    tree = ast.parse((PHYSICS_DIR / "product_locks.py").read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, (ast.With, ast.AsyncWith)):
            pytest.fail("product_locks.py must not open resources at import time")
    assert L0_LIFETIME == 1_000_000_000
