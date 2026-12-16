"""PostgreSQL connection pooling for isolated Stage 2.1.1 persistence."""
from __future__ import annotations

from typing import Any

from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool


_pools: dict[str, ConnectionPool] = {}


def get_pool(
    dsn: str,
    *,
    min_size: int = 8,
    max_size: int = 8,
    **kwargs: Any,
) -> ConnectionPool:
    """Return a process-wide pool for the DSN (created once).

    Blocks until ``min_size`` connections are open. psycopg grows a pool one
    connection at a time; a cold pool smaller than in-flight strikes queues
    checkouts on top of the stone row lock.
    """
    pool = _pools.get(dsn)
    if pool is None or pool.closed:
        pool = ConnectionPool(
            conninfo=dsn,
            min_size=min_size,
            max_size=max_size,
            kwargs={"row_factory": dict_row, "prepare_threshold": 1},
            open=True,
            **kwargs,
        )
        try:
            pool.wait(timeout=30.0)
        except Exception:
            pool.close()
            raise
        _pools[dsn] = pool
    return pool


def close_all_pools() -> None:
    for dsn, pool in list(_pools.items()):
        try:
            pool.close()
        finally:
            _pools.pop(dsn, None)
