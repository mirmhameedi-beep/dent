"""Exact 6-connectivity engine for C_iso (ISO-visible) and C_nz (nonzero-density).

Implements:
  1. Fast bounded local BFS when a strike removes cells from V_iso or V_nz.
  2. Exact global single-BFS fallback on a 1-cell zero-padded 74^3 bytearray
     (branchless 6-neighbor steps) whenever the local patch does not connect all
     surviving boundary neighbors.
  3. Strictly causal identification of newly detached sub-ISO components
     (detached_new) caused exclusively by the current strike's depleted set D_zero.

Pure-Python implementations (*_py) are preserved intact as the canonical
correctness reference and automatic runtime fallback when _fast_core is absent.
"""
from __future__ import annotations

from dataclasses import dataclass

from .constants import (
    GRID_L,
    ISO_THRESH_DFIX,
    PAD_L,
    PAD_L2,
    PAD_N,
    p_to_pad,
    pad_to_p,
)

try:
    from . import _fast_core as _FAST_CORE
except ImportError:  # pragma: no cover - pure-Python fallback path
    _FAST_CORE = None

# 6-neighbor offsets in the 74^3 padded grid
_PAD_OFFSETS: tuple[int, int, int, int, int, int] = (
    1,
    -1,
    PAD_L,
    -PAD_L,
    PAD_L2,
    -PAD_L2,
)


@dataclass(frozen=True)
class ConnectivityResult:
    connected: bool
    used_global_fallback: bool
    component_count_is_zero: bool = False


@dataclass(frozen=True)
class DetachedSubIsoResult:
    connected: bool
    used_global_fallback: bool
    detached_new_p: tuple[int, ...]
    has_non_causal_detached: bool


def build_padded_masks_py(density_arr) -> tuple[bytearray, bytearray, int, int]:
    """Pure-Python reference: build 74^3 padded masks for V_iso and V_nz."""
    iso_mask = bytearray(PAD_N)
    nz_mask = bytearray(PAD_N)
    iso_count = 0
    nz_count = 0
    L = GRID_L
    p = 0
    for i in range(L):
        base_i = (i + 1) * PAD_L2
        for j in range(L):
            base_ij = base_i + (j + 1) * PAD_L + 1
            for k in range(L):
                d = density_arr[p]
                if d:
                    q = base_ij + k
                    nz_mask[q] = 1
                    nz_count += 1
                    if d >= ISO_THRESH_DFIX:
                        iso_mask[q] = 1
                        iso_count += 1
                p += 1
    return iso_mask, nz_mask, iso_count, nz_count


def build_padded_masks(
    density_arr,
    *,
    use_fast_core: bool = True,
) -> tuple[bytearray, bytearray, int, int]:
    """Build 74^3 padded bytearray masks for V_iso and V_nz plus exact counts."""
    if use_fast_core and _FAST_CORE is not None:
        return _FAST_CORE.build_padded_masks_fast(density_arr)
    return build_padded_masks_py(density_arr)


def count_components_global_py(pad_mask: bytearray) -> int:
    """Pure-Python reference: exact full-grid 6-connected component count."""
    visited = bytearray(PAD_N)
    comps = 0
    o0, o1, o2, o3, o4, o5 = _PAD_OFFSETS
    L = GRID_L
    for i in range(L):
        base_i = (i + 1) * PAD_L2
        for j in range(L):
            base_ij = base_i + (j + 1) * PAD_L + 1
            for k in range(L):
                q = base_ij + k
                if pad_mask[q] and not visited[q]:
                    comps += 1
                    visited[q] = 1
                    stack = [q]
                    pop = stack.pop
                    append = stack.append
                    while stack:
                        cur = pop()
                        n = cur + o0
                        if pad_mask[n] and not visited[n]:
                            visited[n] = 1
                            append(n)
                        n = cur + o1
                        if pad_mask[n] and not visited[n]:
                            visited[n] = 1
                            append(n)
                        n = cur + o2
                        if pad_mask[n] and not visited[n]:
                            visited[n] = 1
                            append(n)
                        n = cur + o3
                        if pad_mask[n] and not visited[n]:
                            visited[n] = 1
                            append(n)
                        n = cur + o4
                        if pad_mask[n] and not visited[n]:
                            visited[n] = 1
                            append(n)
                        n = cur + o5
                        if pad_mask[n] and not visited[n]:
                            visited[n] = 1
                            append(n)
    return comps


def count_components_global(
    pad_mask: bytearray,
    *,
    use_fast_core: bool = True,
) -> int:
    """Exact full-grid 6-connected component count on a 74^3 padded mask."""
    if use_fast_core and _FAST_CORE is not None:
        return _FAST_CORE.count_components_global_fast(pad_mask)
    return count_components_global_py(pad_mask)


def _local_neighbors_connected(
    pad_mask: bytearray,
    removed_q: set[int],
    adj_q: list[int],
    pad_margin: int = 4,
) -> bool:
    """Check if all cells in adj_q are mutually connected within a local
    3D bounding box around removed_q, avoiding cells in removed_q.
    """
    if len(adj_q) <= 1:
        return True

    min_i = PAD_L
    max_i = 0
    min_j = PAD_L
    max_j = 0
    min_k = PAD_L
    max_k = 0
    for q in removed_q:
        ip, rem = divmod(q, PAD_L2)
        jp, kp = divmod(rem, PAD_L)
        if ip < min_i:
            min_i = ip
        if ip > max_i:
            max_i = ip
        if jp < min_j:
            min_j = jp
        if jp > max_j:
            max_j = jp
        if kp < min_k:
            min_k = kp
        if kp > max_k:
            max_k = kp

    lo_i = max(1, min_i - pad_margin)
    hi_i = min(GRID_L, max_i + pad_margin)
    lo_j = max(1, min_j - pad_margin)
    hi_j = min(GRID_L, max_j + pad_margin)
    lo_k = max(1, min_k - pad_margin)
    hi_k = min(GRID_L, max_k + pad_margin)

    targets = set(adj_q)
    start = adj_q[0]
    targets.discard(start)
    if not targets:
        return True

    visited = {start}
    stack = [start]
    pop = stack.pop
    append = stack.append
    o0, o1, o2, o3, o4, o5 = _PAD_OFFSETS

    while stack:
        cur = pop()
        for off in (o0, o1, o2, o3, o4, o5):
            nxt = cur + off
            if nxt in visited or not pad_mask[nxt]:
                continue
            ip, rem = divmod(nxt, PAD_L2)
            jp, kp = divmod(rem, PAD_L)
            if lo_i <= ip <= hi_i and lo_j <= jp <= hi_j and lo_k <= kp <= hi_k:
                visited.add(nxt)
                if nxt in targets:
                    targets.discard(nxt)
                    if not targets:
                        return True
                append(nxt)
    return False


def _global_reach_count_py(pad_mask: bytearray, start_q: int) -> tuple[int, bytearray]:
    """Pure-Python reference: single-component BFS from start_q on padded 74^3 mask."""
    visited = bytearray(PAD_N)
    if not pad_mask[start_q]:
        return 0, visited
    visited[start_q] = 1
    stack = [start_q]
    count = 1
    pop = stack.pop
    append = stack.append
    o0, o1, o2, o3, o4, o5 = _PAD_OFFSETS
    while stack:
        cur = pop()
        n = cur + o0
        if pad_mask[n] and not visited[n]:
            visited[n] = 1
            count += 1
            append(n)
        n = cur + o1
        if pad_mask[n] and not visited[n]:
            visited[n] = 1
            count += 1
            append(n)
        n = cur + o2
        if pad_mask[n] and not visited[n]:
            visited[n] = 1
            count += 1
            append(n)
        n = cur + o3
        if pad_mask[n] and not visited[n]:
            visited[n] = 1
            count += 1
            append(n)
        n = cur + o4
        if pad_mask[n] and not visited[n]:
            visited[n] = 1
            count += 1
            append(n)
        n = cur + o5
        if pad_mask[n] and not visited[n]:
            visited[n] = 1
            count += 1
            append(n)
    return count, visited


def _global_reach_count(
    pad_mask: bytearray,
    start_q: int,
    *,
    use_fast_core: bool = True,
) -> tuple[int, bytearray]:
    if use_fast_core and _FAST_CORE is not None:
        return _FAST_CORE.global_reach_count_fast(pad_mask, start_q)
    return _global_reach_count_py(pad_mask, start_q)


def check_iso_connectivity_after_removal(
    iso_pad_mask: bytearray,
    iso_count_pre: int,
    removed_iso_p: list[int],
    force_global: bool = False,
    *,
    use_fast_core: bool = True,
) -> ConnectivityResult:
    """Check whether V_iso remains a single 6-connected body after removing
    `removed_iso_p` from V_iso. Non-mutating (restores mask in finally).
    """
    if not removed_iso_p:
        return ConnectivityResult(
            connected=(iso_count_pre > 0),
            used_global_fallback=False,
            component_count_is_zero=(iso_count_pre == 0),
        )

    iso_count_after = iso_count_pre - len(removed_iso_p)
    if iso_count_after <= 0:
        return ConnectivityResult(
            connected=False,
            used_global_fallback=False,
            component_count_is_zero=True,
        )

    removed_q = {p_to_pad(p) for p in removed_iso_p}
    for q in removed_q:
        iso_pad_mask[q] = 0

    try:
        adj_set: set[int] = set()
        for q in removed_q:
            for off in _PAD_OFFSETS:
                n = q + off
                if iso_pad_mask[n]:
                    adj_set.add(n)

        if not adj_set:
            return ConnectivityResult(connected=False, used_global_fallback=False)

        adj_q = sorted(adj_set)
        if not force_global and _local_neighbors_connected(iso_pad_mask, removed_q, adj_q):
            return ConnectivityResult(connected=True, used_global_fallback=False)

        reached, _ = _global_reach_count(
            iso_pad_mask, adj_q[0], use_fast_core=use_fast_core
        )
        return ConnectivityResult(
            connected=(reached == iso_count_after),
            used_global_fallback=True,
        )
    finally:
        for q in removed_q:
            iso_pad_mask[q] = 1


def check_nz_and_find_causal_detached(
    nz_pad_mask: bytearray,
    iso_pad_mask: bytearray,
    nz_count_pre: int,
    removed_nz_p: list[int],
    removed_iso_p: list[int],
    iso_seed_q: int | None = None,
    force_global: bool = False,
    *,
    use_fast_core: bool = True,
) -> DetachedSubIsoResult:
    r"""Check whether V_nz remains a single 6-connected body after removing
    `removed_nz_p` (D_zero).

    If disconnected, identifies ONLY causally newly detached sub-ISO components
    `detached_new` — i.e., disconnected components S of V_nz_after \ main_after
    that belonged to main_pre before this strike AND are 6-adjacent to D_zero.
    Non-mutating (restores masks in finally).
    """
    if not removed_nz_p:
        return DetachedSubIsoResult(
            connected=(nz_count_pre > 0),
            used_global_fallback=False,
            detached_new_p=(),
            has_non_causal_detached=False,
        )

    nz_count_after = nz_count_pre - len(removed_nz_p)
    if nz_count_after <= 0:
        return DetachedSubIsoResult(
            connected=False,
            used_global_fallback=False,
            detached_new_p=(),
            has_non_causal_detached=False,
        )

    removed_nz_q = {p_to_pad(p) for p in removed_nz_p}
    removed_iso_q = {p_to_pad(p) for p in removed_iso_p}

    for q in removed_nz_q:
        nz_pad_mask[q] = 0
    for q in removed_iso_q:
        iso_pad_mask[q] = 0

    try:
        adj_set: set[int] = set()
        for q in removed_nz_q:
            for off in _PAD_OFFSETS:
                n = q + off
                if nz_pad_mask[n]:
                    adj_set.add(n)

        if not adj_set:
            return DetachedSubIsoResult(
                connected=False,
                used_global_fallback=False,
                detached_new_p=(),
                has_non_causal_detached=True,
            )

        adj_q = sorted(adj_set)
        if not force_global and _local_neighbors_connected(nz_pad_mask, removed_nz_q, adj_q):
            return DetachedSubIsoResult(
                connected=True,
                used_global_fallback=False,
                detached_new_p=(),
                has_non_causal_detached=False,
            )

        seed_q = iso_seed_q
        if seed_q is None or not iso_pad_mask[seed_q]:
            seed_q = None
            for q in adj_q:
                if iso_pad_mask[q]:
                    seed_q = q
                    break
        if seed_q is None:
            L = GRID_L
            for i in range(L):
                base_i = (i + 1) * PAD_L2
                for j in range(L):
                    base_ij = base_i + (j + 1) * PAD_L + 1
                    for k in range(L):
                        q = base_ij + k
                        if iso_pad_mask[q]:
                            seed_q = q
                            break
                    if seed_q is not None:
                        break
                if seed_q is not None:
                    break

        if seed_q is None:
            return DetachedSubIsoResult(
                connected=False,
                used_global_fallback=True,
                detached_new_p=(),
                has_non_causal_detached=True,
            )

        main_count, visited = _global_reach_count(
            nz_pad_mask, seed_q, use_fast_core=use_fast_core
        )
        if main_count == nz_count_after:
            return DetachedSubIsoResult(
                connected=True,
                used_global_fallback=True,
                detached_new_p=(),
                has_non_causal_detached=False,
            )

        detached_q_list: list[int] = []
        o0, o1, o2, o3, o4, o5 = _PAD_OFFSETS
        for start in adj_q:
            if visited[start]:
                continue
            visited[start] = 1
            comp = [start]
            stack = [start]
            pop = stack.pop
            append = stack.append
            while stack:
                cur = pop()
                for off in (o0, o1, o2, o3, o4, o5):
                    n = cur + off
                    if nz_pad_mask[n] and not visited[n]:
                        visited[n] = 1
                        comp.append(n)
                        append(n)
            detached_q_list.extend(comp)

        has_non_causal = (main_count + len(detached_q_list)) != nz_count_after

        if detached_q_list:
            for q in removed_nz_q:
                nz_pad_mask[q] = 1
            _, pre_visited = _global_reach_count(
                nz_pad_mask, seed_q, use_fast_core=use_fast_core
            )
            for q in removed_nz_q:
                nz_pad_mask[q] = 0
            causal_q = [q for q in detached_q_list if pre_visited[q]]
            if len(causal_q) != len(detached_q_list):
                has_non_causal = True
            detached_q_list = causal_q

        detached_p = tuple(sorted(pad_to_p(q) for q in detached_q_list))
        return DetachedSubIsoResult(
            connected=False,
            used_global_fallback=True,
            detached_new_p=detached_p,
            has_non_causal_detached=has_non_causal,
        )
    finally:
        for q in removed_nz_q:
            nz_pad_mask[q] = 1
        for q in removed_iso_q:
            iso_pad_mask[q] = 1
