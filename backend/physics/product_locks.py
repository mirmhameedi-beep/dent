"""Founder product locks D3–D8 — single source of truth for the production path.

Authorized Wave 2 (coordinator). These values are non-negotiable product policy.
Flip-detection tests in ``physics/tests/test_product_locks.py`` fail if any lock
is changed without an explicit founder re-authorization.

Related knobs elsewhere must import from here (or from ``constants`` re-exports)
rather than inventing parallel defaults.
"""
from __future__ import annotations

# D3 — permanent UUID retention ON (Policy B tombstones never drop identity)
D3_PERMANENT_UUID_RETENTION: bool = True

# D4 — production grid resolution L=72 (must match GRID_L in constants.py)
D4_GRID_L: int = 72

# D5 — grained-material bond lattice OFF in production physics
# (visual shader "grain" noise is presentation-only and is not this lock)
D5_GRAINED_LATTICE_ENABLED: bool = False

# D6 — cap safety-margin constant 12% (Model-A-style mass-cap derivation)
D6_CAP_SAFETY_MARGIN_PERCENT: int = 12

# D7 — fragments accept taps; leave the field only at zero density
# (no age/distance/TTL magic despawn)
D7_FRAGMENTS_HITTABLE: bool = True
D7_FRAGMENT_VANISH_ONLY_AT_ZERO_MASS: bool = True

# D8 — adaptive-targeting UX OFF (no miss redirect / fake accepts)
D8_ADAPTIVE_TARGETING_ENABLED: bool = False


def apply_cap_safety_margin(
    nominal_cap: int,
    *,
    margin_percent: int = D6_CAP_SAFETY_MARGIN_PERCENT,
) -> int:
    """Apply D6 safety margin: ``floor(nominal * 100 / (100 + margin))``.

    Stage 1 strike allowance uses the exact Euclidean life-unit identity
    (``q_base * L0 + remainder == M0``). Any Model-A-style per-tap mass-cap
    derivation — including research/preview helpers that bound carve by
    remaining mass — must call this helper so the 12% lock cannot drift.
    """
    if nominal_cap < 0:
        raise ValueError("nominal_cap must be non-negative")
    if margin_percent < 0:
        raise ValueError("margin_percent must be non-negative")
    return (int(nominal_cap) * 100) // (100 + int(margin_percent))
