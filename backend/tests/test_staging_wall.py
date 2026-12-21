"""Physical-rock Wall: contributor identity, ranking, replay, unattributed events."""
from __future__ import annotations

import hashlib
import importlib
import os
import sys
import tempfile
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

_BACKEND = Path(__file__).resolve().parents[1]
if str(_BACKEND) not in sys.path:
    sys.path.insert(0, str(_BACKEND))

from staging_wall import public_id_for

CONTRIBUTOR_A = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
CONTRIBUTOR_B = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
DEFAULT_DSN = "postgresql://dent_stage21:dent_stage21_local_only@127.0.0.1:5432/dent_stage21"


def _memory_client() -> TestClient:
    for key in (
        "DENT_STAGING_DSN",
        "DENT_STAGE21_DSN",
        "DENT_STAGING_TOKEN",
        "DENT_STAGING_ALLOW_RESET",
        "DENT_REQUIRE_FAST_CORE",
    ):
        os.environ.pop(key, None)
    os.environ["DENT_STAGING_MARKS_DIR"] = tempfile.mkdtemp(prefix="dent_wall_mem_")
    import staging_api

    importlib.reload(staging_api)
    return TestClient(staging_api.app)


def _aim(contributor_id: str, *, u: float = 0.5, w: float = 0.55, tool_k: int = 1, cuid: str | None = None) -> dict:
    body = {
        "u": u,
        "v": 0.45,
        "w": w,
        "tool_k": tool_k,
        "contributor_id": contributor_id,
    }
    if cuid is not None:
        body["client_strike_uuid"] = cuid
    return body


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
        yield client, stone_id, principal_id

    for key in (
        "DENT_STAGING_DSN",
        "DENT_STAGING_STONE_ID",
        "DENT_STAGING_PRINCIPAL_ID",
        "DENT_STAGING_ALLOW_RESET",
        "DENT_REQUIRE_FAST_CORE",
    ):
        os.environ.pop(key, None)


def test_public_id_is_first_eight_sha256_hex_chars():
    cid = uuid.UUID(CONTRIBUTOR_A)
    expected = hashlib.sha256(str(cid).encode("utf-8")).hexdigest()[:8]
    assert public_id_for(cid) == expected
    assert len(expected) == 8
    assert expected == expected.lower()


def test_memory_accepted_strike_appears_on_wall():
    with _memory_client() as client:
        empty = client.get("/staging/wall")
        assert empty.status_code == 200
        assert empty.json() == {
            "ok": True,
            "limit": 50,
            "contributor_count": 0,
            "unattributed_strikes": 0,
            "entries": [],
        }
        hit = client.post("/staging/strike_aim", json=_aim(CONTRIBUTOR_A))
        assert hit.status_code == 200
        assert hit.json()["applied"] is True
        wall = client.get("/staging/wall").json()
        assert wall["ok"] is True
        assert wall["contributor_count"] == 1
        assert wall["unattributed_strikes"] == 0
        assert len(wall["entries"]) == 1
        row = wall["entries"][0]
        assert row["public_id"] == public_id_for(uuid.UUID(CONTRIBUTOR_A))
        assert row["strike_count"] == 1
        assert row["dent_count"] == 1
        assert "contributor_id" not in row
        assert CONTRIBUTOR_A not in str(wall)
        assert row["last_contribution_at"].endswith("Z")


def test_memory_missing_or_invalid_contributor_id_is_422():
    with _memory_client() as client:
        missing = client.post(
            "/staging/strike_aim",
            json={"u": 0.5, "v": 0.45, "w": 0.55, "tool_k": 1},
        )
        assert missing.status_code == 422
        invalid = client.post(
            "/staging/strike_aim",
            json={"u": 0.5, "v": 0.45, "w": 0.55, "tool_k": 1, "contributor_id": "not-a-uuid"},
        )
        assert invalid.status_code == 422
        strike_missing = client.post(
            "/staging/strike",
            json={"origin_fix": [0, 0, 0], "dir_fix": [0, -65536, 0], "tool_k": 1},
        )
        assert strike_missing.status_code == 422
        assert client.get("/staging/stone").json()["life_spent"] == 0
        assert client.get("/staging/wall").json()["contributor_count"] == 0


def test_memory_two_contributors_rank_separately():
    with _memory_client() as client:
        assert client.post("/staging/strike_aim", json=_aim(CONTRIBUTOR_A, u=0.5)).json()["applied"] is True
        assert client.post("/staging/strike_aim", json=_aim(CONTRIBUTOR_B, u=0.52)).json()["applied"] is True
        assert client.post("/staging/strike_aim", json=_aim(CONTRIBUTOR_A, u=0.48)).json()["applied"] is True
        wall = client.get("/staging/wall").json()
        assert wall["contributor_count"] == 2
        ids = [row["public_id"] for row in wall["entries"]]
        assert ids[0] == public_id_for(uuid.UUID(CONTRIBUTOR_A))
        assert ids[1] == public_id_for(uuid.UUID(CONTRIBUTOR_B))
        assert wall["entries"][0]["strike_count"] == 2
        assert wall["entries"][1]["strike_count"] == 1


def test_memory_replay_uuid_does_not_double_count_wall():
    with _memory_client() as client:
        cuid = str(uuid.uuid4())
        first = client.post("/staging/strike_aim", json=_aim(CONTRIBUTOR_A, cuid=cuid))
        assert first.status_code == 200 and first.json()["applied"] is True
        replay = client.post("/staging/strike_aim", json=_aim(CONTRIBUTOR_A, cuid=cuid))
        assert replay.status_code == 200
        assert replay.json()["idempotent_replay"] is True
        assert replay.json()["applied"] is False
        assert client.get("/staging/stone").json()["life_spent"] == 1
        wall = client.get("/staging/wall").json()
        assert wall["entries"][0]["strike_count"] == 1
        assert wall["contributor_count"] == 1
        assert wall["unattributed_strikes"] == 0


def test_physical_rock_routes_do_not_use_legacy_sqlite_wall():
    with _memory_client() as client:
        assert client.get("/wall").status_code == 404
        wall = client.get("/staging/wall")
        assert wall.status_code == 200
        assert "entries" in wall.json()
        source = Path(_BACKEND / "staging_api.py").read_text(encoding="utf-8")
        assert "tappers" not in source
        assert "FROM tappers" not in source
        wall_src = Path(_BACKEND / "staging_wall.py").read_text(encoding="utf-8")
        assert "tappers" not in wall_src


@pytest.mark.postgres
def test_durable_accepted_strike_appears_on_wall(durable_client):
    client, _stone_id, principal_id = durable_client
    hit = client.post(
        "/staging/strike_aim",
        json=_aim(CONTRIBUTOR_A, cuid=str(uuid.uuid4())),
    )
    assert hit.status_code == 200
    assert hit.json()["applied"] is True
    health = client.get("/staging/health").json()
    assert health["principal_id"] == principal_id
    wall = client.get("/staging/wall").json()
    assert wall["contributor_count"] == 1
    assert wall["entries"][0]["public_id"] == public_id_for(uuid.UUID(CONTRIBUTOR_A))
    assert wall["entries"][0]["strike_count"] == 1
    assert CONTRIBUTOR_A not in str(wall)
    assert principal_id not in str(wall)


@pytest.mark.postgres
def test_durable_replay_does_not_double_count(durable_client):
    client, _stone_id, _principal_id = durable_client
    cuid = str(uuid.uuid4())
    first = client.post("/staging/strike_aim", json=_aim(CONTRIBUTOR_A, cuid=cuid))
    assert first.status_code == 200 and first.json()["applied"] is True
    replay = client.post("/staging/strike_aim", json=_aim(CONTRIBUTOR_A, cuid=cuid))
    assert replay.status_code == 200
    assert replay.json()["idempotent_replay"] is True
    wall = client.get("/staging/wall").json()
    assert wall["entries"][0]["strike_count"] == 1
    assert wall["contributor_count"] == 1


@pytest.mark.postgres
def test_durable_two_contributors_rank_separately(durable_client):
    client, _stone_id, _principal_id = durable_client
    assert client.post(
        "/staging/strike_aim", json=_aim(CONTRIBUTOR_A, u=0.5, cuid=str(uuid.uuid4()))
    ).json()["applied"] is True
    assert client.post(
        "/staging/strike_aim", json=_aim(CONTRIBUTOR_B, u=0.52, cuid=str(uuid.uuid4()))
    ).json()["applied"] is True
    assert client.post(
        "/staging/strike_aim", json=_aim(CONTRIBUTOR_A, u=0.48, cuid=str(uuid.uuid4()))
    ).json()["applied"] is True
    wall = client.get("/staging/wall").json()
    assert wall["contributor_count"] == 2
    assert wall["entries"][0]["public_id"] == public_id_for(uuid.UUID(CONTRIBUTOR_A))
    assert wall["entries"][0]["strike_count"] == 2
    assert wall["entries"][1]["public_id"] == public_id_for(uuid.UUID(CONTRIBUTOR_B))
    assert wall["entries"][1]["strike_count"] == 1


@pytest.mark.postgres
def test_durable_missing_or_invalid_contributor_id_is_422(durable_client):
    client, _stone_id, _principal_id = durable_client
    missing = client.post(
        "/staging/strike_aim",
        json={"u": 0.5, "v": 0.45, "w": 0.55, "tool_k": 1, "client_strike_uuid": str(uuid.uuid4())},
    )
    assert missing.status_code == 422
    invalid = client.post(
        "/staging/strike_aim",
        json={
            "u": 0.5,
            "v": 0.45,
            "w": 0.55,
            "tool_k": 1,
            "client_strike_uuid": str(uuid.uuid4()),
            "contributor_id": "nope",
        },
    )
    assert invalid.status_code == 422
    assert client.get("/staging/stone").json()["life_spent"] == 0
    assert client.get("/staging/wall").json()["contributor_count"] == 0


@pytest.mark.postgres
def test_durable_unattributed_events_are_counted_not_named(durable_client):
    """Existing seq events with only the shared staging principal stay unnamed."""
    client, stone_id, principal_id = durable_client
    from persistence.contracts import AuthenticatedPrincipal, StrikeRequest
    from persistence.tests.conftest import face_ray

    import staging_api

    origin, direction = face_ray()
    old_uuid = uuid.uuid4()
    result = staging_api._RT.svc.process_strike(
        AuthenticatedPrincipal(principal_id=uuid.UUID(principal_id)),
        StrikeRequest(
            stone_id=uuid.UUID(stone_id),
            client_strike_uuid=old_uuid,
            origin_fix=origin,
            dir_fix=direction,
            tool_class="chisel",
        ),
    )
    assert result.outcome_kind == "accepted"
    assert result.event_seq == 1

    named = client.post(
        "/staging/strike_aim",
        json=_aim(CONTRIBUTOR_A, u=0.52, cuid=str(uuid.uuid4())),
    )
    assert named.status_code == 200
    assert named.json()["applied"] is True

    # Replay of the pre-contributor UUID must not invent a named Wall row.
    replay = client.post(
        "/staging/strike",
        json={
            "origin_fix": list(origin),
            "dir_fix": list(direction),
            "tool_k": 1,
            "client_strike_uuid": str(old_uuid),
            "contributor_id": CONTRIBUTOR_B,
        },
    )
    assert replay.status_code == 200
    assert replay.json()["idempotent_replay"] is True

    wall = client.get("/staging/wall").json()
    assert wall["unattributed_strikes"] == 1
    assert wall["contributor_count"] == 1
    assert len(wall["entries"]) == 1
    assert wall["entries"][0]["public_id"] == public_id_for(uuid.UUID(CONTRIBUTOR_A))
    blob = str(wall)
    assert principal_id not in blob
    assert CONTRIBUTOR_A not in blob
    assert CONTRIBUTOR_B not in blob
    assert "name" not in wall["entries"][0]


@pytest.mark.postgres
def test_durable_miss_does_not_appear_on_wall(durable_client):
    client, _stone_id, _principal_id = durable_client
    from persistence.tests.conftest import miss_ray

    origin, direction = miss_ray()
    miss = client.post(
        "/staging/strike",
        json={
            "origin_fix": list(origin),
            "dir_fix": list(direction),
            "tool_k": 1,
            "client_strike_uuid": str(uuid.uuid4()),
            "contributor_id": CONTRIBUTOR_A,
        },
    )
    assert miss.status_code == 200
    assert miss.json()["applied"] is False
    wall = client.get("/staging/wall").json()
    assert wall["contributor_count"] == 0
    assert wall["unattributed_strikes"] == 0
    assert wall["entries"] == []
