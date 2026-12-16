"""Transactional strike, idempotency, fault-injection, concurrency tests (real PG)."""
from __future__ import annotations

import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import psycopg
import pytest

from persistence.contracts import (
    AuthenticatedPrincipal,
    SimpleRateLimitDecision,
    StrikeRequest,
)
from persistence.stone_service import StoneCache, StrikeService
from persistence.tests.conftest import ASSET_PATH, face_ray, miss_ray


def _req(stone_id, principal, *, tool="chisel", ray="face", cuid=None) -> StrikeRequest:
    o, d = face_ray() if ray == "face" else miss_ray()
    return StrikeRequest(
        stone_id=stone_id,
        client_strike_uuid=cuid or uuid.uuid4(),
        origin_fix=o,
        dir_fix=d,
        tool_class=tool,
    )


def test_accepted_strike_advances_seq(service, principal, stone_id, clean_db):
    r = service.process_strike(principal, _req(stone_id, principal))
    assert r.outcome_kind == "accepted"
    assert r.event_seq == 1
    assert not r.idempotent_replay
    with psycopg.connect(clean_db) as conn:
        row = conn.execute(
            "SELECT seq, state_version, life_spent, action_count FROM stones WHERE stone_id=%s",
            (stone_id,),
        ).fetchone()
    assert row == (1, 1, 1, 1)


def test_miss_is_durable_and_idempotent(service, principal, stone_id):
    cuid = uuid.uuid4()
    req = _req(stone_id, principal, ray="miss", cuid=cuid)
    r1 = service.process_strike(principal, req)
    assert r1.outcome_kind == "miss"
    assert r1.event_seq is None
    r2 = service.process_strike(principal, req)
    assert r2.idempotent_replay
    assert r2.outcome_kind == "miss"
    with service.connect() as conn:
        n = conn.execute(
            "SELECT count(*) FROM strike_events WHERE stone_id=%s", (stone_id,)
        ).fetchone()["count"]
    assert n == 0


def test_same_uuid_different_payload_conflict(service, principal, stone_id):
    cuid = uuid.uuid4()
    r1 = service.process_strike(principal, _req(stone_id, principal, cuid=cuid))
    assert r1.outcome_kind == "accepted"
    o, d = miss_ray()
    bad = StrikeRequest(
        stone_id=stone_id,
        client_strike_uuid=cuid,
        origin_fix=o,
        dir_fix=d,
        tool_class="chisel",
    )
    r2 = service.process_strike(principal, bad)
    assert r2.outcome_kind == "conflict_payload"
    assert r2.http_status == 409


def test_accepted_retry_no_second_strike(service, principal, stone_id, clean_db):
    cuid = uuid.uuid4()
    req = _req(stone_id, principal, cuid=cuid)
    r1 = service.process_strike(principal, req)
    r2 = service.process_strike(principal, req)
    assert r1.event_seq == 1
    assert r2.idempotent_replay and r2.event_seq == 1
    with psycopg.connect(clean_db) as conn:
        seq = conn.execute(
            "SELECT seq FROM stones WHERE stone_id=%s", (stone_id,)
        ).fetchone()[0]
        events = conn.execute(
            "SELECT count(*) FROM strike_events WHERE stone_id=%s", (stone_id,)
        ).fetchone()[0]
    assert seq == 1 and events == 1


def test_rate_limit_does_not_reserve_uuid(service, principal, stone_id):
    service.rate_limiter = lambda _p, _r: SimpleRateLimitDecision(False, "burst")
    cuid = uuid.uuid4()
    r = service.process_strike(principal, _req(stone_id, principal, cuid=cuid))
    assert r.outcome_kind == "rate_limited"
    with service.connect() as conn:
        n = conn.execute(
            """
            SELECT count(*) AS c FROM strike_idempotency
            WHERE stone_id=%s AND client_strike_uuid=%s
            """,
            (stone_id, cuid),
        ).fetchone()["c"]
    assert n == 0
    service.rate_limiter = lambda _p, _r: SimpleRateLimitDecision(True)
    r2 = service.process_strike(principal, _req(stone_id, principal, cuid=cuid))
    assert r2.outcome_kind == "accepted"


def test_fail_before_commit_rolls_back(service, principal, stone_id, asset, clean_db):
    service.fail_before_commit = True
    with pytest.raises(RuntimeError, match="injected_fail_before_commit"):
        service.process_strike(principal, _req(stone_id, principal))
    service.fail_before_commit = False
    with psycopg.connect(clean_db) as conn:
        seq = conn.execute(
            "SELECT seq FROM stones WHERE stone_id=%s", (stone_id,)
        ).fetchone()[0]
        events = conn.execute(
            "SELECT count(*) FROM strike_events WHERE stone_id=%s", (stone_id,)
        ).fetchone()[0]
    assert seq == 0 and events == 0
    mem = service.cache.get(stone_id)
    assert mem is not None and mem.state_version == 0


def test_fail_after_commit_quarantines_and_recovers(
    service, principal, stone_id, asset, clean_db
):
    service.fail_after_commit_before_apply = True
    with pytest.raises(RuntimeError, match="injected_fail_after_commit_before_apply"):
        service.process_strike(principal, _req(stone_id, principal))
    service.fail_after_commit_before_apply = False
    assert service.cache.is_quarantined(stone_id) or service.cache.get(stone_id) is None
    with psycopg.connect(clean_db) as conn:
        seq = conn.execute(
            "SELECT seq FROM stones WHERE stone_id=%s", (stone_id,)
        ).fetchone()[0]
    assert seq == 1
    # Next strike reconstructs from DB; must not re-apply seq=1 as a new strike
    r2 = service.process_strike(principal, _req(stone_id, principal))
    assert r2.outcome_kind == "accepted"
    assert r2.event_seq == 2


def test_stale_memory_reconstructs(service, principal, stone_id, asset, clean_db):
    other = StrikeService(clean_db, asset, ASSET_PATH, cache=StoneCache())
    r1 = other.process_strike(principal, _req(stone_id, principal))
    assert r1.event_seq == 1
    # service still has seq=0 memory
    assert service.cache.get(stone_id).state_version == 0
    r2 = service.process_strike(principal, _req(stone_id, principal))
    assert r2.event_seq == 2
    assert service.cache.get(stone_id).state_version == 2


def test_concurrent_duplicate_uuid(service, principal, stone_id):
    cuid = uuid.uuid4()
    req = _req(stone_id, principal, cuid=cuid)
    results: list = []

    def run():
        results.append(service.process_strike(principal, req))

    t1 = threading.Thread(target=run)
    t2 = threading.Thread(target=run)
    t1.start()
    t2.start()
    t1.join()
    t2.join()
    kinds = sorted(r.outcome_kind for r in results)
    assert kinds == ["accepted", "accepted"]
    asserts_replay = sum(1 for r in results if r.idempotent_replay)
    asserts_fresh = sum(1 for r in results if not r.idempotent_replay)
    assert asserts_fresh == 1 and asserts_replay == 1
    with service.connect() as conn:
        n = conn.execute(
            "SELECT count(*) AS c FROM strike_events WHERE stone_id=%s", (stone_id,)
        ).fetchone()["c"]
    assert n == 1


def test_two_instances_concurrent_distinct_strikes(clean_db, asset, stone_id, principal):
    a = StrikeService(clean_db, asset, ASSET_PATH, cache=StoneCache())
    b = StrikeService(clean_db, asset, ASSET_PATH, cache=StoneCache())
    a.bootstrap_stone(stone_id)

    def hit(svc):
        return svc.process_strike(principal, _req(stone_id, principal))

    with ThreadPoolExecutor(max_workers=2) as pool:
        fa = pool.submit(hit, a)
        fb = pool.submit(hit, b)
        ra, rb = fa.result(), fb.result()
    assert {ra.event_seq, rb.event_seq} == {1, 2}
    with psycopg.connect(clean_db) as conn:
        seq = conn.execute(
            "SELECT seq FROM stones WHERE stone_id=%s", (stone_id,)
        ).fetchone()[0]
    assert seq == 2


def test_tombstone_match_and_conflict(service, principal, stone_id, clean_db):
    cuid = uuid.uuid4()
    req = _req(stone_id, principal, cuid=cuid)
    r1 = service.process_strike(principal, req)
    assert r1.outcome_kind == "accepted"
    # Force expiry in the past and compact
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
    n = service.compact_expired_full_responses()
    assert n == 1
    r2 = service.process_strike(principal, req)
    assert r2.outcome_kind == "idempotency_expired"
    assert r2.http_status == 410
    o, d = miss_ray()
    bad = StrikeRequest(
        stone_id=stone_id,
        client_strike_uuid=cuid,
        origin_fix=o,
        dir_fix=d,
        tool_class="chisel",
    )
    r3 = service.process_strike(principal, bad)
    assert r3.outcome_kind == "conflict_payload"
    # Tombstone row must still exist
    with service.connect() as conn:
        row = conn.execute(
            """
            SELECT is_tombstone, response_compact IS NULL AS gone
            FROM strike_idempotency WHERE client_strike_uuid=%s
            """,
            (cuid,),
        ).fetchone()
    assert row["is_tombstone"] and row["gone"]


def test_event_chain_tip_matches_db(service, principal, stone_id, clean_db):
    r = service.process_strike(principal, _req(stone_id, principal))
    assert r.outcome_kind == "accepted"
    with psycopg.connect(clean_db) as conn:
        tip = conn.execute(
            "SELECT event_chain_digest FROM stones WHERE stone_id=%s", (stone_id,)
        ).fetchone()[0]
        ev = conn.execute(
            "SELECT event_chain_digest FROM strike_events WHERE stone_id=%s AND seq=1",
            (stone_id,),
        ).fetchone()[0]
    assert tip == ev and len(tip) == 64


def test_last_verified_fp_unchanged_on_hot_strike(service, principal, stone_id, clean_db, asset):
    with psycopg.connect(clean_db) as conn:
        before = conn.execute(
            """
            SELECT last_verified_physical_fingerprint, last_verified_at_seq
            FROM stones WHERE stone_id=%s
            """,
            (stone_id,),
        ).fetchone()
    service.process_strike(principal, _req(stone_id, principal))
    with psycopg.connect(clean_db) as conn:
        after = conn.execute(
            """
            SELECT last_verified_physical_fingerprint, last_verified_at_seq, seq
            FROM stones WHERE stone_id=%s
            """,
            (stone_id,),
        ).fetchone()
    assert after[0] == before[0] == asset.physical_fingerprint
    assert after[1] == before[1] == 0
    assert after[2] == 1
