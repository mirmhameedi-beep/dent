"""Production-path PostgreSQL durability contract for the durable store.

Stage 2 design: COMMIT on the strike/idempotency path must flush through WAL
with ``synchronous_commit`` left at the server durable default. Product code
must never weaken session durability to chase latency.

This module is the single fail-closed check used by connection pools and
``StrikeService`` sessions. It does not authorise production cutover.
"""
from __future__ import annotations

from typing import Any

# Required session / server settings for the production durable store path.
# ``synchronous_commit=on`` is the Stage 2 equivalent of full sync commit
# semantics (WAL flush before COMMIT returns). Do not relax these constants.
REQUIRED_SYNCHRONOUS_COMMIT = "on"
REQUIRED_FSYNC = "on"
# ``replica`` / ``logical`` are acceptable supersets of ``replica`` durability;
# ``minimal`` is forbidden for the product path.
ALLOWED_WAL_LEVELS = frozenset({"replica", "logical"})


class DurabilityError(RuntimeError):
    """Session or server durability settings are unsafe for the product path."""


def _show(conn: Any, name: str) -> str:
    row = conn.execute(f"SHOW {name}").fetchone()
    if row is None:
        raise DurabilityError(f"SHOW {name} returned no row")
    if isinstance(row, dict):
        return str(next(iter(row.values()))).strip().lower()
    return str(row[0]).strip().lower()


def read_session_durability(conn: Any) -> dict[str, str]:
    """Return the durability knobs that gate the production store path."""
    return {
        "synchronous_commit": _show(conn, "synchronous_commit"),
        "fsync": _show(conn, "fsync"),
        "wal_level": _show(conn, "wal_level"),
    }


def assert_session_durability(conn: Any) -> dict[str, str]:
    """Fail closed if the connection is not safe for durable commits.

    Never mutates settings — only verifies. Callers must not ``SET
    synchronous_commit`` (or ``fsync`` / ``wal_level``) to weaker values.
    """
    settings = read_session_durability(conn)
    sync = settings["synchronous_commit"]
    if sync != REQUIRED_SYNCHRONOUS_COMMIT:
        raise DurabilityError(
            f"synchronous_commit must be {REQUIRED_SYNCHRONOUS_COMMIT!r} "
            f"on the durable store path; got {sync!r}"
        )
    fsync = settings["fsync"]
    if fsync != REQUIRED_FSYNC:
        raise DurabilityError(
            f"fsync must be {REQUIRED_FSYNC!r} on the durable store path; got {fsync!r}"
        )
    wal = settings["wal_level"]
    if wal not in ALLOWED_WAL_LEVELS:
        raise DurabilityError(
            f"wal_level must be one of {sorted(ALLOWED_WAL_LEVELS)}; got {wal!r}"
        )
    return settings


def configure_durable_connection(conn: Any) -> dict[str, str]:
    """Pool/session hook: verify durability; never weaken settings.

    Runs under ``autocommit`` so ``SHOW`` checks do not leave the pooled
    connection in ``INTRANS`` (psycopg_pool discards that as misconfigured).
    """
    previous = bool(getattr(conn, "autocommit", False))
    conn.autocommit = True
    try:
        return assert_session_durability(conn)
    finally:
        conn.autocommit = previous
