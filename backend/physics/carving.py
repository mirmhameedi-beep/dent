"""Deterministic two-phase integer water-filling carving & AA-shell allocation.

Implements STAGE1_ENGINEERING_DESIGN.md Sections 3.2 and 3.3 with both final
clarifications:
  1. Radial smoothstep weight is highest at the impact point (dist_fix == 0) and
     decreases monotonically to 0 at the kernel boundary (dist_fix >= rc).
  2. Cells with W[c] == 0 are strictly excluded from K(hit, k_eff) (NO max(1)).
  3. Strict locality: never widens kernel radius or shifts the impact point.
  4. Exact Phase A (saturation water-filling) + Phase B (exact integer floor +
     deterministic (-r, -w, spec_idx) remainder distribution).
  5. Strictly causal disposal of newly detached sub-ISO components charged to
     the same strike's allowance, or clean rejection if insufficient.

Pure-Python implementations (*_py) are preserved intact as the canonical
correctness reference and automatic runtime fallback when _fast_core is absent.
"""
from __future__ import annotations

from array import array
from dataclasses import dataclass
from math import isqrt as _isqrt

from .constants import (
    CELL_SCALED,
    GRID_L,
    GRID_L2,
    ISO_THRESH_DFIX,
    ORIGIN_FIX,
    R_IMPACT_Q16,
    SPAN_FIX,
)
from .fixed_math import tool_scale_q16

try:
    from . import _fast_core as _FAST_CORE
except ImportError:  # pragma: no cover - pure-Python fallback path
    _FAST_CORE = None

HAS_FAST_CORE: bool = _FAST_CORE is not None


@dataclass(frozen=True, slots=True)
class CandidateCell:
    p: int             # lex flat index (i*72 + j)*72 + k
    spec_idx: int      # canonical spec index i + 72*j + 5184*k
    weight: int        # strictly positive uint64 weight W[c] > 0
    density: int       # current pre-strike density_dfix[c] > 0


def build_candidate_kernel_py(
    density_arr,
    hardness_q8_arr,
    hit_point_fix: tuple[int, int, int],
    k_eff: int,
) -> list[CandidateCell]:
    """Pure-Python reference candidate kernel K(hit, k_eff) in canonical
    ascending (i, j, k) order.
    """
    L = GRID_L
    L2 = GRID_L2
    S = CELL_SCALED
    span = SPAN_FIX
    hx, hy, hz = hit_point_fix

    two_L = 2 * L
    gx = (hx - ORIGIN_FIX) * two_L
    gy = (hy - ORIGIN_FIX) * two_L
    gz = (hz - ORIGIN_FIX) * two_L

    scale_q16 = tool_scale_q16(k_eff)
    rc_scaled = (R_IMPACT_Q16 * scale_q16 * S) >> 32
    if rc_scaled <= 0:
        return []
    rc2_scaled = rc_scaled * rc_scaled

    r_box = (rc_scaled + S - 1) // S + 1
    ci = gx // S
    cj = gy // S
    ck = gz // S
    ci = 0 if ci < 0 else (L - 1 if ci >= L else ci)
    cj = 0 if cj < 0 else (L - 1 if cj >= L else cj)
    ck = 0 if ck < 0 else (L - 1 if ck >= L else ck)

    i_lo = max(0, ci - r_box)
    i_hi = min(L - 1, ci + r_box)
    j_lo = max(0, cj - r_box)
    j_hi = min(L - 1, cj + r_box)
    k_lo = max(0, ck - r_box)
    k_hi = min(L - 1, ck + r_box)

    three_q16 = 3 << 16
    isqrt_fn = _isqrt
    cand_cls = CandidateCell
    candidates: list[CandidateCell] = []
    append = candidates.append
    k_items = []
    for k in range(k_lo, k_hi + 1):
        dz = (2 * k + 1) * span - gz
        dz2 = dz * dz
        if dz2 < rc2_scaled:
            k_items.append((k, dz2, k * L2))

    for i in range(i_lo, i_hi + 1):
        dx = (2 * i + 1) * span - gx
        dx2 = dx * dx
        if dx2 >= rc2_scaled:
            continue
        base_i = i * L2
        for j in range(j_lo, j_hi + 1):
            dy = (2 * j + 1) * span - gy
            dxy2 = dx2 + dy * dy
            if dxy2 >= rc2_scaled:
                continue
            base_ij = base_i + j * L
            spec_ij = i + j * L
            rem_r2 = rc2_scaled - dxy2
            for k, dz2, k_l2 in k_items:
                if dz2 >= rem_r2:
                    continue
                p = base_ij + k
                dcur = density_arr[p]
                if dcur == 0:
                    continue

                dist = isqrt_fn(dxy2 + dz2)
                if dist >= rc_scaled:
                    continue

                u_q16 = ((rc_scaled - dist) << 16) // rc_scaled
                if u_q16 <= 0:
                    continue
                u2_q16 = (u_q16 * u_q16) >> 16
                wgt_q16 = (u2_q16 * (three_q16 - 2 * u_q16)) >> 16
                if wgt_q16 <= 0:
                    continue

                # Strict zero-weight exclusion: NO max(1, ...) floor
                w = (wgt_q16 << 8) // hardness_q8_arr[p]
                if w <= 0:
                    continue

                append(cand_cls(p, spec_ij + k_l2, w, dcur))

    return candidates


def build_candidate_kernel(
    density_arr,
    hardness_q8_arr,
    hit_point_fix: tuple[int, int, int],
    k_eff: int,
    *,
    use_fast_core: bool = True,
) -> list[CandidateCell]:
    """Build exact deterministic candidate kernel K(hit, k_eff) as CandidateCell list."""
    if use_fast_core and _FAST_CORE is not None:
        scale_q16 = tool_scale_q16(k_eff)
        p_arr, spec_arr, w_arr, d_arr = _FAST_CORE.build_candidate_kernel_fast(
            density_arr,
            hardness_q8_arr,
            hit_point_fix[0],
            hit_point_fix[1],
            hit_point_fix[2],
            scale_q16,
        )
        cand_cls = CandidateCell
        return [
            cand_cls(p_arr[i], spec_arr[i], w_arr[i], d_arr[i])
            for i in range(len(p_arr))
        ]
    return build_candidate_kernel_py(density_arr, hardness_q8_arr, hit_point_fix, k_eff)


def build_candidate_kernel_packed(
    density_arr,
    hardness_q8_arr,
    hit_point_fix: tuple[int, int, int],
    k_eff: int,
    *,
    use_fast_core: bool = True,
) -> tuple[array, array, array, array]:
    """Build candidate kernel as contiguous packed arrays (p, spec_idx, weight, density)."""
    if use_fast_core and _FAST_CORE is not None:
        scale_q16 = tool_scale_q16(k_eff)
        return _FAST_CORE.build_candidate_kernel_fast(
            density_arr,
            hardness_q8_arr,
            hit_point_fix[0],
            hit_point_fix[1],
            hit_point_fix[2],
            scale_q16,
        )
    cands = build_candidate_kernel_py(density_arr, hardness_q8_arr, hit_point_fix, k_eff)
    return (
        array("I", (c.p for c in cands)),
        array("I", (c.spec_idx for c in cands)),
        array("Q", (c.weight for c in cands)),
        array("I", (c.density for c in cands)),
    )


def waterfill_allocate_py(
    candidates: list[CandidateCell],
    allowance: int,
    exclude_p: set[int] | None = None,
) -> dict[int, int] | None:
    """Pure-Python reference two-phase deterministic integer water-filling allocation."""
    if allowance < 0:
        raise ValueError("allowance must be non-negative")
    if allowance == 0:
        return {}

    if exclude_p:
        active = [c for c in candidates if c.p not in exclude_p]
    else:
        active = list(candidates)

    m_local = sum(c.density for c in active)
    if m_local < allowance:
        return None

    take: dict[int, int] = {}
    budget = allowance

    # Phase A — Iterative saturation water-filling
    while budget > 0 and active:
        w_sum = sum(c.weight for c in active)
        saturated: list[CandidateCell] = []
        remaining: list[CandidateCell] = []
        for c in active:
            if (budget * c.weight) // w_sum >= c.density:
                saturated.append(c)
            else:
                remaining.append(c)

        if not saturated:
            break

        for c in saturated:
            take[c.p] = c.density
            budget -= c.density
        active = remaining

    # Phase B — Exact integer floor + deterministic remainder distribution
    if budget > 0 and active:
        w_sum = sum(c.weight for c in active)
        remainders: list[tuple[int, int, int, int]] = []  # (-r, -w, spec_idx, p)
        assigned = 0
        for c in active:
            prod = budget * c.weight
            q, r = divmod(prod, w_sum)
            if q > 0:
                take[c.p] = q
                assigned += q
            remainders.append((-r, -c.weight, c.spec_idx, c.p))

        leftover = budget - assigned
        if leftover > 0:
            remainders.sort()
            for idx in range(leftover):
                p = remainders[idx][3]
                take[p] = take.get(p, 0) + 1
        budget = 0

    assert budget == 0
    return take


def waterfill_allocate(
    candidates: list[CandidateCell],
    allowance: int,
    exclude_p: set[int] | None = None,
    *,
    use_fast_core: bool = True,
) -> dict[int, int] | None:
    """Two-phase deterministic integer water-filling returning dict[p -> take_dfix]."""
    if use_fast_core and _FAST_CORE is not None:
        p_arr = array("I", (c.p for c in candidates))
        spec_arr = array("I", (c.spec_idx for c in candidates))
        w_arr = array("Q", (c.weight for c in candidates))
        d_arr = array("I", (c.density for c in candidates))
        try:
            res = _FAST_CORE.waterfill_allocate_packed_fast(
                p_arr, spec_arr, w_arr, d_arr, allowance, exclude_p
            )
        except OverflowError:
            return waterfill_allocate_py(candidates, allowance, exclude_p)
        if res is None:
            return None
        dp, dold, dnew, _, _ = res
        return {dp[i]: dold[i] - dnew[i] for i in range(len(dp))}
    return waterfill_allocate_py(candidates, allowance, exclude_p)


def waterfill_allocate_packed(
    p_arr: array,
    spec_arr: array,
    w_arr: array,
    d_arr: array,
    allowance: int,
    exclude_p: set[int] | None = None,
    *,
    use_fast_core: bool = True,
) -> tuple[array, array, array, list[int], list[int]] | None:
    """Packed-array two-phase integer water-filling returning:
        (delta_p, delta_old, delta_new, removed_iso_p, removed_nz_p)
    or None if M_local < allowance.
    """
    if use_fast_core and _FAST_CORE is not None:
        try:
            return _FAST_CORE.waterfill_allocate_packed_fast(
                p_arr, spec_arr, w_arr, d_arr, allowance, exclude_p
            )
        except OverflowError:
            pass  # seamlessly fall back to Python arbitrary-precision integers

    # Pure-Python packed fallback using waterfill_allocate_py verbatim
    cands = [
        CandidateCell(p_arr[i], spec_arr[i], w_arr[i], d_arr[i])
        for i in range(len(p_arr))
    ]
    take = waterfill_allocate_py(cands, allowance, exclude_p)
    if take is None:
        return None
    dp = array("I")
    dold = array("I")
    dnew = array("I")
    removed_iso: list[int] = []
    removed_nz: list[int] = []
    for c in cands:
        t = take.get(c.p, 0)
        if t > 0:
            d_pre = c.density
            d_post = d_pre - t
            dp.append(c.p)
            dold.append(d_pre)
            dnew.append(d_post)
            if d_pre >= ISO_THRESH_DFIX and d_post < ISO_THRESH_DFIX:
                removed_iso.append(c.p)
            if d_post == 0:
                removed_nz.append(c.p)
    return dp, dold, dnew, removed_iso, removed_nz


def classify_threshold_crossings(
    density_arr,
    take: dict[int, int],
) -> tuple[list[int], list[int]]:
    """Return (removed_iso_p, removed_nz_p) for a tentative take dict."""
    removed_iso: list[int] = []
    removed_nz: list[int] = []
    for p, t in take.items():
        if t <= 0:
            continue
        d_pre = density_arr[p]
        d_post = d_pre - t
        if d_pre >= ISO_THRESH_DFIX and d_post < ISO_THRESH_DFIX:
            removed_iso.append(p)
        if d_post == 0:
            removed_nz.append(p)
    return removed_iso, removed_nz
