"""Authoritative Stage 1 StoneState: non-mutating strike evaluation, post-commit
proposal application, decoupled dirty/versioned canonical physical-state
fingerprints, packed deltas, and checksummed binary snapshots.

Design guarantees:
  - evaluate_strike(...) NEVER mutates StoneState.
  - apply_proposal(proposal) enforces strict base_state_version fencing and
    applies only accepted proposals atomically to live memory.
  - Exact material conservation:
        mass_dfix + consumed_ordinary + terminal_disposal == M0_dfix
  - Ordinary removal and terminal disposal are tracked strictly separately.
  - Physical-state fingerprint uses dirty/versioned caching:
      * Physical mutation marks cached fingerprint dirty.
      * Synchronous hot strike path does NOT run full-grid SHA-256 unless
        explicitly requested via compute_fingerprint=True.
      * Explicit physical_fingerprint() / physical_fingerprint_with_version(),
        snapshot export/load, and verification checkpoints compute the exact
        canonical SHA-256 against the consistent state_version.
  - No runtime dependency on Python pickle or floating-point math.
    Delta packing prefers the compiled core, then optional NumPy on
    little-endian hosts when that export is absent, then the struct reference.
    Strike evaluation does not require NumPy.
"""
from __future__ import annotations

import hashlib
import struct
import sys
import zlib
from array import array
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable

from .asset import LoadedStoneAsset, compute_physical_fingerprint, load_stone_binary
from .carving import (
    build_candidate_kernel_packed,
    waterfill_allocate_packed,
)
from .connectivity import (
    build_padded_masks,
    check_iso_connectivity_after_removal,
    check_nz_and_find_causal_detached,
    count_components_global,
)
from .constants import (
    DENS_MAX_DFIX,
    DFIX,
    GRID_L,
    GRID_N,
    ISO_THRESH_DFIX,
    L0_LIFETIME,
    PERMITTED_TOOLS,
    SNAPSHOT_FORMAT_VERSION,
    SNAPSHOT_MAGIC,
    p_to_pad,
)
from .fixed_math import compute_allowance_dfix
from .raycast import RayHit, resolve_iso_ray

try:
    from . import _fast_core as _FAST_CORE
except ImportError:  # pragma: no cover - pure-Python fallback path
    _FAST_CORE = None

SNAPSHOT_HEADER_STRUCT = struct.Struct("<8sIIIQQQQQQQQQQIIB3xI32s32s")

_DELTA_HEADER_STRUCT = struct.Struct("<I")
_DELTA_ENTRY_STRUCT = struct.Struct("<III")
_EMPTY_U32 = array("I")
_EMPTY_FP_HEX = hashlib.sha256(b"").hexdigest()


@dataclass(frozen=True, slots=True)
class CellDelta:
    p: int             # lex flat index (i*72 + j)*72 + k
    old_density: int   # pre-strike density_dfix
    new_density: int   # post-strike density_dfix


@dataclass(frozen=True)
class StrikeProposal:
    ok: bool
    reason: str
    detail: str
    k_req: int
    k_eff: int
    allowance_dfix: int
    removed_dfix: int
    ordinary_removed_dfix: int
    terminal_disposal_dfix: int
    base_state_version: int
    next_state_version: int
    next_life_spent: int
    next_action_count: int
    next_completed: bool
    hit_point_fix: tuple[int, int, int] | None
    normal_fix: tuple[int, int, int] | None
    hit_node_cell: tuple[int, int, int] | None
    detached_swept_p: tuple[int, ...]
    candidate_count: int
    fingerprint_after: str | None
    fingerprint_version: int | None
    used_global_connectivity_fallback: bool
    # Contiguous packed uint32 delta buffers (strictly sorted by p ascending)
    _dp_arr: array = field(default_factory=lambda: _EMPTY_U32)
    _dold_arr: array = field(default_factory=lambda: _EMPTY_U32)
    _dnew_arr: array = field(default_factory=lambda: _EMPTY_U32)
    # Signed occupancy deltas from the same threshold rules as apply_proposal.
    # None forces a density walk (injected proposals that did not classify).
    _delta_occ: int | None = None
    _delta_iso: int | None = None

    @property
    def changed_cells(self) -> int:
        return len(self._dp_arr)

    @property
    def cell_deltas(self) -> tuple[CellDelta, ...]:
        """Materialize immutable CellDelta tuple lazily from packed uint32 buffers."""
        dp = self._dp_arr
        dold = self._dold_arr
        dnew = self._dnew_arr
        n = len(dp)
        if n == 0:
            return ()
        cls = CellDelta
        return tuple(cls(dp[i], dold[i], dnew[i]) for i in range(n))


def _encode_packed_struct(dp: array, dold: array, dnew: array) -> bytes:
    n = len(dp)
    buf = bytearray(_DELTA_HEADER_STRUCT.size + n * _DELTA_ENTRY_STRUCT.size)
    _DELTA_HEADER_STRUCT.pack_into(buf, 0, n)
    off = _DELTA_HEADER_STRUCT.size
    pack = _DELTA_ENTRY_STRUCT.pack_into
    for i in range(n):
        pack(buf, off, dp[i], dold[i], dnew[i])
        off += _DELTA_ENTRY_STRUCT.size
    return bytes(buf)


def _encode_packed_little_endian(dp: array, dold: array, dnew: array) -> bytes | None:
    """Pack `<I count><III p, old, new>*n` without a per-cell Python loop.

    Prefers the compiled core. NumPy is only a fallback when that export is
    absent (older extension) and only on little-endian hosts, where `<u4`
    matches the canonical layout. Returns None to use the struct reference.
    """
    if _FAST_CORE is not None:
        fast = getattr(_FAST_CORE, "encode_packed_deltas_fast", None)
        if fast is not None:
            return fast(dp, dold, dnew)
    if sys.byteorder != "little":
        return None
    try:
        import numpy as np
    except ImportError:
        return None
    n = len(dp)
    out = np.empty(1 + 3 * n, dtype="<u4")
    out[0] = n
    if n:
        out[1::3] = np.frombuffer(memoryview(dp), dtype=np.uint32, count=n)
        out[2::3] = np.frombuffer(memoryview(dold), dtype=np.uint32, count=n)
        out[3::3] = np.frombuffer(memoryview(dnew), dtype=np.uint32, count=n)
    return out.tobytes()


def encode_deltas(deltas: tuple[CellDelta, ...] | StrikeProposal) -> bytes:
    """Serialize cell deltas into deterministic little-endian binary bytes."""
    if isinstance(deltas, StrikeProposal):
        packed = _encode_packed_little_endian(
            deltas._dp_arr, deltas._dold_arr, deltas._dnew_arr
        )
        if packed is not None:
            return packed
        return _encode_packed_struct(deltas._dp_arr, deltas._dold_arr, deltas._dnew_arr)

    buf = bytearray(_DELTA_HEADER_STRUCT.size + len(deltas) * _DELTA_ENTRY_STRUCT.size)
    _DELTA_HEADER_STRUCT.pack_into(buf, 0, len(deltas))
    off = _DELTA_HEADER_STRUCT.size
    pack = _DELTA_ENTRY_STRUCT.pack_into
    for d in deltas:
        pack(buf, off, d.p, d.old_density, d.new_density)
        off += _DELTA_ENTRY_STRUCT.size
    return bytes(buf)


def decode_deltas(blob: bytes) -> tuple[CellDelta, ...]:
    """Deserialize binary cell deltas back into immutable CellDelta tuple."""
    if len(blob) < _DELTA_HEADER_STRUCT.size:
        raise ValueError("Truncated delta payload")
    (count,) = _DELTA_HEADER_STRUCT.unpack_from(blob, 0)
    expected = _DELTA_HEADER_STRUCT.size + count * _DELTA_ENTRY_STRUCT.size
    if len(blob) != expected:
        raise ValueError(f"Delta size mismatch: got {len(blob)}, expected {expected}")
    unpack = _DELTA_ENTRY_STRUCT.unpack_from
    off = _DELTA_HEADER_STRUCT.size
    out: list[CellDelta] = []
    for _ in range(count):
        p, old_d, new_d = unpack(blob, off)
        out.append(CellDelta(p=p, old_density=old_d, new_density=new_d))
        off += _DELTA_ENTRY_STRUCT.size
    return tuple(out)


def _merge_detached_and_rest_packed(
    density_arr: array,
    detached_sorted_p: tuple[int, ...],
    dp_rest: array,
    dold_rest: array,
    dnew_rest: array,
) -> tuple[array, array, array, list[int], list[int]]:
    """Merge sorted detached_new cells (swept cleanly to 0) with sorted rest deltas
    in O(|detached| + |rest|) preserving strict ascending p order.
    """
    n_det = len(detached_sorted_p)
    n_rest = len(dp_rest)
    total = n_det + n_rest
    dp = array("I", [0]) * total
    dold = array("I", [0]) * total
    dnew = array("I", [0]) * total
    removed_iso: list[int] = []
    removed_nz: list[int] = []

    i_det = 0
    i_rest = 0
    out_i = 0
    while i_det < n_det and i_rest < n_rest:
        p_det = detached_sorted_p[i_det]
        p_r = dp_rest[i_rest]
        if p_det < p_r:
            d_pre = density_arr[p_det]
            dp[out_i] = p_det
            dold[out_i] = d_pre
            dnew[out_i] = 0
            if d_pre >= ISO_THRESH_DFIX:
                removed_iso.append(p_det)
            removed_nz.append(p_det)
            i_det += 1
        else:
            d_pre = dold_rest[i_rest]
            d_post = dnew_rest[i_rest]
            dp[out_i] = p_r
            dold[out_i] = d_pre
            dnew[out_i] = d_post
            if d_pre >= ISO_THRESH_DFIX and d_post < ISO_THRESH_DFIX:
                removed_iso.append(p_r)
            if d_post == 0:
                removed_nz.append(p_r)
            i_rest += 1
        out_i += 1

    while i_det < n_det:
        p_det = detached_sorted_p[i_det]
        d_pre = density_arr[p_det]
        dp[out_i] = p_det
        dold[out_i] = d_pre
        dnew[out_i] = 0
        if d_pre >= ISO_THRESH_DFIX:
            removed_iso.append(p_det)
        removed_nz.append(p_det)
        i_det += 1
        out_i += 1

    while i_rest < n_rest:
        p_r = dp_rest[i_rest]
        d_pre = dold_rest[i_rest]
        d_post = dnew_rest[i_rest]
        dp[out_i] = p_r
        dold[out_i] = d_pre
        dnew[out_i] = d_post
        if d_pre >= ISO_THRESH_DFIX and d_post < ISO_THRESH_DFIX:
            removed_iso.append(p_r)
        if d_post == 0:
            removed_nz.append(p_r)
        i_rest += 1
        out_i += 1

    return dp, dold, dnew, removed_iso, removed_nz


def _apply_packed_deltas_py(
    density_arr: array,
    iso_mask: bytearray,
    nz_mask: bytearray,
    dp: array,
    dold: array,
    dnew: array,
) -> tuple[int, int, int]:
    """Pure-Python reference atomic delta validation and application."""
    n = len(dp)
    for idx in range(n):
        p = dp[idx]
        old_d = dold[idx]
        new_d = dnew[idx]
        if p >= GRID_N:
            raise ValueError(f"Delta p={p} out of range")
        if density_arr[p] != old_d:
            raise ValueError(
                f"Delta precondition mismatch at p={p}: live={density_arr[p]} != delta.old={old_d}"
            )
        if new_d > old_d:
            raise ValueError(f"Delta increases density at p={p}")

    delta_mass = 0
    delta_occ = 0
    delta_iso = 0
    for idx in range(n):
        p = dp[idx]
        old_d = dold[idx]
        new_d = dnew[idx]
        density_arr[p] = new_d
        delta_mass += old_d - new_d
        q = p_to_pad(p)
        if old_d > 0 and new_d == 0:
            nz_mask[q] = 0
            delta_occ -= 1
        if old_d >= ISO_THRESH_DFIX and new_d < ISO_THRESH_DFIX:
            iso_mask[q] = 0
            delta_iso -= 1
    return delta_mass, delta_occ, delta_iso


class StoneState:
    """Isolated, deterministic, server-authoritative Stone physics core."""

    def __init__(
        self,
        density: array,
        hardness_q8: array,
        *,
        L0: int = L0_LIFETIME,
        M0_dfix: int | None = None,
        q_base: int | None = None,
        remainder: int | None = None,
        life_spent: int = 0,
        action_count: int = 0,
        consumed_ordinary: int = 0,
        terminal_disposal: int = 0,
        completed: bool = False,
        state_version: int = 0,
        verify_invariants: bool = True,
        use_fast_core: bool = True,
        initial_fingerprint: str | None = None,
    ) -> None:
        if len(density) != GRID_N or len(hardness_q8) != GRID_N:
            raise ValueError(f"Expected grid arrays of length {GRID_N}")

        self._use_fast_core: bool = bool(use_fast_core and _FAST_CORE is not None)
        self._density = array("I", density)
        self._hardness_q8 = array("H", hardness_q8)

        self.L: int = GRID_L
        self.dfix: int = DFIX
        self.L0: int = int(L0)
        self.life_spent: int = int(life_spent)
        self.action_count: int = int(action_count)
        self.consumed_ordinary: int = int(consumed_ordinary)
        self.terminal_disposal: int = int(terminal_disposal)
        self.completed: bool = bool(completed)
        self.state_version: int = int(state_version)

        # Build padded connectivity masks and exact live mass/counts
        iso_mask, nz_mask, iso_cnt, nz_cnt = build_padded_masks(
            self._density, use_fast_core=self._use_fast_core
        )
        self._iso_mask = iso_mask
        self._nz_mask = nz_mask
        self.iso_count: int = iso_cnt
        self.occupied_count: int = nz_cnt
        self.mass_dfix: int = sum(self._density)

        if M0_dfix is None:
            self.M0_dfix = self.mass_dfix + self.consumed_ordinary + self.terminal_disposal
        else:
            self.M0_dfix = int(M0_dfix)

        if q_base is None or remainder is None:
            self.q_base, self.remainder = divmod(self.M0_dfix, self.L0)
        else:
            self.q_base = int(q_base)
            self.remainder = int(remainder)

        # Dirty/versioned physical-state fingerprint cache (NO upfront full-grid hash
        # if already verified via initial_fingerprint; otherwise computed lazily on demand)
        if initial_fingerprint is not None:
            self._cached_fp: str | None = initial_fingerprint
            self._cached_fp_version: int | None = self.state_version
            self._fp_dirty: bool = False
        else:
            self._cached_fp = None
            self._cached_fp_version = None
            self._fp_dirty = True

        if verify_invariants:
            self._assert_state_invariants()

    def clone(self) -> StoneState:
        """Independent copy for planning that must not mutate the cached tip."""
        cloned = object.__new__(StoneState)
        cloned._use_fast_core = self._use_fast_core
        cloned._density = array("I", self._density)
        cloned._hardness_q8 = array("H", self._hardness_q8)
        cloned.L = self.L
        cloned.dfix = self.dfix
        cloned.L0 = self.L0
        cloned.life_spent = self.life_spent
        cloned.action_count = self.action_count
        cloned.consumed_ordinary = self.consumed_ordinary
        cloned.terminal_disposal = self.terminal_disposal
        cloned.completed = self.completed
        cloned.state_version = self.state_version
        cloned._iso_mask = bytearray(self._iso_mask)
        cloned._nz_mask = bytearray(self._nz_mask)
        cloned.iso_count = self.iso_count
        cloned.occupied_count = self.occupied_count
        cloned.mass_dfix = self.mass_dfix
        cloned.M0_dfix = self.M0_dfix
        cloned.q_base = self.q_base
        cloned.remainder = self.remainder
        cloned._cached_fp = self._cached_fp
        cloned._cached_fp_version = self._cached_fp_version
        cloned._fp_dirty = self._fp_dirty
        return cloned

    @classmethod
    def from_asset(
        cls,
        asset: LoadedStoneAsset,
        verify_invariants: bool = True,
        *,
        use_fast_core: bool = True,
    ) -> StoneState:
        """Create a fresh StoneState at state_version=0 from a verified LoadedStoneAsset."""
        state = cls(
            density=asset.density,
            hardness_q8=asset.hardness_q8,
            L0=asset.L0,
            M0_dfix=asset.M0_dfix,
            q_base=asset.q_base_dfix,
            remainder=asset.remainder_dfix,
            life_spent=0,
            action_count=0,
            consumed_ordinary=0,
            terminal_disposal=0,
            completed=False,
            state_version=0,
            verify_invariants=verify_invariants,
            use_fast_core=use_fast_core,
            initial_fingerprint=asset.physical_fingerprint,
        )
        if verify_invariants and state.verify_full_fingerprint() != asset.physical_fingerprint:
            raise ValueError("Hydrated StoneState fingerprint mismatch with asset")
        return state

    @classmethod
    def from_binary_file(
        cls,
        path: str | Path,
        verify_invariants: bool = True,
        *,
        use_fast_core: bool = True,
    ) -> tuple[StoneState, LoadedStoneAsset]:
        asset = load_stone_binary(
            path,
            verify_connectivity=verify_invariants,
            use_fast_core=use_fast_core,
        )
        # Asset already verified connectivity + canonical fingerprint when verify_invariants=True;
        # hydrate directly and assert accounting/mass consistency without redundant double-BFS.
        state = cls(
            density=asset.density,
            hardness_q8=asset.hardness_q8,
            L0=asset.L0,
            M0_dfix=asset.M0_dfix,
            q_base=asset.q_base_dfix,
            remainder=asset.remainder_dfix,
            life_spent=0,
            action_count=0,
            consumed_ordinary=0,
            terminal_disposal=0,
            completed=False,
            state_version=0,
            verify_invariants=False,
            use_fast_core=use_fast_core,
            initial_fingerprint=asset.physical_fingerprint,
        )
        if verify_invariants:
            if state.mass_dfix != asset.M0_dfix or state.iso_count != asset.iso_count:
                raise ValueError("Hydrated StoneState mass/iso mismatch with asset")
        return state, asset

    @property
    def using_fast_core(self) -> bool:
        return self._use_fast_core

    @property
    def fingerprint_dirty(self) -> bool:
        return self._fp_dirty

    @property
    def life_remaining(self) -> int:
        return self.L0 - self.life_spent

    @property
    def sub_iso_count(self) -> int:
        return self.occupied_count - self.iso_count

    @property
    def density_view(self) -> memoryview:
        """Read-only view of the live uint32[72^3] density array."""
        return memoryview(self._density).toreadonly()

    @property
    def hardness_q8_view(self) -> memoryview:
        """Read-only view of the pre-baked uint16[72^3] Q8.8 hardness LUT."""
        return memoryview(self._hardness_q8).toreadonly()

    def density_at(self, i: int, j: int, k: int) -> int:
        return int(self._density[(i * GRID_L + j) * GRID_L + k])

    def physical_fingerprint_with_version(self) -> tuple[str, int]:
        """Return (canonical_sha256, state_version), recomputing lazily if dirty."""
        if (
            self._fp_dirty
            or self._cached_fp is None
            or self._cached_fp_version != self.state_version
        ):
            if self.completed and self.occupied_count == 0:
                fp = _EMPTY_FP_HEX
            else:
                fp = compute_physical_fingerprint(
                    self._density, use_fast_core=self._use_fast_core
                )
            self._cached_fp = fp
            self._cached_fp_version = self.state_version
            self._fp_dirty = False
        return self._cached_fp, self.state_version

    def physical_fingerprint(self) -> str:
        """Return exact canonical SHA-256 physical-state fingerprint (`aab34781...20` format)."""
        fp, _ = self.physical_fingerprint_with_version()
        return fp

    def verify_full_fingerprint(self) -> str:
        """Force full recomputation of canonical SHA-256 from live 72^3 density array
        and assert consistency with cached value if clean.
        """
        fp = compute_physical_fingerprint(self._density, use_fast_core=self._use_fast_core)
        if not self._fp_dirty and self._cached_fp is not None:
            assert fp == self._cached_fp, f"Cached fp {self._cached_fp} != full fp {fp}"
            assert self._cached_fp_version == self.state_version
        self._cached_fp = fp
        self._cached_fp_version = self.state_version
        self._fp_dirty = False
        return fp

    def connectivity_counts(self) -> tuple[int, int]:
        """Exact global (C_iso, C_nz) 6-connected component counts (audit helper)."""
        return (
            count_components_global(self._iso_mask, use_fast_core=self._use_fast_core),
            count_components_global(self._nz_mask, use_fast_core=self._use_fast_core),
        )

    def _assert_state_invariants(self) -> None:
        if self.q_base * self.L0 + self.remainder != self.M0_dfix:
            raise ValueError("Euclidean accounting identity violated")
        if self.mass_dfix + self.consumed_ordinary + self.terminal_disposal != self.M0_dfix:
            raise ValueError(
                f"Material conservation violated: {self.mass_dfix} + "
                f"{self.consumed_ordinary} + {self.terminal_disposal} != {self.M0_dfix}"
            )
        if not (0 <= self.life_spent <= self.L0):
            raise ValueError(f"Invalid life_spent={self.life_spent}")
        if self.completed:
            if self.mass_dfix != 0 or self.occupied_count != 0 or self.iso_count != 0:
                raise ValueError("Completed stone must have zero remaining mass/cells")
            if self.life_spent != self.L0:
                raise ValueError("Completed stone must have life_spent == L0")
        else:
            c_iso, c_nz = self.connectivity_counts()
            if c_iso != 1:
                raise ValueError(f"Precondition C_iso == 1 violated: got {c_iso}")
            if c_nz != 1:
                raise ValueError(f"Precondition C_nz == 1 violated: got {c_nz}")

    def _make_rejection(
        self,
        reason: str,
        detail: str,
        k_req: int,
        *,
        hit: RayHit | None = None,
        candidate_count: int = 0,
        used_global_fallback: bool = False,
        compute_fingerprint: bool = False,
    ) -> StrikeProposal:
        fp: str | None = None
        fp_ver: int | None = None
        if compute_fingerprint:
            fp, fp_ver = self.physical_fingerprint_with_version()
        elif not self._fp_dirty and self._cached_fp is not None:
            fp = self._cached_fp
            fp_ver = self._cached_fp_version
        return StrikeProposal(
            ok=False,
            reason=reason,
            detail=detail,
            k_req=k_req,
            k_eff=0,
            allowance_dfix=0,
            removed_dfix=0,
            ordinary_removed_dfix=0,
            terminal_disposal_dfix=0,
            base_state_version=self.state_version,
            next_state_version=self.state_version,
            next_life_spent=self.life_spent,
            next_action_count=self.action_count,
            next_completed=self.completed,
            hit_point_fix=hit.hit_point_fix if hit else None,
            normal_fix=hit.normal_fix if hit else None,
            hit_node_cell=hit.node_cell if hit else None,
            detached_swept_p=(),
            candidate_count=candidate_count,
            fingerprint_after=fp,
            fingerprint_version=fp_ver,
            used_global_connectivity_fallback=used_global_fallback,
        )

    def _compute_post_fingerprint_non_mutating(
        self,
        dp: array,
        dold: array,
        dnew: array,
        is_empty_after: bool = False,
    ) -> str:
        """Compute exact post-strike canonical SHA-256 without mutating self."""
        if is_empty_after:
            return _EMPTY_FP_HEX
        n = len(dp)
        dens = self._density
        for idx in range(n):
            dens[dp[idx]] = dnew[idx]
        try:
            return compute_physical_fingerprint(dens, use_fast_core=self._use_fast_core)
        finally:
            for idx in range(n):
                dens[dp[idx]] = dold[idx]

    def evaluate_strike(
        self,
        ray_origin_fix: tuple[int, int, int],
        ray_dir_fix: tuple[int, int, int],
        tool_k: int,
        *,
        allow_unpermitted_tool: bool = False,
        compute_fingerprint: bool = False,
        force_global_connectivity: bool = False,
    ) -> StrikeProposal:
        """Non-mutating authoritative strike evaluation.

        Note: compute_fingerprint defaults to False to keep full-grid SHA-256
        decoupled from the synchronous per-strike physics path. Pass
        compute_fingerprint=True to explicitly compute fingerprint_after for
        the proposal's next_state_version.
        """
        k_req = int(tool_k)
        if not allow_unpermitted_tool and k_req not in PERMITTED_TOOLS:
            return self._make_rejection(
                "invalid_tool",
                f"tool_k={k_req} not permitted",
                k_req,
                compute_fingerprint=compute_fingerprint,
            )
        if k_req <= 0:
            return self._make_rejection(
                "invalid_tool",
                f"tool_k={k_req} must be positive",
                k_req,
                compute_fingerprint=compute_fingerprint,
            )

        if self.completed or self.life_spent >= self.L0:
            return self._make_rejection(
                "completed",
                "stone already completed",
                k_req,
                compute_fingerprint=compute_fingerprint,
            )

        hit = resolve_iso_ray(self._density, ray_origin_fix, ray_dir_fix)
        if hit is None:
            return self._make_rejection(
                "miss",
                "ray missed ISO=120 surface",
                k_req,
                compute_fingerprint=compute_fingerprint,
            )

        remaining_life = self.L0 - self.life_spent
        k_eff = min(k_req, remaining_life)
        is_finishing = (self.life_spent + k_eff) >= self.L0

        # Terminal disposal branch (distinct from ordinary removal)
        if is_finishing:
            occ = self.occupied_count
            dp = array("I", [0]) * occ
            dold = array("I", [0]) * occ
            dnew = array("I", [0]) * occ
            out_i = 0
            dens = self._density
            for p in range(GRID_N):
                d = dens[p]
                if d:
                    dp[out_i] = p
                    dold[out_i] = d
                    out_i += 1
            fp_after = _EMPTY_FP_HEX if compute_fingerprint else None
            fp_ver = (self.state_version + 1) if compute_fingerprint else None
            return StrikeProposal(
                ok=True,
                reason="terminal_disposal",
                detail="finishing strike cleared remaining stone mass",
                k_req=k_req,
                k_eff=k_eff,
                allowance_dfix=0,
                removed_dfix=self.mass_dfix,
                ordinary_removed_dfix=0,
                terminal_disposal_dfix=self.mass_dfix,
                base_state_version=self.state_version,
                next_state_version=self.state_version + 1,
                next_life_spent=self.L0,
                next_action_count=self.action_count + 1,
                next_completed=True,
                hit_point_fix=hit.hit_point_fix,
                normal_fix=hit.normal_fix,
                hit_node_cell=hit.node_cell,
                detached_swept_p=(),
                candidate_count=0,
                fingerprint_after=fp_after,
                fingerprint_version=fp_ver,
                used_global_connectivity_fallback=False,
                _dp_arr=dp,
                _dold_arr=dold,
                _dnew_arr=dnew,
                # Every occupied cell is cleared, so counts fall to zero.
                _delta_occ=(-occ if out_i == occ else None),
                _delta_iso=(-self.iso_count if out_i == occ else None),
            )

        # Ordinary (non-finishing) strike
        use_fast = self._use_fast_core
        allowance = compute_allowance_dfix(self.life_spent, k_eff, self.q_base, self.remainder)
        p_arr, spec_arr, w_arr, d_arr = build_candidate_kernel_packed(
            self._density,
            self._hardness_q8,
            hit.hit_point_fix,
            k_eff,
            use_fast_core=use_fast,
        )
        cand_count = len(p_arr)

        # Phase A + B integer water-filling strictly inside K(hit, k_eff)
        wf_res = waterfill_allocate_packed(
            p_arr, spec_arr, w_arr, d_arr, allowance, use_fast_core=use_fast
        )
        if wf_res is None:
            return self._make_rejection(
                "insufficient_local_capacity",
                "available mass in K(hit, k_eff) is less than strike allowance",
                k_req,
                hit=hit,
                candidate_count=cand_count,
                compute_fingerprint=compute_fingerprint,
            )

        dp, dold, dnew, removed_iso, removed_nz = wf_res
        # Same comparisons as apply_proposal / preview_occupancy (not a second walk).
        delta_occ = -len(removed_nz)
        delta_iso = -len(removed_iso)
        used_global = False

        # Step 1: Authoritative C_iso connectivity gate (reject-on-split)
        iso_res = check_iso_connectivity_after_removal(
            self._iso_mask,
            self.iso_count,
            removed_iso,
            force_global=force_global_connectivity,
            use_fast_core=use_fast,
        )
        used_global = used_global or iso_res.used_global_fallback
        if not iso_res.connected:
            return self._make_rejection(
                "topology_reject",
                "iso_split" if not iso_res.component_count_is_zero else "iso_exhausted_non_terminal",
                k_req,
                hit=hit,
                candidate_count=cand_count,
                used_global_fallback=used_global,
                compute_fingerprint=compute_fingerprint,
            )

        # Step 2: Authoritative C_nz connectivity & strictly causal detached_new protocol
        nz_res = check_nz_and_find_causal_detached(
            self._nz_mask,
            self._iso_mask,
            self.occupied_count,
            removed_nz,
            removed_iso,
            force_global=force_global_connectivity,
            use_fast_core=use_fast,
        )
        used_global = used_global or nz_res.used_global_fallback

        detached_swept: tuple[int, ...] = ()

        if nz_res.has_non_causal_detached:
            return self._make_rejection(
                "topology_reject",
                "non_causal_detached_invariant",
                k_req,
                hit=hit,
                candidate_count=cand_count,
                used_global_fallback=used_global,
                compute_fingerprint=compute_fingerprint,
            )

        if not nz_res.connected:
            detached_new = set(nz_res.detached_new_p)
            if not detached_new:
                return self._make_rejection(
                    "topology_reject",
                    "detached_sub_iso_empty_causal_set",
                    k_req,
                    hit=hit,
                    candidate_count=cand_count,
                    used_global_fallback=used_global,
                    compute_fingerprint=compute_fingerprint,
                )

            m_det_pre = sum(self._density[p] for p in detached_new)

            # Case B: allowance insufficient to absorb causally newly detached sub-ISO mass
            if m_det_pre > allowance:
                return self._make_rejection(
                    "topology_reject",
                    "detached_sub_iso_shell",
                    k_req,
                    hit=hit,
                    candidate_count=cand_count,
                    used_global_fallback=used_global,
                    compute_fingerprint=compute_fingerprint,
                )

            # Case A: Single re-evaluation from density_pre charging m_det_pre to same allowance
            remaining_budget = allowance - m_det_pre
            wf_rest = waterfill_allocate_packed(
                p_arr,
                spec_arr,
                w_arr,
                d_arr,
                remaining_budget,
                exclude_p=detached_new,
                use_fast_core=use_fast,
            )
            if wf_rest is None:
                return self._make_rejection(
                    "topology_reject",
                    "detached_sub_iso_insufficient_local_capacity",
                    k_req,
                    hit=hit,
                    candidate_count=cand_count,
                    used_global_fallback=used_global,
                    compute_fingerprint=compute_fingerprint,
                )

            dp_r, dold_r, dnew_r, _, _ = wf_rest
            dp2, dold2, dnew2, removed_iso_2, removed_nz_2 = _merge_detached_and_rest_packed(
                self._density,
                nz_res.detached_new_p,
                dp_r,
                dold_r,
                dnew_r,
            )

            iso_res_2 = check_iso_connectivity_after_removal(
                self._iso_mask,
                self.iso_count,
                removed_iso_2,
                force_global=force_global_connectivity,
                use_fast_core=use_fast,
            )
            used_global = used_global or iso_res_2.used_global_fallback
            if not iso_res_2.connected:
                return self._make_rejection(
                    "topology_reject",
                    "detached_sub_iso_reeval_iso_split",
                    k_req,
                    hit=hit,
                    candidate_count=cand_count,
                    used_global_fallback=used_global,
                    compute_fingerprint=compute_fingerprint,
                )

            nz_res_2 = check_nz_and_find_causal_detached(
                self._nz_mask,
                self._iso_mask,
                self.occupied_count,
                removed_nz_2,
                removed_iso_2,
                force_global=force_global_connectivity,
                use_fast_core=use_fast,
            )
            used_global = used_global or nz_res_2.used_global_fallback
            if not nz_res_2.connected or nz_res_2.has_non_causal_detached:
                return self._make_rejection(
                    "topology_reject",
                    "detached_sub_iso_shell",
                    k_req,
                    hit=hit,
                    candidate_count=cand_count,
                    used_global_fallback=used_global,
                    compute_fingerprint=compute_fingerprint,
                )

            dp, dold, dnew = dp2, dold2, dnew2
            delta_occ = -len(removed_nz_2)
            delta_iso = -len(removed_iso_2)
            detached_swept = nz_res.detached_new_p

        fp_after: str | None = None
        fp_ver: int | None = None
        if compute_fingerprint:
            fp_after = self._compute_post_fingerprint_non_mutating(
                dp, dold, dnew, is_empty_after=False
            )
            fp_ver = self.state_version + 1

        return StrikeProposal(
            ok=True,
            reason="accepted",
            detail="ordinary_carve" if not detached_swept else "ordinary_carve_with_causal_sub_iso_sweep",
            k_req=k_req,
            k_eff=k_eff,
            allowance_dfix=allowance,
            removed_dfix=allowance,
            ordinary_removed_dfix=allowance,
            terminal_disposal_dfix=0,
            base_state_version=self.state_version,
            next_state_version=self.state_version + 1,
            next_life_spent=self.life_spent + k_eff,
            next_action_count=self.action_count + 1,
            next_completed=False,
            hit_point_fix=hit.hit_point_fix,
            normal_fix=hit.normal_fix,
            hit_node_cell=hit.node_cell,
            detached_swept_p=detached_swept,
            candidate_count=cand_count,
            fingerprint_after=fp_after,
            fingerprint_version=fp_ver,
            used_global_connectivity_fallback=used_global,
            _dp_arr=dp,
            _dold_arr=dold,
            _dnew_arr=dnew,
            _delta_occ=delta_occ,
            _delta_iso=delta_iso,
        )

    def apply_proposal(self, proposal: StrikeProposal) -> None:
        """Apply a verified, accepted StrikeProposal to live in-memory state.

        Enforces strict base_state_version fencing and marks the cached
        physical-state fingerprint dirty (never recomputes full SHA-256 on the
        hot commit path).
        """
        if not proposal.ok:
            raise ValueError(
                f"Cannot apply rejected StrikeProposal (reason={proposal.reason!r})"
            )
        if proposal.base_state_version != self.state_version:
            raise ValueError(
                f"Stale StrikeProposal: base_state_version={proposal.base_state_version} "
                f"!= current state_version={self.state_version}"
            )

        if self._use_fast_core and _FAST_CORE is not None:
            delta_mass, delta_occ, delta_iso = _FAST_CORE.apply_packed_deltas_fast(
                self._density,
                self._iso_mask,
                self._nz_mask,
                proposal._dp_arr,
                proposal._dold_arr,
                proposal._dnew_arr,
            )
        else:
            delta_mass, delta_occ, delta_iso = _apply_packed_deltas_py(
                self._density,
                self._iso_mask,
                self._nz_mask,
                proposal._dp_arr,
                proposal._dold_arr,
                proposal._dnew_arr,
            )

        if delta_mass != proposal.removed_dfix:
            raise ValueError(
                f"Applied delta_mass={delta_mass} != proposal.removed_dfix={proposal.removed_dfix}"
            )

        self.mass_dfix -= delta_mass
        self.occupied_count += delta_occ
        self.iso_count += delta_iso
        self.life_spent = proposal.next_life_spent
        self.action_count = proposal.next_action_count
        self.consumed_ordinary += proposal.ordinary_removed_dfix
        self.terminal_disposal += proposal.terminal_disposal_dfix
        self.completed = proposal.next_completed
        self.state_version = proposal.next_state_version

        # Dirty/versioned fingerprint cache update
        if (
            proposal.fingerprint_after is not None
            and proposal.fingerprint_version == self.state_version
        ):
            self._cached_fp = proposal.fingerprint_after
            self._cached_fp_version = self.state_version
            self._fp_dirty = False
        elif self.completed and self.occupied_count == 0:
            self._cached_fp = _EMPTY_FP_HEX
            self._cached_fp_version = self.state_version
            self._fp_dirty = False
        else:
            self._fp_dirty = True

    def export_snapshot(self) -> bytes:
        """Export a self-verifying, zlib-compressed binary state snapshot.
        Always computes and verifies the canonical physical-state fingerprint
        against the current state_version.
        """
        fp_hex, fp_ver = self.physical_fingerprint_with_version()
        assert fp_ver == self.state_version

        sparse_buf = bytearray(self.occupied_count * 8)
        pack = struct.Struct("<II").pack_into
        idx = 0
        dens = self._density
        for p in range(GRID_N):
            d = dens[p]
            if d:
                pack(sparse_buf, idx * 8, p, d)
                idx += 1
        assert idx == self.occupied_count

        compressed = zlib.compress(bytes(sparse_buf), level=3)
        payload_sha256 = hashlib.sha256(compressed).digest()
        fp_bytes = bytes.fromhex(fp_hex)

        header = SNAPSHOT_HEADER_STRUCT.pack(
            SNAPSHOT_MAGIC,
            SNAPSHOT_FORMAT_VERSION,
            self.L,
            self.dfix,
            self.state_version,
            self.L0,
            self.M0_dfix,
            self.q_base,
            self.remainder,
            self.life_spent,
            self.action_count,
            self.consumed_ordinary,
            self.terminal_disposal,
            self.mass_dfix,
            self.occupied_count,
            self.iso_count,
            1 if self.completed else 0,
            len(compressed),
            fp_bytes,
            payload_sha256,
        )
        return header + compressed

    @classmethod
    def from_snapshot(
        cls,
        blob: bytes,
        hardness_q8: array,
        *,
        verify_invariants: bool = True,
        use_fast_core: bool = True,
    ) -> StoneState:
        """Restore and cryptographically verify a StoneState from a binary snapshot."""
        hdr_size = SNAPSHOT_HEADER_STRUCT.size
        if len(blob) < hdr_size:
            raise ValueError("Truncated snapshot header")

        (
            magic,
            version,
            L,
            dfix,
            state_version,
            L0,
            M0_dfix,
            q_base,
            remainder,
            life_spent,
            action_count,
            consumed_ordinary,
            terminal_disposal,
            mass_dfix,
            occupied_count,
            iso_count,
            completed_u8,
            compressed_len,
            fp_bytes,
            payload_sha256,
        ) = SNAPSHOT_HEADER_STRUCT.unpack_from(blob, 0)

        if magic != SNAPSHOT_MAGIC or version != SNAPSHOT_FORMAT_VERSION:
            raise ValueError(f"Unsupported snapshot magic/version: {magic!r}/{version}")
        if L != GRID_L or dfix != DFIX:
            raise ValueError(f"Snapshot grid mismatch: L={L}, dfix={dfix}")
        if completed_u8 not in (0, 1):
            raise ValueError(f"Invalid completed flag: {completed_u8}")
        if len(blob) != hdr_size + compressed_len:
            raise ValueError("Snapshot byte length mismatch")

        compressed = blob[hdr_size:]
        if hashlib.sha256(compressed).digest() != payload_sha256:
            raise ValueError("Snapshot payload SHA-256 mismatch")

        raw_sparse = zlib.decompress(compressed)
        if len(raw_sparse) != occupied_count * 8:
            raise ValueError("Decompressed sparse table size mismatch")

        density = array("I", [0]) * GRID_N
        unpack = struct.Struct("<II").unpack_from
        prev_p = -1
        for idx in range(occupied_count):
            p, d = unpack(raw_sparse, idx * 8)
            if p <= prev_p or p >= GRID_N or d == 0 or d > DENS_MAX_DFIX:
                raise ValueError(f"Corrupt snapshot entry at idx={idx}: p={p}, d={d}")
            prev_p = p
            density[p] = d

        state = cls(
            density=density,
            hardness_q8=hardness_q8,
            L0=L0,
            M0_dfix=M0_dfix,
            q_base=q_base,
            remainder=remainder,
            life_spent=life_spent,
            action_count=action_count,
            consumed_ordinary=consumed_ordinary,
            terminal_disposal=terminal_disposal,
            completed=completed_u8 == 1,
            state_version=state_version,
            verify_invariants=verify_invariants,
            use_fast_core=use_fast_core,
        )
        if state.mass_dfix != mass_dfix or state.iso_count != iso_count:
            raise ValueError("Snapshot mass/iso count mismatch")
        if state.physical_fingerprint() != fp_bytes.hex():
            raise ValueError("Snapshot physical fingerprint mismatch")
        return state

    def replay_strikes(
        self,
        strikes: Iterable[tuple[tuple[int, int, int], tuple[int, int, int], int]],
        *,
        allow_unpermitted_tool: bool = False,
        compute_fingerprint: bool = False,
    ) -> list[StrikeProposal]:
        """Deterministically evaluate and apply a sequence of (origin_fix, dir_fix, k)
        strikes, returning every StrikeProposal (accepted or rejected).
        """
        results: list[StrikeProposal] = []
        for origin_fix, dir_fix, k in strikes:
            prop = self.evaluate_strike(
                origin_fix,
                dir_fix,
                k,
                allow_unpermitted_tool=allow_unpermitted_tool,
                compute_fingerprint=compute_fingerprint,
            )
            if prop.ok:
                self.apply_proposal(prop)
            results.append(prop)
        return results
