"""Hardening tests for the in-memory staging API (input bounds, density cache, auth)."""
from __future__ import annotations

import importlib
import os
import sys
import tempfile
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
    "DENT_REQUIRE_FAST_CORE",
)


def _client(token: str | None = None):
    for key in _ENV_KEYS:
        os.environ.pop(key, None)
    os.environ["DENT_STAGING_MARKS_DIR"] = tempfile.mkdtemp(prefix="dent_marks_hard_")
    if token:
        os.environ["DENT_STAGING_TOKEN"] = token
    import staging_api

    importlib.reload(staging_api)
    return staging_api, TestClient(staging_api.app)


@pytest.fixture(autouse=True)
def _clean_env():
    yield
    os.environ.pop("DENT_STAGING_TOKEN", None)


AIM = {
    "u": 0.5,
    "v": 0.45,
    "w": 0.55,
    "tool_k": 1,
    "contributor_id": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
}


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
            '"contributor_id":"aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",'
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
            json={
                "origin_fix": [big, 0, 0],
                "dir_fix": [0, -65536, 0],
                "tool_k": 1,
                "contributor_id": AIM["contributor_id"],
            },
        )
        assert r.status_code == 422
        r = client.post(
            "/staging/strike",
            json={
                "origin_fix": [0, 0, 0],
                "dir_fix": [-big, 0, 0],
                "tool_k": 1,
                "contributor_id": AIM["contributor_id"],
            },
        )
        assert r.status_code == 422


def test_numpy_density_pack_matches_reference_loop():
    api, _ = _client()
    with TestClient(api.app) as client:
        for u, w in ((0.5, 0.55), (0.3, 0.4)):
            assert client.post(
                "/staging/strike_aim",
                json={"u": u, "v": 0.45, "w": w, "tool_k": 1000, "contributor_id": AIM["contributor_id"]},
            ).status_code == 200
        st = api._stone_memory()
        ref = api._density_f32_bytes(st)
        got, _ver, _epoch = api._density_f32_cached(st)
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

# ---------------------------------------------------------------------------
# Strike delta: viewers patch their volume instead of re-downloading it
# ---------------------------------------------------------------------------

np = pytest.importorskip("numpy")


def _apply(client, local: "np.ndarray", since: int, epoch: str):
    """What the viewer does: GET /staging/delta and patch a local float32 volume."""
    r = client.get("/staging/delta", params={"since": since, "epoch": epoch})
    if r.status_code != 200:
        return r, since, epoch
    n = int(r.headers["X-Dent-Delta-Count"])
    assert len(r.content) == n * 8
    idx = np.frombuffer(r.content, dtype="<u4", count=n)
    val = np.frombuffer(r.content, dtype="<f4", count=n, offset=n * 4)
    local[idx] = val
    return r, int(r.headers["X-Dent-State-Version"]), r.headers["X-Dent-Epoch"]


def _full(client):
    r = client.get("/staging/density")
    local = np.frombuffer(r.content, dtype="<f4").copy()
    return local, int(r.headers["X-Dent-State-Version"]), r.headers["X-Dent-Epoch"]


def test_delta_patch_equals_full_density_over_many_strikes():
    api, _ = _client()
    with TestClient(api.app) as client:
        local, version, epoch = _full(client)
        for (u, w, tool) in ((0.5, 0.55, 1), (0.5, 0.55, 100), (0.3, 0.4, 1000), (0.7, 0.5, 100)):
            client.post(
                "/staging/strike_aim",
                json={"u": u, "v": 0.45, "w": w, "tool_k": tool, "contributor_id": AIM["contributor_id"]},
            )
            r, version, epoch = _apply(client, local, version, epoch)
            assert r.status_code == 200 and int(r.headers["X-Dent-Delta-Count"]) > 0
            assert len(r.content) < 200_000  # vs a 1.5 MB full volume
            truth = np.frombuffer(client.get("/staging/density").content, dtype="<f4")
            assert np.array_equal(local, truth)
        # Nothing changed since: 204, no body.
        r = client.get("/staging/delta", params={"since": version, "epoch": epoch})
        assert r.status_code == 204 and r.content == b""


def test_delta_spanning_several_strikes_and_a_stale_viewer():
    api, _ = _client()
    with TestClient(api.app) as client:
        a, va, ea = _full(client)
        b, vb, eb = _full(client)
        for u in (0.3, 0.5, 0.7):
            client.post(
                "/staging/strike_aim",
                json={"u": u, "v": 0.45, "w": 0.5, "tool_k": 100, "contributor_id": AIM["contributor_id"]},
            )
            _, va, ea = _apply(client, a, va, ea)  # viewer A follows every strike
        # Viewer B slept through all three strikes: one request catches it up.
        r, vb, eb = _apply(client, b, vb, eb)
        assert r.status_code == 200 and vb == va
        truth = np.frombuffer(client.get("/staging/density").content, dtype="<f4")
        assert np.array_equal(a, truth) and np.array_equal(b, truth)


def test_delta_resyncs_on_reset_wrong_epoch_and_unknown_versions():
    api, _ = _client()
    with TestClient(api.app) as client:
        _local, version, epoch = _full(client)
        client.post("/staging/strike_aim", json={**AIM, "tool_k": 100})
        assert client.get("/staging/delta", params={"since": version, "epoch": "deadbeef0"}).status_code == 410
        assert client.get("/staging/delta", params={"since": 999, "epoch": epoch}).status_code == 410
        client.post("/staging/reset")
        r = client.get("/staging/delta", params={"since": version, "epoch": epoch})
        assert r.status_code == 410 and r.json()["resync"] is True
        # A fresh full download works and starts a clean chain on the new epoch.
        local, v2, e2 = _full(client)
        assert e2 != epoch and v2 == 0
        client.post("/staging/strike_aim", json={**AIM, "tool_k": 100})
        _, v2, e2 = _apply(client, local, v2, e2)
        assert np.array_equal(local, np.frombuffer(client.get("/staging/density").content, dtype="<f4"))


def test_delta_rejects_malformed_query_and_obeys_token():
    api, _ = _client(token="tok")
    with TestClient(api.app) as client:
        h = {"X-Dent-Staging-Token": "tok"}
        assert client.get("/staging/delta", params={"since": 0, "epoch": "ab"}).status_code == 401
        for bad in ({"since": -1, "epoch": "ab"}, {"since": "x", "epoch": "ab"},
                    {"since": 0, "epoch": "../../etc"}, {"since": 0, "epoch": "A" * 40}, {"since": 0}):
            assert client.get("/staging/delta", params=bad, headers=h).status_code == 422


def test_strike_response_is_slim_and_still_carries_what_the_viewer_needs():
    api, _ = _client()
    with TestClient(api.app) as client:
        r = client.post("/staging/strike_aim", json={**AIM, "tool_k": 1000})
        body = r.json()
        assert len(r.content) < 1500
        for key in ("applied", "k_eff", "hit_point_fix", "reason", "after", "next_state_version"):
            assert key in body
        assert "cell_deltas_preview" not in body and "before" not in body
        assert body["after"]["state_version"] == body["next_state_version"] == 1

def test_strike_does_not_recompute_the_fingerprint_but_stone_still_reports_it(monkeypatch):
    """The full-fingerprint SHA-256 was three quarters of a strike's latency and only fed one
    diagnostic field. Strikes skip it; GET /staging/stone computes it once per version."""
    import physics.state as ps

    api, _ = _client()
    calls = {"fp": 0, "conn": 0}
    real_fp = ps.compute_physical_fingerprint
    monkeypatch.setattr(
        ps, "compute_physical_fingerprint",
        lambda *a, **k: (calls.__setitem__("fp", calls["fp"] + 1), real_fp(*a, **k))[1],
    )
    with TestClient(api.app) as client:
        calls["fp"] = 0  # startup hashes the genesis asset once; only the strike path matters here
        r = client.post("/staging/strike_aim", json={**AIM, "tool_k": 100})
        assert r.status_code == 200 and r.json()["applied"] is True
        assert "physical_fingerprint_sha256" not in r.json()["after"]
        assert calls["fp"] == 0  # nothing hashed on the strike path

        real_cc = api.StoneState.connectivity_counts
        monkeypatch.setattr(
            api.StoneState, "connectivity_counts",
            lambda self: (calls.__setitem__("conn", calls["conn"] + 1), real_cc(self))[1],
        )
        first = client.get("/staging/stone").json()
        again = client.get("/staging/stone").json()
        assert first == again
        assert first["physical_fingerprint_sha256"] == api._stone_memory().physical_fingerprint()
        assert first["connectivity"] == {"c_iso": 1, "c_nz": 1}
        assert calls["conn"] == 1  # the flood fill ran once for this version, not per request
        # A new strike invalidates both.
        client.post("/staging/strike_aim", json={**AIM, "u": 0.3, "tool_k": 100})
        second = client.get("/staging/stone").json()
        assert second["state_version"] == first["state_version"] + 1
        assert second["physical_fingerprint_sha256"] != first["physical_fingerprint_sha256"]
        assert calls["conn"] == 2

def test_require_fast_core_fails_closed_when_missing():
    """DENT_REQUIRE_FAST_CORE=1 must refuse boot if Cython is absent."""
    from physics import carving as carving_mod

    if carving_mod.HAS_FAST_CORE:
        pytest.skip("fast core is present; cannot assert the missing-extension path")

    for key in _ENV_KEYS:
        os.environ.pop(key, None)
    os.environ["DENT_REQUIRE_FAST_CORE"] = "1"
    import staging_api

    importlib.reload(staging_api)
    try:
        with pytest.raises(RuntimeError, match="DENT_REQUIRE_FAST_CORE"):
            with TestClient(staging_api.app):
                pass
    finally:
        os.environ.pop("DENT_REQUIRE_FAST_CORE", None)


def test_life_header_on_density_and_changed_deltas_only():
    api, _ = _client()
    with TestClient(api.app) as client:
        full = client.get("/staging/density")
        assert full.headers["X-Dent-Life-Remaining"] == str(10**9)
        version, epoch = full.headers["X-Dent-State-Version"], full.headers["X-Dent-Epoch"]
        spent = client.post("/staging/strike_aim", json={**AIM, "tool_k": 100}).json()["k_eff"]
        changed = client.get("/staging/delta", params={"since": version, "epoch": epoch})
        assert changed.status_code == 200
        assert changed.headers["X-Dent-Life-Remaining"] == str(10**9 - spent)  # others' strikes update the counter
        tip = changed.headers["X-Dent-State-Version"]
        same = client.get("/staging/delta", params={"since": tip, "epoch": epoch})
        assert same.status_code == 204 and same.content == b""
        assert "X-Dent-Life-Remaining" not in same.headers  # an unchanged check stays minimal
