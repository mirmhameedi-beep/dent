"""Same-stone commit coalescing: order, rejects, fence retry, idempotent replay."""
from __future__ import annotations

import threading
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager

import psycopg
import pytest

from persistence.contracts import canonical_request_hash
from persistence.strike_batch import run_coalesced_batch
from persistence.strike_coalescer import CoalesceOps, StrikeWork
from persistence.tests.conftest import face_ray, miss_ray
from physics.state import StrikeProposal


class _Ops(CoalesceOps):
    def __init__(self) -> None:
        self.pull = lambda: []
        self.seal = lambda: []
        self.close = lambda: None
        self.requeue = lambda items: None
        self.handoff = lambda: None


def _work(service, principal, request, k_req: int = 1) -> StrikeWork:
    return StrikeWork(
        principal=principal,
        request=request,
        k_req=k_req,
        req_hash=canonical_request_hash(principal, request, k_req=k_req),
    )


def _req(stone_id, *, ray="face", cuid=None, tool="chisel"):
    from persistence.contracts import StrikeRequest

    origin, direction = face_ray() if ray == "face" else miss_ray()
    return StrikeRequest(
        stone_id=stone_id,
        client_strike_uuid=cuid or uuid.uuid4(),
        origin_fix=origin,
        dir_fix=direction,
        tool_class=tool,
    )


def _xmins(conn, stone_id) -> list[tuple]:
    return conn.execute(
        """
        SELECT 'event' AS kind, seq::text AS seq, xmin::text AS xmin
        FROM strike_events WHERE stone_id = %s
        UNION ALL
        SELECT 'idemp', client_strike_uuid::text, xmin::text
        FROM strike_idempotency WHERE stone_id = %s
        UNION ALL
        SELECT 'stone', seq::text, xmin::text
        FROM stones WHERE stone_id = %s
        """,
        (stone_id, stone_id, stone_id),
    ).fetchall()


def _sync_mode(service) -> str:
    with service.connection() as conn:
        row = conn.execute("SHOW synchronous_commit").fetchone()
    if isinstance(row, dict):
        return next(iter(row.values()))
    return row[0]


def test_ordered_batch_miss_and_topology_do_not_advance_tip(service, principal, stone_id):
    """Hits, a miss, and a topology reject share one commit and keep strike order."""
    hit_a = _req(stone_id)
    miss = _req(stone_id, ray="miss")
    topo = _req(stone_id)
    hit_b = _req(stone_id)
    topo_id = topo.client_strike_uuid

    def override(state, request, k_req):
        if request.client_strike_uuid == topo_id:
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
        return state.evaluate_strike(
            request.origin_fix, request.dir_fix, k_req, compute_fingerprint=False
        )

    service.evaluate_override = override
    works = [
        _work(service, principal, hit_a),
        _work(service, principal, miss),
        _work(service, principal, topo),
        _work(service, principal, hit_b),
    ]
    run_coalesced_batch(service, works, _Ops())
    service.evaluate_override = None

    assert [w.result.outcome_kind for w in works] == [
        "accepted",
        "miss",
        "topology_reject",
        "accepted",
    ]
    assert works[0].result.event_seq == 1
    assert works[1].result.event_seq is None
    assert works[2].result.event_seq is None
    assert works[3].result.event_seq == 2
    assert works[1].result.k_eff == 0 and works[2].result.k_eff == 0
    assert service.cache.get(stone_id).state_version == 2

    with service.connection() as conn:
        assert _sync_mode(service) == "on"
        tip = conn.execute(
            "SELECT seq, life_spent, action_count FROM stones WHERE stone_id=%s",
            (stone_id,),
        ).fetchone()
        events = conn.execute(
            """
            SELECT seq, base_state_version, next_state_version, client_strike_uuid
            FROM strike_events WHERE stone_id=%s ORDER BY seq
            """,
            (stone_id,),
        ).fetchall()
        idem = {
            row["client_strike_uuid"]: row
            for row in conn.execute(
                """
                SELECT client_strike_uuid, outcome_kind, event_seq,
                       evaluated_at_version, k_eff
                FROM strike_idempotency WHERE stone_id=%s
                """,
                (stone_id,),
            ).fetchall()
        }
        kinds = _xmins(conn, stone_id)
    assert (tip["seq"], tip["life_spent"], tip["action_count"]) == (2, 2, 2)
    assert [e["client_strike_uuid"] for e in events] == [
        hit_a.client_strike_uuid,
        hit_b.client_strike_uuid,
    ]
    assert events[0]["base_state_version"] == 0 and events[0]["next_state_version"] == 1
    assert events[1]["base_state_version"] == 1 and events[1]["next_state_version"] == 2
    assert idem[miss.client_strike_uuid]["outcome_kind"] == "miss"
    assert idem[miss.client_strike_uuid]["evaluated_at_version"] == 1
    assert idem[miss.client_strike_uuid]["event_seq"] is None
    assert idem[topo.client_strike_uuid]["outcome_kind"] == "topology_reject"
    assert idem[topo.client_strike_uuid]["evaluated_at_version"] == 1
    assert idem[topo.client_strike_uuid]["k_eff"] == 0
    event_xmins = {row["xmin"] for row in kinds if row["kind"] == "event"}
    idemp_xmins = {row["xmin"] for row in kinds if row["kind"] == "idemp"}
    stone_xmins = {row["xmin"] for row in kinds if row["kind"] == "stone"}
    assert len(event_xmins) == 1
    assert event_xmins == idemp_xmins == stone_xmins


def test_fence_loss_rolls_back_and_retries_without_partial_tip(
    service, principal, stone_id
):
    works = [_work(service, principal, _req(stone_id)) for _ in range(3)]
    service.inject_fence_failures = 1
    run_coalesced_batch(service, works, _Ops())
    assert service.inject_fence_failures == 0
    assert service._coalesce_fence_retries == 1
    assert [w.result.event_seq for w in works] == [1, 2, 3]
    assert service.cache.get(stone_id).state_version == 3
    with service.connection() as conn:
        tip = conn.execute(
            "SELECT seq, life_spent FROM stones WHERE stone_id=%s", (stone_id,)
        ).fetchone()
        n = conn.execute(
            "SELECT count(*) AS c FROM strike_events WHERE stone_id=%s", (stone_id,)
        ).fetchone()["c"]
        seqs = [
            row["seq"]
            for row in conn.execute(
                "SELECT seq FROM strike_events WHERE stone_id=%s ORDER BY seq",
                (stone_id,),
            ).fetchall()
        ]
    assert tip["seq"] == 3 and tip["life_spent"] == 3 and n == 3
    assert seqs == [1, 2, 3]
    # A later strike still chains; the failed attempt left nothing behind.
    again = service.process_strike(principal, _req(stone_id))
    assert again.outcome_kind == "accepted" and again.event_seq == 4


def test_duplicate_uuid_inside_batch_is_one_event(service, principal, stone_id):
    cuid = uuid.uuid4()
    first = _req(stone_id, cuid=cuid)
    fresh = [
        _work(service, principal, first),
        _work(service, principal, _req(stone_id, cuid=cuid)),
    ]
    run_coalesced_batch(service, fresh, _Ops())
    assert fresh[0].result.idempotent_replay is False
    assert fresh[1].result.idempotent_replay is True
    assert fresh[0].result.event_seq == fresh[1].result.event_seq == 1
    assert fresh[0].result.outcome_kind == fresh[1].result.outcome_kind == "accepted"

    miss_uuid = uuid.uuid4()
    pair = [
        _work(service, principal, _req(stone_id, ray="miss", cuid=miss_uuid)),
        _work(service, principal, _req(stone_id, ray="face", cuid=miss_uuid)),
    ]
    run_coalesced_batch(service, pair, _Ops())
    assert pair[0].result.outcome_kind == "miss"
    assert pair[1].result.outcome_kind == "conflict_payload"
    assert pair[1].result.idempotent_replay is True

    replay = service.process_strike(principal, first)
    assert replay.idempotent_replay and replay.event_seq == 1
    with service.connection() as conn:
        n = conn.execute(
            "SELECT count(*) AS c FROM strike_events WHERE stone_id=%s", (stone_id,)
        ).fetchone()["c"]
        idem = conn.execute(
            """
            SELECT count(*) AS c FROM strike_idempotency
            WHERE stone_id=%s AND client_strike_uuid=%s
            """,
            (stone_id, cuid),
        ).fetchone()["c"]
        conflict_rows = conn.execute(
            """
            SELECT count(*) AS c FROM strike_idempotency
            WHERE stone_id=%s AND client_strike_uuid=%s
            """,
            (stone_id, miss_uuid),
        ).fetchone()["c"]
    # The miss is not an event. The conflicting face payload did not insert a row.
    assert n == 1
    assert idem == 1
    assert conflict_rows == 1


def test_barrier_batch_is_one_transaction(service, principal, stone_id):
    n = 8
    service.gather_barrier = threading.Barrier(n)
    results = []
    errors = []
    lock = threading.Lock()

    def run():
        try:
            result = service.process_strike(principal, _req(stone_id))
            with lock:
                results.append(result)
        except Exception as exc:  # noqa: BLE001
            with lock:
                errors.append(exc)

    threads = [threading.Thread(target=run) for _ in range(n)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert not errors, errors
    assert len(results) == n
    assert {r.event_seq for r in results} == set(range(1, n + 1))
    assert service._coalesce_max_batch >= n
    with service.connection() as conn:
        rows = conn.execute(
            "SELECT xmin::text AS xmin FROM strike_events WHERE stone_id=%s",
            (stone_id,),
        ).fetchall()
        tip = conn.execute(
            "SELECT seq, xmin::text AS xmin FROM stones WHERE stone_id=%s",
            (stone_id,),
        ).fetchone()
    assert tip["seq"] == n
    assert {row["xmin"] for row in rows} == {tip["xmin"]}
    assert len(rows) == n


def test_fail_before_commit_discards_the_whole_batch(service, principal, stone_id):
    n = 3
    service.gather_barrier = threading.Barrier(n)
    service.fail_before_commit = True
    errors = []

    def run():
        try:
            service.process_strike(principal, _req(stone_id))
        except RuntimeError as exc:
            errors.append(str(exc))

    threads = [threading.Thread(target=run) for _ in range(n)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    service.gather_barrier = None
    service.fail_before_commit = False
    assert len(errors) == n
    assert all("injected_fail_before_commit" in msg for msg in errors)
    with service.connection() as conn:
        seq = conn.execute(
            "SELECT seq FROM stones WHERE stone_id=%s", (stone_id,)
        ).fetchone()["seq"]
        events = conn.execute(
            "SELECT count(*) AS c FROM strike_events WHERE stone_id=%s", (stone_id,)
        ).fetchone()["c"]
    assert seq == 0 and events == 0
    nxt = service.process_strike(principal, _req(stone_id))
    assert nxt.outcome_kind == "accepted" and nxt.event_seq == 1


def test_no_cross_stone_batch(clean_db, asset, principal):
    from persistence.stone_service import StoneCache, StrikeService
    from persistence.tests.conftest import ASSET_PATH

    stone_a = uuid.uuid4()
    stone_b = uuid.uuid4()
    service = StrikeService(clean_db, asset, ASSET_PATH, cache=StoneCache())
    service.bootstrap_stone(stone_a)
    service.bootstrap_stone(stone_b)

    def hit(stone_id):
        return service.process_strike(principal, _req(stone_id))

    with ThreadPoolExecutor(max_workers=8) as pool:
        futs = [pool.submit(hit, stone_a if i % 2 == 0 else stone_b) for i in range(8)]
        results = [f.result(timeout=30) for f in futs]
    assert all(r.outcome_kind == "accepted" for r in results)
    with psycopg.connect(clean_db) as conn:
        rows = conn.execute(
            """
            SELECT stone_id::text AS stone_id, xmin::text AS xmin
            FROM strike_events
            WHERE stone_id IN (%s, %s)
            """,
            (stone_a, stone_b),
        ).fetchall()
        tips = conn.execute(
            "SELECT stone_id::text AS stone_id, seq FROM stones WHERE stone_id IN (%s, %s)",
            (stone_a, stone_b),
        ).fetchall()
    by_xmin: dict[str, set[str]] = {}
    for row in rows:
        by_xmin.setdefault(row[1] if not isinstance(row, dict) else row["xmin"], set()).add(
            row[0] if not isinstance(row, dict) else row["stone_id"]
        )
    assert all(len(stones) == 1 for stones in by_xmin.values())
    tip_map = {
        (row["stone_id"] if isinstance(row, dict) else row[0]): (
            row["seq"] if isinstance(row, dict) else row[1]
        )
        for row in tips
    }
    assert tip_map[str(stone_a)] == 4
    assert tip_map[str(stone_b)] == 4


def test_coalesced_batch_locks_stone_row_before_transition_lock(
    service, principal, stone_id
):
    """Same-stone coalesce keeps lock order: stones FOR UPDATE, then transition_lock."""
    order: list[str] = []
    real_connection = service.connection
    real_tl = service.cache.transition_lock

    def _is_stones_for_update(query) -> bool:
        text = query if isinstance(query, str) else str(query)
        compact = " ".join(text.split()).upper()
        return "FROM STONES" in compact and "FOR UPDATE" in compact

    class _TrackingCursor:
        def __init__(self, cur):
            self._cur = cur

        def execute(self, query, params=None, **kwargs):
            if _is_stones_for_update(query):
                order.append("for_update")
            if params is None:
                return self._cur.execute(query, **kwargs)
            return self._cur.execute(query, params, **kwargs)

        def __getattr__(self, name):
            return getattr(self._cur, name)

        def __enter__(self):
            self._cur.__enter__()
            return self

        def __exit__(self, *exc):
            return self._cur.__exit__(*exc)

    class _TrackingConnection:
        def __init__(self, conn):
            self._conn = conn

        def cursor(self, *args, **kwargs):
            return _TrackingCursor(self._conn.cursor(*args, **kwargs))

        def execute(self, query, params=None, **kwargs):
            if _is_stones_for_update(query):
                order.append("for_update")
            if params is None:
                return self._conn.execute(query, **kwargs)
            return self._conn.execute(query, params, **kwargs)

        def __getattr__(self, name):
            return getattr(self._conn, name)

    @contextmanager
    def tracking_connection():
        with real_connection() as conn:
            yield _TrackingConnection(conn)

    def tracking_transition_lock(sid):
        order.append("transition_lock")
        return real_tl(sid)

    service.connection = tracking_connection  # type: ignore[method-assign]
    service.cache.transition_lock = tracking_transition_lock  # type: ignore[method-assign]
    n = 4
    service.gather_barrier = threading.Barrier(n)
    errors: list[BaseException] = []

    def run():
        try:
            result = service.process_strike(principal, _req(stone_id))
            assert result.outcome_kind == "accepted", result
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=run) for _ in range(n)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    service.gather_barrier = None
    assert not errors, errors
    assert "for_update" in order
    assert "transition_lock" in order
    assert order.index("for_update") < order.index("transition_lock")


def test_coalesced_multi_batch_copy_outside_transition_lock(
    service, principal, stone_id
):
    """Bulk COPY must not hold StoneCache.transition_lock (snapshot contract)."""
    held = {"during_copy": False}
    real_tl = service.cache.transition_lock
    real_connection = service.connection

    class _TrackingCursor:
        def __init__(self, cur):
            self._cur = cur

        def copy(self, sql):
            lock = real_tl(stone_id)
            held["during_copy"] = lock._is_owned()
            return self._cur.copy(sql)

        def __getattr__(self, name):
            return getattr(self._cur, name)

        def __enter__(self):
            self._cur.__enter__()
            return self

        def __exit__(self, *exc):
            return self._cur.__exit__(*exc)

    class _TrackingConnection:
        def __init__(self, conn):
            self._conn = conn

        def cursor(self, *args, **kwargs):
            return _TrackingCursor(self._conn.cursor(*args, **kwargs))

        def __getattr__(self, name):
            return getattr(self._conn, name)

    @contextmanager
    def tracking_connection():
        with real_connection() as conn:
            yield _TrackingConnection(conn)

    service.connection = tracking_connection  # type: ignore[method-assign]
    n = 4
    service.gather_barrier = threading.Barrier(n)
    errors: list[BaseException] = []

    def run():
        try:
            result = service.process_strike(principal, _req(stone_id))
            assert result.outcome_kind == "accepted", result
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=run) for _ in range(n)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    service.gather_barrier = None
    service.connection = real_connection  # type: ignore[method-assign]
    assert not errors, errors
    assert held["during_copy"] is False


def test_coalesced_cache_stays_on_durable_tip_during_copy(
    service, principal, stone_id
):
    """Uncommitted multi-batch planning must not publish an advanced cache tip."""
    seen = {"cache_seq": None, "durable_seq": None}
    real_connection = service.connection

    class _TrackingCursor:
        def __init__(self, cur):
            self._cur = cur

        def copy(self, sql):
            cached = service.cache.get(stone_id)
            seen["cache_seq"] = None if cached is None else int(cached.state_version)
            with service.connection() as conn:
                row = conn.execute(
                    "SELECT seq FROM stones WHERE stone_id=%s", (stone_id,)
                ).fetchone()
            seen["durable_seq"] = int(row["seq"] if isinstance(row, dict) else row[0])
            return self._cur.copy(sql)

        def __getattr__(self, name):
            return getattr(self._cur, name)

        def __enter__(self):
            self._cur.__enter__()
            return self

        def __exit__(self, *exc):
            return self._cur.__exit__(*exc)

    class _TrackingConnection:
        def __init__(self, conn):
            self._conn = conn

        def cursor(self, *args, **kwargs):
            return _TrackingCursor(self._conn.cursor(*args, **kwargs))

        def __getattr__(self, name):
            return getattr(self._conn, name)

    @contextmanager
    def tracking_connection():
        with real_connection() as conn:
            yield _TrackingConnection(conn)

    service.connection = tracking_connection  # type: ignore[method-assign]
    n = 4
    service.gather_barrier = threading.Barrier(n)
    errors: list[BaseException] = []

    def run():
        try:
            result = service.process_strike(principal, _req(stone_id))
            assert result.outcome_kind == "accepted", result
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=run) for _ in range(n)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    service.gather_barrier = None
    service.connection = real_connection  # type: ignore[method-assign]
    assert not errors, errors
    assert seen["durable_seq"] == 0
    assert seen["cache_seq"] == 0
    assert service.cache.get(stone_id).state_version == 4

