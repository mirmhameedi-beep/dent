"""Smoke tests for in-memory staging physics API."""
from __future__ import annotations

import sys
from pathlib import Path

from fastapi.testclient import TestClient

_BACKEND = Path(__file__).resolve().parents[1]
if str(_BACKEND) not in sys.path:
    sys.path.insert(0, str(_BACKEND))

from staging_api import app  # noqa: E402


def test_staging_health_and_strike_aim_roundtrip():
    with TestClient(app) as client:
        h = client.get("/staging/health")
        assert h.status_code == 200
        body = h.json()
        assert body["ok"] is True
        assert body["production"] is False
        assert body["postgres"] is False
        assert body["asset_fingerprint"] == body["expected_fingerprint"]
        assert body["L0"] == 1_000_000_000

        stone = client.get("/staging/stone")
        assert stone.status_code == 200
        assert stone.json()["life_remaining"] == 1_000_000_000
        assert stone.json()["state_version"] == 0

        hit = client.post(
            "/staging/strike_aim",
            json={"u": 0.5, "v": 0.45, "w": 0.55, "tool_k": 1},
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
            json={"u": 0.5, "v": 0.45, "w": 0.55, "tool_k": 7},
        )
        assert bad.status_code == 422

        reset = client.post("/staging/reset")
        assert reset.status_code == 200
        assert reset.json()["state"]["life_spent"] == 0
        assert reset.json()["state"]["state_version"] == 0
