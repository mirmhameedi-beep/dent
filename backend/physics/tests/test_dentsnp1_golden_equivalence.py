"""Gate 2.2.2 — DENTSNP1 golden equivalence and malformed-snapshot integrity.

Test-only milestone. Does not modify DENTSNP1 production serialization.
"""
from __future__ import annotations

import hashlib
import struct
import zlib
from array import array

import pytest

from physics.constants import (
    DENS_MAX_DFIX,
    DFIX,
    GRID_L,
    GRID_N,
    L0_LIFETIME,
    SNAPSHOT_FORMAT_VERSION,
    SNAPSHOT_MAGIC,
)
from physics.state import SNAPSHOT_HEADER_STRUCT, StoneState, StrikeProposal

from .conftest import cell_center_fix, ray_from_to_fix, world_to_fix

# ---------------------------------------------------------------------------
# Comparison helpers (exact / no tolerance)
# ---------------------------------------------------------------------------


def assert_proposals_equal(a: StrikeProposal, b: StrikeProposal) -> None:
    assert a.ok == b.ok
    assert a.reason == b.reason
    assert a.detail == b.detail
    assert a.k_req == b.k_req
    assert a.k_eff == b.k_eff
    assert a.allowance_dfix == b.allowance_dfix
    assert a.removed_dfix == b.removed_dfix
    assert a.ordinary_removed_dfix == b.ordinary_removed_dfix
    assert a.terminal_disposal_dfix == b.terminal_disposal_dfix
    assert a.base_state_version == b.base_state_version
    assert a.next_state_version == b.next_state_version
    assert a.next_life_spent == b.next_life_spent
    assert a.next_action_count == b.next_action_count
    assert a.next_completed == b.next_completed
    assert a.hit_point_fix == b.hit_point_fix
    assert a.normal_fix == b.normal_fix
    assert a.hit_node_cell == b.hit_node_cell
    assert a.detached_swept_p == b.detached_swept_p
    assert a.candidate_count == b.candidate_count
    assert a.used_global_connectivity_fallback == b.used_global_connectivity_fallback
    assert bytes(a._dp_arr) == bytes(b._dp_arr)
    assert bytes(a._dold_arr) == bytes(b._dold_arr)
    assert bytes(a._dnew_arr) == bytes(b._dnew_arr)
    assert a.cell_deltas == b.cell_deltas
    assert a.fingerprint_after == b.fingerprint_after
    assert a.fingerprint_version == b.fingerprint_version


def assert_states_equal(a: StoneState, b: StoneState) -> None:
    assert a.L == b.L == GRID_L
    assert a.dfix == b.dfix == DFIX
    assert a.state_version == b.state_version
    assert a.L0 == b.L0
    assert a.M0_dfix == b.M0_dfix
    assert a.q_base == b.q_base
    assert a.remainder == b.remainder
    assert a.life_spent == b.life_spent
    assert a.life_remaining == b.life_remaining
    assert a.action_count == b.action_count
    assert a.consumed_ordinary == b.consumed_ordinary
    assert a.terminal_disposal == b.terminal_disposal
    assert a.mass_dfix == b.mass_dfix
    assert a.occupied_count == b.occupied_count
    assert a.iso_count == b.iso_count
    assert a.completed == b.completed
    assert a.mass_dfix + a.consumed_ordinary + a.terminal_disposal == a.M0_dfix
    assert b.mass_dfix + b.consumed_ordinary + b.terminal_disposal == b.M0_dfix
    assert bytes(a.density_view) == bytes(b.density_view)
    assert a.connectivity_counts() == b.connectivity_counts()
    fp_a = a.verify_full_fingerprint()
    fp_b = b.verify_full_fingerprint()
    assert fp_a == fp_b
    assert a.physical_fingerprint() == fp_a
    assert b.physical_fingerprint() == fp_b


def clone_via_snapshot(st: StoneState, hardness_q8: array, *, use_fast_core: bool) -> StoneState:
    snap = st.export_snapshot()
    restored = StoneState.from_snapshot(
        snap,
        hardness_q8,
        verify_invariants=True,
        use_fast_core=use_fast_core,
    )
    assert_states_equal(st, restored)
    return restored


def apply_command_stream(
    st: StoneState,
    commands: list[tuple[tuple[int, int, int], tuple[int, int, int], int]],
) -> list[StrikeProposal]:
    out: list[StrikeProposal] = []
    for origin, direction, k in commands:
        prop = st.evaluate_strike(origin, direction, k)
        if prop.ok:
            st.apply_proposal(prop)
        out.append(prop)
    return out


def assert_streams_and_states_equal(
    a: StoneState,
    b: StoneState,
    commands: list[tuple[tuple[int, int, int], tuple[int, int, int], int]],
) -> None:
    for origin, direction, k in commands:
        pa = a.evaluate_strike(origin, direction, k)
        pb = b.evaluate_strike(origin, direction, k)
        assert_proposals_equal(pa, pb)
        if pa.ok:
            a.apply_proposal(pa)
            b.apply_proposal(pb)
        assert_states_equal(a, b)


# ---------------------------------------------------------------------------
# Fixture builders
# ---------------------------------------------------------------------------


def _face_ray():
    return ray_from_to_fix(world_to_fix(0.05, 0.05, 1.45), cell_center_fix(36, 36, 36))


def _peak_ray():
    return ray_from_to_fix(world_to_fix(0.05, 1.45, 0.35), cell_center_fix(37, 40, 49))


def _crevice_ray():
    return ray_from_to_fix(world_to_fix(0.0, 0.10, 1.45), cell_center_fix(34, 17, 36))


def _side_ray():
    return ray_from_to_fix(world_to_fix(1.45, 0.05, 0.05), cell_center_fix(54, 17, 36))


def _miss_ray():
    return (world_to_fix(0.0, 0.95, 1.45), world_to_fix(0.0, 0.0, -1.0))


def _neck_ray():
    # Stage 1 provisional needle tip (archived). Used only by topology-pressure goldens.
    tgt = cell_center_fix(19, 42, 36)
    return ray_from_to_fix((tgt[0] - 80_000, tgt[1] - 25_000, tgt[2]), tgt)


def _archived_peak_ray():
    return ray_from_to_fix(world_to_fix(0.25, 1.45, 0.25), cell_center_fix(43, 53, 41))


def _archived_crevice_ray():
    return ray_from_to_fix(world_to_fix(-0.10, 0.15, 1.45), cell_center_fix(32, 40, 36))


def _archived_side_ray():
    return ray_from_to_fix(world_to_fix(1.45, 0.05, 0.05), cell_center_fix(48, 36, 36))


def _archived_face_ray():
    return ray_from_to_fix(world_to_fix(0.05, 0.05, 1.45), cell_center_fix(36, 36, 36))


def mixed_100_commands() -> list[tuple[tuple[int, int, int], tuple[int, int, int], int]]:
    """Deterministic 100-command mix (hits, misses, topology pressure).

    Uses archived Stage 1 provisional aim points so the mix still produces a
    real topology_reject (needle tip). Call only with archived_provisional_asset.
    """
    neck = _neck_ray()
    peak = _archived_peak_ray()
    face = _archived_face_ray()
    crev = _archived_crevice_ray()
    side = _archived_side_ray()
    miss = _miss_ray()
    strikes: list[tuple[tuple[int, int, int], tuple[int, int, int], int]] = []
    for _ in range(43):
        strikes.append((neck[0], neck[1], 1000))
    mix = [
        (peak, 1),
        (face, 100),
        (miss, 1000),
        (crev, 1000),
        (side, 100),
        (face, 1),
    ]
    for i in range(57):
        ray, k = mix[i % len(mix)]
        strikes.append((ray[0], ray[1], k))
    assert len(strikes) == 100
    return strikes


def build_concentrated(loaded_asset, *, use_fast_core: bool) -> StoneState:
    st = StoneState.from_asset(
        loaded_asset, verify_invariants=False, use_fast_core=use_fast_core
    )
    face = _face_ray()
    for _ in range(40):
        prop = st.evaluate_strike(face[0], face[1], 1000)
        if prop.ok:
            st.apply_proposal(prop)
    assert st.state_version > 0
    return st


def build_distributed(loaded_asset, *, use_fast_core: bool) -> StoneState:
    st = StoneState.from_asset(
        loaded_asset, verify_invariants=False, use_fast_core=use_fast_core
    )
    rays = [_face_ray(), _peak_ray(), _crevice_ray(), _side_ray()]
    for i in range(40):
        ray = rays[i % len(rays)]
        prop = st.evaluate_strike(ray[0], ray[1], 1000 if i % 2 == 0 else 100)
        if prop.ok:
            st.apply_proposal(prop)
    assert st.state_version > 0
    return st


def build_near_topology(loaded_asset, *, use_fast_core: bool) -> StoneState:
    """Advance neck carving until next neck strike is likely topology-sensitive."""
    st = StoneState.from_asset(
        loaded_asset, verify_invariants=False, use_fast_core=use_fast_core
    )
    neck = _neck_ray()
    # 41 accepted-pressure strikes; index 42 historically hits topology_reject.
    for _ in range(41):
        prop = st.evaluate_strike(neck[0], neck[1], 1000)
        if prop.ok:
            st.apply_proposal(prop)
    assert st.connectivity_counts() == (1, 1)
    return st


def build_late_life(loaded_asset, *, use_fast_core: bool) -> StoneState:
    st0 = StoneState.from_asset(
        loaded_asset, verify_invariants=False, use_fast_core=use_fast_core
    )
    face = _face_ray()
    p = st0.evaluate_strike(face[0], face[1], 1000)
    assert p.ok
    st0.apply_proposal(p)
    st = StoneState(
        density=st0._density,
        hardness_q8=loaded_asset.hardness_q8,
        L0=L0_LIFETIME,
        M0_dfix=loaded_asset.M0_dfix,
        q_base=loaded_asset.q_base_dfix,
        remainder=loaded_asset.remainder_dfix,
        life_spent=L0_LIFETIME - 750,
        action_count=st0.action_count + 50_000,
        consumed_ordinary=st0.consumed_ordinary,
        terminal_disposal=st0.terminal_disposal,
        completed=False,
        state_version=st0.state_version + 50_000,
        verify_invariants=True,
        use_fast_core=use_fast_core,
    )
    assert st.life_remaining == 750
    return st


def build_completed(loaded_asset, *, use_fast_core: bool) -> StoneState:
    st = build_late_life(loaded_asset, use_fast_core=use_fast_core)
    # Force finishing with remaining life short enough that terminal path triggers.
    st2 = StoneState(
        density=st._density,
        hardness_q8=loaded_asset.hardness_q8,
        L0=L0_LIFETIME,
        M0_dfix=loaded_asset.M0_dfix,
        q_base=loaded_asset.q_base_dfix,
        remainder=loaded_asset.remainder_dfix,
        life_spent=L0_LIFETIME - 500,
        action_count=st.action_count,
        consumed_ordinary=st.consumed_ordinary,
        terminal_disposal=st.terminal_disposal,
        completed=False,
        state_version=st.state_version,
        verify_invariants=True,
        use_fast_core=use_fast_core,
    )
    face = _face_ray()
    prop = st2.evaluate_strike(face[0], face[1], 1000)
    assert prop.ok and prop.next_completed
    st2.apply_proposal(prop)
    assert st2.completed
    return st2


# ---------------------------------------------------------------------------
# Snapshot mutation helpers for malformed tests
# ---------------------------------------------------------------------------


def _unpack_header(blob: bytes):
    return SNAPSHOT_HEADER_STRUCT.unpack_from(blob, 0)


def _repack_header(fields: tuple, compressed: bytes) -> bytes:
    hdr = SNAPSHOT_HEADER_STRUCT.pack(*fields)
    return hdr + compressed


def _with_header_fields(blob: bytes, **overrides) -> bytes:
    fields = list(_unpack_header(blob))
    names = [
        "magic",
        "version",
        "L",
        "dfix",
        "state_version",
        "L0",
        "M0_dfix",
        "q_base",
        "remainder",
        "life_spent",
        "action_count",
        "consumed_ordinary",
        "terminal_disposal",
        "mass_dfix",
        "occupied_count",
        "iso_count",
        "completed_u8",
        "compressed_len",
        "fp_bytes",
        "payload_sha256",
    ]
    by_name = dict(zip(names, fields))
    by_name.update(overrides)
    hdr_size = SNAPSHOT_HEADER_STRUCT.size
    compressed = blob[hdr_size : hdr_size + by_name["compressed_len"]]
    ordered = tuple(by_name[n] for n in names)
    return _repack_header(ordered, compressed)


def _rebuild_sparse_snapshot(
    *,
    base: StoneState,
    sparse_entries: list[tuple[int, int]],
    hardness_q8: array,
    header_overrides: dict | None = None,
) -> bytes:
    """Build a custom snapshot from sparse entries + optional header overrides."""
    occupied = len(sparse_entries)
    sparse_buf = bytearray(occupied * 8)
    pack = struct.Struct("<II").pack_into
    for i, (p, d) in enumerate(sparse_entries):
        pack(sparse_buf, i * 8, p, d)
    compressed = zlib.compress(bytes(sparse_buf), level=3)
    dens = array("I", [0]) * GRID_N
    for p, d in sparse_entries:
        dens[p] = d
    mass = sum(dens)
    # Use base accounting unless overridden.
    fp_hex = base.physical_fingerprint()
    fields = {
        "magic": SNAPSHOT_MAGIC,
        "version": SNAPSHOT_FORMAT_VERSION,
        "L": GRID_L,
        "dfix": DFIX,
        "state_version": base.state_version,
        "L0": base.L0,
        "M0_dfix": base.M0_dfix,
        "q_base": base.q_base,
        "remainder": base.remainder,
        "life_spent": base.life_spent,
        "action_count": base.action_count,
        "consumed_ordinary": base.consumed_ordinary,
        "terminal_disposal": base.terminal_disposal,
        "mass_dfix": mass,
        "occupied_count": occupied,
        "iso_count": base.iso_count,
        "completed_u8": 1 if base.completed else 0,
        "compressed_len": len(compressed),
        "fp_bytes": bytes.fromhex(fp_hex),
        "payload_sha256": hashlib.sha256(compressed).digest(),
    }
    if header_overrides:
        fields.update(header_overrides)
        fields["compressed_len"] = len(compressed)
        fields["payload_sha256"] = hashlib.sha256(compressed).digest()
    names = [
        "magic",
        "version",
        "L",
        "dfix",
        "state_version",
        "L0",
        "M0_dfix",
        "q_base",
        "remainder",
        "life_spent",
        "action_count",
        "consumed_ordinary",
        "terminal_disposal",
        "mass_dfix",
        "occupied_count",
        "iso_count",
        "completed_u8",
        "compressed_len",
        "fp_bytes",
        "payload_sha256",
    ]
    return SNAPSHOT_HEADER_STRUCT.pack(*(fields[n] for n in names)) + compressed


# ---------------------------------------------------------------------------
# Golden equivalence
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("use_fast_core", [False, True])
def test_golden_genesis_roundtrip_and_continue(loaded_asset, use_fast_core: bool):
    genesis_fp = loaded_asset.physical_fingerprint
    a = StoneState.from_asset(
        loaded_asset, verify_invariants=True, use_fast_core=use_fast_core
    )
    assert a.verify_full_fingerprint() == genesis_fp
    b = clone_via_snapshot(a, loaded_asset.hardness_q8, use_fast_core=use_fast_core)
    cmds = [
        (*_face_ray(), 1000),
        (*_peak_ray(), 100),
        (*_miss_ray(), 1000),
        (*_face_ray(), 1),
    ]
    assert_streams_and_states_equal(a, b, cmds)


@pytest.mark.parametrize("use_fast_core", [False, True])
def test_golden_ordinary_accepted_strikes(loaded_asset, use_fast_core: bool):
    a = StoneState.from_asset(
        loaded_asset, verify_invariants=False, use_fast_core=use_fast_core
    )
    setup = [(*_face_ray(), 1000), (*_face_ray(), 100), (*_peak_ray(), 1000)]
    apply_command_stream(a, setup)
    b = clone_via_snapshot(a, loaded_asset.hardness_q8, use_fast_core=use_fast_core)
    tail = [(*_crevice_ray(), 100), (*_face_ray(), 1000), (*_miss_ray(), 1)]
    assert_streams_and_states_equal(a, b, tail)


@pytest.mark.parametrize("use_fast_core", [False, True])
def test_golden_concentrated_carving(loaded_asset, use_fast_core: bool):
    genesis = StoneState.from_asset(
        loaded_asset, verify_invariants=False, use_fast_core=use_fast_core
    )
    genesis_fp = genesis.verify_full_fingerprint()
    a = build_concentrated(loaded_asset, use_fast_core=use_fast_core)
    assert a.verify_full_fingerprint() != genesis_fp
    b = clone_via_snapshot(a, loaded_asset.hardness_q8, use_fast_core=use_fast_core)
    assert_streams_and_states_equal(
        a, b, [(*_face_ray(), 100), (*_face_ray(), 1000), (*_peak_ray(), 1)]
    )


@pytest.mark.parametrize("use_fast_core", [False, True])
def test_golden_distributed_differs_from_concentrated(loaded_asset, use_fast_core: bool):
    conc = build_concentrated(loaded_asset, use_fast_core=use_fast_core)
    dist = build_distributed(loaded_asset, use_fast_core=use_fast_core)
    assert conc.verify_full_fingerprint() != dist.verify_full_fingerprint()
    assert bytes(conc.density_view) != bytes(dist.density_view)
    b = clone_via_snapshot(dist, loaded_asset.hardness_q8, use_fast_core=use_fast_core)
    assert_streams_and_states_equal(
        dist, b, [(*_side_ray(), 100), (*_crevice_ray(), 1000)]
    )


@pytest.mark.parametrize("use_fast_core", [False, True])
def test_golden_near_topology_boundary(archived_provisional_asset, use_fast_core: bool):
    a = build_near_topology(archived_provisional_asset, use_fast_core=use_fast_core)
    b = clone_via_snapshot(
        a, archived_provisional_asset.hardness_q8, use_fast_core=use_fast_core
    )
    neck = _neck_ray()
    # Next neck strikes should match accept/reject including reason.
    cmds = [
        (neck[0], neck[1], 1000),
        (neck[0], neck[1], 1000),
        (*_archived_face_ray(), 100),
        (neck[0], neck[1], 1000),
    ]
    props_a = []
    props_b = []
    for origin, direction, k in cmds:
        pa = a.evaluate_strike(origin, direction, k)
        pb = b.evaluate_strike(origin, direction, k)
        assert_proposals_equal(pa, pb)
        props_a.append(pa)
        props_b.append(pb)
        if pa.ok:
            a.apply_proposal(pa)
            b.apply_proposal(pb)
        assert_states_equal(a, b)
    # At least one topology_reject expected in this neighbourhood progression.
    assert any((not p.ok and p.reason == "topology_reject") for p in props_a)


@pytest.mark.parametrize("use_fast_core", [False, True])
@pytest.mark.slow  # ~55 s per variant: replays the 100-command stream several times
@pytest.mark.pr_correctness  # PR gate runs this; True variant needs compiled _fast_core
def test_golden_history_misses_rejects_mid_snapshot(
    archived_provisional_asset, use_fast_core: bool
):
    commands = mixed_100_commands()
    full = StoneState.from_asset(
        archived_provisional_asset, verify_invariants=False, use_fast_core=use_fast_core
    )
    snap_at = 50
    snap_bytes: bytes | None = None
    for idx, (o, d, k) in enumerate(commands):
        if idx == snap_at:
            snap_bytes = full.export_snapshot()
        prop = full.evaluate_strike(o, d, k)
        if prop.ok:
            full.apply_proposal(prop)
    assert snap_bytes is not None
    restored = StoneState.from_snapshot(
        snap_bytes,
        archived_provisional_asset.hardness_q8,
        verify_invariants=True,
        use_fast_core=use_fast_core,
    )
    twin = StoneState.from_asset(
        archived_provisional_asset, verify_invariants=False, use_fast_core=use_fast_core
    )
    apply_command_stream(twin, commands[:snap_at])
    assert_states_equal(restored, twin)
    assert_streams_and_states_equal(restored, twin, commands[snap_at:])
    assert_states_equal(restored, full)
    # Prove the fixture included misses / rejects somewhere in the 100-command mix.
    probe = StoneState.from_asset(
        archived_provisional_asset, verify_invariants=False, use_fast_core=use_fast_core
    )
    props = apply_command_stream(probe, commands)
    assert any((not p.ok and p.reason == "miss") for p in props)
    assert any((not p.ok and p.reason == "topology_reject") for p in props)


@pytest.mark.parametrize("use_fast_core", [False, True])
def test_golden_late_life_limited_capacity(loaded_asset, use_fast_core: bool):
    a = build_late_life(loaded_asset, use_fast_core=use_fast_core)
    assert a.life_remaining == 750
    b = clone_via_snapshot(a, loaded_asset.hardness_q8, use_fast_core=use_fast_core)
    face = _face_ray()
    # k larger than remaining life → k_eff clamped by life.
    pa = a.evaluate_strike(face[0], face[1], 1000)
    pb = b.evaluate_strike(face[0], face[1], 1000)
    assert_proposals_equal(pa, pb)
    assert pa.ok
    assert pa.k_eff == 750
    a.apply_proposal(pa)
    b.apply_proposal(pb)
    assert_states_equal(a, b)
    assert a.completed and b.completed


@pytest.mark.parametrize("use_fast_core", [False, True])
def test_golden_completed_terminal(loaded_asset, use_fast_core: bool):
    a = build_completed(loaded_asset, use_fast_core=use_fast_core)
    empty_fp = hashlib.sha256(b"").hexdigest()
    assert a.completed
    assert a.verify_full_fingerprint() == empty_fp
    b = clone_via_snapshot(a, loaded_asset.hardness_q8, use_fast_core=use_fast_core)
    assert b.completed
    assert b.verify_full_fingerprint() == empty_fp
    face = _face_ray()
    pa = a.evaluate_strike(face[0], face[1], 1)
    pb = b.evaluate_strike(face[0], face[1], 1)
    assert_proposals_equal(pa, pb)
    assert not pa.ok and pa.reason == "completed"
    assert_states_equal(a, b)


# ---------------------------------------------------------------------------
# Asset / hardness compatibility (documented hydration contract)
# ---------------------------------------------------------------------------


def test_hardness_not_embedded_wrong_lut_diverges_on_continue(loaded_asset):
    """DENTSNP1 omits hardness; wrong LUT can load but diverge on subsequent strikes.

    Future hydration contract (persistence/recovery — not Gate 2.2.2):
      1. Load asset identified by snapshot metadata.
      2. Verify asset_binary_sha256 and hardness_lut_sha256.
      3. Verify physics engine version.
      4. Only then pass matching hardness into from_snapshot.
      5. Refuse traffic if compatibility cannot be established.
    """
    st = StoneState.from_asset(loaded_asset, verify_invariants=False, use_fast_core=False)
    face = _face_ray()
    p0 = st.evaluate_strike(face[0], face[1], 1000)
    assert p0.ok
    st.apply_proposal(p0)
    snap = st.export_snapshot()

    good = StoneState.from_snapshot(
        snap, loaded_asset.hardness_q8, verify_invariants=True, use_fast_core=False
    )
    # Mutate hardness LUT (still valid Q8.8 range) without changing density.
    bad_h = array("H", loaded_asset.hardness_q8)
    for i in range(0, len(bad_h), 17):
        bad_h[i] = min(0xFFFF, bad_h[i] + 64) if bad_h[i] else 256
    assert bytes(bad_h) != bytes(loaded_asset.hardness_q8)

    bad = StoneState.from_snapshot(
        snap, bad_h, verify_invariants=True, use_fast_core=False
    )
    # Density/FP match despite hardness mismatch — from_snapshot does not bind LUT identity.
    assert bytes(good.density_view) == bytes(bad.density_view)
    assert good.verify_full_fingerprint() == bad.verify_full_fingerprint()

    pg = good.evaluate_strike(face[0], face[1], 1000)
    pb = bad.evaluate_strike(face[0], face[1], 1000)
    # Continuation must diverge under a different hardness field.
    diverge = (
        pg.ok != pb.ok
        or pg.allowance_dfix != pb.allowance_dfix
        or pg.removed_dfix != pb.removed_dfix
        or pg.cell_deltas != pb.cell_deltas
        or pg.k_eff != pb.k_eff
    )
    assert diverge, "expected strike outcomes to diverge under altered hardness LUT"


# ---------------------------------------------------------------------------
# Malformed snapshots
# ---------------------------------------------------------------------------


@pytest.fixture
def sample_snap(loaded_asset):
    st = StoneState.from_asset(loaded_asset, verify_invariants=False, use_fast_core=False)
    face = _face_ray()
    prop = st.evaluate_strike(face[0], face[1], 1000)
    assert prop.ok
    st.apply_proposal(prop)
    return st, st.export_snapshot()


def test_malformed_incorrect_magic(loaded_asset, sample_snap):
    st, snap = sample_snap
    bad = _with_header_fields(snap, magic=b"BADMAGIC")
    with pytest.raises(ValueError, match="Unsupported snapshot magic/version"):
        StoneState.from_snapshot(bad, loaded_asset.hardness_q8)


def test_malformed_unsupported_version(loaded_asset, sample_snap):
    _, snap = sample_snap
    bad = _with_header_fields(snap, version=SNAPSHOT_FORMAT_VERSION + 7)
    with pytest.raises(ValueError, match="Unsupported snapshot magic/version"):
        StoneState.from_snapshot(bad, loaded_asset.hardness_q8)


def test_malformed_truncated_header(loaded_asset):
    with pytest.raises(ValueError, match="Truncated snapshot header"):
        StoneState.from_snapshot(b"\x00" * 20, loaded_asset.hardness_q8)


def test_malformed_truncated_compressed_payload(loaded_asset, sample_snap):
    _, snap = sample_snap
    hdr_size = SNAPSHOT_HEADER_STRUCT.size
    # Keep header compressed_len but shorten body.
    fields = list(_unpack_header(snap))
    compressed_len = fields[17]
    truncated = snap[: hdr_size + max(0, compressed_len - 8)]
    with pytest.raises(ValueError, match="Snapshot byte length mismatch"):
        StoneState.from_snapshot(truncated, loaded_asset.hardness_q8)


def test_malformed_incorrect_payload_checksum(loaded_asset, sample_snap):
    _, snap = sample_snap
    bad_hash = bytes([0xFF]) * 32
    bad = _with_header_fields(snap, payload_sha256=bad_hash)
    with pytest.raises(ValueError, match="payload SHA-256"):
        StoneState.from_snapshot(bad, loaded_asset.hardness_q8)


def test_malformed_corrupt_zlib_with_matching_checksum(loaded_asset, sample_snap):
    _, snap = sample_snap
    hdr_size = SNAPSHOT_HEADER_STRUCT.size
    fields = list(_unpack_header(snap))
    compressed_len = fields[17]
    garbage = b"\x00\x01\x02\x03" * max(1, compressed_len // 4)
    garbage = garbage[:compressed_len]
    fields[17] = len(garbage)
    fields[19] = hashlib.sha256(garbage).digest()  # payload_sha256
    bad = SNAPSHOT_HEADER_STRUCT.pack(*fields) + garbage
    with pytest.raises(zlib.error):
        StoneState.from_snapshot(bad, loaded_asset.hardness_q8)


def test_malformed_incorrect_embedded_fingerprint(loaded_asset, sample_snap):
    _, snap = sample_snap
    bad_fp = bytes([0x11]) * 32
    bad = _with_header_fields(snap, fp_bytes=bad_fp)
    with pytest.raises(ValueError, match="physical fingerprint"):
        StoneState.from_snapshot(bad, loaded_asset.hardness_q8)


def test_malformed_invalid_sparse_index(loaded_asset, sample_snap):
    st, snap = sample_snap
    # Craft sparse table with out-of-range p without indexing live dens[].
    sparse_buf = struct.Struct("<II").pack(GRID_N, 1)
    compressed = zlib.compress(sparse_buf, level=3)
    fields = list(_unpack_header(snap))
    fields[13] = 1  # mass_dfix
    fields[14] = 1  # occupied_count
    fields[15] = 0  # iso_count
    fields[17] = len(compressed)
    fields[18] = bytes([0xAB]) * 32  # fp placeholder
    fields[19] = hashlib.sha256(compressed).digest()
    blob = SNAPSHOT_HEADER_STRUCT.pack(*fields) + compressed
    with pytest.raises(ValueError, match="Corrupt snapshot entry"):
        StoneState.from_snapshot(blob, loaded_asset.hardness_q8)


def test_malformed_duplicate_sparse_index(loaded_asset, sample_snap):
    st, snap = sample_snap
    # Extract first two real cells if possible; force duplicate p.
    hdr_size = SNAPSHOT_HEADER_STRUCT.size
    fields = _unpack_header(snap)
    occupied = fields[14]
    raw = zlib.decompress(snap[hdr_size:])
    unpack = struct.Struct("<II").unpack_from
    p0, d0 = unpack(raw, 0)
    entries = [(p0, d0), (p0, d0)]
    blob = _rebuild_sparse_snapshot(
        base=st,
        sparse_entries=entries,
        hardness_q8=loaded_asset.hardness_q8,
        header_overrides={"iso_count": st.iso_count, "occupied_count": 2},
    )
    with pytest.raises(ValueError, match="Corrupt snapshot entry"):
        StoneState.from_snapshot(blob, loaded_asset.hardness_q8)


def test_malformed_unordered_sparse_entries(loaded_asset, sample_snap):
    st, snap = sample_snap
    hdr_size = SNAPSHOT_HEADER_STRUCT.size
    raw = zlib.decompress(snap[hdr_size:])
    unpack = struct.Struct("<II").unpack_from
    p0, d0 = unpack(raw, 0)
    p1, d1 = unpack(raw, 8)
    assert p1 > p0
    blob = _rebuild_sparse_snapshot(
        base=st,
        sparse_entries=[(p1, d1), (p0, d0)],
        hardness_q8=loaded_asset.hardness_q8,
        header_overrides={"occupied_count": 2, "iso_count": st.iso_count},
    )
    with pytest.raises(ValueError, match="Corrupt snapshot entry"):
        StoneState.from_snapshot(blob, loaded_asset.hardness_q8)


def test_malformed_zero_density_entry(loaded_asset, sample_snap):
    st, snap = sample_snap
    hdr_size = SNAPSHOT_HEADER_STRUCT.size
    raw = zlib.decompress(snap[hdr_size:])
    p0, _ = struct.Struct("<II").unpack_from(raw, 0)
    blob = _rebuild_sparse_snapshot(
        base=st,
        sparse_entries=[(p0, 0)],
        hardness_q8=loaded_asset.hardness_q8,
        header_overrides={"occupied_count": 1, "mass_dfix": 0, "iso_count": 0},
    )
    with pytest.raises(ValueError, match="Corrupt snapshot entry"):
        StoneState.from_snapshot(blob, loaded_asset.hardness_q8)


def test_malformed_density_exceeds_max(loaded_asset, sample_snap):
    st, snap = sample_snap
    hdr_size = SNAPSHOT_HEADER_STRUCT.size
    raw = zlib.decompress(snap[hdr_size:])
    p0, _ = struct.Struct("<II").unpack_from(raw, 0)
    blob = _rebuild_sparse_snapshot(
        base=st,
        sparse_entries=[(p0, DENS_MAX_DFIX + 1)],
        hardness_q8=loaded_asset.hardness_q8,
        header_overrides={
            "occupied_count": 1,
            "mass_dfix": DENS_MAX_DFIX + 1,
            "iso_count": 1,
        },
    )
    with pytest.raises(ValueError, match="Corrupt snapshot entry"):
        StoneState.from_snapshot(blob, loaded_asset.hardness_q8)


def test_malformed_sparse_size_inconsistent_with_occupied(loaded_asset, sample_snap):
    st, snap = sample_snap
    hdr_size = SNAPSHOT_HEADER_STRUCT.size
    fields = list(_unpack_header(snap))
    compressed = snap[hdr_size:]
    # Lie about occupied_count so decompressed size != occupied*8.
    fields[14] = fields[14] + 3  # occupied_count
    bad = SNAPSHOT_HEADER_STRUCT.pack(*fields) + compressed
    with pytest.raises(ValueError, match="sparse table size mismatch"):
        StoneState.from_snapshot(bad, loaded_asset.hardness_q8)


def test_malformed_impossible_conservation(loaded_asset, sample_snap):
    st, snap = sample_snap
    # Break material conservation while keeping sparse consistent with mass header.
    bad = _with_header_fields(
        snap,
        consumed_ordinary=st.consumed_ordinary + 1,
        # mass header still matches density; conservation fails in invariants.
    )
    with pytest.raises(ValueError, match="Material conservation violated"):
        StoneState.from_snapshot(bad, loaded_asset.hardness_q8, verify_invariants=True)


def test_malformed_invalid_grid_or_dfix(loaded_asset, sample_snap):
    _, snap = sample_snap
    bad_l = _with_header_fields(snap, L=GRID_L + 1)
    with pytest.raises(ValueError, match="grid mismatch"):
        StoneState.from_snapshot(bad_l, loaded_asset.hardness_q8)
    bad_d = _with_header_fields(snap, dfix=DFIX + 1)
    with pytest.raises(ValueError, match="grid mismatch"):
        StoneState.from_snapshot(bad_d, loaded_asset.hardness_q8)


def test_malformed_impossible_life_spent(loaded_asset, sample_snap):
    st, snap = sample_snap
    bad = _with_header_fields(snap, life_spent=st.L0 + 1)
    with pytest.raises(ValueError, match="Invalid life_spent"):
        StoneState.from_snapshot(bad, loaded_asset.hardness_q8, verify_invariants=True)


def test_completed_flag_zero_and_one_accepted(loaded_asset, sample_snap):
    st, snap = sample_snap
    assert st.completed is False
    ok0 = _with_header_fields(snap, completed_u8=0)
    restored0 = StoneState.from_snapshot(
        ok0, loaded_asset.hardness_q8, verify_invariants=False, use_fast_core=False
    )
    assert restored0.completed is False

    # Valid completed=1 on an otherwise incomplete payload is accepted at the flag
    # layer; structural completed invariants are controlled by verify_invariants.
    ok1 = _with_header_fields(snap, completed_u8=1)
    restored1 = StoneState.from_snapshot(
        ok1, loaded_asset.hardness_q8, verify_invariants=False, use_fast_core=False
    )
    assert restored1.completed is True


def test_malformed_completed_flag_two_rejected(loaded_asset, sample_snap):
    st, snap = sample_snap
    assert st.completed is False
    bad = _with_header_fields(snap, completed_u8=2)
    with pytest.raises(ValueError, match="Invalid completed flag"):
        StoneState.from_snapshot(bad, loaded_asset.hardness_q8, verify_invariants=False)


def test_malformed_completed_flag_255_rejected(loaded_asset, sample_snap):
    st, snap = sample_snap
    assert st.completed is False
    bad = _with_header_fields(snap, completed_u8=255)
    with pytest.raises(ValueError, match="Invalid completed flag"):
        StoneState.from_snapshot(bad, loaded_asset.hardness_q8, verify_invariants=False)
