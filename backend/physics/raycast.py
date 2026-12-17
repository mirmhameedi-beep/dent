"""Authoritative pure-integer trilinear ISO=120 raycaster.

Properties:
  - 100% deterministic integer arithmetic (zero runtime floats).
  - Evaluates the exact same raw 72^3 density grid used for Option A Marching Cubes.
  - Finds the smallest t >= 0 where trilinear density >= ISO_THRESH_DFIX (120 * 65536).
  - Zero state mutation, zero hit redirection, zero nearest-cell snapping.
  - D7: any ISO surface in the density field is hittable (including fragment mass
    that remains above ISO); no age/distance despawn lives here.
  - D8: adaptive targeting is OFF — misses stay misses (no redirect / fake accept).
"""
from __future__ import annotations

from dataclasses import dataclass

from .constants import (
    CELL_SCALED,
    FIX,
    GRID_L,
    GRID_L2,
    ISO_THRESH_DFIX,
    ORIGIN_FIX,
    SPAN_FIX,
)
from .fixed_math import isqrt

_SEG_Q_BITS: int = 20
_SEG_Q: int = 1 << _SEG_Q_BITS                 # 1,048,576
_SEG_Q6: int = _SEG_Q ** 6                     # 2^120
_ISO_SCALED: int = ISO_THRESH_DFIX * _SEG_Q6


@dataclass(frozen=True)
class RayHit:
    hit_point_fix: tuple[int, int, int]
    normal_fix: tuple[int, int, int]
    node_cell: tuple[int, int, int]
    t_num: int
    t_den: int


def _round_div(num: int, den: int) -> int:
    """Deterministic nearest-integer division (den > 0)."""
    if num >= 0:
        return (num + (den >> 1)) // den
    return -((-num + (den >> 1)) // den)


def _rat_lt(n1: int, d1: int, n2: int, d2: int) -> bool:
    return n1 * d2 < n2 * d1


def _rat_gt(n1: int, d1: int, n2: int, d2: int) -> bool:
    return n1 * d2 > n2 * d1


def _eval_cubic(a3: int, a2: int, a1: int, a0: int, s: int) -> int:
    return ((a3 * s + a2) * s + a1) * s + a0


def _solve_segment_crossing(
    v000: int,
    v001: int,
    v010: int,
    v011: int,
    v100: int,
    v101: int,
    v110: int,
    v111: int,
    fx0: int,
    fy0: int,
    fz0: int,
    fx1: int,
    fy1: int,
    fz1: int,
) -> int | None:
    """Find smallest integer s in [0, _SEG_Q] where trilinear density along the
    segment (fx0,fy0,fz0) -> (fx1,fy1,fz1) reaches >= ISO_THRESH_DFIX.

    All coordinates are in [0, _SEG_Q]. Returns None if no crossing exists.
    """
    Q = _SEG_Q
    dfx = fx1 - fx0
    dfy = fy1 - fy0
    dfz = fz1 - fz0

    # Linear factors over s in [0, Q], scaled by Q^2:
    # P0(s) = (Q - fx0)*Q - dfx*s,  P1(s) = fx0*Q + dfx*s
    pa0, da0 = (Q - fx0) * Q, -dfx
    pa1, da1 = fx0 * Q, dfx
    pb0, db0 = (Q - fy0) * Q, -dfy
    pb1, db1 = fy0 * Q, dfy
    pc0, dc0 = (Q - fz0) * Q, -dfz
    pc1, dc1 = fz0 * Q, dfz

    P = ((pa0, da0), (pa1, da1))
    Qb = ((pb0, db0), (pb1, db1))
    R = ((pc0, dc0), (pc1, dc1))
    verts = (v000, v001, v010, v011, v100, v101, v110, v111)

    a3 = 0
    a2 = 0
    a1 = 0
    a0 = 0
    idx = 0
    for ix in (0, 1):
        pa, da = P[ix]
        for iy in (0, 1):
            pb, db = Qb[iy]
            pab = pa * pb
            dab = da * pb + pa * db
            da_db = da * db
            for iz in (0, 1):
                w = verts[idx]
                idx += 1
                if w == 0:
                    continue
                pc, dc = R[iz]
                a0 += w * (pab * pc)
                a1 += w * (dab * pc + pab * dc)
                a2 += w * (da_db * pc + dab * dc)
                a3 += w * (da_db * dc)

    # Check start endpoint immediately
    if a0 >= _ISO_SCALED:
        return 0

    # Collect monotone sub-interval cut points from derivative roots:
    # F'(s) = 3*a3*s^2 + 2*a2*s + a1 = 0
    cuts = {0, Q}
    if a3 != 0:
        qa = 3 * a3
        qb = 2 * a2
        qc = a1
        disc = qb * qb - 4 * qa * qc
        if disc >= 0:
            sq = isqrt(disc)
            den = 2 * qa
            for r in ((-qb - sq) // den, (-qb + sq) // den):
                for cand in (r - 1, r, r + 1):
                    if 0 < cand < Q:
                        cuts.add(cand)
    elif a2 != 0:
        r = -a1 // (2 * a2)
        for cand in (r - 1, r, r + 1):
            if 0 < cand < Q:
                cuts.add(cand)

    cut_list = sorted(cuts)
    for sa, sb in zip(cut_list, cut_list[1:]):
        va = _eval_cubic(a3, a2, a1, a0, sa)
        if va >= _ISO_SCALED:
            return sa
        vb = _eval_cubic(a3, a2, a1, a0, sb)
        if vb >= _ISO_SCALED:
            # Exact integer bisection on monotone crossing interval (sa, sb]
            lo, hi = sa, sb
            while hi - lo > 1:
                mid = (lo + hi) >> 1
                if _eval_cubic(a3, a2, a1, a0, mid) >= _ISO_SCALED:
                    hi = mid
                else:
                    lo = mid
            return hi
    return None


def _compute_normal_fix(
    v000: int,
    v001: int,
    v010: int,
    v011: int,
    v100: int,
    v101: int,
    v110: int,
    v111: int,
    fx: int,
    fy: int,
    fz: int,
) -> tuple[int, int, int]:
    """Deterministic outward normal (-grad density) quantized to FIX units."""
    Q = _SEG_Q
    omx = Q - fx
    omy = Q - fy
    omz = Q - fz

    gx = (
        (v100 - v000) * omy * omz
        + (v101 - v001) * omy * fz
        + (v110 - v010) * fy * omz
        + (v111 - v011) * fy * fz
    )
    gy = (
        (v010 - v000) * omx * omz
        + (v011 - v001) * omx * fz
        + (v110 - v100) * fx * omz
        + (v111 - v101) * fx * fz
    )
    gz = (
        (v001 - v000) * omx * omy
        + (v011 - v010) * omx * fy
        + (v101 - v100) * fx * omy
        + (v111 - v110) * fx * fy
    )
    # Outward normal points from high density toward low density (-grad)
    nx, ny, nz = -gx, -gy, -gz
    n2 = nx * nx + ny * ny + nz * nz
    if n2 == 0:
        return (0, FIX, 0)
    mag = isqrt(n2)
    if mag == 0:
        return (0, FIX, 0)
    return (
        _round_div(nx * FIX, mag),
        _round_div(ny * FIX, mag),
        _round_div(nz * FIX, mag),
    )


def resolve_iso_ray(
    density_arr,
    ray_origin_fix: tuple[int, int, int],
    ray_dir_fix: tuple[int, int, int],
) -> RayHit | None:
    """Authoritative pure-integer trilinear ISO=120 raycast on flat uint32[72^3].

    Args:
        density_arr: flat length-72^3 sequence indexed by p = (i*72 + j)*72 + k.
        ray_origin_fix: (ox_fix, oy_fix, oz_fix) in int32 world fixed-point (FIX=65536).
        ray_dir_fix: (dx_fix, dy_fix, dz_fix) non-zero integer direction vector.

    Returns:
        RayHit if the ray intersects the trilinear ISO=120 surface for t >= 0,
        else None (genuine miss).
    """
    ox, oy, oz = int(ray_origin_fix[0]), int(ray_origin_fix[1]), int(ray_origin_fix[2])
    dx, dy, dz = int(ray_dir_fix[0]), int(ray_dir_fix[1]), int(ray_dir_fix[2])
    if dx == 0 and dy == 0 and dz == 0:
        return None

    L = GRID_L
    L2 = GRID_L2
    S = CELL_SCALED
    two_L = 2 * L

    # Node-scaled coordinates: node i sits at exact integer i * S
    p0x = (ox - ORIGIN_FIX) * two_L - SPAN_FIX
    p0y = (oy - ORIGIN_FIX) * two_L - SPAN_FIX
    p0z = (oz - ORIGIN_FIX) * two_L - SPAN_FIX
    vx = dx * two_L
    vy = dy * two_L
    vz = dz * two_L

    # Slab clip against active node-cube bounding box [-S, L * S]^3
    box_lo = -S
    box_hi = L * S
    ts_n, ts_d = 0, 1          # t_start >= 0
    te_n, te_d = None, None    # t_end

    for p0, v in ((p0x, vx), (p0y, vy), (p0z, vz)):
        if v == 0:
            if p0 < box_lo or p0 > box_hi:
                return None
            continue
        if v > 0:
            a_n, a_d = box_lo - p0, v
            b_n, b_d = box_hi - p0, v
        else:
            a_n, a_d = p0 - box_hi, -v
            b_n, b_d = p0 - box_lo, -v
        if _rat_gt(a_n, a_d, ts_n, ts_d):
            ts_n, ts_d = a_n, a_d
        if te_n is None or _rat_lt(b_n, b_d, te_n, te_d):
            te_n, te_d = b_n, b_d

    if te_n is None or _rat_gt(ts_n, ts_d, te_n, te_d):
        return None

    # Determine starting node-cube (i0, j0, k0) and next plane crossing per axis
    s_ts_d = S * ts_d

    def _axis_init(p0: int, v: int) -> tuple[int, int, int | None, int | None]:
        pos_num = p0 * ts_d + v * ts_n
        idx, rem = divmod(pos_num, s_ts_d)
        if v < 0 and rem == 0:
            idx -= 1
        if v > 0:
            return idx, 1, (idx + 1) * S - p0, v
        if v < 0:
            return idx, -1, p0 - idx * S, -v
        return idx, 0, None, None

    i0, sgn_x, tx_n, tx_d = _axis_init(p0x, vx)
    j0, sgn_y, ty_n, ty_d = _axis_init(p0y, vy)
    k0, sgn_z, tz_n, tz_d = _axis_init(p0z, vz)

    lo_n, lo_d = ts_n, ts_d
    max_steps = 4 * L + 32

    for _ in range(max_steps):
        # Next plane crossing = min(tx, ty, tz, t_end)
        hi_n, hi_d = te_n, te_d
        if tx_n is not None and _rat_lt(tx_n, tx_d, hi_n, hi_d):
            hi_n, hi_d = tx_n, tx_d
        if ty_n is not None and _rat_lt(ty_n, ty_d, hi_n, hi_d):
            hi_n, hi_d = ty_n, ty_d
        if tz_n is not None and _rat_lt(tz_n, tz_d, hi_n, hi_d):
            hi_n, hi_d = tz_n, tz_d

        # Evaluate cube (i0, j0, k0) if it overlaps [0..L-1]^3 and segment has positive length
        if -1 <= i0 < L and -1 <= j0 < L and -1 <= k0 < L:
            # Fetch 8 corner densities
            i1 = i0 + 1
            j1 = j0 + 1
            k1 = k0 + 1
            if 0 <= i0 < L - 1 and 0 <= j0 < L - 1 and 0 <= k0 < L - 1:
                b00 = i0 * L2 + j0 * L + k0
                b01 = b00 + L
                b10 = b00 + L2
                b11 = b10 + L
                v000 = density_arr[b00]
                v001 = density_arr[b00 + 1]
                v010 = density_arr[b01]
                v011 = density_arr[b01 + 1]
                v100 = density_arr[b10]
                v101 = density_arr[b10 + 1]
                v110 = density_arr[b11]
                v111 = density_arr[b11 + 1]
            else:
                def _get(ii: int, jj: int, kk: int) -> int:
                    if 0 <= ii < L and 0 <= jj < L and 0 <= kk < L:
                        return density_arr[(ii * L + jj) * L + kk]
                    return 0

                v000 = _get(i0, j0, k0)
                v001 = _get(i0, j0, k1)
                v010 = _get(i0, j1, k0)
                v011 = _get(i0, j1, k1)
                v100 = _get(i1, j0, k0)
                v101 = _get(i1, j0, k1)
                v110 = _get(i1, j1, k0)
                v111 = _get(i1, j1, k1)

            # Exact convex-hull reject: trilinear value <= max(8 corners)
            if (
                v000 >= ISO_THRESH_DFIX
                or v001 >= ISO_THRESH_DFIX
                or v010 >= ISO_THRESH_DFIX
                or v011 >= ISO_THRESH_DFIX
                or v100 >= ISO_THRESH_DFIX
                or v101 >= ISO_THRESH_DFIX
                or v110 >= ISO_THRESH_DFIX
                or v111 >= ISO_THRESH_DFIX
            ):
                Q = _SEG_Q
                s_lo_d = S * lo_d
                s_hi_d = S * hi_d

                fx0 = ((p0x * lo_d + vx * lo_n - i0 * s_lo_d) << _SEG_Q_BITS) // s_lo_d
                fy0 = ((p0y * lo_d + vy * lo_n - j0 * s_lo_d) << _SEG_Q_BITS) // s_lo_d
                fz0 = ((p0z * lo_d + vz * lo_n - k0 * s_lo_d) << _SEG_Q_BITS) // s_lo_d
                fx1 = ((p0x * hi_d + vx * hi_n - i0 * s_hi_d) << _SEG_Q_BITS) // s_hi_d
                fy1 = ((p0y * hi_d + vy * hi_n - j0 * s_hi_d) << _SEG_Q_BITS) // s_hi_d
                fz1 = ((p0z * hi_d + vz * hi_n - k0 * s_hi_d) << _SEG_Q_BITS) // s_hi_d

                # Clamp 1-ULP boundary rounding strictly into [0, Q]
                fx0 = 0 if fx0 < 0 else (Q if fx0 > Q else fx0)
                fy0 = 0 if fy0 < 0 else (Q if fy0 > Q else fy0)
                fz0 = 0 if fz0 < 0 else (Q if fz0 > Q else fz0)
                fx1 = 0 if fx1 < 0 else (Q if fx1 > Q else fx1)
                fy1 = 0 if fy1 < 0 else (Q if fy1 > Q else fy1)
                fz1 = 0 if fz1 < 0 else (Q if fz1 > Q else fz1)

                s_hit = _solve_segment_crossing(
                    v000, v001, v010, v011, v100, v101, v110, v111,
                    fx0, fy0, fz0, fx1, fy1, fz1,
                )
                if s_hit is not None:
                    t_num = lo_n * hi_d * (Q - s_hit) + hi_n * lo_d * s_hit
                    t_den = lo_d * hi_d * Q
                    hx_fix = ox + _round_div(dx * t_num, t_den)
                    hy_fix = oy + _round_div(dy * t_num, t_den)
                    hz_fix = oz + _round_div(dz * t_num, t_den)
                    fx_h = fx0 + ((fx1 - fx0) * s_hit) // Q
                    fy_h = fy0 + ((fy1 - fy0) * s_hit) // Q
                    fz_h = fz0 + ((fz1 - fz0) * s_hit) // Q
                    normal_fix = _compute_normal_fix(
                        v000, v001, v010, v011, v100, v101, v110, v111,
                        fx_h, fy_h, fz_h,
                    )
                    return RayHit(
                        hit_point_fix=(hx_fix, hy_fix, hz_fix),
                        normal_fix=normal_fix,
                        node_cell=(i0, j0, k0),
                        t_num=t_num,
                        t_den=t_den,
                    )

        # Stop if we reached t_end
        if hi_n * te_d >= te_n * hi_d:
            return None

        # Advance past all axes tied at hi
        lo_n, lo_d = hi_n, hi_d
        if tx_n is not None and tx_n * hi_d == hi_n * tx_d:
            i0 += sgn_x
            tx_n += S
        if ty_n is not None and ty_n * hi_d == hi_n * ty_d:
            j0 += sgn_y
            ty_n += S
        if tz_n is not None and tz_n * hi_d == hi_n * tz_d:
            k0 += sgn_z
            tz_n += S

    return None
