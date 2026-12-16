"""In-process per-stone strike commit coalescing.

Invariants
----------
* A batch contains one ``stone_id`` only. Different stones never share a
  transaction.
* Queue order is evaluation order and persist order.
* The leader holds the stone row once (``SELECT … FOR UPDATE``), writes every
  strike in the sealed batch, and commits once. ``synchronous_commit`` is not
  changed.
* Each strike keeps its own event (when accepted) and its own idempotency key.
  Replays and hash conflicts do not insert a second row.
* Callers that arrive after the batch is sealed form the next batch. They are
  not folded into a commit that has already started, and they are not dropped.
* The lane lock is never held across database I/O.
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable


@dataclass
class StrikeWork:
    """One caller waiting to enter a same-stone commit batch."""

    principal: Any
    request: Any
    k_req: int
    req_hash: str
    probe: Any = None
    result: Any = None
    error: BaseException | None = None
    apply_prop: Any = None
    promoted: bool = False
    enqueued_at: float = field(default_factory=time.perf_counter)
    done: threading.Event = field(default_factory=threading.Event)


@dataclass
class CoalesceOps:
    """Leader callbacks. Each acquires the lane lock only for the queue update."""

    pull: Callable[[], list[StrikeWork]]
    seal: Callable[[], list[StrikeWork]]
    close: Callable[[], None]
    requeue: Callable[[list[StrikeWork]], None]
    handoff: Callable[[], None]


CoalesceRunner = Callable[[list[StrikeWork], CoalesceOps], None]


class _Lane:
    def __init__(self) -> None:
        self.cv = threading.Lock()
        self.state = "idle"  # idle | open | sealed
        self.queue: list[StrikeWork] = []
        self.waiting: list[StrikeWork] = []
        self.leader_id: int = 0
        self.inflight: int = 0


class StrikeCoalescer:
    """Serialize same-key strikes onto one leader without cross-key batching."""

    def __init__(self) -> None:
        self._guard = threading.Lock()
        self._lanes: dict[Any, _Lane] = {}

    def _lane(self, key: Any) -> _Lane:
        with self._guard:
            lane = self._lanes.get(key)
            if lane is None:
                lane = _Lane()
                self._lanes[key] = lane
            return lane

    def submit(
        self,
        key: Any,
        work: StrikeWork,
        runner: CoalesceRunner,
        *,
        gather_barrier: threading.Barrier | None = None,
    ) -> Any:
        lane = self._lane(key)
        with lane.cv:
            lane.inflight += 1
            if lane.state == "open":
                lane.queue.append(work)
                role = "follower"
            elif lane.state == "idle":
                lane.state = "open"
                lane.leader_id = id(work)
                lane.queue.append(work)
                role = "leader"
            else:
                lane.waiting.append(work)
                role = "blocked"
        try:
            if gather_barrier is not None:
                gather_barrier.wait()
            if role == "leader":
                return self._lead(lane, work, runner)
            if not work.done.wait(timeout=120.0):
                raise TimeoutError("coalesced strike timed out waiting for the leader")
            if work.promoted:
                work.promoted = False
                work.done.clear()
                return self._lead(lane, work, runner)
        except BaseException:
            if role == "leader":
                self._release_leadership(lane, work)
            raise
        finally:
            with lane.cv:
                lane.inflight -= 1
        if work.error is not None:
            raise work.error
        if work.result is None:
            raise RuntimeError("coalesced strike produced no result")
        return work.result

    def _lead(self, lane: _Lane, work: StrikeWork, runner: CoalesceRunner) -> Any:
        with lane.cv:
            works = list(lane.queue)
            lane.queue = []
            lane.leader_id = id(work)

        def pull() -> list[StrikeWork]:
            with lane.cv:
                if lane.state != "open":
                    return []
                items = lane.queue
                lane.queue = []
                return items

        def seal() -> list[StrikeWork]:
            with lane.cv:
                if lane.state != "open":
                    return []
                items = lane.queue
                lane.queue = []
                lane.state = "sealed"
                return items

        def close() -> None:
            with lane.cv:
                if lane.state == "open":
                    lane.state = "sealed"

        def requeue(items: list[StrikeWork]) -> None:
            if not items:
                return
            with lane.cv:
                if lane.state == "open":
                    lane.queue[0:0] = list(items)
                else:
                    lane.waiting[0:0] = list(items)

        def handoff() -> None:
            self._release_leadership(lane, work)

        ops = CoalesceOps(
            pull=pull, seal=seal, close=close, requeue=requeue, handoff=handoff
        )
        try:
            runner(works, ops)
        except Exception as exc:
            for item in works:
                if item.error is None:
                    item.error = exc
                item.done.set()
            raise
        finally:
            handoff()
        for item in works:
            item.done.set()
        if work.error is not None:
            raise work.error
        if work.result is None:
            raise RuntimeError("coalesced strike produced no result")
        return work.result

    def _release_leadership(self, lane: _Lane, leader: StrikeWork) -> None:
        with lane.cv:
            if lane.leader_id != id(leader):
                return
            lane.waiting = list(lane.queue) + list(lane.waiting)
            lane.queue = []
            lane.state = "sealed"
            lane.leader_id = 0
            if lane.waiting:
                lane.queue = lane.waiting
                lane.waiting = []
                lane.state = "open"
                nxt = lane.queue[0]
                lane.leader_id = id(nxt)
                nxt.promoted = True
                nxt.done.set()
            else:
                lane.state = "idle"
