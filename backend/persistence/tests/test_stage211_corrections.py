"""Stage 2.1.1 corrective tests: idempotency matrix, races, partitions, replay."""
from __future__ import annotations

import threading
import time
import uuid
from datetime import datetime, timedelta, timezone

import psycopg
import pytest

from physics.constants import ORIGIN_FIX, SPAN_FIX, GRID_L
from physics.state import StrikeProposal
from persistence.contracts import (
    AuthenticatedPrincipal,
    SimpleRateLimitDecision,
    StrikeRequest,
)
from persistence.partitions import (
    INITIAL_PARTITION_UPPER_EXCLUSIVE,
    ensure_next_partition,
    get_partition_status,
)
from persistence.reconstruction import reconstruct_to_seq
from persistence.stone_service import StoneCache, StrikeService
from persistence.tests.conftest import ASSET_PATH, face_ray, miss_ray


def cell_center_fix(i: int, j: int, k: int) -> tuple[int, int, int]:
    return (
        ORIGIN_FIX + ((2 * i + 1) * SPAN_FIX) // (2 * GRID_L),
        ORIGIN_FIX + ((2 * j + 1) * SPAN_FIX) // (2 * GRID_L),
        ORIGIN_FIX + ((2 * k + 1) * SPAN_FIX) // (2 * GRID_L),
    )


def ray_from_to_fix(origin, target):
    return origin, (
        target[0] - origin[0],
        target[1] - origin[1],
        target[2] - origin[2],
    )


def _req(stone_id, *, tool="chisel", ray="face", cuid=None, origin=None, direction=None):
    if origin is None or direction is None:
        o, d = face_ray() if ray == "face" else miss_ray()
    else:
        o, d = origin, direction
    return StrikeRequest(
        stone_id=stone_id,
        client_strike_uuid=cuid or uuid.uuid4(),
        origin_fix=o,
        dir_fix=d,
        tool_class=tool,
    )


def test_invalid_tool_idempotent(service, principal, stone_id):
    cuid = uuid.uuid4()
    req = _req(stone_id, tool="banana", cuid=cuid)
    r1 = service.process_strike(principal, req)
    assert r1.outcome_kind == "invalid_tool"
    r2 = service.process_strike(principal, req)
    assert r2.idempotent_replay and r2.outcome_kind == "invalid_tool"
    with service.connection() as conn:
        n = conn.execute(
            "SELECT count(*) AS c FROM strike_idempotency WHERE client_strike_uuid=%s",
            (cuid,),
        ).fetchone()["c"]
    assert n == 1


def test_unauthenticated_no_uuid_reservation(service, stone_id):
    cuid = uuid.uuid4()
    r = service.process_strike(None, _req(stone_id, cuid=cuid))
    assert r.outcome_kind == "unauthenticated"
    with service.connection() as conn:
        n = conn.execute(
            "SELECT count(*) AS c FROM strike_idempotency WHERE client_strike_uuid=%s",
            (cuid,),
        ).fetchone()["c"]
    assert n == 0


def test_rate_limit_no_uuid_reservation(service, principal, stone_id):
    service.rate_limiter = lambda *_: SimpleRateLimitDecision(False, "burst")
    cuid = uuid.uuid4()
    r = service.process_strike(principal, _req(stone_id, cuid=cuid))
    assert r.outcome_kind == "rate_limited"
    with service.connection() as conn:
        n = conn.execute(
            "SELECT count(*) AS c FROM strike_idempotency WHERE client_strike_uuid=%s",
            (cuid,),
        ).fetchone()["c"]
    assert n == 0


def test_same_uuid_different_request_conflict(service, principal, stone_id):
    cuid = uuid.uuid4()
    r1 = service.process_strike(principal, _req(stone_id, cuid=cuid))
    assert r1.outcome_kind == "accepted"
    o, d = miss_ray()
    r2 = service.process_strike(
        principal, _req(stone_id, cuid=cuid, origin=o, direction=d)
    )
    assert r2.outcome_kind == "conflict_payload"


def test_insufficient_capacity_retry_no_reeval(service, principal, stone_id):
    calls = {"n": 0}

    def override(state, request, k_req):
        calls["n"] += 1
        return StrikeProposal(
            ok=False,
            reason="insufficient_local_capacity",
            detail="injected",
            k_req=k_req,
            k_eff=0,
            allowance_dfix=0,
            removed_dfix=0,
            ordinary_removed_dfix=0,
            terminal_disposal_dfix=0,
            base_state_version=state.state_version,
            next_state_version=state.state_version,
            next_life_spent=state.life_spent,
            next_action_count=state.action_count,
            next_completed=False,
            hit_point_fix=None,
            normal_fix=None,
            hit_node_cell=None,
            detached_swept_p=(),
            candidate_count=0,
            fingerprint_after=None,
            fingerprint_version=None,
            used_global_connectivity_fallback=False,
        )

    service.evaluate_override = override
    cuid = uuid.uuid4()
    req = _req(stone_id, cuid=cuid)
    r1 = service.process_strike(principal, req)
    assert r1.outcome_kind == "insufficient_local_capacity"
    assert calls["n"] == 1
    service.evaluate_override = None  # must not re-evaluate on retry
    r2 = service.process_strike(principal, req)
    assert r2.idempotent_replay
    assert r2.outcome_kind == "insufficient_local_capacity"
    assert calls["n"] == 1


def test_completed_stone_retry(service, principal, stone_id, clean_db, asset):
    with psycopg.connect(clean_db) as conn:
        conn.execute(
            """
            UPDATE stones SET
              completed = true,
              completed_at = now(),
              life_spent = "L0"
            WHERE stone_id = %s
            """,
            (stone_id,),
        )
        conn.commit()
    service.cache.quarantine(stone_id)
    cuid = uuid.uuid4()
    req = _req(stone_id, cuid=cuid)
    r1 = service.process_strike(principal, req)
    assert r1.outcome_kind == "completed"
    r2 = service.process_strike(principal, req)
    assert r2.idempotent_replay and r2.outcome_kind == "completed"


def test_topology_reject_retry(service, principal, stone_id):
    """A stored topology_reject is replayed idempotently and costs no life.

    The frozen rock 2 is chunky (no thin necks): a real topology reject needs thousands of
    permitted drill strikes at one spot (~3.7k measured), too slow for this suite. The reject
    itself is therefore injected, as in the insufficient-capacity test; the real-rock reject
    behaviour is exercised by the physics tests (Tier A on the archived Stage 1 rock, Tier B
    synthetic neck on the frozen rock).
    """
    calls = {"n": 0}

    def override(state, request, k_req):
        calls["n"] += 1
        return StrikeProposal(
            ok=False,
            reason="topology_reject",
            detail="iso_split",
            k_req=k_req,
            k_eff=0,
            allowance_dfix=0,
            removed_dfix=0,
            ordinary_removed_dfix=0,
            terminal_disposal_dfix=0,
            base_state_version=state.state_version,
            next_state_version=state.state_version,
            next_life_spent=state.life_spent,
            next_action_count=state.action_count,
            next_completed=False,
            hit_point_fix=None,
            normal_fix=None,
            hit_node_cell=None,
            detached_swept_p=(),
            candidate_count=0,
            fingerprint_after=None,
            fingerprint_version=None,
            used_global_connectivity_fallback=False,
        )

    with service.connection() as conn:
        life_before = conn.execute(
            'SELECT life_spent FROM stones WHERE stone_id=%s', (stone_id,)
        ).fetchone()["life_spent"]
    service.evaluate_override = override
    cuid = uuid.uuid4()
    req = _req(stone_id, tool="drill", cuid=cuid)
    r1 = service.process_strike(principal, req)
    assert r1.outcome_kind == "topology_reject"
    assert r1.k_eff == 0
    assert calls["n"] == 1
    service.evaluate_override = None  # must not re-evaluate on retry
    r2 = service.process_strike(principal, req)
    assert r2.idempotent_replay and r2.outcome_kind == "topology_reject"
    assert r2.k_eff == 0
    assert calls["n"] == 1
    with service.connection() as conn:
        life_after = conn.execute(
            'SELECT life_spent FROM stones WHERE stone_id=%s', (stone_id,)
        ).fetchone()["life_spent"]
    # Neither the rejection nor its retry may consume life.
    assert life_after == life_before


def test_tombstone_and_concurrent_duplicate(service, principal, stone_id, clean_db):
    cuid = uuid.uuid4()
    req = _req(stone_id, cuid=cuid)
    assert service.process_strike(principal, req).outcome_kind == "accepted"
    with psycopg.connect(clean_db) as conn:
        conn.execute(
            """
            UPDATE strike_idempotency
            SET full_response_expires_at = %s
            WHERE client_strike_uuid = %s
            """,
            (datetime.now(timezone.utc) - timedelta(seconds=1), cuid),
        )
        conn.commit()
    assert service.compact_expired_full_responses() == 1
    r = service.process_strike(principal, req)
    assert r.outcome_kind == "idempotency_expired"

    cuid2 = uuid.uuid4()
    req2 = _req(stone_id, cuid=cuid2)
    results = []

    def run():
        results.append(service.process_strike(principal, req2))

    t1 = threading.Thread(target=run)
    t2 = threading.Thread(target=run)
    t1.start()
    t2.start()
    t1.join()
    t2.join()
    assert sum(1 for x in results if not x.idempotent_replay) == 1
    assert sum(1 for x in results if x.idempotent_replay) == 1
    with service.connection() as conn:
        n = conn.execute(
            "SELECT count(*) AS c FROM strike_events WHERE client_strike_uuid=%s",
            (cuid2,),
        ).fetchone()["c"]
    assert n == 1


def test_lost_commit_ack_retry(service, principal, stone_id, clean_db):
    cuid = uuid.uuid4()
    req = _req(stone_id, cuid=cuid)
    service.lose_commit_ack = True
    with pytest.raises(RuntimeError, match="injected_lost_commit_ack"):
        service.process_strike(principal, req)
    service.lose_commit_ack = False
    with psycopg.connect(clean_db) as conn:
        seq = conn.execute(
            "SELECT seq, life_spent FROM stones WHERE stone_id=%s", (stone_id,)
        ).fetchone()
        events = conn.execute(
            "SELECT count(*) FROM strike_events WHERE stone_id=%s", (stone_id,)
        ).fetchone()[0]
    assert seq[0] == 1 and seq[1] == 1 and events == 1
    r2 = service.process_strike(principal, req)
    assert r2.idempotent_replay and r2.outcome_kind == "accepted" and r2.event_seq == 1
    with psycopg.connect(clean_db) as conn:
        seq2 = conn.execute(
            "SELECT seq, life_spent FROM stones WHERE stone_id=%s", (stone_id,)
        ).fetchone()
        events2 = conn.execute(
            "SELECT count(*) FROM strike_events WHERE stone_id=%s", (stone_id,)
        ).fetchone()[0]
    assert seq2 == (1, 1) and events2 == 1
    mem = service.cache.get(stone_id)
    assert mem is not None and mem.state_version == 1


@pytest.mark.slow
@pytest.mark.pr_correctness
def test_same_instance_post_commit_race(clean_db, asset, stone_id, principal):
    """A commits then pauses before apply; B processes against durable tip."""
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
        use_pool=False,
    )
    svc.bootstrap_stone(stone_id)
    results: dict = {}
    errors: list = []

    def first():
        try:
            results["a"] = svc.process_strike(principal, _req(stone_id))
        except Exception as exc:  # noqa: BLE001
            errors.append(("a", exc))
            gate.set()

    t1 = threading.Thread(target=first)
    t1.start()
    assert released.wait(timeout=30), "first commit/release signal not seen"
    try:
        results["b"] = svc.process_strike(principal, _req(stone_id))
    except Exception as exc:  # noqa: BLE001
        errors.append(("b", exc))
    finally:
        gate.set()
    t1.join(timeout=30)
    assert not errors, errors
    assert results["a"].outcome_kind == "accepted"
    assert results["b"].outcome_kind == "accepted"
    assert {results["a"].event_seq, results["b"].event_seq} == {1, 2}
    with psycopg.connect(clean_db) as conn:
        row = conn.execute(
            "SELECT seq, life_spent, action_count, mass_dfix, occupied_count, iso_count "
            "FROM stones WHERE stone_id=%s",
            (stone_id,),
        ).fetchone()
        events = conn.execute(
            "SELECT count(*) FROM strike_events WHERE stone_id=%s", (stone_id,)
        ).fetchone()[0]
    assert row[0] == 2 and events == 2
    mem = cache.get(stone_id)
    assert mem is not None and mem.state_version == 2
    with svc.connection() as conn:
        replay = reconstruct_to_seq(
            conn, stone_id=stone_id, asset=asset, target_seq=2
        )
    assert mem.life_spent == replay.state.life_spent == row[1]
    assert mem.action_count == replay.state.action_count == row[2]
    assert mem.mass_dfix == replay.state.mass_dfix == row[3]
    assert mem.occupied_count == replay.state.occupied_count == row[4]
    assert bytes(mem.density_view) == bytes(replay.state.density_view)


def test_command_replay_matches_tip(service, principal, stone_id, asset):
    for _ in range(3):
        assert service.process_strike(principal, _req(stone_id)).outcome_kind == "accepted"
    service.cache.quarantine(stone_id)
    with service.connection() as conn:
        tip = conn.execute(
            "SELECT seq, life_spent, mass_dfix, occupied_count, event_chain_digest "
            "FROM stones WHERE stone_id=%s",
            (stone_id,),
        ).fetchone()
        replay = reconstruct_to_seq(
            conn,
            stone_id=stone_id,
            asset=asset,
            target_seq=int(tip["seq"]),
            compute_tip_fingerprint=True,
        )
    assert replay.state.life_spent == tip["life_spent"]
    assert replay.state.mass_dfix == tip["mass_dfix"]
    assert replay.state.occupied_count == tip["occupied_count"]
    assert replay.tip_event_chain_digest == tip["event_chain_digest"]
    assert replay.tip_physical_fingerprint is not None


def test_occupancy_updated_in_transaction(service, principal, stone_id, clean_db):
    r = service.process_strike(principal, _req(stone_id))
    assert r.outcome_kind == "accepted"
    with psycopg.connect(clean_db) as conn:
        row = conn.execute(
            "SELECT seq, occupied_count, iso_count FROM stones WHERE stone_id=%s",
            (stone_id,),
        ).fetchone()
    mem = service.cache.get(stone_id)
    assert row[0] == 1
    assert row[1] == mem.occupied_count
    assert row[2] == mem.iso_count


def _synthetic_event_params(stone_id, asset, seq):
    return (
        stone_id,
        seq,
        uuid.uuid4(),
        uuid.uuid4(),
        asset.binary_file_sha256,
        "a" * 64,
        asset.M0_dfix,
        "b" * 64,
    )


_EVENT_INSERT_SQL = """
INSERT INTO strike_events (
  stone_id, seq, client_strike_uuid, principal_id, engine_version,
  asset_binary_sha256, hardness_lut_sha256,
  base_state_version, next_state_version,
  origin_x_fix, origin_y_fix, origin_z_fix,
  dir_x_fix, dir_y_fix, dir_z_fix,
  k_req, k_eff, allowance_dfix, removed_dfix,
  ordinary_removed_dfix, terminal_disposal_dfix,
  life_spent_after, action_count_after, mass_after_dfix,
  completed_after, reason, cell_deltas, detached_swept_p,
  event_chain_digest
) VALUES (
  %s, %s, %s, %s, 'stage1-physics@e415abb',
  %s, %s,
  0, 1,
  0,0,0, 1,0,0,
  1,1,0,0, 0,0,
  1,1, %s,
  false, 'accepted', '\\x00'::bytea, NULL,
  %s
)
"""


def test_partition_boundary_rejects_unmapped_seq(clean_db, asset, stone_id):
    svc = StrikeService(clean_db, asset, ASSET_PATH, cache=StoneCache(), use_pool=False)
    svc.bootstrap_stone(stone_id)
    with svc.connection() as conn:
        status0 = get_partition_status(conn)
    # test_partition_provisioning_when_owner adds partitions with DDL that TRUNCATE does not
    # undo, so the mapped range may already extend past the initial 100M on a reused database.
    # Assert on the live boundary (first unmapped seq), not on a fresh-database constant.
    assert status0.current_upper_exclusive >= INITIAL_PARTITION_UPPER_EXCLUSIVE
    assert not status0.next_partition_exists
    first_unmapped = status0.current_upper_exclusive

    with psycopg.connect(clean_db) as conn:
        conn.execute("BEGIN")
        with pytest.raises(psycopg.Error):
            conn.execute(
                _EVENT_INSERT_SQL,
                _synthetic_event_params(stone_id, asset, first_unmapped),
            )
        conn.rollback()


def test_partition_provisioning_when_owner(clean_db, asset, stone_id):
    svc = StrikeService(clean_db, asset, ASSET_PATH, cache=StoneCache(), use_pool=False)
    svc.bootstrap_stone(stone_id)
    with svc.connection() as conn:
        owner = conn.execute(
            """
            SELECT tableowner FROM pg_tables
            WHERE schemaname='public' AND tablename='strike_events'
            """
        ).fetchone()["tableowner"]
        me = conn.execute("SELECT current_user AS u").fetchone()["u"]
    if owner != me:
        pytest.skip(
            f"strike_events owner is {owner!r}, connected as {me!r}; "
            "DDL provisioning requires ownership (ops runbook)"
        )
    status1 = svc.maybe_provision_partitions(
        tip_seq=INITIAL_PARTITION_UPPER_EXCLUSIVE - 1
    )
    assert status1.current_upper_exclusive >= INITIAL_PARTITION_UPPER_EXCLUSIVE + 100_000_000
    with psycopg.connect(clean_db) as conn:
        conn.execute("BEGIN")
        conn.execute(
            _EVENT_INSERT_SQL,
            _synthetic_event_params(
                stone_id, asset, INITIAL_PARTITION_UPPER_EXCLUSIVE
            ),
        )
        conn.rollback()
