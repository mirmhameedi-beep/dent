"""Hardening tests for the in-memory staging API (input bounds, density cache, auth)."""
from __future__ import annotations

import importlib
import os
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

_BACKEND = Path(__file__).resolve().parents[1]
if str(_BACKEND) not in sys.path:
    sys.path.insert(0, str(_BACKEND))

_ENV_KEYS = (
    "DENT_STAGING_DSN",
    "DENT_STAGE21_DSN",
    "DENT_STAGING_TOKEN",
    "DENT_STAGING_ALLOW_RESET",
)


def _client(token: str | None = None):
    for key in _ENV_KEYS:
        os.environ.pop(key, None)
    if token:
        os.environ["DENT_STAGING_TOKEN"] = token
    import staging_api

    importlib.reload(staging_api)
    return staging_api, TestClient(staging_api.app)


@pytest.fixture(autouse=True)
def _clean_env():
    yield
    os.environ.pop("DENT_STAGING_TOKEN", None)


AIM = {"u": 0.5, "v": 0.45, "w": 0.55, "tool_k": 1}


@pytest.mark.parametrize(
    "extra",
    [
        {"origin_world": [1e308, 0.0, 0.0], "dir_world": [0.0, -1.0, 0.0]},
        {"origin_world": [0.0, 2.4, 0.0], "dir_world": [0.0, 1e9, 0.0]},
        {"origin_world": [0.0, 2.4, 0.0], "dir_world": [0.0, -1.0, 1001.0]},
    ],
)
def test_out_of_range_world_vectors_are_rejected_not_500(extra):
    api, _ = _client()
    with TestClient(api.app) as client:
        r = client.post("/staging/strike_aim", json={**AIM, **extra})
        assert r.status_code == 422
        # Nothing spent.
        assert client.get("/staging/stone").json()["life_spent"] == 0


@pytest.mark.parametrize("bad", ["NaN", "Infinity", "-Infinity"])
def test_non_finite_world_vectors_are_rejected_not_500(bad):
    api, _ = _client()
    with TestClient(api.app) as client:
        body = (
            '{"u":0.5,"v":0.45,"w":0.55,"tool_k":1,'
            f'"origin_world":[0.0,2.4,{bad}],"dir_world":[0.0,-1.0,0.0]}}'
        )
        r = client.post(
            "/staging/strike_aim", content=body, headers={"Content-Type": "application/json"}
        )
        assert r.status_code == 422
        assert client.get("/staging/stone").json()["life_spent"] == 0


def test_out_of_range_fixed_point_strike_is_rejected():
    api, _ = _client()
    with TestClient(api.app) as client:
        big = 2**62
        r = client.post(
            "/staging/strike",
            json={"origin_fix": [big, 0, 0], "dir_fix": [0, -65536, 0], "tool_k": 1},
        )
        assert r.status_code == 422
        r = client.post(
            "/staging/strike",
            json={"origin_fix": [0, 0, 0], "dir_fix": [-big, 0, 0], "tool_k": 1},
        )
        assert r.status_code == 422


def test_numpy_density_pack_matches_reference_loop():
    api, _ = _client()
    with TestClient(api.app) as client:
        for u, w in ((0.5, 0.55), (0.3, 0.4)):
            assert client.post(
                "/staging/strike_aim", json={"u": u, "v": 0.45, "w": w, "tool_k": 1000}
            ).status_code == 200
        st = api._stone_memory()
        ref = api._density_f32_bytes(st)
        got, _ver = api._density_f32_cached(st)
        assert got == ref
        assert client.get("/staging/density").content == ref


def test_density_cache_tracks_state_and_survives_reset():
    api, _ = _client()
    with TestClient(api.app) as client:
        genesis = client.get("/staging/density").content
        assert client.get("/staging/density").content == genesis  # cached hit
        client.post("/staging/strike_aim", json={**AIM, "tool_k": 1000})
        after = client.get("/staging/density")
        assert after.headers["X-Dent-State-Version"] == "1"
        assert after.content != genesis
        client.post("/staging/reset")
        again = client.get("/staging/density")
        assert again.headers["X-Dent-State-Version"] == "0"
        assert again.content == genesis
        # Re-strike to version 1: must not be served the pre-reset version-1 entry.
        client.post("/staging/strike_aim", json={**AIM, "tool_k": 1})
        small = client.get("/staging/density").content
        assert small != after.content


def test_staging_token_enforced_with_constant_time_compare():
    api, _ = _client(token="s3cret-token")
    with TestClient(api.app) as client:
        assert client.post("/staging/strike_aim", json=AIM).status_code == 401
        assert client.post("/staging/reset").status_code == 401
        assert client.get("/staging/density").status_code == 401
        wrong = {"X-Dent-Staging-Token": "s3cret-tokeX"}
        assert client.post("/staging/strike_aim", json=AIM, headers=wrong).status_code == 401
        ok = {"X-Dent-Staging-Token": "s3cret-token"}
        assert client.post("/staging/strike_aim", json=AIM, headers=ok).status_code == 200
        assert client.post("/staging/reset", headers=ok).status_code == 200
