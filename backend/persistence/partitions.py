"""Safe strike_events partition provisioning (outside hot strike transactions)."""
from __future__ import annotations

from dataclasses import dataclass

import psycopg

# Matches migration 001: strike_events_p0_100m FOR VALUES FROM (1) TO (100000001)
INITIAL_PARTITION_UPPER_EXCLUSIVE = 100_000_001
DEFAULT_PARTITION_WIDTH = 100_000_000
ADVISORY_LOCK_KEY = 0x44454E54_50415254  # 'DENT' + 'PART' truncated mix


@dataclass(frozen=True, slots=True)
class PartitionStatus:
    current_upper_exclusive: int
    partitions: tuple[tuple[str, int, int], ...]  # name, from_incl, to_excl
    next_from_inclusive: int
    next_partition_exists: bool


def _parse_bound(bound: str | None) -> tuple[int, int] | None:
    """Parse pg_get_expr partition bound like FOR VALUES FROM ('1') TO ('100000001')."""
    if not bound or "DEFAULT" in bound.upper():
        return None
    import re

    m = re.search(
        r"FROM\s*\('?(\d+)'?\)\s*TO\s*\('?(\d+)'?\)", bound, flags=re.IGNORECASE
    )
    if not m:
        return None
    return int(m.group(1)), int(m.group(2))


def get_partition_status(conn: psycopg.Connection) -> PartitionStatus:
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT c.relname::text AS name,
                   pg_get_expr(c.relpartbound, c.oid) AS bound
            FROM pg_class c
            JOIN pg_inherits i ON i.inhrelid = c.oid
            JOIN pg_class p ON p.oid = i.inhparent
            WHERE p.relname = 'strike_events'
            ORDER BY 1
            """
        )
        rows = cur.fetchall()

    parts: list[tuple[str, int, int]] = []
    for row in rows:
        name = row[0] if not isinstance(row, dict) else row["name"]
        bound = row[1] if not isinstance(row, dict) else row["bound"]
        parsed = _parse_bound(bound)
        if parsed is None:
            raise RuntimeError(
                f"DEFAULT or unparseable partition {name!r} bound={bound!r} "
                f"is forbidden for strike_events"
            )
        parts.append((name, parsed[0], parsed[1]))

    if not parts:
        raise RuntimeError("no strike_events partitions found")

    parts.sort(key=lambda x: x[1])
    upper = max(p[2] for p in parts)
    next_from = upper
    next_exists = any(p[1] == next_from for p in parts)
    return PartitionStatus(
        current_upper_exclusive=upper,
        partitions=tuple(parts),
        next_from_inclusive=next_from,
        next_partition_exists=next_exists,
    )


def ensure_next_partition(
    conn: psycopg.Connection,
    *,
    width: int = DEFAULT_PARTITION_WIDTH,
    tip_seq: int | None = None,
    headroom_fraction: float = 0.2,
) -> PartitionStatus:
    """Pre-create the next RANGE partition under an advisory DDL lock.

    Creates the next partition when tip_seq is within headroom_fraction of the
    current upper exclusive bound, or whenever the next partition is missing and
    tip_seq is None (explicit provision call).

    Never creates a DEFAULT partition.
    """
    if width <= 0:
        raise ValueError("width must be positive")

    with conn.cursor() as cur:
        cur.execute("SELECT pg_advisory_lock(%s)", (ADVISORY_LOCK_KEY,))
        try:
            status = get_partition_status(conn)
            need = False
            if tip_seq is None:
                need = not status.next_partition_exists
            else:
                threshold = int(
                    status.current_upper_exclusive
                    - width * headroom_fraction
                )
                if tip_seq >= threshold and not status.next_partition_exists:
                    need = True
                elif tip_seq >= status.current_upper_exclusive:
                    need = not status.next_partition_exists

            if need and not status.next_partition_exists:
                lo = status.next_from_inclusive
                hi = lo + width
                name = f"strike_events_p{lo}_{hi}"
                # Identifier is generated from integers only.
                try:
                    # Partition bounds cannot use bind parameters in PostgreSQL DDL.
                    lo_i, hi_i = int(lo), int(hi)
                    cur.execute(
                        f"""
                        CREATE TABLE IF NOT EXISTS {name}
                          PARTITION OF strike_events
                          FOR VALUES FROM ({lo_i}) TO ({hi_i})
                        """
                    )
                except psycopg.errors.InsufficientPrivilege as exc:
                    conn.rollback()
                    raise PermissionError(
                        "strike_events partition DDL requires table ownership; "
                        "run provisioning as the table owner role"
                    ) from exc
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            try:
                cur.execute("SELECT pg_advisory_unlock(%s)", (ADVISORY_LOCK_KEY,))
                conn.commit()
            except Exception:
                try:
                    conn.rollback()
                except Exception:
                    pass

    return get_partition_status(conn)
