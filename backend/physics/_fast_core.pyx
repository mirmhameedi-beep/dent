# cython: language_level=3, boundscheck=False, wraparound=False, cdivision=True
"""Isolated Cython acceleration for Dent Stage 1 physics core.

Accelerates ONLY the four measured hot paths:
  1. Candidate-kernel generation (build_candidate_kernel_fast)
  2. Two-phase deterministic integer water-filling (waterfill_allocate_fast)
  3. Global 6-connectivity BFS & padded mask construction (C_iso / C_nz)
  4. Packed-array delta application & asset hydration / canonical fingerprint formatting

Preserves 100% pure-integer arithmetic and deterministic tie-breaking bit-for-bit
identical to the pure-Python reference engine. Zero NumPy runtime dependency.
"""

from array import array
from cpython.array cimport array as c_array, clone
from libc.stdint cimport int32_t, int64_t, uint8_t, uint16_t, uint32_t, uint64_t
from libc.stdio cimport snprintf
from libc.stdlib cimport free, malloc, qsort
from libc.string cimport memcpy, memset

cdef enum:
    GRID_L = 72
    GRID_L2 = 5184
    GRID_N = 373248
    PAD_L = 74
    PAD_L2 = 5476
    PAD_N = 405224
    ORIGIN_FIX = -68813
    SPAN_FIX = 137626
    CELL_SCALED = 275252
    R_IMPACT_Q16 = 170394
    ISO_THRESH_DFIX = 7864320
    THREE_Q16 = 196608

cdef c_array _UINT32_TMPL = array("I")
cdef c_array _UINT64_TMPL = array("Q")


cdef inline uint64_t _c_isqrt64(uint64_t n) noexcept nogil:
    """Exact integer floor(sqrt(n)) for all uint64_t, zero floats, zero division."""
    if n < 2:
        return n
    cdef uint64_t bit
    if n < (<uint64_t>1 << 46):
        bit = <uint64_t>1 << 44
    else:
        bit = <uint64_t>1 << 62
    while bit > n:
        bit >>= 2
    cdef uint64_t res = 0
    while bit != 0:
        if n >= res + bit:
            n -= res + bit
            res = (res >> 1) + bit
        else:
            res >>= 1
        bit >>= 2
    return res


cdef struct RemItem:
    uint64_t r
    uint64_t w
    uint32_t spec_idx
    uint32_t cand_idx


cdef int _cmp_rem_item(const void *pa, const void *pb) noexcept nogil:
    """Deterministic Phase B remainder comparator matching Python (-r, -w, spec_idx)."""
    cdef const RemItem *a = <const RemItem *>pa
    cdef const RemItem *b = <const RemItem *>pb
    if a.r > b.r:
        return -1
    if a.r < b.r:
        return 1
    if a.w > b.w:
        return -1
    if a.w < b.w:
        return 1
    if a.spec_idx < b.spec_idx:
        return -1
    if a.spec_idx > b.spec_idx:
        return 1
    return 0


def build_candidate_kernel_fast(
    const uint32_t[:] density_mv,
    const uint16_t[:] hardness_mv,
    int64_t hx_fix,
    int64_t hy_fix,
    int64_t hz_fix,
    uint64_t scale_q16,
):
    """Build exact deterministic candidate kernel K(hit, k_eff) as packed arrays:
    (p_arr: array('I'), spec_arr: array('I'), weight_arr: array('Q'), dens_arr: array('I')).

    Matches carving.build_candidate_kernel_py bit-for-bit:
      - density > 0
      - d2 < rc_scaled^2 (boundary/outside excluded)
      - W[c] > 0 (zero-weight cells strictly excluded, NO max(1))
      - canonical ascending (i, j, k) order (so p_arr is strictly ascending)
    """
    cdef int64_t two_L = 2 * GRID_L
    cdef int64_t gx = (hx_fix - ORIGIN_FIX) * two_L
    cdef int64_t gy = (hy_fix - ORIGIN_FIX) * two_L
    cdef int64_t gz = (hz_fix - ORIGIN_FIX) * two_L

    cdef uint64_t rc_scaled = ((<uint64_t>R_IMPACT_Q16) * scale_q16 * (<uint64_t>CELL_SCALED)) >> 32
    if rc_scaled == 0:
        return (
            clone(_UINT32_TMPL, 0, False),
            clone(_UINT32_TMPL, 0, False),
            clone(_UINT64_TMPL, 0, False),
            clone(_UINT32_TMPL, 0, False),
        )
    cdef uint64_t rc2_scaled = rc_scaled * rc_scaled

    cdef int64_t r_box = <int64_t>((rc_scaled + CELL_SCALED - 1) // CELL_SCALED) + 1
    # Python floor division for potentially negative gx, gy, gz
    cdef int64_t ci = gx // CELL_SCALED if gx >= 0 else -((-gx + CELL_SCALED - 1) // CELL_SCALED)
    cdef int64_t cj = gy // CELL_SCALED if gy >= 0 else -((-gy + CELL_SCALED - 1) // CELL_SCALED)
    cdef int64_t ck = gz // CELL_SCALED if gz >= 0 else -((-gz + CELL_SCALED - 1) // CELL_SCALED)

    if ci < 0:
        ci = 0
    elif ci >= GRID_L:
        ci = GRID_L - 1
    if cj < 0:
        cj = 0
    elif cj >= GRID_L:
        cj = GRID_L - 1
    if ck < 0:
        ck = 0
    elif ck >= GRID_L:
        ck = GRID_L - 1

    cdef int i_lo = <int>(ci - r_box) if ci - r_box > 0 else 0
    cdef int i_hi = <int>(ci + r_box) if ci + r_box < GRID_L - 1 else GRID_L - 1
    cdef int j_lo = <int>(cj - r_box) if cj - r_box > 0 else 0
    cdef int j_hi = <int>(cj + r_box) if cj + r_box < GRID_L - 1 else GRID_L - 1
    cdef int k_lo = <int>(ck - r_box) if ck - r_box > 0 else 0
    cdef int k_hi = <int>(ck + r_box) if ck + r_box < GRID_L - 1 else GRID_L - 1

    # Precompute valid k entries once
    cdef int k_vals[72]
    cdef uint64_t k_dz2[72]
    cdef uint32_t k_spec[72]
    cdef int nk = 0
    cdef int k
    cdef int64_t dz
    cdef uint64_t dz2

    for k in range(k_lo, k_hi + 1):
        dz = (<int64_t>(2 * k + 1)) * SPAN_FIX - gz
        dz2 = <uint64_t>(dz * dz)
        if dz2 < rc2_scaled:
            k_vals[nk] = k
            k_dz2[nk] = dz2
            k_spec[nk] = <uint32_t>(k * GRID_L2)
            nk += 1

    cdef Py_ssize_t cap = (<Py_ssize_t>(i_hi - i_lo + 1)) * (j_hi - j_lo + 1) * (nk if nk > 0 else 1)
    if cap == 0:
        return (
            clone(_UINT32_TMPL, 0, False),
            clone(_UINT32_TMPL, 0, False),
            clone(_UINT64_TMPL, 0, False),
            clone(_UINT32_TMPL, 0, False),
        )

    cdef uint32_t *buf_p = <uint32_t *>malloc(cap * sizeof(uint32_t))
    cdef uint32_t *buf_spec = <uint32_t *>malloc(cap * sizeof(uint32_t))
    cdef uint64_t *buf_w = <uint64_t *>malloc(cap * sizeof(uint64_t))
    cdef uint32_t *buf_d = <uint32_t *>malloc(cap * sizeof(uint32_t))
    if not buf_p or not buf_spec or not buf_w or not buf_d:
        free(buf_p)
        free(buf_spec)
        free(buf_w)
        free(buf_d)
        raise MemoryError()

    cdef Py_ssize_t count = 0
    cdef int i, j, ki
    cdef int64_t dx, dy
    cdef uint64_t dx2, dxy2, rem_r2, dist, u_q16, u2_q16, wgt_q16, w
    cdef uint32_t base_i, base_ij, spec_ij, p, dcur, h_q8

    with nogil:
        for i in range(i_lo, i_hi + 1):
            dx = (<int64_t>(2 * i + 1)) * SPAN_FIX - gx
            dx2 = <uint64_t>(dx * dx)
            if dx2 >= rc2_scaled:
                continue
            base_i = <uint32_t>(i * GRID_L2)
            for j in range(j_lo, j_hi + 1):
                dy = (<int64_t>(2 * j + 1)) * SPAN_FIX - gy
                dxy2 = dx2 + <uint64_t>(dy * dy)
                if dxy2 >= rc2_scaled:
                    continue
                base_ij = base_i + <uint32_t>(j * GRID_L)
                spec_ij = <uint32_t>(i + j * GRID_L)
                rem_r2 = rc2_scaled - dxy2
                for ki in range(nk):
                    dz2 = k_dz2[ki]
                    if dz2 >= rem_r2:
                        continue
                    p = base_ij + <uint32_t>k_vals[ki]
                    dcur = density_mv[p]
                    if dcur == 0:
                        continue

                    dist = _c_isqrt64(dxy2 + dz2)
                    if dist >= rc_scaled:
                        continue

                    u_q16 = ((rc_scaled - dist) << 16) // rc_scaled
                    if u_q16 == 0:
                        continue
                    u2_q16 = (u_q16 * u_q16) >> 16
                    wgt_q16 = (u2_q16 * (THREE_Q16 - 2 * u_q16)) >> 16
                    if wgt_q16 == 0:
                        continue

                    h_q8 = hardness_mv[p]
                    w = (wgt_q16 << 8) // h_q8
                    if w == 0:
                        continue

                    buf_p[count] = p
                    buf_spec[count] = spec_ij + k_spec[ki]
                    buf_w[count] = w
                    buf_d[count] = dcur
                    count += 1

    cdef c_array p_arr = clone(_UINT32_TMPL, count, False)
    cdef c_array spec_arr = clone(_UINT32_TMPL, count, False)
    cdef c_array w_arr = clone(_UINT64_TMPL, count, False)
    cdef c_array d_arr = clone(_UINT32_TMPL, count, False)

    if count > 0:
        memcpy(p_arr.data.as_voidptr, buf_p, count * sizeof(uint32_t))
        memcpy(spec_arr.data.as_voidptr, buf_spec, count * sizeof(uint32_t))
        memcpy(w_arr.data.as_voidptr, buf_w, count * sizeof(uint64_t))
        memcpy(d_arr.data.as_voidptr, buf_d, count * sizeof(uint32_t))

    free(buf_p)
    free(buf_spec)
    free(buf_w)
    free(buf_d)
    return p_arr, spec_arr, w_arr, d_arr


def waterfill_allocate_packed_fast(
    const uint32_t[:] p_mv,
    const uint32_t[:] spec_mv,
    const uint64_t[:] weight_mv,
    const uint32_t[:] dens_mv,
    uint64_t allowance,
    object exclude_p=None,
):
    """Two-phase deterministic integer water-filling returning packed sorted
    delta arrays + crossing lists:
        (delta_p, delta_old, delta_new, removed_iso_list, removed_nz_list)
    Returns None if M_local < allowance, or raises OverflowError if budget*max_w
    would overflow uint64 (caller falls back to Python arbitrary-precision int).
    """
    cdef Py_ssize_t n = p_mv.shape[0]
    if allowance == 0:
        return (
            clone(_UINT32_TMPL, 0, False),
            clone(_UINT32_TMPL, 0, False),
            clone(_UINT32_TMPL, 0, False),
            [],
            [],
        )
    if n == 0:
        return None

    cdef uint8_t *active = <uint8_t *>malloc(n * sizeof(uint8_t))
    cdef uint32_t *take = <uint32_t *>malloc(n * sizeof(uint32_t))
    if not active or not take:
        free(active)
        free(take)
        raise MemoryError()
    memset(take, 0, n * sizeof(uint32_t))

    cdef Py_ssize_t i
    cdef uint64_t m_local = 0
    cdef uint64_t max_w = 0
    cdef uint64_t w_val
    cdef uint32_t d_val

    if exclude_p is not None and len(exclude_p) > 0:
        for i in range(n):
            if p_mv[i] in exclude_p:
                active[i] = 0
            else:
                active[i] = 1
                m_local += dens_mv[i]
                w_val = weight_mv[i]
                if w_val > max_w:
                    max_w = w_val
    else:
        with nogil:
            for i in range(n):
                active[i] = 1
                m_local += dens_mv[i]
                w_val = weight_mv[i]
                if w_val > max_w:
                    max_w = w_val

    if m_local < allowance:
        free(active)
        free(take)
        return None

    # Guard against uint64 overflow in budget * weight (Python fallback handles > 2^64)
    if max_w > 0 and allowance > (<uint64_t>0xFFFFFFFFFFFFFFFFULL) // max_w:
        free(active)
        free(take)
        raise OverflowError("allowance * max_weight exceeds uint64; use Python fallback")

    cdef uint64_t budget = allowance
    cdef uint64_t w_sum
    cdef uint64_t prod, q, r, assigned, leftover
    cdef int any_sat
    cdef Py_ssize_t n_active = 0
    cdef RemItem *rem_items = NULL

    with nogil:
        # Phase A — Iterative saturation water-filling
        while budget > 0:
            w_sum = 0
            n_active = 0
            for i in range(n):
                if active[i]:
                    w_sum += weight_mv[i]
                    n_active += 1
            if n_active == 0:
                break

            any_sat = 0
            for i in range(n):
                if active[i]:
                    d_val = dens_mv[i]
                    if (budget * weight_mv[i]) // w_sum >= d_val:
                        take[i] = d_val
                        budget -= d_val
                        active[i] = 0
                        any_sat = 1
            if not any_sat:
                break

    # Phase B — Exact integer floor + deterministic (-r, -w, spec_idx) remainder
    if budget > 0 and n_active > 0:
        rem_items = <RemItem *>malloc(n_active * sizeof(RemItem))
        if not rem_items:
            free(active)
            free(take)
            raise MemoryError()

        with nogil:
            w_sum = 0
            for i in range(n):
                if active[i]:
                    w_sum += weight_mv[i]

            assigned = 0
            n_active = 0
            for i in range(n):
                if active[i]:
                    w_val = weight_mv[i]
                    prod = budget * w_val
                    q = prod // w_sum
                    r = prod % w_sum
                    take[i] = <uint32_t>q
                    assigned += q
                    rem_items[n_active].r = r
                    rem_items[n_active].w = w_val
                    rem_items[n_active].spec_idx = spec_mv[i]
                    rem_items[n_active].cand_idx = <uint32_t>i
                    n_active += 1

            leftover = budget - assigned
            if leftover > 0:
                qsort(rem_items, n_active, sizeof(RemItem), _cmp_rem_item)
                for i in range(<Py_ssize_t>leftover):
                    take[rem_items[i].cand_idx] += 1
            budget = 0

        free(rem_items)

    # Count non-zero deltas and pack contiguous sorted arrays (p_mv is already ascending)
    cdef Py_ssize_t out_n = 0
    with nogil:
        for i in range(n):
            if take[i] > 0:
                out_n += 1

    cdef c_array dp_arr = clone(_UINT32_TMPL, out_n, False)
    cdef c_array dold_arr = clone(_UINT32_TMPL, out_n, False)
    cdef c_array dnew_arr = clone(_UINT32_TMPL, out_n, False)
    cdef uint32_t *dp_ptr = dp_arr.data.as_uints
    cdef uint32_t *dold_ptr = dold_arr.data.as_uints
    cdef uint32_t *dnew_ptr = dnew_arr.data.as_uints

    removed_iso = []
    removed_nz = []
    cdef Py_ssize_t out_i = 0
    cdef uint32_t d_pre, d_post, t_val, p_val

    for i in range(n):
        t_val = take[i]
        if t_val > 0:
            p_val = p_mv[i]
            d_pre = dens_mv[i]
            d_post = d_pre - t_val
            dp_ptr[out_i] = p_val
            dold_ptr[out_i] = d_pre
            dnew_ptr[out_i] = d_post
            out_i += 1
            if d_pre >= ISO_THRESH_DFIX and d_post < ISO_THRESH_DFIX:
                removed_iso.append(p_val)
            if d_post == 0:
                removed_nz.append(p_val)

    free(active)
    free(take)
    return dp_arr, dold_arr, dnew_arr, removed_iso, removed_nz


def build_padded_masks_fast(const uint32_t[:] density_mv):
    """Build 74^3 padded bytearray masks for V_iso and V_nz plus exact counts."""
    cdef bytearray iso_mask = bytearray(PAD_N)
    cdef bytearray nz_mask = bytearray(PAD_N)
    cdef uint8_t[:] iso_mv = iso_mask
    cdef uint8_t[:] nz_mv = nz_mask

    cdef int iso_count = 0
    cdef int nz_count = 0
    cdef int i, j, k, p = 0, base_i, base_ij, q
    cdef uint32_t d

    with nogil:
        for i in range(GRID_L):
            base_i = (i + 1) * PAD_L2
            for j in range(GRID_L):
                base_ij = base_i + (j + 1) * PAD_L + 1
                for k in range(GRID_L):
                    d = density_mv[p]
                    if d != 0:
                        q = base_ij + k
                        nz_mv[q] = 1
                        nz_count += 1
                        if d >= ISO_THRESH_DFIX:
                            iso_mv[q] = 1
                            iso_count += 1
                    p += 1

    return iso_mask, nz_mask, iso_count, nz_count


def count_components_global_fast(const uint8_t[:] pad_mask_mv) -> int:
    """Exact full-grid 6-connected component count on a 74^3 padded mask."""
    cdef uint8_t *visited = <uint8_t *>malloc(PAD_N * sizeof(uint8_t))
    cdef int32_t *stack = <int32_t *>malloc(GRID_N * sizeof(int32_t))
    if not visited or not stack:
        free(visited)
        free(stack)
        raise MemoryError()
    memset(visited, 0, PAD_N * sizeof(uint8_t))

    cdef int comps = 0
    cdef int i, j, k, base_i, base_ij, q, top, cur, n

    with nogil:
        for i in range(GRID_L):
            base_i = (i + 1) * PAD_L2
            for j in range(GRID_L):
                base_ij = base_i + (j + 1) * PAD_L + 1
                for k in range(GRID_L):
                    q = base_ij + k
                    if pad_mask_mv[q] and not visited[q]:
                        comps += 1
                        visited[q] = 1
                        stack[0] = q
                        top = 1
                        while top > 0:
                            top -= 1
                            cur = stack[top]
                            n = cur + 1
                            if pad_mask_mv[n] and not visited[n]:
                                visited[n] = 1
                                stack[top] = n
                                top += 1
                            n = cur - 1
                            if pad_mask_mv[n] and not visited[n]:
                                visited[n] = 1
                                stack[top] = n
                                top += 1
                            n = cur + PAD_L
                            if pad_mask_mv[n] and not visited[n]:
                                visited[n] = 1
                                stack[top] = n
                                top += 1
                            n = cur - PAD_L
                            if pad_mask_mv[n] and not visited[n]:
                                visited[n] = 1
                                stack[top] = n
                                top += 1
                            n = cur + PAD_L2
                            if pad_mask_mv[n] and not visited[n]:
                                visited[n] = 1
                                stack[top] = n
                                top += 1
                            n = cur - PAD_L2
                            if pad_mask_mv[n] and not visited[n]:
                                visited[n] = 1
                                stack[top] = n
                                top += 1

    free(visited)
    free(stack)
    return comps


def global_reach_count_fast(const uint8_t[:] pad_mask_mv, int start_q):
    """Single-component BFS from start_q on padded 74^3 mask.
    Returns (visited_count, visited_bytearray).
    """
    cdef bytearray visited_ba = bytearray(PAD_N)
    if start_q < 0 or start_q >= PAD_N or not pad_mask_mv[start_q]:
        return 0, visited_ba

    cdef uint8_t[:] visited = visited_ba
    cdef int32_t *stack = <int32_t *>malloc(GRID_N * sizeof(int32_t))
    if not stack:
        raise MemoryError()

    cdef int top = 1
    cdef int count = 1
    cdef int cur, n
    visited[start_q] = 1
    stack[0] = start_q

    with nogil:
        while top > 0:
            top -= 1
            cur = stack[top]
            n = cur + 1
            if pad_mask_mv[n] and not visited[n]:
                visited[n] = 1
                count += 1
                stack[top] = n
                top += 1
            n = cur - 1
            if pad_mask_mv[n] and not visited[n]:
                visited[n] = 1
                count += 1
                stack[top] = n
                top += 1
            n = cur + PAD_L
            if pad_mask_mv[n] and not visited[n]:
                visited[n] = 1
                count += 1
                stack[top] = n
                top += 1
            n = cur - PAD_L
            if pad_mask_mv[n] and not visited[n]:
                visited[n] = 1
                count += 1
                stack[top] = n
                top += 1
            n = cur + PAD_L2
            if pad_mask_mv[n] and not visited[n]:
                visited[n] = 1
                count += 1
                stack[top] = n
                top += 1
            n = cur - PAD_L2
            if pad_mask_mv[n] and not visited[n]:
                visited[n] = 1
                count += 1
                stack[top] = n
                top += 1

    free(stack)
    return count, visited_ba


def apply_packed_deltas_fast(
    uint32_t[:] density_mv,
    uint8_t[:] iso_mask_mv,
    uint8_t[:] nz_mask_mv,
    const uint32_t[:] dp_mv,
    const uint32_t[:] dold_mv,
    const uint32_t[:] dnew_mv,
):
    """Atomically validate and apply packed deltas to live density and padded masks.
    Returns (delta_mass: int, delta_occ: int, delta_iso: int).
    Raises ValueError on precondition mismatch without mutating any cell.
    """
    cdef Py_ssize_t n = dp_mv.shape[0]
    cdef Py_ssize_t idx
    cdef uint32_t p, old_d, new_d
    cdef int i, rem, j, k, q
    cdef int64_t delta_mass = 0
    cdef int64_t delta_occ = 0
    cdef int64_t delta_iso = 0

    # Atomic precondition validation pass before mutating
    for idx in range(n):
        p = dp_mv[idx]
        old_d = dold_mv[idx]
        new_d = dnew_mv[idx]
        if p >= GRID_N:
            raise ValueError(f"Delta p={p} out of range")
        if density_mv[p] != old_d:
            raise ValueError(
                f"Delta precondition mismatch at p={p}: live={density_mv[p]} != delta.old={old_d}"
            )
        if new_d > old_d:
            raise ValueError(f"Delta increases density at p={p}")

    with nogil:
        for idx in range(n):
            p = dp_mv[idx]
            old_d = dold_mv[idx]
            new_d = dnew_mv[idx]
            density_mv[p] = new_d
            delta_mass += <int64_t>(old_d - new_d)
            i = <int>(p // GRID_L2)
            rem = <int>(p % GRID_L2)
            j = rem // GRID_L
            k = rem % GRID_L
            q = ((i + 1) * PAD_L + (j + 1)) * PAD_L + (k + 1)
            if old_d > 0 and new_d == 0:
                nz_mask_mv[q] = 0
                delta_occ -= 1
            if old_d >= ISO_THRESH_DFIX and new_d < ISO_THRESH_DFIX:
                iso_mask_mv[q] = 0
                delta_iso -= 1

    return delta_mass, delta_occ, delta_iso


def transpose_hardness_spec_to_lex_fast(const uint16_t[:] hardness_spec_mv):
    """Transpose Q8.8 hardness LUT from spec index (i + 72*j + 5184*k) to lex
    index ((i*72 + j)*72 + k), validating every cell has hardness > 0.
    """
    cdef c_array out = clone(array("H"), GRID_N, False)
    cdef uint16_t *out_ptr = out.data.as_ushorts
    cdef int i, j, k, k_base, jk_base, spec_idx, p
    cdef uint16_t h_val
    cdef int bad_idx = -1

    with nogil:
        for k in range(GRID_L):
            k_base = k * GRID_L2
            for j in range(GRID_L):
                jk_base = k_base + j * GRID_L
                for i in range(GRID_L):
                    spec_idx = jk_base + i
                    h_val = hardness_spec_mv[spec_idx]
                    if h_val == 0:
                        bad_idx = spec_idx
                        break
                    p = (i * GRID_L + j) * GRID_L + k
                    out_ptr[p] = h_val
                if bad_idx >= 0:
                    break
            if bad_idx >= 0:
                break

    if bad_idx >= 0:
        raise ValueError(f"Zero hardness_q8 at spec_idx={bad_idx}")
    return out


def format_canonical_fingerprint_bytes_fast(const uint32_t[:] density_mv) -> bytes:
    """Format canonical ASCII fingerprint byte stream `i,j,k,d;` in exact lex
    (i, j, k) order for SHA-256 hashing. Bit-for-bit identical to Python.
    """
    # Count occupied cells first for exact safe buffer allocation (max 24 bytes/cell)
    cdef Py_ssize_t occ = 0
    cdef Py_ssize_t p
    with nogil:
        for p in range(GRID_N):
            if density_mv[p] != 0:
                occ += 1
    if occ == 0:
        return b""

    cdef Py_ssize_t buf_cap = occ * 24 + 64
    cdef char *buf = <char *>malloc(buf_cap)
    if not buf:
        raise MemoryError()

    cdef Py_ssize_t pos = 0
    cdef int i, j, k, written
    cdef uint32_t d
    p = 0

    with nogil:
        for i in range(GRID_L):
            for j in range(GRID_L):
                for k in range(GRID_L):
                    d = density_mv[p]
                    if d != 0:
                        written = snprintf(
                            buf + pos,
                            buf_cap - pos,
                            "%d,%d,%d,%u;",
                            i,
                            j,
                            k,
                            d,
                        )
                        pos += written
                    p += 1

    try:
        return buf[:pos]
    finally:
        free(buf)


cdef inline void _put_u32_le(unsigned char *p, uint32_t v) noexcept nogil:
    p[0] = <unsigned char>(v & 0xFF)
    p[1] = <unsigned char>((v >> 8) & 0xFF)
    p[2] = <unsigned char>((v >> 16) & 0xFF)
    p[3] = <unsigned char>((v >> 24) & 0xFF)


def encode_packed_deltas_fast(
    const uint32_t[:] dp_mv,
    const uint32_t[:] dold_mv,
    const uint32_t[:] dnew_mv,
) -> bytes:
    """Little-endian cell-delta blob. Bit-identical to ``encode_deltas``."""
    cdef Py_ssize_t n = dp_mv.shape[0]
    if dold_mv.shape[0] != n or dnew_mv.shape[0] != n:
        raise ValueError("packed delta length mismatch")
    cdef bytearray buf = bytearray((1 + 3 * n) * 4)
    cdef unsigned char[:] raw = buf
    cdef unsigned char *base = &raw[0]
    cdef Py_ssize_t i
    cdef Py_ssize_t off = 4
    _put_u32_le(base, <uint32_t>n)
    for i in range(n):
        _put_u32_le(base + off, dp_mv[i])
        _put_u32_le(base + off + 4, dold_mv[i])
        _put_u32_le(base + off + 8, dnew_mv[i])
        off += 12
    return bytes(buf)
