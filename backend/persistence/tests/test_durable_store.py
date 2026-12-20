"""Production-path durable completion/idempotency store guarantees.

Covers Stage 2 crash safety, D3 permanent UUID retention, idempotency, and
concurrency against real PostgreSQL. Does not claim concurrent p95 < 15 ms
or authorise production cutover.
"""
from __future__ import annotations

import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import psycopg
import pytest

from persistence.contracts import (
    PERMANENT_UUID_RETENTION,
    REQUIRED_FSYNC,
    REQUIRED_SYNCHRONOUS_COMMIT,
    StrikeRequest,
    canonical_request_hash,
)
from persistence.db import close_all_pools, get_pool
from persistence.durability import (
    DurabilityError,
    assert_session_durability,
    read_session_durability,
)
from persistence.stone_service import StoneCache, StrikeService
from persistence.tests.conftest import ASSET_PATH, face_ray, miss_ray


def _req(stone_id, *, tool="chisel", ray="face", cuid=None) -> StrikeRequest:
    o, d = face_ray() if ray == "face" else miss_ray()
    return StrikeRequest(
        stone_id=stone_id,
        client_strike_uuid=cuid or uuid.uuid4(),
        origin_fix=o,
        dir_fix=d,
        tool_class=tool,
    )


def test_d3_permanent_uuid_retention_contract_locked():
    assert PERMANENT_UUID_RETENTION is True


def test_session_durability_contract_on_product_path(clean_db):
    close_all_pools()
    pool = get_pool(clean_db, min_size=1, max_size=2)
    with pool.connection() as conn:
        settings = assert_session_durability(conn)
    assert settings["synchronous_commit"] == REQUIRED_SYNCHRONOUS_COMMIT
    assert settings["fsync"] == REQUIRED_FSYNC
    assert "synchronous_standby_names" in settings
    close_all_pools()


def test_durability_assert_refuses_async_commit(clean_db):
    """Fail closed if a session weakens synchronous_commit (forbidden for product)."""
    with psycopg.connect(clean_db) as conn:
        conn.execute("SET synchronous_commit TO local")
        with pytest.raises(DurabilityError, match="synchronous_commit"):
            assert_session_durability(conn)
        # Restore so the connection is not left poisoned for the pool.
        conn.execute("SET synchronous_commit TO on")
        assert read_session_durability(conn)["synchronous_commit"] == "on"


def test_strike_service_direct_connection_asserts_durability(clean_db, asset, stone_id):
    close_all_pools()
    svc = StrikeService(clean_db, asset, ASSET_PATH, cache=StoneCache(), use_pool=False)
    svc.bootstrap_stone(stone_id)
    with svc.connection() as conn:
        assert_session_durability(conn)


def test_crash_before_commit_leaves_tip_and_idempotency_unchanged(
    service, principal, stone_id, clean_db
):
    service.fail_before_commit = True
    with pytest.raises(RuntimeError, match="injected_fail_before_commit"):
        service.process_strike(principal, _req(stone_id))
    service.fail_before_commit = False
    with psycopg.connect(clean_db) as conn:
        tip = conn.execute(
            "SELECT seq, completed FROM stones WHERE stone_id=%s", (stone_id,)
        ).fetchone()
        n_ev = conn.execute(
            "SELECT count(*) FROM strike_events WHERE stone_id=%s", (stone_id,)
        ).fetchone()[0]
        n_id = conn.execute(
            "SELECT count(*) FROM strike_idempotency WHERE stone_id=%s", (stone_id,)
        ).fetchone()[0]
    assert tip == (0, False)
    assert n_ev == 0 and n_id == 0
    mem = service.cache.get(stone_id)
    assert mem is not None and mem.state_version == 0


def test_crash_after_commit_before_apply_keeps_durable_tip(
    service, principal, stone_id, clean_db
):
    cuid = uuid.uuid4()
    service.fail_after_commit_before_apply = True
    with pytest.raises(RuntimeError, match="injected_fail_after_commit_before_apply"):
        service.process_strike(principal, _req(stone_id, cuid=cuid))
    service.fail_after_commit_before_apply = False
    tip = service.stone_tip(stone_id)
    assert tip is not None and int(tip["seq"]) == 1
    row = service.lookup_idempotency(
        stone_id=stone_id,
        principal_id=principal.principal_id,
        client_strike_uuid=cuid,
    )
    assert row is not None
    assert row["outcome_kind"] == "accepted"
    assert int(row["event_seq"]) == 1
    # Uncertain-COMMIT retry: same UUID must replay, not double-apply.
    r2 = service.process_strike(principal, _req(stone_id, cuid=cuid))
    assert r2.idempotent_replay and r2.event_seq == 1
    tip2 = service.stone_tip(stone_id)
    assert tip2 is not None and int(tip2["seq"]) == 1


def test_lost_commit_ack_then_idempotent_replay(service, principal, stone_id):
    cuid = uuid.uuid4()
    req = _req(stone_id, cuid=cuid)
    service.lose_commit_ack = True
    with pytest.raises(RuntimeError, match="injected_lost_commit_ack"):
        service.process_strike(principal, req)
    service.lose_commit_ack = False
    tip = service.stone_tip(stone_id)
    assert tip is not None and int(tip["seq"]) == 1
    r2 = service.process_strike(principal, req)
    assert r2.idempotent_replay and r2.outcome_kind == "accepted"
    assert r2.event_seq == 1
    tip2 = service.stone_tip(stone_id)
    assert tip2 is not None and int(tip2["seq"]) == 1


def test_connection_loss_before_commit_does_not_advance_memory(
    clean_db, asset, stone_id, principal
):
    """Closed connection mid-flight must not leave memory ahead of PostgreSQL."""
    from contextlib import contextmanager

    from psycopg.rows import dict_row

    svc = StrikeService(clean_db, asset, ASSET_PATH, cache=StoneCache(), use_pool=False)
    svc.bootstrap_stone(stone_id)
    mem_before = svc.cache.get(stone_id)
    assert mem_before is not None and mem_before.state_version == 0

    class _BoomConn:
        def __init__(self, real):
            self._real = real

        def cursor(self):
            return self._real.cursor()

        def commit(self):
            self._real.close()
            raise psycopg.OperationalError("injected_connection_loss")

        def rollback(self):
            try:
                self._real.rollback()
            except Exception:  # noqa: BLE001
                pass

        def __getattr__(self, name):
            return getattr(self._real, name)

    @contextmanager
    def _lossy_connection():
        with psycopg.connect(clean_db, row_factory=dict_row) as real:
            assert_session_durability(real)
            yield _BoomConn(real)

    svc.connection = _lossy_connection  # type: ignore[method-assign]
    with pytest.raises(psycopg.OperationalError, match="injected_connection_loss"):
        svc.process_strike(principal, _req(stone_id))

    # Rebind a healthy service view of the same cache / DSN.
    healthy = StrikeService(
        clean_db, asset, ASSET_PATH, cache=svc.cache, use_pool=False
    )
    tip = healthy.stone_tip(stone_id)
    assert tip is not None and int(tip["seq"]) == 0
    mem = healthy.cache.get(stone_id)
    assert mem is not None and mem.state_version == 0
    r = healthy.process_strike(principal, _req(stone_id))
    assert r.outcome_kind == "accepted" and r.event_seq == 1


def test_concurrent_duplicate_uuid_exactly_one_event(service, principal, stone_id):
    cuid = uuid.uuid4()
    req = _req(stone_id, cuid=cuid)
    results: list = []

    def run():
        results.append(service.process_strike(principal, req))

    threads = [threading.Thread(target=run) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(results) == 8
    fresh = [r for r in results if not r.idempotent_replay]
    replays = [r for r in results if r.idempotent_replay]
    assert len(fresh) == 1 and len(replays) == 7
    assert all(r.outcome_kind == "accepted" for r in results)
    assert all(r.event_seq == 1 for r in results)
    with service.connection() as conn:
        n = conn.execute(
            "SELECT count(*) AS c FROM strike_events WHERE stone_id=%s",
            (stone_id,),
        ).fetchone()["c"]
        n_id = conn.execute(
            "SELECT count(*) AS c FROM strike_idempotency WHERE stone_id=%s",
            (stone_id,),
        ).fetchone()["c"]
    assert n == 1 and n_id == 1


def test_two_instances_concurrent_distinct_strikes_serialize(
    clean_db, asset, stone_id, principal
):
    a = StrikeService(clean_db, asset, ASSET_PATH, cache=StoneCache())
    b = StrikeService(clean_db, asset, ASSET_PATH, cache=StoneCache())
    a.bootstrap_stone(stone_id)

    def hit(svc: StrikeService):
        return svc.process_strike(principal, _req(stone_id))

    with ThreadPoolExecutor(max_workers=2) as pool:
        ra, rb = pool.submit(hit, a).result(), pool.submit(hit, b).result()
    assert {ra.event_seq, rb.event_seq} == {1, 2}
    tip = a.stone_tip(stone_id)
    assert tip is not None and int(tip["seq"]) == 2


def test_unique_violation_on_idempotency_recovers_as_replay(
    service, principal, stone_id, clean_db
):
    """If a scoped UUID row already exists, product path must not invent a second event.

    Simulates the unique-constraint conflict case from architecture §2.3 by
    inserting the idempotency winner out-of-band, then retrying the same UUID.
    """
    cuid = uuid.uuid4()
    req = _req(stone_id, cuid=cuid)
    req_hash = canonical_request_hash(principal, req, k_req=1)
    from persistence.contracts import compact_response_dict

    payload = {
        "outcome_kind": "accepted",
        "reason": "seeded",
        "detail": "unique_violation_seed",
        "event_seq": 0,
    }
    raw, raw_sha = compact_response_dict(payload)
    with psycopg.connect(clean_db) as conn:
        conn.execute(
            """
            INSERT INTO strike_idempotency (
              stone_id, principal_id, client_strike_uuid, request_hash,
              outcome_kind, http_status, evaluated_at_seq, evaluated_at_version,
              k_req, k_eff, reason, detail, event_seq,
              response_compact, response_sha256, is_tombstone
            ) VALUES (
              %s,%s,%s,%s,
              'accepted',200,0,0,
              1,1,'seeded','unique_violation_seed',NULL,
              %s,%s,false
            )
            """,
            (
                stone_id,
                principal.principal_id,
                cuid,
                req_hash,
                raw,
                raw_sha,
            ),
        )
        conn.commit()
    r = service.process_strike(principal, req)
    assert r.idempotent_replay
    assert r.outcome_kind == "accepted"
    with service.connection() as conn:
        n = conn.execute(
            "SELECT count(*) AS c FROM strike_events WHERE stone_id=%s",
            (stone_id,),
        ).fetchone()["c"]
    assert n == 0


def test_tombstone_never_drops_uuid_identity(service, principal, stone_id, clean_db):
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
    row = service.lookup_idempotency(
        stone_id=stone_id,
        principal_id=principal.principal_id,
        client_strike_uuid=cuid,
    )
    assert row is not None and row["is_tombstone"] is True
    assert row["response_compact"] is None
    r = service.process_strike(principal, req)
    assert r.outcome_kind == "idempotency_expired"
    assert r.http_status == 410
    # Still exactly one durable identity row.
    with service.connection() as conn:
        n = conn.execute(
            "SELECT count(*) AS c FROM strike_idempotency WHERE client_strike_uuid=%s",
            (cuid,),
        ).fetchone()["c"]
    assert n == 1


def test_completed_stone_records_durable_completion_outcome(
    service, principal, stone_id, clean_db
):
    with psycopg.connect(clean_db) as conn:
        conn.execute(
            """
            UPDATE stones
            SET completed = true, completed_at = now()
            WHERE stone_id = %s
            """,
            (stone_id,),
        )
        conn.commit()
    cuid = uuid.uuid4()
    r1 = service.process_strike(principal, _req(stone_id, cuid=cuid))
    assert r1.outcome_kind == "completed"
    assert r1.http_status == 409
    r2 = service.process_strike(principal, _req(stone_id, cuid=cuid))
    assert r2.idempotent_replay and r2.outcome_kind == "completed"
    tip = service.stone_tip(stone_id)
    assert tip is not None and tip["completed"] is True
    with service.connection() as conn:
        n = conn.execute(
            "SELECT count(*) AS c FROM strike_events WHERE stone_id=%s",
            (stone_id,),
        ).fetchone()["c"]
    assert n == 0
