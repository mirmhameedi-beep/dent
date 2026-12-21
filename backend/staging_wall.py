"""Physical-rock Wall: named contributors ranked by accepted applied strikes.

The contributor key is ``contributor_id`` (UUID). Public rows expose only a short
``public_id`` = first 8 lowercase hex chars of SHA-256(canonical contributor_id).
StrikeService principal_id is unchanged.

Replay of the same ``client_strike_uuid`` must not increment counts twice.
Accepted events with no contributor mapping are reported as ``unattributed_strikes``.
"""
from __future__ import annotations

import hashlib
import threading
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Protocol

WALL_DEFAULT_LIMIT = 50
WALL_MAX_LIMIT = 100


def public_id_for(contributor_id: uuid.UUID) -> str:
    """Short public Wall id. No PII; not the raw contributor UUID."""
    digest = hashlib.sha256(str(contributor_id).encode("utf-8")).hexdigest()
    return digest[:8]


def clamp_wall_limit(limit: int) -> int:
    if limit < 1:
        return 1
    return min(int(limit), WALL_MAX_LIMIT)


def iso_utc(value: datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _rank_key(entry: dict[str, Any]) -> tuple[Any, ...]:
    return (-int(entry["strike_count"]), str(entry["last_contribution_at"]), str(entry["public_id"]))


def wall_payload(*, limit: int, entries: list[dict[str, Any]], contributor_count: int, unattributed_strikes: int) -> dict[str, Any]:
    capped = sorted(entries, key=_rank_key)[:limit]
    public_entries = [
        {
            "public_id": row["public_id"],
            "strike_count": int(row["strike_count"]),
            "dent_count": int(row["dent_count"]),
            "last_contribution_at": row["last_contribution_at"],
        }
        for row in capped
    ]
    return {
        "ok": True,
        "limit": limit,
        "contributor_count": int(contributor_count),
        "unattributed_strikes": int(unattributed_strikes),
        "entries": public_entries,
    }


@dataclass
class _MemoryContributor:
    public_id: str
    strike_count: int
    first_seen: datetime
    last_contribution_at: datetime


class WallStore(Protocol):
    def record_accepted(
        self,
        *,
        stone_id: uuid.UUID,
        contributor_id: uuid.UUID,
        event_seq: int,
        client_strike_uuid: uuid.UUID,
    ) -> None: ...

    def snapshot(self, stone_id: uuid.UUID, *, limit: int) -> dict[str, Any]: ...

    def clear(self, stone_id: uuid.UUID) -> None: ...


class MemoryWallStore:
    """In-process Wall for staging_in_memory preview."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._contributors: dict[tuple[uuid.UUID, uuid.UUID], _MemoryContributor] = {}
        self._by_uuid: dict[tuple[uuid.UUID, uuid.UUID], uuid.UUID] = {}
        self._by_seq: dict[tuple[uuid.UUID, int], uuid.UUID] = {}
        self._accepted_seqs: dict[uuid.UUID, set[int]] = {}

    def record_accepted(
        self,
        *,
        stone_id: uuid.UUID,
        contributor_id: uuid.UUID,
        event_seq: int,
        client_strike_uuid: uuid.UUID,
    ) -> None:
        now = datetime.now(timezone.utc)
        with self._lock:
            seqs = self._accepted_seqs.setdefault(stone_id, set())
            seqs.add(int(event_seq))
            uuid_key = (stone_id, client_strike_uuid)
            seq_key = (stone_id, int(event_seq))
            if uuid_key in self._by_uuid or seq_key in self._by_seq:
                return
            self._by_uuid[uuid_key] = contributor_id
            self._by_seq[seq_key] = contributor_id
            key = (stone_id, contributor_id)
            existing = self._contributors.get(key)
            if existing is None:
                self._contributors[key] = _MemoryContributor(
                    public_id=public_id_for(contributor_id),
                    strike_count=1,
                    first_seen=now,
                    last_contribution_at=now,
                )
            else:
                existing.strike_count += 1
                existing.last_contribution_at = now

    def note_unattributed_accepted(self, stone_id: uuid.UUID, event_seq: int) -> None:
        """Memory-only: count an accepted event that has no contributor mapping."""
        with self._lock:
            self._accepted_seqs.setdefault(stone_id, set()).add(int(event_seq))

    def snapshot(self, stone_id: uuid.UUID, *, limit: int) -> dict[str, Any]:
        limit = clamp_wall_limit(limit)
        with self._lock:
            entries: list[dict[str, Any]] = []
            for (sid, _cid), row in self._contributors.items():
                if sid != stone_id:
                    continue
                entries.append(
                    {
                        "public_id": row.public_id,
                        "strike_count": row.strike_count,
                        "dent_count": row.strike_count,
                        "last_contribution_at": iso_utc(row.last_contribution_at),
                    }
                )
            mapped = sum(1 for (sid, _seq) in self._by_seq if sid == stone_id)
            accepted = len(self._accepted_seqs.get(stone_id, set()))
            unattributed = max(0, accepted - mapped)
            contributor_count = len(entries)
        return wall_payload(
            limit=limit,
            entries=entries,
            contributor_count=contributor_count,
            unattributed_strikes=unattributed,
        )

    def clear(self, stone_id: uuid.UUID) -> None:
        with self._lock:
            self._contributors = {k: v for k, v in self._contributors.items() if k[0] != stone_id}
            self._by_uuid = {k: v for k, v in self._by_uuid.items() if k[0] != stone_id}
            self._by_seq = {k: v for k, v in self._by_seq.items() if k[0] != stone_id}
            self._accepted_seqs.pop(stone_id, None)


class PostgresWallStore:
    """Durable Wall tables created by migration 007_wall_contributors.sql."""

    def __init__(self, connection_factory: Callable[[], Any]) -> None:
        self._connection = connection_factory

    def record_accepted(
        self,
        *,
        stone_id: uuid.UUID,
        contributor_id: uuid.UUID,
        event_seq: int,
        client_strike_uuid: uuid.UUID,
    ) -> None:
        public_id = public_id_for(contributor_id)
        with self._connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO wall_strike_contributors (
                      stone_id, event_seq, contributor_id, client_strike_uuid
                    ) VALUES (%s, %s, %s, %s)
                    ON CONFLICT DO NOTHING
                    RETURNING event_seq
                    """,
                    (stone_id, int(event_seq), contributor_id, client_strike_uuid),
                )
                inserted = cur.fetchone()
                if inserted is None:
                    conn.commit()
                    return
                cur.execute(
                    """
                    INSERT INTO wall_contributors (
                      stone_id, contributor_id, public_id, strike_count,
                      first_seen, last_contribution_at
                    ) VALUES (%s, %s, %s, 1, now(), now())
                    ON CONFLICT (stone_id, contributor_id) DO UPDATE SET
                      strike_count = wall_contributors.strike_count + 1,
                      last_contribution_at = now()
                    """,
                    (stone_id, contributor_id, public_id),
                )
            conn.commit()

    def snapshot(self, stone_id: uuid.UUID, *, limit: int) -> dict[str, Any]:
        limit = clamp_wall_limit(limit)
        with self._connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT public_id, strike_count, last_contribution_at
                    FROM wall_contributors
                    WHERE stone_id = %s
                    ORDER BY strike_count DESC, last_contribution_at ASC, public_id ASC
                    LIMIT %s
                    """,
                    (stone_id, limit),
                )
                rows = cur.fetchall()
                cur.execute(
                    "SELECT count(*) AS c FROM wall_contributors WHERE stone_id = %s",
                    (stone_id,),
                )
                contributor_count = int(cur.fetchone()["c"])
                cur.execute(
                    """
                    SELECT count(*) AS c
                    FROM strike_events e
                    WHERE e.stone_id = %s
                      AND NOT EXISTS (
                        SELECT 1
                        FROM wall_strike_contributors w
                        WHERE w.stone_id = e.stone_id
                          AND w.event_seq = e.seq
                      )
                    """,
                    (stone_id,),
                )
                unattributed = int(cur.fetchone()["c"])
        entries = [
            {
                "public_id": str(row["public_id"]).strip(),
                "strike_count": int(row["strike_count"]),
                "dent_count": int(row["strike_count"]),
                "last_contribution_at": iso_utc(row["last_contribution_at"]),
            }
            for row in rows
        ]
        return wall_payload(
            limit=limit,
            entries=entries,
            contributor_count=contributor_count,
            unattributed_strikes=unattributed,
        )

    def clear(self, stone_id: uuid.UUID) -> None:
        with self._connection() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "DELETE FROM wall_strike_contributors WHERE stone_id = %s",
                    (stone_id,),
                )
                cur.execute(
                    "DELETE FROM wall_contributors WHERE stone_id = %s",
                    (stone_id,),
                )
            conn.commit()
