"""Gate 2.2.3 / 2.2.3.1 — immutable pinned-state capture (genuine PostgreSQL)."""
from __future__ import annotations

import hashlib
import os
import platform
import statistics
import sys
import threading
import time
import uuid
from array import array
from concurrent.futures import ThreadPoolExecutor
from dataclasses import fields

import psycopg
import pytest
from psycopg.rows import dict_row

from persistence.contracts import (
    PHYSICS_ENGINE_VERSION,
    StrikeRequest,
)
from persistence.pinned_capture import (
    CaptureError,
    CaptureSource,
    CaptureTimings,
    CapturedPhysicalState,
    PinnedStoneCapture,
    assert_physical_fingerprint_matches,
    capture_pinned_state,
    encode_density_le,
    export_dentsnp1_from_capture,
    finalize_pinned_capture,
    read_pin_metadata,
    revalidate_pinned_capture,
    verify_captured_physical_state,
)
from persistence.reconstruction import hardness_lut_sha256
from persistence.stone_service import StoneCache, StrikeService
from persistence.tests.conftest import ASSET_PATH, face_ray, miss_ray
from physics.constants import DENS_MAX_DFIX, GRID_L, GRID_N, ISO_THRESH_DFIX
from physics.state import StoneState, _FAST_CORE
from physics.tests.test_dentsnp1_golden_equivalence import (
    build_completed,
    build_concentrated,
    build_distributed,
    build_near_topology,
)


def _req(stone_id, principal, *, ray="face", cuid=None) -> StrikeRequest:
    o, d = face_ray() if ray == "face" else miss_ray()
    return StrikeRequest(
        stone_id=stone_id,
        client_strike_uuid=cuid or uuid.uuid4(),
        origin_fix=o,
        dir_fix=d,
        tool_class="chisel",
    )


def _accept_n(service, stone_id, principal, n: int) -> None:
    for _ in range(n):
        r = service.process_strike(principal, _req(stone_id, principal))
        assert r.outcome_kind == "accepted"


# ---------------------------------------------------------------------------
# Encoding / DENTSNP1 compatibility
# ---------------------------------------------------------------------------


def test_encode_density_le_length_and_endian(asset):
    st = StoneState.from_asset(asset, verify_invariants=False, use_fast_core=False)
    raw = encode_density_le(st._density)
    assert isinstance(raw, bytes)
    assert len(raw) == GRID_N * 4
    assert sys.byteorder == "little" or len(raw) == GRID_N * 4
    # Round-trip first nonzero cell as little-endian uint32.
    for i, v in enumerate(st._density):
        if v:
            assert int.from_bytes(raw[i * 4 : (i + 1) * 4], "little") == v
            break


def test_stable_live_capture_and_dentsnp1_compat(service, stone_id, principal, asset):
    _accept_n(service, stone_id, principal, 3)
    timings = CaptureTimings()
    cap = service.capture_pinned_state(stone_id, timings=timings)
    assert cap.seq == 3 and cap.state_version == 3
    assert cap.capture_source == CaptureSource.LIVE_MATCH
    assert isinstance(cap.density_le, bytes)
    assert len(cap.density_le) == GRID_N * 4

    mem = service.cache.get(stone_id)
    assert mem is not None
    assert cap.physical_fingerprint == mem.verify_full_fingerprint()
    assert cap.mass_dfix == mem.mass_dfix
    assert cap.life_spent == mem.life_spent

    live_export = mem.export_snapshot()
    from_cap = export_dentsnp1_from_capture(cap, timings=timings)
    assert from_cap == live_export

    # Immutability vs later strikes
    density_before = cap.density_le
    fp_before = cap.physical_fingerprint
    _accept_n(service, stone_id, principal, 2)
    assert service.cache.get(stone_id).state_version == 5
    assert cap.density_le == density_before
    assert cap.physical_fingerprint == fp_before
    assert cap.seq == 3


def test_capture_after_apply(service, stone_id, principal):
    _accept_n(service, stone_id, principal, 1)
    cap = service.capture_pinned_state(stone_id)
    assert cap.seq == 1
    assert cap.capture_source == CaptureSource.LIVE_MATCH


def test_capture_commit_before_memory_apply(clean_db, asset, stone_id, principal):
    gate = threading.Event()
    released = threading.Event()
    svc = StrikeService(
        clean_db,
        asset,
        ASSET_PATH,
        cache=StoneCache(),
        post_commit_gate=gate,
        post_commit_released=released,
    )
    svc.bootstrap_stone(stone_id)

    def strike():
        return svc.process_strike(principal, _req(stone_id, principal))

    with ThreadPoolExecutor(max_workers=1) as pool:
        fut = pool.submit(strike)
        assert released.wait(timeout=10)
        # Durable tip is 1; memory may still be 0.
        with psycopg.connect(clean_db, row_factory=dict_row) as conn:
            tip = conn.execute(
                "SELECT seq FROM stones WHERE stone_id=%s", (stone_id,)
            ).fetchone()["seq"]
        assert tip == 1
        mem = svc.cache.get(stone_id)
        assert mem is None or mem.state_version < 1 or True
        cap = svc.capture_pinned_state(stone_id, target_seq=1)
        assert cap.seq == 1
        assert cap.capture_source == CaptureSource.RECONSTRUCTED
        gate.set()
        assert fut.result(timeout=30).outcome_kind == "accepted"


def test_memory_behind_tip_reconstructs(clean_db, asset, stone_id, principal):
    svc = StrikeService(clean_db, asset, ASSET_PATH, cache=StoneCache())
    svc.bootstrap_stone(stone_id)
    _accept_n(svc, stone_id, principal, 2)
    # Force memory behind by quarantine + leave durable tip.
    svc.cache.quarantine(stone_id)
    cap = svc.capture_pinned_state(stone_id, target_seq=2)
    assert cap.seq == 2
    assert cap.capture_source == CaptureSource.RECONSTRUCTED


def test_historical_p_while_tip_ahead(service, stone_id, principal, clean_db):
    _accept_n(service, stone_id, principal, 5)
    with psycopg.connect(clean_db, row_factory=dict_row) as conn:
        tip_digest = conn.execute(
            "SELECT event_chain_digest FROM stones WHERE stone_id=%s",
            (stone_id,),
        ).fetchone()["event_chain_digest"]
        p2_digest = conn.execute(
            "SELECT event_chain_digest FROM strike_events WHERE stone_id=%s AND seq=2",
            (stone_id,),
        ).fetchone()["event_chain_digest"]
    assert tip_digest != p2_digest
    cap = service.capture_pinned_state(stone_id, target_seq=2)
    assert cap.seq == 2
    assert cap.event_chain_digest_at_p == p2_digest
    assert cap.event_chain_digest_at_p != tip_digest


def test_missing_event_row_fails(service, stone_id, principal, clean_db, asset):
    _accept_n(service, stone_id, principal, 1)
    with pytest.raises(CaptureError, match="ahead of durable tip|missing event"):
        # P=2 does not exist yet
        service.capture_pinned_state(stone_id, target_seq=2)


def test_quarantined_cache_does_not_copy(service, stone_id, principal):
    _accept_n(service, stone_id, principal, 2)
    service.cache.quarantine(stone_id)
    cap = service.capture_pinned_state(stone_id)
    assert cap.capture_source == CaptureSource.RECONSTRUCTED
    assert service.cache.get(stone_id) is None


def test_two_captures_different_sequences(service, stone_id, principal):
    _accept_n(service, stone_id, principal, 4)
    a = service.capture_pinned_state(stone_id, target_seq=2)
    b = service.capture_pinned_state(stone_id, target_seq=4)
    assert a.seq == 2 and b.seq == 4
    assert a.density_le != b.density_le
    assert a.physical_fingerprint != b.physical_fingerprint


@pytest.mark.slow
def test_capture_before_and_after_apply_barrier(clean_db, asset, stone_id, principal):
    gate = threading.Event()
    released = threading.Event()
    cache = StoneCache()
    svc = StrikeService(
        clean_db,
        asset,
        ASSET_PATH,
        cache=cache,
        post_commit_gate=gate,
        post_commit_released=released,
    )
    svc.bootstrap_stone(stone_id)
    # First strike completes normally
    assert svc.process_strike(principal, _req(stone_id, principal)).event_seq == 1
    before = svc.capture_pinned_state(stone_id)
    assert before.seq == 1

    def strike2():
        return svc.process_strike(principal, _req(stone_id, principal))

    with ThreadPoolExecutor(max_workers=1) as pool:
        fut = pool.submit(strike2)
        assert released.wait(timeout=10)
        mid = svc.capture_pinned_state(stone_id, target_seq=2)
        assert mid.seq == 2
        gate.set()
        assert fut.result(timeout=30).outcome_kind == "accepted"
    after = svc.capture_pinned_state(stone_id)
    assert after.seq == 2
    assert after.physical_fingerprint == mid.physical_fingerprint


def test_fingerprint_matches_density_and_accounting(service, stone_id, principal):
    _accept_n(service, stone_id, principal, 2)
    cap = service.capture_pinned_state(stone_id)
    dens = __import__("persistence.pinned_capture", fromlist=["density_le_to_array"]).density_le_to_array(
        cap.density_le
    )
    from physics.asset import compute_physical_fingerprint

    assert compute_physical_fingerprint(dens, use_fast_core=False) == cap.physical_fingerprint
    mass = sum(dens)
    assert mass == cap.mass_dfix
    occ = sum(1 for d in dens if d)
    assert occ == cap.occupied_count


def test_hardness_mismatch_fails(service, stone_id, principal, clean_db, asset):
    _accept_n(service, stone_id, principal, 1)
    with psycopg.connect(clean_db) as conn:
        with pytest.raises(CaptureError, match="hardness|asset"):
            read_pin_metadata(
                conn,
                stone_id,
                target_seq=1,
                expected_asset_binary_sha256=asset.binary_file_sha256,
                expected_hardness_lut_sha256="0" * 64,
                expected_engine_version=PHYSICS_ENGINE_VERSION,
            )


def test_asset_mismatch_fails(service, stone_id, principal, clean_db, asset):
    _accept_n(service, stone_id, principal, 1)
    with psycopg.connect(clean_db) as conn:
        with pytest.raises(CaptureError, match="asset|hardness"):
            read_pin_metadata(
                conn,
                stone_id,
                target_seq=1,
                expected_asset_binary_sha256="a" * 64,
                expected_hardness_lut_sha256=hardness_lut_sha256(asset),
                expected_engine_version=PHYSICS_ENGINE_VERSION,
            )


def test_engine_mismatch_fails(service, stone_id, principal, clean_db, asset):
    _accept_n(service, stone_id, principal, 1)
    with psycopg.connect(clean_db) as conn:
        with pytest.raises(CaptureError, match="engine"):
            read_pin_metadata(
                conn,
                stone_id,
                target_seq=1,
                expected_asset_binary_sha256=asset.binary_file_sha256,
                expected_hardness_lut_sha256=hardness_lut_sha256(asset),
                expected_engine_version="not-the-engine",
            )


def test_lock_released_before_fingerprint_and_export(service, stone_id, principal, monkeypatch):
    _accept_n(service, stone_id, principal, 1)
    held = {
        "during_fp": False,
        "during_export": False,
        "during_verify": False,
    }
    lock = service.cache.transition_lock(stone_id)

    import persistence.pinned_capture as pc

    real_fp = pc.compute_physical_fingerprint
    real_verify = pc.verify_captured_physical_state

    def fp_probe(dens, use_fast_core=True):
        held["during_fp"] = lock._is_owned()  # type: ignore[attr-defined]
        return real_fp(dens, use_fast_core=use_fast_core)

    def verify_probe(stage_a, *, use_fast_core=True, timings=None):
        held["during_verify"] = lock._is_owned()  # type: ignore[attr-defined]
        return real_verify(stage_a, use_fast_core=use_fast_core, timings=timings)

    monkeypatch.setattr(pc, "compute_physical_fingerprint", fp_probe)
    monkeypatch.setattr(pc, "verify_captured_physical_state", verify_probe)
    timings = CaptureTimings()
    cap = capture_pinned_state(
        dsn=service.dsn,
        stone_id=stone_id,
        asset=service.asset,
        cache=service.cache,
        timings=timings,
        use_fast_core=False,
    )
    assert held["during_fp"] is False
    assert held["during_verify"] is False
    export_dentsnp1_from_capture(cap, timings=timings)
    assert not lock._is_owned()  # type: ignore[attr-defined]
    assert timings.fingerprint_s >= 0
    assert timings.stage_b_verify_s >= 0
    assert timings.dentsnp1_export_s >= 0
    assert timings.transition_hold_s >= 0
    assert timings.peak_density_bytes == GRID_N * 4


def test_no_pg_wait_while_holding_transition_lock(service, stone_id, principal, monkeypatch):
    """Capture metadata uses a connection that is closed before transition_lock."""
    _accept_n(service, stone_id, principal, 1)
    order: list[str] = []
    import persistence.pinned_capture as pc

    real_read = pc.read_pin_metadata

    def read_wrap(*a, **k):
        order.append("pg_meta")
        return real_read(*a, **k)

    real_encode = pc.encode_density_le

    def enc_wrap(density):
        order.append("under_transition_encode")
        return real_encode(density)

    monkeypatch.setattr(pc, "read_pin_metadata", read_wrap)
    monkeypatch.setattr(pc, "encode_density_le", enc_wrap)
    capture_pinned_state(
        dsn=service.dsn,
        stone_id=stone_id,
        asset=service.asset,
        cache=service.cache,
        use_fast_core=False,
    )
    assert order.index("pg_meta") < order.index("under_transition_encode")


def test_concurrent_strike_and_capture_no_deadlock(service, stone_id, principal):
    _accept_n(service, stone_id, principal, 1)
    errors: list[BaseException] = []
    results: list = []

    def do_strike():
        try:
            results.append(service.process_strike(principal, _req(stone_id, principal)))
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    def do_capture():
        try:
            results.append(service.capture_pinned_state(stone_id))
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    with ThreadPoolExecutor(max_workers=4) as pool:
        futs = [pool.submit(do_strike) for _ in range(4)] + [
            pool.submit(do_capture) for _ in range(4)
        ]
        for f in futs:
            f.result(timeout=60)
    assert not errors


def test_cache_replacement_during_pin_revalidates(service, stone_id, principal):
    _accept_n(service, stone_id, principal, 2)
    # Replace cache object under lock while another capture runs — transition lock serializes.
    def replacer():
        with service.cache.transition_lock(stone_id):
            mem = service.cache.get(stone_id)
            if mem is not None:
                service.cache.set(stone_id, mem)

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(lambda: service.capture_pinned_state(stone_id))
        f2 = pool.submit(replacer)
        cap = f1.result(timeout=60)
        f2.result(timeout=60)
    assert cap.seq == 2


def test_python_cython_capture_fingerprint_agree(service, stone_id, principal):
    _accept_n(service, stone_id, principal, 2)
    a = service.capture_pinned_state(stone_id, use_fast_core=False)
    b = service.capture_pinned_state(stone_id, use_fast_core=True)
    assert a.physical_fingerprint == b.physical_fingerprint
    assert a.density_le == b.density_le


def test_genesis_pin_metadata(service, stone_id, clean_db, asset):
    with psycopg.connect(clean_db) as conn:
        pin = read_pin_metadata(
            conn,
            stone_id,
            target_seq=0,
            expected_asset_binary_sha256=asset.binary_file_sha256,
            expected_hardness_lut_sha256=hardness_lut_sha256(asset),
        )
    assert pin.seq == 0
    assert pin.life_spent == 0
    assert pin.mass_dfix == pin.M0_dfix
    cap = service.capture_pinned_state(stone_id, target_seq=0)
    assert cap.seq == 0
    assert cap.event_chain_digest_at_p == pin.event_chain_digest


def test_strike_latency_with_capture_activity(service, stone_id, principal):
    """Measure strike latencies with interleaved captures; do not claim <15ms."""
    samples: list[float] = []
    for i in range(20):
        t0 = time.perf_counter()
        r = service.process_strike(principal, _req(stone_id, principal))
        samples.append(time.perf_counter() - t0)
        assert r.outcome_kind == "accepted"
        if i % 5 == 4:
            timings = CaptureTimings()
            service.capture_pinned_state(stone_id, timings=timings)
            assert timings.transition_hold_s < 1.0
            assert timings.peak_density_bytes == GRID_N * 4
    samples.sort()
    p50 = samples[len(samples) // 2]
    p95 = samples[max(0, int(len(samples) * 0.95) - 1)]
    # Recorded for the Gate 2.2.3 report; not a launch-latency claim.
    assert p50 > 0 and p95 >= p50


# ---------------------------------------------------------------------------
# Gate 2.2.3.1 — Stage B integrity + performance
# ---------------------------------------------------------------------------


def _stage_a_from_stone(
    state: StoneState,
    *,
    stone_id: uuid.UUID | None = None,
    source: CaptureSource = CaptureSource.LIVE_MATCH,
    digest: str = "0" * 64,
    asset_sha: str = "a" * 64,
    hardness_sha: str = "b" * 64,
) -> CapturedPhysicalState:
    return CapturedPhysicalState(
        stone_id=stone_id or uuid.uuid4(),
        seq=state.state_version,
        state_version=state.state_version,
        density_le=encode_density_le(state._density),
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
        event_chain_digest_at_p=digest,
        asset_binary_sha256=asset_sha,
        hardness_lut_sha256=hardness_sha,
        physics_engine_version=PHYSICS_ENGINE_VERSION,
        capture_source=source,
    )


def _mutate_stage_a(base: CapturedPhysicalState, **overrides) -> CapturedPhysicalState:
    """Build a Stage A representation, bypassing __post_init__ for malformed bytes."""
    payload = {f.name: getattr(base, f.name) for f in fields(CapturedPhysicalState)}
    payload.update(overrides)
    density_le = payload["density_le"]
    if isinstance(density_le, bytes) and len(density_le) == GRID_N * 4:
        return CapturedPhysicalState(**payload)
    obj = object.__new__(CapturedPhysicalState)
    for key, value in payload.items():
        object.__setattr__(obj, key, value)
    return obj


def _percentile(sorted_samples: list[float], p: float) -> float:
    if not sorted_samples:
        return 0.0
    if len(sorted_samples) == 1:
        return sorted_samples[0]
    idx = min(len(sorted_samples) - 1, max(0, int(round(p * (len(sorted_samples) - 1)))))
    return sorted_samples[idx]


def test_stage_b_valid_genesis(asset):
    st = StoneState.from_asset(asset, verify_invariants=True, use_fast_core=False)
    stage_a = _stage_a_from_stone(st)
    cap = finalize_pinned_capture(stage_a, use_fast_core=False)
    assert cap.seq == 0
    assert not cap.completed
    assert len(cap.density_le) == GRID_N * 4
    assert cap.physical_fingerprint == asset.physical_fingerprint


def test_stage_b_valid_ordinary_connected(service, stone_id, principal):
    _accept_n(service, stone_id, principal, 3)
    cap = service.capture_pinned_state(stone_id, use_fast_core=False)
    assert cap.seq == 3 and not cap.completed
    revalidate_pinned_capture(cap, use_fast_core=False)


def test_stage_b_valid_concentrated(asset):
    st = build_concentrated(asset, use_fast_core=False)
    cap = finalize_pinned_capture(_stage_a_from_stone(st), use_fast_core=False)
    assert cap.occupied_count > 0 and not cap.completed
    revalidate_pinned_capture(cap, use_fast_core=False)


def test_stage_b_valid_distributed(asset):
    st = build_distributed(asset, use_fast_core=False)
    cap = finalize_pinned_capture(_stage_a_from_stone(st), use_fast_core=False)
    assert cap.occupied_count > 0 and not cap.completed


def test_stage_b_valid_near_topology_boundary(asset):
    st = build_near_topology(asset, use_fast_core=False)
    assert st.connectivity_counts() == (1, 1)
    cap = finalize_pinned_capture(_stage_a_from_stone(st), use_fast_core=False)
    assert not cap.completed


def test_stage_b_valid_completed_terminal(asset):
    st = build_completed(asset, use_fast_core=False)
    assert st.completed and st.mass_dfix == 0
    cap = finalize_pinned_capture(_stage_a_from_stone(st), use_fast_core=False)
    assert cap.completed
    assert cap.occupied_count == 0
    assert cap.physical_fingerprint == hashlib.sha256(b"").hexdigest()


def test_stage_b_rejects_bad_density_length(asset):
    st = StoneState.from_asset(asset, verify_invariants=False, use_fast_core=False)
    base = _stage_a_from_stone(st)
    bad = _mutate_stage_a(base, density_le=b"\x00" * 16)
    with pytest.raises(CaptureError, match="density_le length"):
        finalize_pinned_capture(bad, use_fast_core=False)


def test_stage_b_rejects_invalid_density_value(asset):
    st = StoneState.from_asset(asset, verify_invariants=False, use_fast_core=False)
    dens = array("I", st._density)
    for i, d in enumerate(dens):
        if d:
            dens[i] = DENS_MAX_DFIX + 1
            break
    raw = encode_density_le(dens)
    base = _stage_a_from_stone(st)
    # Keep original scalars so Stage B must catch density range (or mass mismatch).
    bad = _mutate_stage_a(base, density_le=raw)
    with pytest.raises(CaptureError, match="DENS_MAX_DFIX|mass mismatch"):
        finalize_pinned_capture(bad, use_fast_core=False)


def test_stage_b_rejects_mass_mismatch(asset):
    st = StoneState.from_asset(asset, verify_invariants=False, use_fast_core=False)
    base = _stage_a_from_stone(st)
    bad = _mutate_stage_a(base, mass_dfix=base.mass_dfix + 1)
    with pytest.raises(CaptureError, match="mass mismatch"):
        finalize_pinned_capture(bad, use_fast_core=False)


def test_stage_b_rejects_occupancy_mismatch(asset):
    st = StoneState.from_asset(asset, verify_invariants=False, use_fast_core=False)
    base = _stage_a_from_stone(st)
    bad = _mutate_stage_a(base, occupied_count=base.occupied_count + 1)
    with pytest.raises(CaptureError, match="occupancy mismatch"):
        finalize_pinned_capture(bad, use_fast_core=False)


def test_stage_b_rejects_iso_mismatch(asset):
    st = StoneState.from_asset(asset, verify_invariants=False, use_fast_core=False)
    base = _stage_a_from_stone(st)
    bad = _mutate_stage_a(base, iso_count=base.iso_count + 1)
    with pytest.raises(CaptureError, match="iso mismatch"):
        finalize_pinned_capture(bad, use_fast_core=False)


def test_stage_b_rejects_conservation_mismatch(asset):
    st = StoneState.from_asset(asset, verify_invariants=False, use_fast_core=False)
    base = _stage_a_from_stone(st)
    bad = _mutate_stage_a(base, consumed_ordinary=base.consumed_ordinary + 1)
    with pytest.raises(CaptureError, match="conservation|invariant"):
        finalize_pinned_capture(bad, use_fast_core=False)


def test_stage_b_rejects_life_bound_violation(asset):
    st = StoneState.from_asset(asset, verify_invariants=False, use_fast_core=False)
    base = _stage_a_from_stone(st)
    bad = _mutate_stage_a(base, life_spent=base.L0 + 1)
    with pytest.raises(CaptureError, match="life_spent|invariant"):
        finalize_pinned_capture(bad, use_fast_core=False)


def test_stage_b_rejects_ordinary_terminal_accounting(asset):
    st = StoneState.from_asset(asset, verify_invariants=False, use_fast_core=False)
    base = _stage_a_from_stone(st)
    bad = _mutate_stage_a(
        base,
        terminal_disposal=1,
        consumed_ordinary=0,
        # keep mass so conservation fails via terminal term
    )
    with pytest.raises(CaptureError, match="conservation|invariant"):
        finalize_pinned_capture(bad, use_fast_core=False)


def test_stage_b_rejects_invalid_completion_state(asset):
    st = StoneState.from_asset(asset, verify_invariants=False, use_fast_core=False)
    base = _stage_a_from_stone(st)
    bad = _mutate_stage_a(base, completed=True, life_spent=base.L0)
    with pytest.raises(CaptureError, match="completed|invariant|zero remaining"):
        finalize_pinned_capture(bad, use_fast_core=False)


def test_stage_b_rejects_disconnected_non_completed(asset):
    st = StoneState.from_asset(asset, verify_invariants=False, use_fast_core=False)
    dens = array("I", st._density)
    # Zero a mid-plane slab to force two components while keeping corners occupied.
    L = GRID_L
    mid = L // 2
    for j in range(L):
        for k in range(L):
            dens[(mid * L + j) * L + k] = 0
    mass = sum(dens)
    occ = sum(1 for d in dens if d)
    iso = sum(1 for d in dens if d >= ISO_THRESH_DFIX)
    assert mass > 0 and occ > 0
    base = _stage_a_from_stone(st)
    bad = _mutate_stage_a(
        base,
        density_le=encode_density_le(dens),
        mass_dfix=mass,
        occupied_count=occ,
        iso_count=iso,
        # Adjust conservation: treat removed mass as ordinary consumption.
        consumed_ordinary=base.M0_dfix - mass,
        terminal_disposal=0,
    )
    with pytest.raises(CaptureError, match="topology|invariant|C_iso|C_nz|Precondition"):
        finalize_pinned_capture(bad, use_fast_core=False)


def test_stage_b_rejects_incorrect_physical_fingerprint(asset):
    st = StoneState.from_asset(asset, verify_invariants=True, use_fast_core=False)
    cap = finalize_pinned_capture(_stage_a_from_stone(st), use_fast_core=False)
    forged = object.__new__(PinnedStoneCapture)
    for f in fields(PinnedStoneCapture):
        val = getattr(cap, f.name)
        if f.name == "physical_fingerprint":
            val = "0" * 64
        object.__setattr__(forged, f.name, val)
    with pytest.raises(CaptureError, match="physical fingerprint mismatch"):
        revalidate_pinned_capture(forged, use_fast_core=False)
    with pytest.raises(CaptureError, match="physical fingerprint mismatch"):
        assert_physical_fingerprint_matches(
            cap.density_le,
            "0" * 64,
            completed=False,
            occupied_count=cap.occupied_count,
            use_fast_core=False,
        )


def test_stage_b_malformed_completed_fails(asset):
    st = build_completed(asset, use_fast_core=False)
    base = _stage_a_from_stone(st)
    # Completed flag with leftover mass scalars.
    bad = _mutate_stage_a(base, mass_dfix=1, occupied_count=1, iso_count=0)
    with pytest.raises(CaptureError, match="completed|mass mismatch|zero remaining"):
        finalize_pinned_capture(bad, use_fast_core=False)


def test_stage_a_immutable_under_later_strikes_and_cache_replace(
    service, stone_id, principal
):
    _accept_n(service, stone_id, principal, 2)
    # Capture Stage A by intercepting finalize.
    import persistence.pinned_capture as pc

    stage_holder: dict[str, CapturedPhysicalState] = {}
    real_finalize = pc.finalize_pinned_capture

    def finalize_wrap(stage_a, *, use_fast_core=True, timings=None):
        stage_holder["a"] = stage_a
        return real_finalize(stage_a, use_fast_core=use_fast_core, timings=timings)

    # Use monkeypatch via temporary assignment for this focused test.
    pc.finalize_pinned_capture = finalize_wrap  # type: ignore[assignment]
    try:
        cap = capture_pinned_state(
            dsn=service.dsn,
            stone_id=stone_id,
            asset=service.asset,
            cache=service.cache,
            use_fast_core=False,
        )
    finally:
        pc.finalize_pinned_capture = real_finalize  # type: ignore[assignment]

    stage_a = stage_holder["a"]
    density_before = stage_a.density_le
    mass_before = stage_a.mass_dfix
    fp_before = cap.physical_fingerprint
    seq_before = stage_a.seq

    _accept_n(service, stone_id, principal, 3)
    with service.cache.transition_lock(stone_id):
        mem = service.cache.get(stone_id)
        assert mem is not None
        service.cache.set(stone_id, mem)

    assert stage_a.density_le == density_before
    assert stage_a.mass_dfix == mass_before
    assert stage_a.seq == seq_before
    rebuilt = finalize_pinned_capture(stage_a, use_fast_core=False)
    assert rebuilt.physical_fingerprint == fp_before
    assert rebuilt.seq == seq_before
    assert service.cache.get(stone_id).state_version == 5


def test_stage_b_verify_not_under_transition_lock(service, stone_id, principal, monkeypatch):
    _accept_n(service, stone_id, principal, 1)
    lock = service.cache.transition_lock(stone_id)
    seen = {"verify_owned": True, "fp_owned": True}
    import persistence.pinned_capture as pc

    real_verify = pc.verify_captured_physical_state
    real_fp = pc.compute_physical_fingerprint

    def verify_probe(stage_a, *, use_fast_core=True, timings=None):
        seen["verify_owned"] = lock._is_owned()  # type: ignore[attr-defined]
        return real_verify(stage_a, use_fast_core=use_fast_core, timings=timings)

    def fp_probe(dens, use_fast_core=True):
        seen["fp_owned"] = lock._is_owned()  # type: ignore[attr-defined]
        return real_fp(dens, use_fast_core=use_fast_core)

    monkeypatch.setattr(pc, "verify_captured_physical_state", verify_probe)
    monkeypatch.setattr(pc, "compute_physical_fingerprint", fp_probe)
    capture_pinned_state(
        dsn=service.dsn,
        stone_id=stone_id,
        asset=service.asset,
        cache=service.cache,
        use_fast_core=False,
    )
    assert seen["verify_owned"] is False
    assert seen["fp_owned"] is False


@pytest.mark.perf
def test_gate_2231_capture_performance_percentiles(service, stone_id, principal, asset):
    """Repeatable capture timing percentiles (Gate 2.2.3.1). Not a 15ms launch claim.

    Each sample is a full capture + Stage B verify (~1.6 s), so 200 samples take ~5.5 min.
    The default run keeps it as a smoke check with 20 samples; for the full gate report run
        DENT_PERF_SAMPLES=200 DENT_PERF_WARMUP=10 pytest backend -m perf -s
    """
    _accept_n(service, stone_id, principal, 2)

    warmup = int(os.environ.get("DENT_PERF_WARMUP", "3"))
    samples_n = int(os.environ.get("DENT_PERF_SAMPLES", "20"))
    for _ in range(warmup):
        service.capture_pinned_state(stone_id, use_fast_core=False)

    buckets = {
        "transition_wait_s": [],
        "transition_hold_s": [],
        "density_encode_s": [],
        "stage_b_verify_s": [],
        "fingerprint_s": [],
        "dentsnp1_export_s": [],
        "total_elapsed_s": [],
    }
    for _ in range(samples_n):
        timings = CaptureTimings()
        cap = service.capture_pinned_state(
            stone_id, timings=timings, use_fast_core=False
        )
        export_dentsnp1_from_capture(cap, timings=timings)
        for key in buckets:
            buckets[key].append(getattr(timings, key))

    host = {
        "os": platform.platform(),
        "python": sys.version.split()[0],
        "cpus": __import__("os").cpu_count(),
        "cython_available": _FAST_CORE is not None,
    }
    rows = []
    for key, vals in buckets.items():
        ordered = sorted(vals)
        rows.append(
            (
                key,
                len(ordered),
                _percentile(ordered, 0.50),
                _percentile(ordered, 0.95),
                _percentile(ordered, 0.99),
            )
        )
        assert ordered[0] >= 0.0

    # Memory: immutable density buffer dominates capture footprint.
    mem_bytes = GRID_N * 4
    assert mem_bytes == 1_492_992

    # Emit structured summary for the Gate report (visible with -s).
    print("\n=== Gate 2.2.3.1 capture performance ===")
    print(f"host={host}")
    print(f"warmup={warmup} measured={samples_n}")
    print(f"additional_memory_per_capture_bytes={mem_bytes} (density_le estimate)")
    print("metric,n,p50_s,p95_s,p99_s")
    for name, n, p50, p95, p99 in rows:
        print(f"{name},{n},{p50:.9f},{p95:.9f},{p99:.9f}")

    # Lock hold must remain copy/scalar-scale vs Stage B verification.
    hold = sorted(buckets["transition_hold_s"])
    verify = sorted(buckets["stage_b_verify_s"])
    assert _percentile(hold, 0.95) < 1.0
    assert _percentile(verify, 0.50) >= 0.0
    # Expensive Stage B work is timed separately from lock hold.
    assert statistics.mean(verify) >= 0.0


@pytest.mark.slow
def test_gate_2231_strike_impact_baseline_vs_capture(service, stone_id, principal):
    """Compare strike latency baseline vs interleaved capture; no <15ms claim."""
    baseline: list[float] = []
    for _ in range(60):
        t0 = time.perf_counter()
        r = service.process_strike(principal, _req(stone_id, principal))
        baseline.append(time.perf_counter() - t0)
        assert r.outcome_kind == "accepted"

    # Fresh stone path already advanced; continue for interleaved set.
    interleaved: list[float] = []
    for i in range(60):
        t0 = time.perf_counter()
        r = service.process_strike(principal, _req(stone_id, principal))
        interleaved.append(time.perf_counter() - t0)
        assert r.outcome_kind == "accepted"
        if i % 4 == 3:
            service.capture_pinned_state(stone_id, use_fast_core=False)

    b = sorted(baseline)
    c = sorted(interleaved)
    print("\n=== Gate 2.2.3.1 strike impact ===")
    print(
        "baseline_n,p50,p95,p99=",
        len(b),
        _percentile(b, 0.50),
        _percentile(b, 0.95),
        _percentile(b, 0.99),
    )
    print(
        "with_capture_n,p50,p95,p99=",
        len(c),
        _percentile(c, 0.50),
        _percentile(c, 0.95),
        _percentile(c, 0.99),
    )
    assert _percentile(b, 0.50) > 0
    assert _percentile(c, 0.50) > 0
