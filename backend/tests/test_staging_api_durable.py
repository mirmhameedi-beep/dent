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

CONTRIBUTOR_ID = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"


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
    os.environ.pop("DENT_REQUIRE_FAST_CORE", None)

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
        "DENT_REQUIRE_FAST_CORE",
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
        json={
            "u": 0.5,
            "v": 0.45,
            "w": 0.55,
            "tool_k": 1,
            "contributor_id": CONTRIBUTOR_ID,
        },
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
            "contributor_id": CONTRIBUTOR_ID,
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
            "contributor_id": CONTRIBUTOR_ID,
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


def test_durable_marks_survive_reload_and_reset_clears(durable_client):
    """Postgres tip: marks reload into a fresh MarkLog; durable reset clears the row."""
    client, stone_id = durable_client
    cuid = str(uuid.uuid4())

    hit = client.post(
        "/staging/strike_aim",
        json={
            "u": 0.5,
            "v": 0.45,
            "w": 0.55,
            "tool_k": 100,
            "client_strike_uuid": cuid,
            "contributor_id": CONTRIBUTOR_ID,
            "origin_world": [0.0, 2.4, 0.0],
            "dir_world": [0.0, -1.0, 0.0],
        },
    )
    assert hit.status_code == 200
    assert hit.json()["applied"] is True
    before = client.get("/staging/marks").json()["marks"]
    assert len(before) >= 1
    assert {"x", "y", "z", "rd"} <= set(before[0].keys())

    import staging_api
    from staging_marks import MarkLog

    store = staging_api._RT.mark_store
    assert store is not None
    tip = store.load(uuid.UUID(stone_id))
    assert tip is not None
    assert len(tip.marks) >= 1

    # Simulated restart: new MarkLog hydrated from the durable store tip.
    reloaded = MarkLog()
    reloaded.load(tip.marks, epoch="reloaded", version=tip.state_version)
    assert reloaded.snapshot(epoch="reloaded")["marks"] == before

    # In-process hydrate path used on durable boot.
    staging_api._RT.mark_log = MarkLog()
    staging_api._hydrate_marks()
    assert staging_api._RT.mark_log.snapshot(
        epoch=staging_api._epoch(staging_api._RT.density_gen)
    )["marks"] == before

    cleared = client.post("/staging/reset")
    assert cleared.status_code == 200
    assert client.get("/staging/marks").json()["marks"] == []
    assert store.load(uuid.UUID(stone_id)) is None


def test_durable_recover_genesis_success(durable_client, monkeypatch):
    """POST /staging/recover installs genesis when no snapshot is published.

    Default object storage stays unset (in-memory factory). The route is the
    staging token gate, same header as the other staging endpoints.
    """
    client, stone_id = durable_client
    monkeypatch.delenv("DENT_OBJECT_STORAGE", raising=False)
    monkeypatch.delenv("DENT_OBJECT_STORAGE_ALLOW_MEMORY", raising=False)

    import staging_api

    staging_api._RT.svc.cache._states.clear()
    recovered = client.post("/staging/recover", json={"stone_id": stone_id})
    assert recovered.status_code == 200
    body = recovered.json()
    assert body["stone_id"] == stone_id
    assert body["success"] is True
    assert body["ok"] is True
    assert body["outcome"] == "success_genesis"
    assert body["recovery_source"] == "genesis"
    assert body["recovered_seq"] == 0
    assert body["recovered_state_version"] == 0
    assert body["events_replayed"] == 0
    assert body["cache_installed"] is True
    assert body["fallback_required"] is False
    assert body["production"] is False
    assert body["cutover_authorised"] is False
    assert body["original_tip_seq"] == 0
    installed = staging_api._RT.svc.cache.get(uuid.UUID(stone_id))
    assert installed is not None
    assert installed.state_version == 0
    assert os.environ.get("DENT_OBJECT_STORAGE") in (None, "")

    omitted = client.post("/staging/recover", json={})
    assert omitted.status_code == 200
    assert omitted.json()["stone_id"] == stone_id
    assert omitted.json()["outcome"] == "success_genesis"

    staging_api._RT.staging_token = "stage-secret"
    denied = client.post("/staging/recover", json={"stone_id": stone_id})
    assert denied.status_code == 401
    wrong = client.post(
        "/staging/recover",
        json={"stone_id": stone_id},
        headers={"X-Dent-Staging-Token": "nope"},
    )
    assert wrong.status_code == 401
    allowed = client.post(
        "/staging/recover",
        json={"stone_id": stone_id},
        headers={"X-Dent-Staging-Token": "stage-secret"},
    )
    assert allowed.status_code == 200
    assert allowed.json()["outcome"] == "success_genesis"

    bad = client.post(
        "/staging/recover",
        json={"stone_id": "not-a-uuid"},
        headers={"X-Dent-Staging-Token": "stage-secret"},
    )
    assert bad.status_code == 422
