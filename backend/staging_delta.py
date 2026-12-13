"""Versioned change log of the staging density, so viewers can fetch a few KB instead of 1.5 MB.

The log never reads strike internals. It diffs consecutive density snapshots, which makes it
identical for the in-memory and the durable (Postgres) staging modes and safe under concurrent
strikes: whatever changed between two snapshots is recorded, however many strikes that was.

Model
  * One *epoch* = one continuous timeline (a process boot plus a reset generation). A client's
    `(version, epoch)` pair identifies the exact density it holds.
  * `publish(snapshot, version, epoch)` records the cells that differ from the previous snapshot.
    Entries form a contiguous chain `base_version .. version`.
  * `delta_since(since, epoch)` returns the union of cells changed after `since`, with their
    *current* values. Re-sending a cell the client already has is harmless (absolute values), so a
    `since` that falls inside a coalesced entry is still answered correctly.
  * Anything it cannot answer exactly (other epoch, unknown/too old/future version, change too big
    to be worth it) returns None and the client downloads the full density instead.

Wire format (little endian, see `encode`): `count` u32 texture indices, then `count` f32 values.
"""
from __future__ import annotations

import threading
from collections import deque
from dataclasses import dataclass

import numpy as np

# Beyond this many cells a delta (8 B/cell) stops being cheaper than the gzipped full volume.
MAX_DELTA_CELLS = 60_000
MAX_ENTRIES = 256
MAX_LOGGED_CELLS = 2_000_000

SAME = "same"  # the client is already at the tip


@dataclass(frozen=True)
class Delta:
    version: int
    tex_index: np.ndarray  # uint32, index into the Three.js (i-fastest) float32 volume
    values: np.ndarray  # float32 density at `version`

    def encode(self) -> bytes:
        return self.tex_index.astype("<u4", copy=False).tobytes() + self.values.astype(
            "<f4", copy=False
        ).tobytes()

    @property
    def count(self) -> int:
        return int(self.tex_index.size)


class DeltaLog:
    def __init__(self, grid_l: int, dfix: int) -> None:
        self._l = int(grid_l)
        self._inv = 1.0 / float(dfix)
        self._lock = threading.Lock()
        self._epoch: str | None = None
        self._snap: np.ndarray | None = None  # uint32, lexicographic [i, j, k]
        self._version: int | None = None
        self._base: int | None = None
        self._entries: deque[tuple[int, int, np.ndarray]] = deque()
        self._cells = 0

    # ------------------------------------------------------------------ state
    @property
    def version(self) -> int | None:
        return self._version

    @property
    def epoch(self) -> str | None:
        return self._epoch

    def reset(self, epoch: str | None = None) -> None:
        """Forget everything. A new timeline starts; with `epoch` given, snapshots from any other
        epoch (a slow request that started before the reset) are ignored, and the next snapshot
        of `epoch` becomes the baseline."""
        with self._lock:
            self._epoch = epoch
            self._snap = self._version = self._base = None
            self._entries.clear()
            self._cells = 0

    # ---------------------------------------------------------------- publish
    def publish(self, snapshot: bytes, version: int, epoch: str) -> None:
        """Record the density at `version`. Cheap no-op when nothing advanced."""
        with self._lock:
            if self._epoch is not None and epoch != self._epoch:
                return  # snapshot of a timeline that has been reset away
            if self._snap is None:
                # First snapshot of a timeline: becomes the baseline, nothing to diff against.
                self._epoch = epoch
                self._snap = np.frombuffer(snapshot, dtype=np.uint32).copy()
                self._version = self._base = int(version)
                self._entries.clear()
                self._cells = 0
                return
            if version <= self._version:
                return  # stale snapshot taken before a newer one was published
            new = np.frombuffer(snapshot, dtype=np.uint32)
            idx = np.flatnonzero(new != self._snap).astype(np.uint32)
            self._entries.append((self._version, int(version), idx))
            self._cells += int(idx.size)
            self._snap = new.copy()
            self._version = int(version)
            while self._entries and (
                len(self._entries) > MAX_ENTRIES or self._cells > MAX_LOGGED_CELLS
            ):
                _, v_to, old = self._entries.popleft()
                self._cells -= int(old.size)
                self._base = v_to

    # ------------------------------------------------------------------ query
    def _tex_index(self, lex: np.ndarray) -> np.ndarray:
        L = self._l
        p = lex.astype(np.uint64)
        i = p // (L * L)
        j = (p // L) % L
        k = p % L
        return (i + j * L + k * L * L).astype(np.uint32)

    def delta_since(self, since: int, epoch: str) -> Delta | str | None:
        """Cells changed after `since` (see module docstring), SAME, or None = resync."""
        with self._lock:
            if self._snap is None or epoch != self._epoch:
                return None
            if since == self._version:
                return SAME
            if since < self._base or since > self._version:
                return None
            parts = [idx for (_, v_to, idx) in self._entries if v_to > since]
            lex = np.unique(np.concatenate(parts)) if parts else np.empty(0, np.uint32)
            if lex.size > MAX_DELTA_CELLS:
                return None
            values = (self._snap[lex].astype(np.float64) * self._inv).astype("<f4")
            return Delta(self._version, self._tex_index(lex), values)
