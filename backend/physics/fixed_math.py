"""Deterministic pure-integer fixed-point math utilities.

Zero floating-point operations are used anywhere in this module so results are
bit-for-bit identical across platforms, CPUs, and Python/C/Rust implementations.
"""
from __future__ import annotations

import math

from .constants import MAX_SCALE_Q16, MIN_SCALE_Q16
from .product_locks import D6_CAP_SAFETY_MARGIN_PERCENT, apply_cap_safety_margin


def isqrt(n: int) -> int:
    """Exact integer square root: floor(sqrt(n)) for n >= 0."""
    if n < 0:
        raise ValueError("isqrt requires non-negative integer")
    return math.isqrt(n)


def icbrt(n: int) -> int:
    """Exact integer cube root: floor(n^(1/3)) for n >= 0."""
    if n < 0:
        raise ValueError("icbrt requires non-negative integer")
    if n < 2:
        return n
    # Bit-length initial upper bound + Newton iteration in exact integers
    x = 1 << ((n.bit_length() + 2) // 3)
    while True:
        x_next = (2 * x + n // (x * x)) // 3
        if x_next >= x:
            break
        x = x_next
    # Exact monotonic correction (guarantees x^3 <= n < (x+1)^3)
    while (x + 1) ** 3 <= n:
        x += 1
    while x ** 3 > n:
        x -= 1
    return x


def icbrt_q16(k: int) -> int:
    """Exact integer Q16.16 cube root: floor(k^(1/3) * 2^16) for k >= 0.

    Computed as icbrt(k << 48) because (k * 2^48)^(1/3) = k^(1/3) * 2^16.
    """
    if k < 0:
        raise ValueError("icbrt_q16 requires non-negative integer")
    return icbrt(k << 48)


def tool_scale_q16(k_eff: int) -> int:
    """Deterministic Q16.16 impact radius scale factor for tool multiplier k_eff.

    Matches STAGE1_ENGINEERING_DESIGN.md Section 3.2.2:
        scale_q16 = min(4 << 16, max(1 << 16, icbrt_q16(k_eff)))
    """
    if k_eff <= 0:
        raise ValueError("k_eff must be positive")
    s = icbrt_q16(k_eff)
    if s < MIN_SCALE_Q16:
        return MIN_SCALE_Q16
    if s > MAX_SCALE_Q16:
        return MAX_SCALE_Q16
    return s


def compute_allowance_dfix(
    life_spent: int,
    k_eff: int,
    q_base: int,
    remainder: int,
) -> int:
    """Exact deterministic allowance in dfix units for k_eff life units
    starting at life_spent.

    Matches the exact Euclidean identity:
        q_base * L0 + remainder == M0
    with +1 dfix awarded to each of the first `remainder` life units.

    D6 note: life-unit Euclidean allowance is exact (no early-death headroom
    formula). Model-A-style mass-cap derivation must use
    ``apply_cap_safety_margin`` (12% lock) instead of inventing a parallel margin.
    """
    if k_eff <= 0:
        return 0
    bonus = min(remainder, life_spent + k_eff) - min(remainder, life_spent)
    if bonus < 0:
        bonus = 0
    return k_eff * q_base + bonus


def production_mass_cap_dfix(nominal_cap_dfix: int) -> int:
    """D6-locked production mass cap from a nominal per-tap / remaining-mass budget."""
    return apply_cap_safety_margin(
        nominal_cap_dfix, margin_percent=D6_CAP_SAFETY_MARGIN_PERCENT
    )
