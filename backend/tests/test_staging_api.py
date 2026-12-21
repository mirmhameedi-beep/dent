"""Smoke tests for in-memory staging physics API."""
from __future__ import annotations

import importlib
import os
import sys
import tempfile
from pathlib import Path

from fastapi.testclient import TestClient

_BACKEND = Path(__file__).resolve().parents[1]
if str(_BACKEND) not in sys.path:
    sys.path.insert(0, str(_BACKEND))


def _memory_client(*, marks_dir: Path | None = None) -> TestClient:
    # Ensure durable env cannot leak from other tests / shells.
    for key in (
        "DENT_STAGING_DSN",
        "DENT_STAGE21_DSN",
        "DENT_STAGING_TOKEN",
        "DENT_STAGING_ALLOW_RESET",
        "DENT_REQUIRE_FAST_CORE",
    ):
        os.environ.pop(key, None)
    # Isolate memory-mode mark files so scars do not leak across tests.
    if marks_dir is None:
        marks_dir = Path(tempfile.mkdtemp(prefix="dent_marks_test_"))
    os.environ["DENT_STAGING_MARKS_DIR"] = str(marks_dir)
    import staging_api

    importlib.reload(staging_api)
    return TestClient(staging_api.app)


CONTRIBUTOR_ID = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"


def test_staging_health_and_strike_aim_roundtrip():
    with _memory_client() as client:
        h = client.get("/staging/health")
        assert h.status_code == 200
        body = h.json()
        assert body["ok"] is True
        assert body["production"] is False
        assert body["postgres"] is False
        assert body["mode"] == "staging_in_memory"
        assert body["asset_fingerprint"] == body["expected_fingerprint"]
        assert body["L0"] == 1_000_000_000

        stone = client.get("/staging/stone")
        assert stone.status_code == 200
        assert stone.json()["life_remaining"] == 1_000_000_000
        assert stone.json()["state_version"] == 0
        assert stone.json()["durable"] is False

        hit = client.post(
            "/staging/strike_aim",
            json={"u": 0.5, "v": 0.45, "w": 0.55, "tool_k": 1, "contributor_id": CONTRIBUTOR_ID},
        )
        assert hit.status_code == 200
        payload = hit.json()
        assert payload["ok"] is True
        assert payload["applied"] is True
        assert payload["k_eff"] == 1
        assert payload["after"]["life_spent"] == 1
        assert payload["after"]["state_version"] == 1
        assert payload["durable"] is False

        bad = client.post(
            "/staging/strike_aim",
            json={"u": 0.5, "v": 0.45, "w": 0.55, "tool_k": 7, "contributor_id": CONTRIBUTOR_ID},
        )
        assert bad.status_code == 422

        dens = client.get("/staging/density")
        assert dens.status_code == 200
        assert dens.headers["content-type"].startswith("application/octet-stream")
        assert len(dens.content) == 72 * 72 * 72 * 4

        aimed = client.post(
            "/staging/strike_aim",
            json={
                "u": 0.5,
                "v": 0.45,
                "w": 0.55,
                "tool_k": 1,
                "origin_world": [0.0, 2.4, 0.0],
                "dir_world": [0.0, -1.0, 0.0],
                "contributor_id": CONTRIBUTOR_ID,
            },
        )
        assert aimed.status_code == 200
        assert "applied" in aimed.json()

        half = client.post(
            "/staging/strike_aim",
            json={
                "u": 0.5,
                "v": 0.45,
                "w": 0.55,
                "tool_k": 1,
                "origin_world": [0.0, 2.4, 0.0],
                "contributor_id": CONTRIBUTOR_ID,
            },
        )
        assert half.status_code == 422

        reset = client.post("/staging/reset")
        assert reset.status_code == 200
        assert reset.json()["state"]["life_spent"] == 0
        assert reset.json()["state"]["state_version"] == 0


def test_shared_display_marks_identical_for_every_viewer():
    """Accepted strikes stamp server scars; GET /staging/marks is the tip every client paints."""
    with _memory_client() as client:
        empty = client.get("/staging/marks")
        assert empty.status_code == 200
        assert empty.json()["marks"] == []

        hit = client.post(
            "/staging/strike_aim",
            json={
                "u": 0.5,
                "v": 0.45,
                "w": 0.55,
                "tool_k": 100,
                "origin_world": [0.0, 2.4, 0.0],
                "dir_world": [0.0, -1.0, 0.0],
                "contributor_id": CONTRIBUTOR_ID,
            },
        )
        assert hit.status_code == 200
        payload = hit.json()
        assert payload["applied"] is True
        assert isinstance(payload.get("display_marks"), list)
        assert len(payload["display_marks"]) >= 1
        tip = payload["display_marks"]
        m0 = tip[0]
        assert {"x", "y", "z", "rd"} <= set(m0.keys())
        assert m0["rd"] > 0.14  # hammer ladder, not chisel speck

        a = client.get("/staging/marks").json()["marks"]
        b = client.get("/staging/marks").json()["marks"]
        assert a == b == tip

        nearby = client.post(
            "/staging/strike_aim",
            json={
                "u": 0.52,
                "v": 0.45,
                "w": 0.55,
                "tool_k": 1,
                "origin_world": [0.0, 2.4, 0.0],
                "dir_world": [0.0, -1.0, 0.0],
                "contributor_id": CONTRIBUTOR_ID,
            },
        )
        assert nearby.status_code == 200
        if nearby.json().get("applied"):
            marks = client.get("/staging/marks").json()["marks"]
            assert len(marks) >= 1
            # Two independent viewers always see the same tip.
            assert client.get("/staging/marks").json()["marks"] == marks

        cleared = client.post("/staging/reset")
        assert cleared.status_code == 200
        assert client.get("/staging/marks").json()["marks"] == []


def test_memory_marks_survive_process_reload_then_reset_clears_file():
    """File tip keyed by stone id: new MarkLog/process reload keeps scars; reset wipes them."""
    marks_dir = Path(tempfile.mkdtemp(prefix="dent_marks_persist_"))
    with _memory_client(marks_dir=marks_dir) as client:
        hit = client.post(
            "/staging/strike_aim",
            json={
                "u": 0.5,
                "v": 0.45,
                "w": 0.55,
                "tool_k": 100,
                "origin_world": [0.0, 2.4, 0.0],
                "dir_world": [0.0, -1.0, 0.0],
                "contributor_id": CONTRIBUTOR_ID,
            },
        )
        assert hit.status_code == 200
        assert hit.json()["applied"] is True
        before = client.get("/staging/marks").json()["marks"]
        assert len(before) >= 1

    # Simulated restart: reload module, same marks dir + default stone id.
    with _memory_client(marks_dir=marks_dir) as client2:
        after = client2.get("/staging/marks").json()["marks"]
        assert after == before
        assert {"x", "y", "z", "rd"} <= set(after[0].keys())
        assert client2.post("/staging/reset").status_code == 200
        assert client2.get("/staging/marks").json()["marks"] == []

    with _memory_client(marks_dir=marks_dir) as client3:
        assert client3.get("/staging/marks").json()["marks"] == []


def test_recover_requires_durable_staging():
    """In-memory staging has no PostgreSQL tip. Recover stays off that mode."""
    with _memory_client() as client:
        refused = client.post("/staging/recover", json={})
        assert refused.status_code == 503
        assert "durable" in refused.json()["detail"]
