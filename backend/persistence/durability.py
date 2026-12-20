"""Production-path PostgreSQL durability contract for the durable store.

Stage 2 design: COMMIT on the strike/idempotency path must flush through WAL
with ``synchronous_commit`` left at the server durable default. Product code
must never weaken session durability to chase latency.

This module is the single fail-closed check used by connection pools and
``StrikeService`` sessions. It does not authorise production cutover.

Two fail-closed profiles are accepted after ``SHOW`` (never ``SET``):

- Classic Postgres: ``fsync=on`` with ``synchronous_commit=on`` and
  ``wal_level`` in {replica, logical}.
- Neon: ``fsync=off`` is accepted **only** when
  ``synchronous_standby_names`` is ``walproposer`` (safekeeper quorum),
  still with ``synchronous_commit=on`` and the same ``wal_level`` rule.
  ``fsync=off`` without walproposer is unsafe and fails closed.
"""
from __future__ import annotations

from typing import Any

# Required session / server settings for the production durable store path.
# ``synchronous_commit=on`` is the Stage 2 equivalent of full sync commit
# semantics (WAL flush before COMMIT returns). Do not relax these constants.
REQUIRED_SYNCHRONOUS_COMMIT = "on"
REQUIRED_FSYNC = "on"
# Neon documents fsync=off by design; durability is safekeeper quorum.
NEON_FSYNC = "off"
NEON_WALPROPOSER = "walproposer"
# ``replica`` / ``logical`` are acceptable supersets of ``replica`` durability;
# ``minimal`` is forbidden for the product path.
ALLOWED_WAL_LEVELS = frozenset({"replica", "logical"})


class DurabilityError(RuntimeError):
    """Session or server durability settings are unsafe for the product path."""


def _normalize_guc(value: str) -> str:
    text = str(value).strip().lower()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in {"'", '"'}:
        text = text[1:-1].strip().lower()
    return text


def _show(conn: Any, name: str) -> str:
    row = conn.execute(f"SHOW {name}").fetchone()
    if row is None:
        raise DurabilityError(f"SHOW {name} returned no row")
    if isinstance(row, dict):
        return _normalize_guc(str(next(iter(row.values()))))
    return _normalize_guc(str(row[0]))


def read_session_durability(conn: Any) -> dict[str, str]:
    """Return the durability knobs that gate the production store path."""
    return {
        "synchronous_commit": _show(conn, "synchronous_commit"),
        "fsync": _show(conn, "fsync"),
        "wal_level": _show(conn, "wal_level"),
        "synchronous_standby_names": _show(conn, "synchronous_standby_names"),
    }


def assert_session_durability(conn: Any) -> dict[str, str]:
    """Fail closed if the connection is not safe for durable commits.

    Never mutates settings — only verifies. Callers must not ``SET
    synchronous_commit`` (or ``fsync`` / ``wal_level`` /
    ``synchronous_standby_names``) to weaker values.
    """
    settings = read_session_durability(conn)
    sync = settings["synchronous_commit"]
    if sync != REQUIRED_SYNCHRONOUS_COMMIT:
        raise DurabilityError(
            f"synchronous_commit must be {REQUIRED_SYNCHRONOUS_COMMIT!r} "
            f"on the durable store path; got {sync!r}"
        )
    wal = settings["wal_level"]
    if wal not in ALLOWED_WAL_LEVELS:
        raise DurabilityError(
            f"wal_level must be one of {sorted(ALLOWED_WAL_LEVELS)}; got {wal!r}"
        )
    fsync = settings["fsync"]
    standby = settings["synchronous_standby_names"]
    if fsync == REQUIRED_FSYNC:
        return settings
    if fsync == NEON_FSYNC:
        if standby != NEON_WALPROPOSER:
            raise DurabilityError(
                "fsync is 'off'; Neon profile requires "
                f"synchronous_standby_names={NEON_WALPROPOSER!r}; got {standby!r}"
            )
        return settings
    raise DurabilityError(
        f"fsync must be {REQUIRED_FSYNC!r} (classic) or {NEON_FSYNC!r} with "
        f"{NEON_WALPROPOSER!r}; got {fsync!r}"
    )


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
