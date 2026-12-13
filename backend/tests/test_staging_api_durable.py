"""Durable staging API tests (Postgres + StrikeService). Skips if DB unavailable."""
from __future__ import annotations

import importlib
import os
import sys
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

_BACKEND = Path(__file__).resolve().parents[1]
if str(_BACKEND) not in sys.path:
    sys.path.insert(0, str(_BACKEND))

DEFAULT_DSN = "postgresql://dent_stage21:dent_stage21_local_only@127.0.0.1:5432/dent_stage21"

pytestmark = pytest.mark.postgres


def _dsn() -> str:
    return os.environ.get("DENT_STAGE21_DSN", DEFAULT_DSN)


def _pg_ready(dsn: str) -> bool:
    try:
        import psycopg

        with psycopg.connect(dsn) as conn:
            conn.execute("SELECT 1")
        return True
    except Exception:
        return False


@pytest.fixture
def durable_client():
    dsn = _dsn()
    if not _pg_ready(dsn):
        pytest.skip(f"PostgreSQL unavailable for durable staging: {dsn}")

    stone_id = str(uuid.uuid4())
    principal_id = str(uuid.uuid4())
    os.environ["DENT_STAGING_DSN"] = dsn
    os.environ["DENT_STAGING_STONE_ID"] = stone_id
    os.environ["DENT_STAGING_PRINCIPAL_ID"] = principal_id
    os.environ["DENT_STAGING_ALLOW_RESET"] = "1"
    os.environ.pop("DENT_STAGING_TOKEN", None)

    import staging_api

    importlib.reload(staging_api)
    with TestClient(staging_api.app) as client:
        yield client, stone_id

    # cleanup env so in-memory tests stay clean if run after
    for key in (
        "DENT_STAGING_DSN",
        "DENT_STAGING_STONE_ID",
        "DENT_STAGING_PRINCIPAL_ID",
        "DENT_STAGING_ALLOW_RESET",
    ):
        os.environ.pop(key, None)


def test_durable_health_strike_idempotency_and_reset(durable_client):
    client, stone_id = durable_client
    cuid = str(uuid.uuid4())

    h = client.get("/staging/health")
    assert h.status_code == 200
    body = h.json()
    assert body["mode"] == "staging_postgres"
    assert body["postgres"] is True
    assert body["production"] is False
    assert body["stone_id"] == stone_id
    assert body["seq"] == 0

    missing = client.post(
        "/staging/strike_aim",
        json={"u": 0.5, "v": 0.45, "w": 0.55, "tool_k": 1},
    )
    assert missing.status_code == 422

    hit = client.post(
        "/staging/strike_aim",
        json={
            "u": 0.5,
            "v": 0.45,
            "w": 0.55,
            "tool_k": 1,
            "client_strike_uuid": cuid,
        },
    )
    assert hit.status_code == 200
    p1 = hit.json()
    assert p1["durable"] is True
    assert p1["outcome_kind"] == "accepted"
    assert p1["applied"] is True
    assert p1["idempotent_replay"] is False
    assert p1["event_seq"] == 1
    assert p1["after"]["life_spent"] == 1
    assert p1["after"]["seq"] == 1

    replay = client.post(
        "/staging/strike_aim",
        json={
            "u": 0.5,
            "v": 0.45,
            "w": 0.55,
            "tool_k": 1,
            "client_strike_uuid": cuid,
        },
    )
    assert replay.status_code == 200
    p2 = replay.json()
    assert p2["idempotent_replay"] is True
    assert p2["event_seq"] == 1
    assert p2["after"]["life_spent"] == 1

    stone = client.get("/staging/stone")
    assert stone.status_code == 200
    assert stone.json()["durable"] is True
    assert stone.json()["life_spent"] == 1

    dens = client.get("/staging/density")
    assert dens.status_code == 200
    assert len(dens.content) == 72 * 72 * 72 * 4

    reset = client.post("/staging/reset")
    assert reset.status_code == 200
    assert reset.json()["durable"] is True
    assert reset.json()["state"]["life_spent"] == 0
    assert reset.json()["state"]["seq"] == 0
