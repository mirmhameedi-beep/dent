"""Gate 2.2.3 — immutable pinned-state capture at exact sequence P.

Lock discipline: never wait on PostgreSQL stone-row locks while holding
StoneCache.transition_lock. Fingerprint / DENTSNP1 export happen after unlock.
"""
from __future__ import annotations

import hashlib
import struct
import sys
import time
import uuid
import zlib
from array import array
from dataclasses import dataclass
from enum import Enum

import psycopg
from psycopg.rows import dict_row

from physics.asset import LoadedStoneAsset, compute_physical_fingerprint
from physics.constants import (
    DFIX,
    DENS_MAX_DFIX,
    GRID_L,
    GRID_N,
    ISO_THRESH_DFIX,
    SNAPSHOT_FORMAT_VERSION,
    SNAPSHOT_MAGIC,
)
from physics.state import SNAPSHOT_HEADER_STRUCT, StoneState

from .contracts import PHYSICS_ENGINE_VERSION
from .event_chain import genesis_digest_hex
from .reconstruction import (
    ReconstructionError,
    hardness_lut_sha256,
    reconstruct_to_seq,
)
from .stone_service import StoneCache


class CaptureError(RuntimeError):
    """Trusted capture refused or failed closed."""


class CaptureSource(str, Enum):
    LIVE_MATCH = "live_match"
    RECONSTRUCTED = "reconstructed"


@dataclass(frozen=True, slots=True)
class PinMetadata:
    """Durable exact-P pin identity (from PostgreSQL, before transition lock)."""

    stone_id: uuid.UUID
    seq: int
    state_version: int
    L0: int
    M0_dfix: int
    q_base: int
    remainder: int
    life_spent: int
    action_count: int
    consumed_ordinary: int
    terminal_disposal: int
    mass_dfix: int
    occupied_count: int | None  # None when historical events lack occupancy
    iso_count: int | None
    completed: bool
    event_chain_digest: str
    asset_binary_sha256: str
    hardness_lut_sha256: str
    physics_engine_version: str
    grid_l: int
    dfix: int
    tip_seq: int

    @property
    def life_remaining(self) -> int:
        return self.L0 - self.life_spent


@dataclass(frozen=True, slots=True)
class CapturedPhysicalState:
    """Stage A — immutable physical pin without fingerprint."""

    stone_id: uuid.UUID
    seq: int
    state_version: int
    density_le: bytes
    L0: int
    M0_dfix: int
    q_base: int
    remainder: int
    life_spent: int
    action_count: int
    consumed_ordinary: int
    terminal_disposal: int
    mass_dfix: int
    occupied_count: int
    iso_count: int
    completed: bool
    grid_l: int
    dfix: int
    event_chain_digest_at_p: str
    asset_binary_sha256: str
    hardness_lut_sha256: str
    physics_engine_version: str
    capture_source: CaptureSource

    def __post_init__(self) -> None:
        if not isinstance(self.density_le, bytes):
            raise TypeError("density_le must be immutable bytes")
        if len(self.density_le) != GRID_N * 4:
            raise ValueError(
                f"density_le length {len(self.density_le)} != {GRID_N * 4}"
            )
        if self.seq != self.state_version:
            raise ValueError("seq must equal state_version")


@dataclass(frozen=True, slots=True)
class PinnedStoneCapture:
    """Stage B — final trusted immutable capture with verified physical fingerprint."""

    stone_id: uuid.UUID
    seq: int
    state_version: int
    density_le: bytes
    L0: int
    M0_dfix: int
    q_base: int
    remainder: int
    life_spent: int
    action_count: int
    consumed_ordinary: int
    terminal_disposal: int
    mass_dfix: int
    occupied_count: int
    iso_count: int
    completed: bool
    grid_l: int
    dfix: int
    event_chain_digest_at_p: str
    asset_binary_sha256: str
    hardness_lut_sha256: str
    physics_engine_version: str
    capture_source: CaptureSource
    physical_fingerprint: str

    @property
    def life_remaining(self) -> int:
        return self.L0 - self.life_spent


@dataclass(slots=True)
class CaptureTimings:
    pin_metadata_s: float = 0.0
    transition_wait_s: float = 0.0
    transition_hold_s: float = 0.0
    density_encode_s: float = 0.0
    reconstruct_s: float = 0.0
    stage_b_verify_s: float = 0.0
    fingerprint_s: float = 0.0
    dentsnp1_export_s: float = 0.0
    total_elapsed_s: float = 0.0
    peak_density_bytes: int = GRID_N * 4


def encode_density_le(density: array) -> bytes:
    """Canonical little-endian uint32[GRID_N] density bytes (immutable)."""
    if density.typecode != "I" or density.itemsize != 4:
        raise CaptureError(
            f"unsupported density array typecode/itemsize: "
            f"{density.typecode}/{density.itemsize}"
        )
    if len(density) != GRID_N:
        raise CaptureError(f"density length {len(density)} != GRID_N={GRID_N}")

    if sys.byteorder == "little":
        raw = density.tobytes()
        if density[0] != int.from_bytes(raw[0:4], "little"):
            raise CaptureError("native tobytes() is not little-endian as required")
    else:
        raw = struct.pack(f"<{GRID_N}I", *density)

    if len(raw) != GRID_N * 4:
        raise CaptureError(f"encoded density length {len(raw)} != {GRID_N * 4}")
    return bytes(raw)


def density_le_to_array(density_le: bytes) -> array:
    if len(density_le) != GRID_N * 4:
        raise CaptureError(f"density_le length {len(density_le)} != {GRID_N * 4}")
    if sys.byteorder == "little":
        out = array("I")
        out.frombytes(density_le)
        if len(out) != GRID_N:
            raise CaptureError("frombytes produced unexpected length")
        return out
    return array("I", struct.unpack(f"<{GRID_N}I", density_le))


def _mass_and_counts_from_density_le(density_le: bytes) -> tuple[int, int, int]:
    dens = density_le_to_array(density_le)
    mass = 0
    occ = 0
    iso = 0
    for d in dens:
        if d:
            if d > DENS_MAX_DFIX:
                raise CaptureError(f"density value {d} exceeds DENS_MAX_DFIX")
            mass += d
            occ += 1
            if d >= ISO_THRESH_DFIX:
                iso += 1
    return mass, occ, iso


def _dummy_hardness_lut() -> array:
    """Private hardness stand-in for Stage B topology verification only.

    Hardness is unused by Stage 1 connectivity / conservation invariants.
    The verifier StoneState is never installed into a shared cache.
    """
    return array("H", [1]) * GRID_N


def _stage_a_fields_from_capture(capture: PinnedStoneCapture) -> CapturedPhysicalState:
    """Rebuild Stage A view from a final capture (immutable density bytes only)."""
    return CapturedPhysicalState(
        stone_id=capture.stone_id,
        seq=capture.seq,
        state_version=capture.state_version,
        density_le=capture.density_le,
        L0=capture.L0,
        M0_dfix=capture.M0_dfix,
        q_base=capture.q_base,
        remainder=capture.remainder,
        life_spent=capture.life_spent,
        action_count=capture.action_count,
        consumed_ordinary=capture.consumed_ordinary,
        terminal_disposal=capture.terminal_disposal,
        mass_dfix=capture.mass_dfix,
        occupied_count=capture.occupied_count,
        iso_count=capture.iso_count,
        completed=capture.completed,
        grid_l=capture.grid_l,
        dfix=capture.dfix,
        event_chain_digest_at_p=capture.event_chain_digest_at_p,
        asset_binary_sha256=capture.asset_binary_sha256,
        hardness_lut_sha256=capture.hardness_lut_sha256,
        physics_engine_version=capture.physics_engine_version,
        capture_source=capture.capture_source,
    )


def verify_captured_physical_state(
    stage_a: CapturedPhysicalState,
    *,
    use_fast_core: bool = True,
    timings: CaptureTimings | None = None,
) -> array:
    """Independently verify Stage A using only immutable ``density_le`` + scalars.

    All work is lock-free. Topology/conservation reuse Stage 1
    ``StoneState._assert_state_invariants`` / ``connectivity_counts`` via a
    private verifier state that is never published to a shared cache.
    """
    timings = timings or CaptureTimings()
    t0 = time.perf_counter()
    try:
        if not isinstance(stage_a.density_le, bytes):
            raise CaptureError("density_le must be immutable bytes")
        if len(stage_a.density_le) != GRID_N * 4:
            raise CaptureError(
                f"density_le length {len(stage_a.density_le)} != {GRID_N * 4}"
            )
        if stage_a.grid_l != GRID_L or stage_a.dfix != DFIX:
            raise CaptureError(
                f"captured grid/dfix mismatch: L={stage_a.grid_l} dfix={stage_a.dfix}"
            )
        if stage_a.seq != stage_a.state_version:
            raise CaptureError("seq must equal state_version")

        dens = density_le_to_array(stage_a.density_le)
        mass = 0
        occ = 0
        iso = 0
        for d in dens:
            # uint32 decode is non-negative; enforce physics upper bound.
            if d > DENS_MAX_DFIX:
                raise CaptureError(f"density value {d} exceeds DENS_MAX_DFIX")
            if d:
                mass += d
                occ += 1
                if d >= ISO_THRESH_DFIX:
                    iso += 1

        if mass != stage_a.mass_dfix:
            raise CaptureError(
                f"captured mass mismatch: density={mass} scalar={stage_a.mass_dfix}"
            )
        if occ != stage_a.occupied_count:
            raise CaptureError(
                f"captured occupancy mismatch: density={occ} "
                f"scalar={stage_a.occupied_count}"
            )
        if iso != stage_a.iso_count:
            raise CaptureError(
                f"captured iso mismatch: density={iso} scalar={stage_a.iso_count}"
            )

        if stage_a.q_base * stage_a.L0 + stage_a.remainder != stage_a.M0_dfix:
            raise CaptureError("captured Euclidean accounting identity violated")

        if (
            mass + stage_a.consumed_ordinary + stage_a.terminal_disposal
            != stage_a.M0_dfix
        ):
            raise CaptureError("captured material conservation violated")

        if not (0 <= stage_a.life_spent <= stage_a.L0):
            raise CaptureError("captured life_spent out of bounds")

        if stage_a.completed:
            if mass != 0 or occ != 0 or iso != 0:
                raise CaptureError(
                    "completed capture must have zero remaining mass/cells"
                )
            if stage_a.life_spent != stage_a.L0:
                raise CaptureError("completed capture must have life_spent == L0")

        # Private Stage 1 verifier: copies density, uses dummy hardness, never cached.
        try:
            verifier = StoneState(
                density=dens,
                hardness_q8=_dummy_hardness_lut(),
                L0=stage_a.L0,
                M0_dfix=stage_a.M0_dfix,
                q_base=stage_a.q_base,
                remainder=stage_a.remainder,
                life_spent=stage_a.life_spent,
                action_count=stage_a.action_count,
                consumed_ordinary=stage_a.consumed_ordinary,
                terminal_disposal=stage_a.terminal_disposal,
                completed=stage_a.completed,
                state_version=stage_a.state_version,
                verify_invariants=True,
                use_fast_core=use_fast_core,
            )
        except ValueError as exc:
            raise CaptureError(f"captured state invariant failed: {exc}") from exc

        if (
            verifier.mass_dfix != stage_a.mass_dfix
            or verifier.occupied_count != stage_a.occupied_count
            or verifier.iso_count != stage_a.iso_count
        ):
            raise CaptureError(
                "verifier mass/occupancy/iso diverged from captured scalars"
            )

        # Explicit connectivity pass for non-completed stones (Stage 1 rules).
        if not stage_a.completed:
            c_iso, c_nz = verifier.connectivity_counts()
            if c_iso != 1 or c_nz != 1:
                raise CaptureError(
                    f"captured topology invariant failed: C_iso={c_iso} C_nz={c_nz}"
                )

        return dens
    finally:
        timings.stage_b_verify_s += time.perf_counter() - t0


def assert_physical_fingerprint_matches(
    density_le: bytes,
    claimed_fingerprint: str,
    *,
    completed: bool,
    occupied_count: int,
    use_fast_core: bool = True,
) -> None:
    """Reject when claimed fingerprint does not match exact density bytes."""
    dens = density_le_to_array(density_le)
    if completed and occupied_count == 0:
        actual = hashlib.sha256(b"").hexdigest()
    else:
        actual = compute_physical_fingerprint(dens, use_fast_core=use_fast_core)
    if actual != claimed_fingerprint:
        raise CaptureError(
            f"physical fingerprint mismatch: claimed={claimed_fingerprint} "
            f"actual={actual}"
        )


def revalidate_pinned_capture(
    capture: PinnedStoneCapture,
    *,
    use_fast_core: bool = True,
    timings: CaptureTimings | None = None,
) -> PinnedStoneCapture:
    """Re-run Stage B against an existing capture; fingerprint must agree."""
    rebuilt = finalize_pinned_capture(
        _stage_a_fields_from_capture(capture),
        use_fast_core=use_fast_core,
        timings=timings,
    )
    if rebuilt.physical_fingerprint != capture.physical_fingerprint:
        raise CaptureError("physical fingerprint mismatch on revalidation")
    return rebuilt


def read_pin_metadata(
    conn: psycopg.Connection,
    stone_id: uuid.UUID,
    *,
    target_seq: int | None,
    expected_asset_binary_sha256: str,
    expected_hardness_lut_sha256: str,
    expected_engine_version: str = PHYSICS_ENGINE_VERSION,
) -> PinMetadata:
    """Read durable pin metadata for tip or exact historical P; no transition lock."""
    with conn.cursor(row_factory=dict_row) as cur:
        # Plain SELECT — never hold FOR UPDATE into transition_lock.
        cur.execute(
            """
            SELECT stone_id, seq, state_version,
                   "L0", "M0_dfix", q_base, remainder_dfix,
                   life_spent, action_count, mass_dfix,
                   consumed_ordinary_dfix, terminal_disposal_dfix,
                   occupied_count, iso_count, completed,
                   event_chain_digest, asset_physical_fingerprint,
                   asset_binary_sha256, hardness_lut_sha256, engine_version
            FROM stones
            WHERE stone_id = %s
            """,
            (stone_id,),
        )
        stone = cur.fetchone()
        if stone is None:
            raise CaptureError(f"unknown stone_id={stone_id}")

        tip_seq = int(stone["seq"])
        if int(stone["state_version"]) != tip_seq:
            raise CaptureError("stones.seq != stones.state_version")

        p = tip_seq if target_seq is None else int(target_seq)
        if p < 0:
            raise CaptureError("target_seq must be >= 0")
        if p > tip_seq:
            raise CaptureError(
                f"target_seq {p} is ahead of durable tip {tip_seq}"
            )

        if (
            stone["asset_binary_sha256"] != expected_asset_binary_sha256
            or stone["hardness_lut_sha256"] != expected_hardness_lut_sha256
        ):
            raise CaptureError("asset or hardness identity mismatch on stone row")
        if stone["engine_version"] != expected_engine_version:
            raise CaptureError(
                f"engine version mismatch: stone={stone['engine_version']!r} "
                f"expected={expected_engine_version!r}"
            )

        if p == tip_seq:
            return PinMetadata(
                stone_id=stone_id,
                seq=p,
                state_version=p,
                L0=int(stone["L0"]),
                M0_dfix=int(stone["M0_dfix"]),
                q_base=int(stone["q_base"]),
                remainder=int(stone["remainder_dfix"]),
                life_spent=int(stone["life_spent"]),
                action_count=int(stone["action_count"]),
                consumed_ordinary=int(stone["consumed_ordinary_dfix"]),
                terminal_disposal=int(stone["terminal_disposal_dfix"]),
                mass_dfix=int(stone["mass_dfix"]),
                occupied_count=int(stone["occupied_count"]),
                iso_count=int(stone["iso_count"]),
                completed=bool(stone["completed"]),
                event_chain_digest=str(stone["event_chain_digest"]),
                asset_binary_sha256=str(stone["asset_binary_sha256"]),
                hardness_lut_sha256=str(stone["hardness_lut_sha256"]),
                physics_engine_version=str(stone["engine_version"]),
                grid_l=GRID_L,
                dfix=DFIX,
                tip_seq=tip_seq,
            )

        if p == 0:
            digest = genesis_digest_hex(
                stone_id=stone_id,
                asset_binary_sha256=str(stone["asset_binary_sha256"]),
                hardness_lut_sha256=str(stone["hardness_lut_sha256"]),
                asset_physical_fingerprint=str(stone["asset_physical_fingerprint"]),
                engine_version_at_create=str(stone["engine_version"]),
            )
            return PinMetadata(
                stone_id=stone_id,
                seq=0,
                state_version=0,
                L0=int(stone["L0"]),
                M0_dfix=int(stone["M0_dfix"]),
                q_base=int(stone["q_base"]),
                remainder=int(stone["remainder_dfix"]),
                life_spent=0,
                action_count=0,
                consumed_ordinary=0,
                terminal_disposal=0,
                mass_dfix=int(stone["M0_dfix"]),
                occupied_count=None,
                iso_count=None,
                completed=False,
                event_chain_digest=digest,
                asset_binary_sha256=str(stone["asset_binary_sha256"]),
                hardness_lut_sha256=str(stone["hardness_lut_sha256"]),
                physics_engine_version=str(stone["engine_version"]),
                grid_l=GRID_L,
                dfix=DFIX,
                tip_seq=tip_seq,
            )

        cur.execute(
            """
            SELECT seq, next_state_version, engine_version,
                   asset_binary_sha256, hardness_lut_sha256,
                   life_spent_after, action_count_after, mass_after_dfix,
                   completed_after, event_chain_digest
            FROM strike_events
            WHERE stone_id = %s AND seq = %s
            """,
            (stone_id, p),
        )
        ev = cur.fetchone()
        if ev is None:
            raise CaptureError(f"missing event row at seq={p}")
        if int(ev["next_state_version"]) != p:
            raise CaptureError(
                f"event next_state_version {ev['next_state_version']} != P={p}"
            )
        if ev["engine_version"] != expected_engine_version:
            raise CaptureError("engine version mismatch on event at P")
        if (
            ev["asset_binary_sha256"] != expected_asset_binary_sha256
            or ev["hardness_lut_sha256"] != expected_hardness_lut_sha256
        ):
            raise CaptureError("asset/hardness mismatch on event at P")

        cur.execute(
            """
            SELECT
              COALESCE(SUM(ordinary_removed_dfix), 0) AS ordinary_sum,
              COALESCE(SUM(terminal_disposal_dfix), 0) AS terminal_sum
            FROM strike_events
            WHERE stone_id = %s AND seq > 0 AND seq <= %s
            """,
            (stone_id, p),
        )
        sums = cur.fetchone()
        return PinMetadata(
            stone_id=stone_id,
            seq=p,
            state_version=p,
            L0=int(stone["L0"]),
            M0_dfix=int(stone["M0_dfix"]),
            q_base=int(stone["q_base"]),
            remainder=int(stone["remainder_dfix"]),
            life_spent=int(ev["life_spent_after"]),
            action_count=int(ev["action_count_after"]),
            consumed_ordinary=int(sums["ordinary_sum"]),
            terminal_disposal=int(sums["terminal_sum"]),
            mass_dfix=int(ev["mass_after_dfix"]),
            occupied_count=None,
            iso_count=None,
            completed=bool(ev["completed_after"]),
            event_chain_digest=str(ev["event_chain_digest"]),
            asset_binary_sha256=str(ev["asset_binary_sha256"]),
            hardness_lut_sha256=str(ev["hardness_lut_sha256"]),
            physics_engine_version=str(ev["engine_version"]),
            grid_l=GRID_L,
            dfix=DFIX,
            tip_seq=tip_seq,
        )


def _live_matches_pin(state: StoneState, pin: PinMetadata) -> bool:
    if state.state_version != pin.seq:
        return False
    if state.L0 != pin.L0 or state.M0_dfix != pin.M0_dfix:
        return False
    if state.q_base != pin.q_base or state.remainder != pin.remainder:
        return False
    if state.life_spent != pin.life_spent or state.action_count != pin.action_count:
        return False
    if state.consumed_ordinary != pin.consumed_ordinary:
        return False
    if state.terminal_disposal != pin.terminal_disposal:
        return False
    if state.mass_dfix != pin.mass_dfix:
        return False
    if state.completed != pin.completed:
        return False
    if pin.occupied_count is not None and state.occupied_count != pin.occupied_count:
        return False
    if pin.iso_count is not None and state.iso_count != pin.iso_count:
        return False
    if state.L != pin.grid_l or state.dfix != pin.dfix:
        return False
    return True


def _stage_a_from_state(
    state: StoneState,
    pin: PinMetadata,
    *,
    source: CaptureSource,
    timings: CaptureTimings,
) -> CapturedPhysicalState:
    t0 = time.perf_counter()
    density_le = encode_density_le(state._density)
    timings.density_encode_s += time.perf_counter() - t0
    return CapturedPhysicalState(
        stone_id=pin.stone_id,
        seq=pin.seq,
        state_version=pin.seq,
        density_le=density_le,
        L0=state.L0,
        M0_dfix=state.M0_dfix,
        q_base=state.q_base,
        remainder=state.remainder,
        life_spent=state.life_spent,
        action_count=state.action_count,
        consumed_ordinary=state.consumed_ordinary,
        terminal_disposal=state.terminal_disposal,
        mass_dfix=state.mass_dfix,
        occupied_count=state.occupied_count,
        iso_count=state.iso_count,
        completed=state.completed,
        grid_l=state.L,
        dfix=state.dfix,
        event_chain_digest_at_p=pin.event_chain_digest,
        asset_binary_sha256=pin.asset_binary_sha256,
        hardness_lut_sha256=pin.hardness_lut_sha256,
        physics_engine_version=pin.physics_engine_version,
        capture_source=source,
    )


def finalize_pinned_capture(
    stage_a: CapturedPhysicalState,
    *,
    use_fast_core: bool = True,
    timings: CaptureTimings | None = None,
) -> PinnedStoneCapture:
    """Stage B: full physical verification + fingerprint outside all locks.

    Reads only immutable Stage A fields. Never touches live density or
    reacquires ``transition_lock``. Topology uses Stage 1 connectivity rules
    on masks rebuilt from ``density_le``.
    """
    timings = timings or CaptureTimings()
    dens = verify_captured_physical_state(
        stage_a, use_fast_core=use_fast_core, timings=timings
    )

    t0 = time.perf_counter()
    if stage_a.completed and stage_a.occupied_count == 0:
        fp = hashlib.sha256(b"").hexdigest()
    else:
        fp = compute_physical_fingerprint(dens, use_fast_core=use_fast_core)
    timings.fingerprint_s += time.perf_counter() - t0

    return PinnedStoneCapture(
        stone_id=stage_a.stone_id,
        seq=stage_a.seq,
        state_version=stage_a.state_version,
        density_le=stage_a.density_le,
        L0=stage_a.L0,
        M0_dfix=stage_a.M0_dfix,
        q_base=stage_a.q_base,
        remainder=stage_a.remainder,
        life_spent=stage_a.life_spent,
        action_count=stage_a.action_count,
        consumed_ordinary=stage_a.consumed_ordinary,
        terminal_disposal=stage_a.terminal_disposal,
        mass_dfix=stage_a.mass_dfix,
        occupied_count=stage_a.occupied_count,
        iso_count=stage_a.iso_count,
        completed=stage_a.completed,
        grid_l=stage_a.grid_l,
        dfix=stage_a.dfix,
        event_chain_digest_at_p=stage_a.event_chain_digest_at_p,
        asset_binary_sha256=stage_a.asset_binary_sha256,
        hardness_lut_sha256=stage_a.hardness_lut_sha256,
        physics_engine_version=stage_a.physics_engine_version,
        capture_source=stage_a.capture_source,
        physical_fingerprint=fp,
    )


def export_dentsnp1_from_capture(
    capture: PinnedStoneCapture,
    *,
    timings: CaptureTimings | None = None,
) -> bytes:
    """DENTSNP1 bytes from immutable capture (no live StoneState mutation)."""
    timings = timings or CaptureTimings()
    t0 = time.perf_counter()
    dens = density_le_to_array(capture.density_le)
    sparse_buf = bytearray(capture.occupied_count * 8)
    pack = struct.Struct("<II").pack_into
    idx = 0
    for p in range(GRID_N):
        d = dens[p]
        if d:
            pack(sparse_buf, idx * 8, p, d)
            idx += 1
    if idx != capture.occupied_count:
        raise CaptureError("sparse occupancy diverged from captured occupied_count")

    compressed = zlib.compress(bytes(sparse_buf), level=3)
    payload_sha256 = hashlib.sha256(compressed).digest()
    fp_bytes = bytes.fromhex(capture.physical_fingerprint)
    header = SNAPSHOT_HEADER_STRUCT.pack(
        SNAPSHOT_MAGIC,
        SNAPSHOT_FORMAT_VERSION,
        capture.grid_l,
        capture.dfix,
        capture.state_version,
        capture.L0,
        capture.M0_dfix,
        capture.q_base,
        capture.remainder,
        capture.life_spent,
        capture.action_count,
        capture.consumed_ordinary,
        capture.terminal_disposal,
        capture.mass_dfix,
        capture.occupied_count,
        capture.iso_count,
        1 if capture.completed else 0,
        len(compressed),
        fp_bytes,
        payload_sha256,
    )
    out = header + compressed
    timings.dentsnp1_export_s += time.perf_counter() - t0
    return out


def capture_pinned_state(
    *,
    dsn: str,
    stone_id: uuid.UUID,
    asset: LoadedStoneAsset,
    cache: StoneCache,
    target_seq: int | None = None,
    expected_engine_version: str = PHYSICS_ENGINE_VERSION,
    use_fast_core: bool = True,
    timings: CaptureTimings | None = None,
) -> PinnedStoneCapture:
    """Capture exact physical state at P with PG-before-transition lock discipline."""
    timings = timings or CaptureTimings()
    t_total = time.perf_counter()
    expected_asset = asset.binary_file_sha256
    expected_hardness = hardness_lut_sha256(asset)

    t_meta = time.perf_counter()
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        pin = read_pin_metadata(
            conn,
            stone_id,
            target_seq=target_seq,
            expected_asset_binary_sha256=expected_asset,
            expected_hardness_lut_sha256=expected_hardness,
            expected_engine_version=expected_engine_version,
        )
    timings.pin_metadata_s = time.perf_counter() - t_meta

    stage_a: CapturedPhysicalState | None = None

    t_wait = time.perf_counter()
    lock = cache.transition_lock(stone_id)
    lock.acquire(blocking=True)
    timings.transition_wait_s += time.perf_counter() - t_wait
    t_hold = time.perf_counter()
    try:
        if not cache.is_quarantined(stone_id):
            mem = cache.get(stone_id)
            if mem is not None and _live_matches_pin(mem, pin):
                stage_a = _stage_a_from_state(
                    mem, pin, source=CaptureSource.LIVE_MATCH, timings=timings
                )
    finally:
        timings.transition_hold_s += time.perf_counter() - t_hold
        lock.release()

    if stage_a is None:
        t_r = time.perf_counter()
        with psycopg.connect(dsn, row_factory=dict_row) as conn:
            try:
                result = reconstruct_to_seq(
                    conn,
                    stone_id=stone_id,
                    asset=asset,
                    target_seq=pin.seq,
                    expected_engine_version=expected_engine_version,
                    asset_binary_sha256=expected_asset,
                    hardness_sha256=expected_hardness,
                    compute_tip_fingerprint=False,
                )
            except ReconstructionError as exc:
                raise CaptureError(
                    f"reconstruction failed at P={pin.seq}: {exc}"
                ) from exc
        timings.reconstruct_s = time.perf_counter() - t_r
        private = result.state
        if (
            private.state_version != pin.seq
            or private.life_spent != pin.life_spent
            or private.action_count != pin.action_count
            or private.mass_dfix != pin.mass_dfix
            or private.consumed_ordinary != pin.consumed_ordinary
            or private.terminal_disposal != pin.terminal_disposal
            or private.completed != pin.completed
        ):
            raise CaptureError("reconstructed state diverges from pin metadata")
        if result.tip_event_chain_digest != pin.event_chain_digest:
            raise CaptureError(
                "reconstructed event-chain digest mismatch at P "
                f"(got {result.tip_event_chain_digest}, "
                f"want {pin.event_chain_digest})"
            )
        # Prefer no shared cache mutation for this gate.
        stage_a = _stage_a_from_state(
            private, pin, source=CaptureSource.RECONSTRUCTED, timings=timings
        )

    # Stage B: topology, conservation, fingerprint — after transition_lock release.
    capture = finalize_pinned_capture(
        stage_a, use_fast_core=use_fast_core, timings=timings
    )
    timings.total_elapsed_s = time.perf_counter() - t_total
    return capture
