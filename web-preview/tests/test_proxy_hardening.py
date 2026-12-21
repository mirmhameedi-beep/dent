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
    "DENT_CLIENT_IP_HEADER",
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


def test_recover_is_not_on_the_public_proxy(srv):
    """Staging recover stays internal. The preview proxy has no forward for it."""
    r = client(srv).post("/api/staging/recover", json={"stone_id": "00000000-0000-4000-8000-000000000001"})
    assert r.status_code == 404
    assert srv._calls == []


def test_proxy_wall_is_200_and_read_rate_limited(srv, monkeypatch):
    monkeypatch.setenv("DENT_PREVIEW_READ_BURST", "2")
    monkeypatch.setenv("DENT_PREVIEW_READ_PER_SEC", "0.001")
    c = client(srv)
    first = c.get("/api/staging/wall")
    assert first.status_code == 200
    assert first.json()["ok"] is True
    assert srv._calls == [("GET", "/staging/wall")]
    assert c.get("/api/staging/wall", params={"limit": 25}).status_code == 200
    assert srv._calls[-1] == ("GET", "/staging/wall?limit=25")
    limited = c.get("/api/staging/wall")
    assert limited.status_code == 429
    assert limited.json()["reason"] == "rate_limited"
    assert c.get("/api/wall").status_code == 404
    assert c.post("/api/staging/reset").status_code == 403
    assert c.post("/api/staging/recover", json={}).status_code == 404


def test_proxy_wall_rejects_malformed_limit_without_upstream(srv):
    c = client(srv)
    assert c.get("/api/staging/wall?limit=abc").status_code == 422
    assert c.get("/api/staging/wall?limit=-1").status_code == 422
    assert srv._calls == []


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
    body = {
        "u": 0.5,
        "v": 0.5,
        "w": 0.5,
        "tool_k": 1,
        "contributor_id": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
    }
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
    body = {
        "u": 0.5,
        "v": 0.5,
        "w": 0.5,
        "tool_k": 1,
        "contributor_id": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
    }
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
    body = {
        "u": 0.5,
        "v": 0.5,
        "w": 0.5,
        "tool_k": 1,
        "contributor_id": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
    }
    h1 = {"X-Forwarded-For": "1.1.1.1, 9.9.9.9"}  # attacker-supplied first hop is ignored
    h2 = {"X-Forwarded-For": "2.2.2.2, 8.8.8.8"}
    assert c.post("/api/staging/strike_aim", json=body, headers=h1).status_code == 200
    assert c.post("/api/staging/strike_aim", json=body, headers=h1).status_code == 429
    assert c.post("/api/staging/strike_aim", json=body, headers=h2).status_code == 200


def test_cdn_client_ip_header_gives_each_visitor_their_own_bucket(srv, monkeypatch):
    # Behind a CDN the last X-Forwarded-For hop is the CDN edge, shared by everyone.
    monkeypatch.setenv("DENT_TRUST_PROXY", "1")
    monkeypatch.setenv("DENT_CLIENT_IP_HEADER", "CF-Connecting-IP")
    monkeypatch.setenv("DENT_PREVIEW_STRIKE_BURST", "1")
    monkeypatch.setenv("DENT_PREVIEW_STRIKE_PER_SEC", "0.001")
    c = client(srv, "10.1.1.1")
    body = {
        "u": 0.5,
        "v": 0.5,
        "w": 0.5,
        "tool_k": 1,
        "contributor_id": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
    }

    def post(visitor):
        return c.post(
            "/api/staging/strike_aim", json=body,
            headers={"X-Forwarded-For": f"{visitor}, 172.70.0.1", "CF-Connecting-IP": visitor},
        ).status_code

    assert post("1.1.1.1") == 200
    assert post("1.1.1.1") == 429  # same visitor is limited
    assert post("2.2.2.2") == 200  # another visitor behind the same edge is not


def test_cdn_header_is_ignored_unless_proxy_trusted_and_must_be_an_ip(srv, monkeypatch):
    monkeypatch.setenv("DENT_CLIENT_IP_HEADER", "cf-connecting-ip")
    monkeypatch.setenv("DENT_PREVIEW_STRIKE_BURST", "1")
    monkeypatch.setenv("DENT_PREVIEW_STRIKE_PER_SEC", "0.001")
    body = {
        "u": 0.5,
        "v": 0.5,
        "w": 0.5,
        "tool_k": 1,
        "contributor_id": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
    }
    c = client(srv)
    forged = lambda ip: {"cf-connecting-ip": ip}  # noqa: E731
    # Not trusted: a forged header changes nothing, the second request is still limited.
    assert c.post("/api/staging/strike_aim", json=body, headers=forged("3.3.3.3")).status_code == 200
    assert c.post("/api/staging/strike_aim", json=body, headers=forged("4.4.4.4")).status_code == 429
    # Trusted, but junk values cannot mint endless buckets: they all fall back to one key.
    monkeypatch.setenv("DENT_TRUST_PROXY", "1")
    c2 = client(srv, "10.9.9.9")
    assert c2.post("/api/staging/strike_aim", json=body, headers=forged("junk-1")).status_code == 200
    assert c2.post("/api/staging/strike_aim", json=body, headers=forged("junk-2")).status_code == 429


def _counting_upstream(srv, monkeypatch, make):
    """Replace the staging call with `make(path)` and count how often the proxy really asks."""
    calls = []

    def fake(method, path, body=None, content_type=None):
        calls.append((method, path))
        return make(method, path)

    monkeypatch.setattr(srv, "_staging_request", fake)
    return calls


def test_viewers_share_one_upstream_delta_answer(srv, monkeypatch):
    from fastapi.responses import Response

    calls = _counting_upstream(srv, monkeypatch, lambda m, p: Response(status_code=204))
    c = client(srv)
    for _ in range(10):
        assert c.get("/api/staging/delta", params={"since": 4, "epoch": "ab"}).status_code == 204
    assert len(calls) == 1  # ten polls, one staging round trip
    c.get("/api/staging/delta", params={"since": 5, "epoch": "ab"})  # a different question is asked
    assert len(calls) == 2


def test_viewers_share_one_upstream_wall_answer(srv, monkeypatch):
    from fastapi.responses import JSONResponse

    body = {
        "ok": True,
        "limit": 50,
        "contributor_count": 1,
        "unattributed_strikes": 0,
        "entries": [
            {
                "public_id": "a1b2c3d4",
                "strike_count": 3,
                "dent_count": 3,
                "last_contribution_at": "2026-12-21T00:00:00Z",
            }
        ],
    }
    calls = _counting_upstream(srv, monkeypatch, lambda m, p: JSONResponse(body))
    c = client(srv)
    answers = [c.get("/api/staging/wall").json() for _ in range(6)]
    assert len(calls) == 1
    assert calls[0] == ("GET", "/staging/wall")
    assert all(a["entries"][0]["public_id"] == "a1b2c3d4" for a in answers)
    limited = c.get("/api/staging/wall", params={"limit": "10"})
    assert limited.status_code == 200
    assert ("GET", "/staging/wall?limit=10") in calls
    assert c.get("/api/staging/wall", params={"limit": "nope"}).status_code == 422


def test_viewers_share_one_upstream_marks_answer(srv, monkeypatch):
    from fastapi.responses import JSONResponse

    body = {"ok": True, "epoch": "ab", "version": 3, "marks": [{"x": 1.0, "y": 2.0, "z": 3.0, "rd": 0.4}]}
    calls = _counting_upstream(srv, monkeypatch, lambda m, p: JSONResponse(body))
    c = client(srv)
    answers = [c.get("/api/staging/marks").json() for _ in range(8)]
    assert len(calls) == 1
    assert all(a["marks"] == body["marks"] for a in answers)


def test_strike_and_reset_drop_the_shared_answers(srv, monkeypatch):
    from fastapi.responses import Response

    calls = _counting_upstream(srv, monkeypatch, lambda m, p: Response(status_code=204))
    c = client(srv)
    delta = lambda: c.get("/api/staging/delta", params={"since": 1, "epoch": "ab"})  # noqa: E731
    delta(); delta()
    assert len(calls) == 1
    c.post(
        "/api/staging/strike_aim",
        json={
            "u": 0.5,
            "v": 0.5,
            "w": 0.5,
            "tool_k": 1,
            "contributor_id": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
        },
    )
    delta()  # the striker must never be answered from before its own strike
    assert [p for m, p in calls if m == "GET"].__len__() == 2
    monkeypatch.setenv("DENT_PREVIEW_ADMIN_TOKEN", "t0ken")
    assert c.post("/api/staging/reset", json={}, headers={"X-Dent-Admin-Token": "t0ken"}).status_code == 204
    delta()
    assert [p for m, p in calls if m == "GET"].__len__() == 3


def test_shared_answers_expire_and_errors_are_not_kept(srv, monkeypatch):
    from fastapi.responses import JSONResponse, Response

    calls = _counting_upstream(srv, monkeypatch, lambda m, p: JSONResponse({"ok": False}, status_code=502))
    c = client(srv)
    for _ in range(3):
        assert c.get("/api/staging/delta", params={"since": 1, "epoch": "ab"}).status_code == 502
    assert len(calls) == 3  # an outage is never served from memory
    calls.clear()
    monkeypatch.setattr(srv, "_staging_request", lambda *a, **k: (calls.append(1), Response(status_code=204))[1])
    srv._READS.ttl = 0.0  # everything is stale immediately
    for _ in range(3):
        c.get("/api/staging/delta", params={"since": 1, "epoch": "ab"})
    assert len(calls) == 3


def test_a_request_that_started_before_a_strike_is_not_kept(srv):
    from fastapi.responses import Response

    reads = srv._SharedReads()
    calls = []

    def upstream():
        calls.append(1)
        reads.invalidate()  # a strike lands while this answer is being fetched
        return Response(status_code=204)

    reads.fetch(("delta", "1", "ab"), upstream)
    reads.fetch(("delta", "1", "ab"), upstream)
    assert len(calls) == 2  # the pre-strike answer was not stored


def test_full_density_is_gzipped_once_not_per_viewer(srv, monkeypatch):
    import gzip as _gzip
    import os as _os

    from fastapi.responses import Response

    raw = _os.urandom(2000) + bytes(1_500_000)  # compressible, like the real volume
    calls = _counting_upstream(
        srv, monkeypatch,
        lambda m, p: Response(content=raw, media_type="application/octet-stream", headers={"X-Dent-State-Version": "7"}),
    )
    compressions = []
    real = _gzip.compress
    monkeypatch.setattr(srv.gzip, "compress", lambda b, *a, **k: (compressions.append(1), real(b, *a, **k))[1])
    c = client(srv)
    sizes = []
    for _ in range(5):
        r = c.get("/api/staging/density")  # httpx asks for gzip and decodes it
        assert r.status_code == 200 and r.content == raw and r.headers["X-Dent-State-Version"] == "7"
        assert r.headers["Content-Encoding"] == "gzip"
        sizes.append(int(r.headers["content-length"]))
    assert max(sizes) < len(raw) / 50
    assert len(calls) == 1 and len(compressions) == 1
    plain = c.get("/api/staging/density", headers={"Accept-Encoding": "identity"})
    assert plain.content == raw and "content-encoding" not in plain.headers  # no gzip, no gzip


def test_shared_answers_do_not_bypass_rate_limits(srv, monkeypatch):
    from fastapi.responses import Response

    monkeypatch.setenv("DENT_PREVIEW_READ_BURST", "2")
    monkeypatch.setenv("DENT_PREVIEW_READ_PER_SEC", "0.001")
    calls = _counting_upstream(srv, monkeypatch, lambda m, p: Response(status_code=204))
    c = client(srv)
    codes = [c.get("/api/staging/delta", params={"since": 1, "epoch": "ab"}).status_code for _ in range(4)]
    assert codes == [204, 204, 429, 429] and len(calls) == 1


def test_oversized_strike_body_rejected(srv):
    c = client(srv)
    big = {
        "u": 0.5,
        "v": 0.5,
        "w": 0.5,
        "tool_k": 1,
        "contributor_id": "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa",
        "pad": "x" * 10_000,
    }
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
    assert c.get("/vendor/three/three.module.min.js?v=0.170.0").status_code == 200
    assert c.get("/vendor/three/addons/controls/OrbitControls.js").status_code == 200

# ---------------------------------------------------------------------------
# Egress budget: compression, caching, first-load size
# ---------------------------------------------------------------------------

MESH = ROOT / "static" / "mesh"
FIRST_LOAD_BUDGET_BYTES = 10 * 1024 * 1024  # wire bytes for a cold first load (excl. live density); colour+normal volumes measured 8.9 MB


def test_big_binary_is_gzipped_and_roundtrips(srv):
    import gzip

    c = client(srv)
    raw = (MESH / "dent_color_rgba8.bin").read_bytes()
    r = c.get("/mesh/dent_color_rgba8.bin", headers={"Accept-Encoding": "gzip"})
    assert r.status_code == 200
    assert r.headers["content-encoding"] == "gzip"
    assert r.headers["vary"] == "Accept-Encoding"
    assert r.num_bytes_downloaded < len(raw) / 5  # 27 MB -> ~3 MB on the wire
    assert r.content == raw  # httpx decoded it: identical bytes

    plain = c.get("/mesh/dent_color_rgba8.bin", headers={"Accept-Encoding": "identity"})
    assert "content-encoding" not in plain.headers
    assert plain.content == raw
    assert gzip.decompress(gzip.compress(raw[:1000])) == raw[:1000]


def test_mesh_etag_304_and_cache_policy(srv):
    c = client(srv)
    h = {"Accept-Encoding": "gzip"}
    first = c.get("/mesh/volume_meta.json", headers=h)
    assert first.status_code == 200
    assert first.headers["cache-control"] == "no-cache"  # no ?v -> revalidate
    etag = first.headers["etag"]
    again = c.get("/mesh/volume_meta.json", headers={**h, "If-None-Match": etag})
    assert again.status_code == 304
    assert again.num_bytes_downloaded == 0
    pinned = c.get("/mesh/volume_meta.json?v=abc", headers=h)
    assert pinned.headers["cache-control"] == "public, max-age=31536000, immutable"


def test_mesh_rejects_traversal_and_missing(srv):
    c = client(srv)
    assert c.get("/mesh/nope.bin").status_code == 404
    assert c.get("/mesh/..%2fserver.py").status_code == 404
    assert c.get("/mesh/%2e%2e").status_code == 404
    assert c.get("/mesh/").status_code in (404, 405)


def test_text_assets_gzipped_with_revalidation(srv):
    c = client(srv)
    for path in ("/", "/js/viewer.js", "/css/style.css"):
        r = c.get(path, headers={"Accept-Encoding": "gzip"})
        if r.status_code == 404:  # css name may differ; the others must exist
            assert path == "/css/style.css"
            continue
        assert r.headers["content-encoding"] == "gzip", path
        assert r.headers["cache-control"] == "no-cache", path
        assert r.num_bytes_downloaded < len(r.content), path
    v = c.get("/vendor/three/three.module.min.js?v=0.170.0", headers={"Accept-Encoding": "gzip"})
    assert v.headers["cache-control"] == "public, max-age=31536000, immutable"
    assert v.num_bytes_downloaded < 250_000  # 675 KB minified -> ~170 KB gzipped


def test_preview_meta_publishes_content_hashes(srv):
    r = client(srv).get("/api/preview-meta")
    assert r.status_code == 200
    assets = r.json()["assets"]
    assert set(assets) == {"color", "normal", "detail"}
    for v in assets.values():
        assert v is None or (len(v) == 12 and int(v, 16) >= 0)
    # the hash is the real content hash (so the URL changes iff the bytes change)
    import hashlib

    assert assets["color"] == hashlib.sha256((MESH / "dent_color_rgba8.bin").read_bytes()).hexdigest()[:12]
    assert assets["normal"] == hashlib.sha256((MESH / "dent_normal_rgba8.bin").read_bytes()).hexdigest()[:12]


def test_cold_first_load_stays_inside_budget(srv):
    """Everything a first-time visitor downloads before the live density. Guards regressions
    such as an unminified three, a lost gzip, or a new large asset on the critical path."""
    c = client(srv)
    meta = c.get("/api/preview-meta").json()
    ver = meta["assets"]
    urls = [
        "/",
        "/js/viewer.js?v=x",
        "/js/strikefx.js",
        "/vendor/three/three.module.min.js?v=0.170.0",
        "/vendor/three/addons/controls/OrbitControls.js",
        "/fonts/ibm-plex-sans-400-500-latin.woff2?v=1",
        "/fonts/cormorant-garamond-600-latin.woff2?v=1",
        "/mesh/volume_meta.json",
        "/mesh/color_meta.json",
        "/mesh/normal_meta.json",
        f"/mesh/dent_color_rgba8.bin?v={ver['color']}",
        f"/mesh/dent_normal_rgba8.bin?v={ver['normal']}",
    ]
    total = 0
    for u in urls:
        r = c.get(u, headers={"Accept-Encoding": "gzip"})
        assert r.status_code == 200, u
        total += r.num_bytes_downloaded
    assert total < FIRST_LOAD_BUDGET_BYTES, f"first load is {total / 1e6:.1f} MB"

def test_delta_route_validates_query_and_only_forwards_clean_values(srv):
    c = client(srv)
    for bad in ("since=1", "epoch=ab", "since=-1&epoch=ab", "since=1&epoch=AB", "since=1&epoch=../x",
                "since=1%0a&epoch=ab", "since=1&epoch=" + "a" * 33, "since=" + "9" * 16 + "&epoch=ab"):
        assert c.get(f"/api/staging/delta?{bad}").status_code == 422, bad
    assert srv._calls == []  # nothing malformed ever reached staging
    assert c.get("/api/staging/delta?since=12&epoch=0a1b2c3d4").status_code == 200
    assert srv._calls == [("GET", "/staging/delta?since=12&epoch=0a1b2c3d4")]

def test_fonts_are_self_hosted_and_cached_forever(srv):
    import re

    c = client(srv)
    html = c.get("/").text
    css = c.get("/css/preview.css").text
    # No third-party origin anywhere a browser would fetch from.
    for text in (html, css):
        assert not re.search(r"https?://(?!www\.w3\.org)", text), "external URL in page assets"
    csp = c.get("/").headers["content-security-policy"]
    assert "style-src 'self';" in csp and "font-src 'self';" in csp
    assert "googleapis" not in csp and "gstatic" not in csp
    # Every font the CSS points at exists, is a real woff2 and is cached immutably.
    urls = re.findall(r'url\("(/fonts/[^"]+)"\)', css)
    assert len(urls) == 2
    for u in urls:
        r = c.get(u)
        assert r.status_code == 200 and r.content[:4] == b"wOF2", u
        # nosniff + a wrong type (e.g. text/plain) makes browsers reject the font.
        assert r.headers["content-type"].split(";")[0] == "font/woff2", u
        assert r.headers["cache-control"] == "public, max-age=31536000, immutable"
        assert "content-encoding" not in r.headers  # already compressed; no double work

def test_preview_meta_makes_a_single_upstream_call(srv, monkeypatch):
    seen: list[str] = []

    def fake_json(path):
        seen.append(path)
        return {"ok": True, "production": False, "mode": "staging_in_memory", "postgres": False,
                "state_version": 7, "life_remaining": 123, "tools": [1, 100, 1000]}

    monkeypatch.setattr(srv, "_staging_json", fake_json)
    body = client(srv).get("/api/preview-meta").json()
    assert seen == ["/staging/health"]  # /staging/stone would recompute the fingerprint and flood fill
    assert body["life_remaining"] == 123 and body["staging_state_version"] == 7
    assert body["strikes_enabled"] is True

def test_poll_interval_is_server_controlled_and_clamped(srv, monkeypatch):
    def poll():
        return client(srv).get("/api/preview-meta").json()["poll_ms"]

    monkeypatch.delenv("DENT_PREVIEW_POLL_MS", raising=False)
    assert poll() == 4000
    monkeypatch.setenv("DENT_PREVIEW_POLL_MS", "0")
    assert poll() == 0  # off
    monkeypatch.setenv("DENT_PREVIEW_POLL_MS", "5")
    assert poll() == 1000  # a typo cannot become a request flood
    monkeypatch.setenv("DENT_PREVIEW_POLL_MS", "9999999")
    assert poll() == 60000
    monkeypatch.setenv("DENT_PREVIEW_POLL_MS", "junk")
    assert poll() == 4000
