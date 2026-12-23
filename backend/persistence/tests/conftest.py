"""PostgreSQL-backed Stage 2.1 persistence tests.

Requires a real, disposable PostgreSQL database named by env DENT_TEST_DSN, for
example postgresql://USER:PASSWORD@127.0.0.1:5432/dent_test. These tests migrate
and TRUNCATE it. ``db_guard`` refuses anything that is not loopback with a name
ending in _test. A refusal or an unreachable database fails; it does not skip.
"""
from __future__ import annotations

import sys
import uuid
from pathlib import Path

import pytest

_BACKEND = Path(__file__).resolve().parents[2]
if str(_BACKEND) not in sys.path:
    sys.path.insert(0, str(_BACKEND))

import psycopg

from physics.asset import load_stone_binary
from physics.constants import FIX, GRID_L, ORIGIN_FIX, SPAN_FIX
from persistence.contracts import (
    AuthenticatedPrincipal,
    SimpleRateLimitDecision,
    StrikeRequest,
)
from persistence.migrate import apply_migrations
from persistence.stone_service import StoneCache, StrikeService
from persistence.tests.db_guard import assert_test_dsn, require_test_dsn

_PG_FIXTURES = {"pg_available", "migrated_db", "clean_db", "service"}


def pytest_collection_modifyitems(items):
    """Tag every test that touches the live database with the `postgres` marker.

    Selecting `-m "not postgres"` then gives a database-free quick loop. Detection is by
    fixture use (the hook is session-wide), so it needs no per-test decoration.
    """
    for item in items:
        if _PG_FIXTURES.intersection(getattr(item, "fixturenames", ())):
            item.add_marker(pytest.mark.postgres)


ASSET_PATH = _BACKEND / "physics" / "assets" / "dent_stone_v1.bin"


def cell_center_fix(i: int, j: int, k: int) -> tuple[int, int, int]:
    return (
        ORIGIN_FIX + ((2 * i + 1) * SPAN_FIX) // (2 * GRID_L),
        ORIGIN_FIX + ((2 * j + 1) * SPAN_FIX) // (2 * GRID_L),
        ORIGIN_FIX + ((2 * k + 1) * SPAN_FIX) // (2 * GRID_L),
    )


def world_to_fix(x: float, y: float, z: float) -> tuple[int, int, int]:
    return (int(round(x * FIX)), int(round(y * FIX)), int(round(z * FIX)))


def face_ray() -> tuple[tuple[int, int, int], tuple[int, int, int]]:
    target = cell_center_fix(36, 36, 36)
    origin = world_to_fix(0.05, 0.05, 1.45)
    return origin, (
        target[0] - origin[0],
        target[1] - origin[1],
        target[2] - origin[2],
    )


def miss_ray() -> tuple[tuple[int, int, int], tuple[int, int, int]]:
    origin = world_to_fix(0.0, 0.95, 1.45)
    direction = world_to_fix(0.0, 0.0, -1.0)
    return origin, direction


@pytest.fixture(scope="session")
def dsn() -> str:
    return require_test_dsn()


@pytest.fixture(scope="session")
def pg_available(dsn: str) -> bool:
    with psycopg.connect(assert_test_dsn(dsn)) as conn:
        conn.execute("SELECT 1")
    return True


@pytest.fixture(scope="session")
def migrated_db(dsn: str, pg_available: bool) -> str:
    with psycopg.connect(assert_test_dsn(dsn)) as conn:
        apply_migrations(conn, dsn=dsn)
    return dsn


@pytest.fixture
def clean_db(migrated_db: str) -> str:
    with psycopg.connect(assert_test_dsn(migrated_db)) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "TRUNCATE snapshot_cleanup_intents, snapshot_jobs, stone_snapshots, "
                "wall_strike_contributors, wall_contributors, "
                "strike_idempotency, strike_events, stones CASCADE"
            )
        conn.commit()
    return migrated_db


@pytest.fixture(scope="session")
def asset():
    return load_stone_binary(ASSET_PATH, verify_connectivity=True)


@pytest.fixture
def stone_id() -> uuid.UUID:
    return uuid.uuid4()


@pytest.fixture
def principal() -> AuthenticatedPrincipal:
    return AuthenticatedPrincipal(principal_id=uuid.uuid4())


@pytest.fixture
def service(clean_db: str, asset, stone_id: uuid.UUID) -> StrikeService:
    svc = StrikeService(clean_db, asset, ASSET_PATH, cache=StoneCache())
    svc.bootstrap_stone(stone_id)
    return svc
