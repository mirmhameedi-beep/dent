"""Hardening tests for the preview proxy (reset policy, rate limits, caps, headers)."""
from __future__ import annotations

import importlib
import json
import sys
from pathlib import Path

import pytest
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

_ENV = (
    "DENT_PREVIEW_ADMIN_TOKEN",
    "DENT_PREVIEW_PUBLIC_RESET",
    "DENT_TRUST_PROXY",
    "DENT_PREVIEW_STRIKE_BURST",
    "DENT_PREVIEW_STRIKE_PER_SEC",
    "DENT_PREVIEW_RESET_BURST",
    "DENT_STAGING_TOKEN",
)


@pytest.fixture
def srv(monkeypatch):
    for k in _ENV:
        monkeypatch.delenv(k, raising=False)
    import server

    importlib.reload(server)
    calls: list[tuple[str, str]] = []

    def fake(method, path, body=None, content_type=None):
        calls.append((method, path))
        return JSONResponse({"ok": True, "echo_len": len(body or b"")})

    monkeypatch.setattr(server, "_staging_request", fake)
    server._calls = calls
    return server


def client(srv, host="203.0.113.7"):
    # TestClient's peer is fixed; pin the socket peer with a thin ASGI wrapper.
    async def app(scope, receive, send):
        if scope["type"] == "http":
            scope = {**scope, "client": (host, 50000)}
        await srv.app(scope, receive, send)

    return TestClient(app)


def test_reset_blocked_for_remote_clients_by_default(srv):
    c = client(srv)
    r = c.post("/api/staging/reset")
    assert r.status_code == 403
    assert r.json()["reason"] == "reset_disabled"
    assert srv._calls == []  # never reached staging


def test_reset_allowed_for_direct_loopback_only(srv):
    assert client(srv, "127.0.0.1").post("/api/staging/reset").status_code == 200
    # Same loopback peer but via a reverse proxy header => treated as remote.
    r = client(srv, "127.0.0.1").post("/api/staging/reset", headers={"X-Forwarded-For": "198.51.100.9"})
    assert r.status_code == 403


def test_reset_admin_token(srv, monkeypatch):
    monkeypatch.setenv("DENT_PREVIEW_ADMIN_TOKEN", "adm1n")
    c = client(srv, "127.0.0.1")  # even loopback needs the token once configured
    assert c.post("/api/staging/reset").status_code == 403
    assert c.post("/api/staging/reset", headers={"X-Dent-Admin-Token": "wrong"}).status_code == 403
    assert c.post("/api/staging/reset", headers={"X-Dent-Admin-Token": "adm1n"}).status_code == 200


def test_reset_public_opt_in(srv, monkeypatch):
    monkeypatch.setenv("DENT_PREVIEW_PUBLIC_RESET", "1")
    assert client(srv).post("/api/staging/reset").status_code == 200


def test_reset_is_rate_limited(srv, monkeypatch):
    monkeypatch.setenv("DENT_PREVIEW_PUBLIC_RESET", "1")
    monkeypatch.setenv("DENT_PREVIEW_RESET_BURST", "2")
    c = client(srv)
    codes = [c.post("/api/staging/reset").status_code for _ in range(4)]
    assert codes[:2] == [200, 200]
    assert 429 in codes[2:]


def test_strike_rate_limit_is_per_client_with_retry_after(srv, monkeypatch):
    monkeypatch.setenv("DENT_PREVIEW_STRIKE_BURST", "3")
    monkeypatch.setenv("DENT_PREVIEW_STRIKE_PER_SEC", "0.001")
    a, b = client(srv, "203.0.113.1"), client(srv, "203.0.113.2")
    body = {"u": 0.5, "v": 0.5, "w": 0.5, "tool_k": 1}
    codes = [a.post("/api/staging/strike_aim", json=body).status_code for _ in range(5)]
    assert codes == [200, 200, 200, 429, 429]
    limited = a.post("/api/staging/strike_aim", json=body)
    assert limited.json()["reason"] == "rate_limited"
    assert int(limited.headers["Retry-After"]) >= 1
    # A different client is unaffected.
    assert b.post("/api/staging/strike_aim", json=body).status_code == 200


def test_forged_xff_cannot_dodge_limits_unless_proxy_trusted(srv, monkeypatch):
    monkeypatch.setenv("DENT_PREVIEW_STRIKE_BURST", "2")
    monkeypatch.setenv("DENT_PREVIEW_STRIKE_PER_SEC", "0.001")
    c = client(srv)
    body = {"u": 0.5, "v": 0.5, "w": 0.5, "tool_k": 1}
    codes = [
        c.post("/api/staging/strike_aim", json=body, headers={"X-Forwarded-For": f"10.0.0.{i}"}).status_code
        for i in range(4)
    ]
    assert codes == [200, 200, 429, 429]


def test_trusted_proxy_keys_on_last_hop(srv, monkeypatch):
    monkeypatch.setenv("DENT_TRUST_PROXY", "1")
    monkeypatch.setenv("DENT_PREVIEW_STRIKE_BURST", "1")
    monkeypatch.setenv("DENT_PREVIEW_STRIKE_PER_SEC", "0.001")
    c = client(srv, "10.1.1.1")
    body = {"u": 0.5, "v": 0.5, "w": 0.5, "tool_k": 1}
    h1 = {"X-Forwarded-For": "1.1.1.1, 9.9.9.9"}  # attacker-supplied first hop is ignored
    h2 = {"X-Forwarded-For": "2.2.2.2, 8.8.8.8"}
    assert c.post("/api/staging/strike_aim", json=body, headers=h1).status_code == 200
    assert c.post("/api/staging/strike_aim", json=body, headers=h1).status_code == 429
    assert c.post("/api/staging/strike_aim", json=body, headers=h2).status_code == 200


def test_oversized_strike_body_rejected(srv):
    c = client(srv)
    big = {"u": 0.5, "v": 0.5, "w": 0.5, "tool_k": 1, "pad": "x" * 10_000}
    r = c.post("/api/staging/strike_aim", json=big)
    assert r.status_code == 413
    assert srv._calls == []


def test_oversized_chunked_body_rejected(srv):
    c = client(srv)

    def gen():
        for _ in range(10):
            yield b"x" * 1024

    r = c.post("/api/staging/strike_aim", content=gen(), headers={"Content-Type": "application/json"})
    assert r.status_code == 413


def test_health_projection_hides_internal_fields(srv, monkeypatch):
    internal = {
        "ok": True,
        "mode": "staging_postgres",
        "production": False,
        "postgres": True,
        "asset_path": r"C:\secret\dent_stone_v1.bin",
        "stone_id": "00000000-0000-4000-8000-000000000001",
        "principal_id": "00000000-0000-4000-8000-0000000000a1",
        "started_at": 1.0,
        "seq": 12,
        "L0": 10**9,
        "tools": [1, 100, 1000],
        "state_version": 3,
        "life_remaining": 5,
    }
    monkeypatch.setattr(
        srv, "_staging_request", lambda *a, **k: JSONResponse(internal)
    )
    body = client(srv).get("/api/staging/health").json()
    for leaked in ("asset_path", "stone_id", "principal_id", "started_at", "seq"):
        assert leaked not in body
    assert body["L0"] == 10**9 and body["state_version"] == 3


def test_upstream_failure_does_not_leak_internal_url(srv, monkeypatch):
    importlib.reload(srv)  # real _staging_request
    monkeypatch.setenv("DENT_STAGING_URL", "http://10.9.8.7:1")
    monkeypatch.setattr(srv, "_staging_base", lambda: "http://127.0.0.1:1")
    r = client(srv).get("/api/staging/stone")
    assert r.status_code == 502
    text = r.text
    assert "127.0.0.1" not in text and "10.9.8.7" not in text
    assert json.loads(text)["error"] == "staging unreachable"


def test_security_headers_and_csp(srv):
    r = client(srv).get("/")
    assert r.status_code == 200
    assert r.headers["X-Content-Type-Options"] == "nosniff"
    assert r.headers["Referrer-Policy"] == "no-referrer"
    csp = r.headers["Content-Security-Policy"]
    assert "default-src 'self'" in csp and "object-src 'none'" in csp
    assert "unsafe-inline" not in csp.split("style-src")[0]  # scripts never get unsafe-inline
    assert "sha256-" in csp  # the import map is allowed by hash
    html = (srv.STATIC / "index.html").read_text(encoding="utf-8")
    assert "unpkg.com" not in html  # no third-party script origins


def test_vendored_three_is_served(srv):
    c = client(srv)
    assert c.get("/vendor/three/three.module.js").status_code == 200
    assert c.get("/vendor/three/addons/controls/OrbitControls.js").status_code == 200
