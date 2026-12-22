#!/usr/bin/env python3
"""Isolated preview server for the physical rock viewer.

Serves the density-volume raymarch preview and proxies staging strike routes
so the browser can hit durable staging on the same origin. No production DB.

Hardening (all opt-out-safe by default; see README "Hardening"):
  * /api/staging/reset is not public. It needs DENT_PREVIEW_ADMIN_TOKEN
    (header X-Dent-Admin-Token), or DENT_PREVIEW_PUBLIC_RESET=1, or a direct
    loopback request (local dev).
  * Per-client token-bucket rate limits on strikes, density and reset.
  * Request bodies are size-capped; upstream errors never leak internal URLs.
  * /api/staging/health is a whitelisted projection (no filesystem paths/ids).
  * Security headers incl. a CSP (inline import map allowed by hash only).

Egress (see README "Egress budget"):
  * Big binary assets under /mesh are gzipped once per file version and served from memory
    (the 28 MB colour volume goes out as ~3 MB; the normal volume as ~5.6 MB); text and API responses are gzipped on the fly.
  * Content-addressed URLs (?v=...) are cached as immutable, everything else revalidates (ETag).
"""
from __future__ import annotations

import base64
import gzip
import hashlib
import hmac
import ipaddress
import json
import logging
import mimetypes
import os
import re
import threading
import time
import urllib.error
import urllib.request
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

mimetypes.add_type("model/gltf-binary", ".glb")
mimetypes.add_type("application/javascript", ".js")
mimetypes.add_type("text/css", ".css")
# Explicit: with `X-Content-Type-Options: nosniff` a wrong type (some hosts map woff2 to text/plain)
# makes the browser refuse the font.
mimetypes.add_type("font/woff2", ".woff2")
mimetypes.add_type("application/octet-stream", ".bin")

log = logging.getLogger("dent.preview")

ROOT = Path(__file__).resolve().parent
STATIC = ROOT / "static"
MESH_DIR = STATIC / "mesh"

@asynccontextmanager
async def _lifespan(_app: FastAPI):
    # Pre-compress the big assets in the background so the first visitor does not pay for it.
    threading.Thread(target=_warm_assets, name="asset-warm", daemon=True).start()
    yield


app = FastAPI(
    title="Dent Physical Rock Preview",
    lifespan=_lifespan,
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)

# ----------------------------------------------------------------------------
# Config helpers (read per request so tests and operators can change env live)
# ----------------------------------------------------------------------------

_TRUE = {"1", "true", "yes", "on"}


def _env_flag(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in _TRUE


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ.get(name, "").strip() or default)
    except ValueError:
        return default


MAX_STRIKE_BODY = 4096
MAX_RESET_BODY = 1024


def _poll_ms() -> int:
    """Base interval for live updates (DENT_PREVIEW_POLL_MS, default 4000; 0 disables).

    Clamped to 1 s..60 s so a typo cannot turn every open tab into a request flood.
    """
    ms = int(_env_float("DENT_PREVIEW_POLL_MS", 4000))
    return 0 if ms <= 0 else max(1000, min(ms, 60000))


def _staging_base() -> str:
    return os.environ.get("DENT_STAGING_URL", "http://127.0.0.1:8090").rstrip("/")


def _staging_headers(content_type: str | None = None) -> dict[str, str]:
    headers = {"Accept": "*/*"}
    if content_type:
        headers["Content-Type"] = content_type
    token = os.environ.get("DENT_STAGING_TOKEN", "").strip()
    if token:
        headers["X-Dent-Staging-Token"] = token
    return headers


# ----------------------------------------------------------------------------
# Client identity, rate limiting, reset policy
# ----------------------------------------------------------------------------


def _client_key(request: Request) -> str:
    """Best-effort client identity for rate limiting.

    Behind a trusted reverse proxy (Render, historically Railway) set DENT_TRUST_PROXY=1 to key on the
    last X-Forwarded-For hop (the one our own proxy appended). Otherwise key on
    the socket peer, so a client cannot dodge limits by forging the header.

    Behind a CDN that appends its own hop (Cloudflare), the last hop is the CDN edge and every
    visitor would share a bucket. Name the header the CDN sets (DENT_CLIENT_IP_HEADER, for example
    cf-connecting-ip) and that one is used instead. Only do this when the origin accepts traffic
    from the CDN alone, otherwise a client could set the header itself. The value must parse as
    an IP address; anything else falls back to the last forwarded hop.
    """
    if _env_flag("DENT_TRUST_PROXY"):
        header = os.environ.get("DENT_CLIENT_IP_HEADER", "").strip().lower()
        if header:
            candidate = request.headers.get(header, "").strip()
            try:
                return str(ipaddress.ip_address(candidate))
            except ValueError:
                pass
        xff = request.headers.get("x-forwarded-for", "")
        if xff:
            return xff.split(",")[-1].strip() or "unknown"
    return request.client.host if request.client else "unknown"


class _Bucket:
    __slots__ = ("tokens", "stamp")

    def __init__(self, tokens: float, stamp: float) -> None:
        self.tokens = tokens
        self.stamp = stamp


class RateLimiter:
    """Token buckets keyed by (client, route). Thread-safe, bounded memory."""

    MAX_KEYS = 4096

    def __init__(self) -> None:
        self._buckets: dict[tuple[str, str], _Bucket] = {}
        self._lock = threading.Lock()

    def allow(self, client: str, route: str, burst: float, per_sec: float) -> float:
        """Return 0.0 if allowed, else seconds until a token is available."""
        now = time.monotonic()
        key = (client, route)
        with self._lock:
            b = self._buckets.get(key)
            if b is None:
                if len(self._buckets) >= self.MAX_KEYS:
                    self._evict(now)
                b = self._buckets[key] = _Bucket(burst, now)
            b.tokens = min(burst, b.tokens + (now - b.stamp) * per_sec)
            b.stamp = now
            if b.tokens >= 1.0:
                b.tokens -= 1.0
                return 0.0
            return (1.0 - b.tokens) / per_sec if per_sec > 0 else 60.0

    def _evict(self, now: float) -> None:
        # Drop idle buckets first (they are full again anyway), else the oldest half.
        idle = [k for k, b in self._buckets.items() if now - b.stamp > 120.0]
        for k in idle:
            del self._buckets[k]
        if len(self._buckets) >= self.MAX_KEYS:
            for k, _ in sorted(self._buckets.items(), key=lambda kv: kv[1].stamp)[: self.MAX_KEYS // 2]:
                del self._buckets[k]

    def clear(self) -> None:
        with self._lock:
            self._buckets.clear()


_limiter = RateLimiter()

# route -> (env prefix, default burst, default refill per second)
_LIMITS = {
    "strike": ("DENT_PREVIEW_STRIKE", 20.0, 8.0),
    # The viewer refetches the 1.5 MB volume after every strike, so this tracks the strike rate.
    "density": ("DENT_PREVIEW_DENSITY", 30.0, 8.0),
    "read": ("DENT_PREVIEW_READ", 40.0, 10.0),
    "reset": ("DENT_PREVIEW_RESET", 3.0, 0.05),
}


def _rate_limited(request: Request, route: str) -> JSONResponse | None:
    prefix, burst, per_sec = _LIMITS[route]
    burst = _env_float(f"{prefix}_BURST", burst)
    per_sec = _env_float(f"{prefix}_PER_SEC", per_sec)
    if burst <= 0:  # explicit off switch: DENT_PREVIEW_<ROUTE>_BURST=0 disables limiting
        return None
    wait = _limiter.allow(_client_key(request), route, burst, per_sec)
    if wait <= 0.0:
        return None
    retry = max(1, int(wait + 0.999))
    return JSONResponse(
        {"ok": False, "reason": "rate_limited", "retry_after": retry},
        status_code=429,
        headers={"Retry-After": str(retry), "Cache-Control": "no-store"},
    )


def _is_direct_loopback(request: Request) -> bool:
    if request.headers.get("x-forwarded-for") or request.headers.get("forwarded"):
        return False  # came through a proxy: the socket peer is not the real client
    host = request.client.host if request.client else ""
    return host in {"127.0.0.1", "::1", "localhost"}


def _reset_policy(request: Request) -> tuple[bool, str]:
    """(allowed, reason). Reset can wipe a durable stone, so it is not public by default."""
    admin = os.environ.get("DENT_PREVIEW_ADMIN_TOKEN", "").strip()
    if admin:
        supplied = request.headers.get("x-dent-admin-token", "")
        if supplied and hmac.compare_digest(supplied.encode(), admin.encode()):
            return True, "admin_token"
        return False, "admin_token_required"
    if _env_flag("DENT_PREVIEW_PUBLIC_RESET"):
        return True, "public_reset_enabled"
    if _is_direct_loopback(request):
        return True, "local_dev"
    return False, "reset_disabled"


def _reset_visible_to_page(request: Request) -> bool:
    """Whether the page may show the Restore button (it cannot send an admin token)."""
    if os.environ.get("DENT_PREVIEW_ADMIN_TOKEN", "").strip():
        return False
    allowed, _ = _reset_policy(request)
    return allowed


async def _read_capped(request: Request, limit: int) -> bytes | None:
    """Read the body, or None if it exceeds `limit` (never buffers more than limit+chunk)."""
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > limit:
        return None
    chunks: list[bytes] = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > limit:
            return None
        chunks.append(chunk)
    return b"".join(chunks)


def _too_large() -> JSONResponse:
    return JSONResponse({"ok": False, "reason": "payload_too_large"}, status_code=413)


# ----------------------------------------------------------------------------
# Upstream (staging) calls
# ----------------------------------------------------------------------------


def _staging_request(method: str, path: str, body: bytes | None = None, content_type: str | None = None):
    url = f"{_staging_base()}{path}"
    req = urllib.request.Request(
        url,
        data=body if body else None,
        headers=_staging_headers(content_type),
        method=method,
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            data = resp.read()
            media = resp.headers.get_content_type() if resp.headers else "application/octet-stream"
            out_headers = {}
            for key in (
                "X-Dent-Grid-L",
                "X-Dent-State-Version",
                "X-Dent-Epoch",
                "X-Dent-Delta-Count",
                "X-Dent-Life-Remaining",
                "Cache-Control",
            ):
                val = resp.headers.get(key)
                if val:
                    out_headers[key] = val
            return Response(content=data, status_code=resp.status, media_type=media, headers=out_headers)
    except urllib.error.HTTPError as exc:
        data = exc.read()
        media = exc.headers.get_content_type() if exc.headers else "application/json"
        return Response(content=data, status_code=exc.code, media_type=media)
    except Exception as exc:  # noqa: BLE001 - never leak internal addresses to the client
        log.warning("staging upstream %s %s failed: %s", method, path, exc)
        return JSONResponse(
            {"ok": False, "error": "staging unreachable"},
            status_code=502,
        )


def _staging_json(path: str) -> dict | None:
    url = f"{_staging_base()}{path}"
    req = urllib.request.Request(url, headers=_staging_headers(), method="GET")
    try:
        with urllib.request.urlopen(req, timeout=3) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except Exception:
        return None


class _SharedReads:
    """One upstream answer shared by every viewer asking the same thing within a moment.

    Many viewers poll the same delta (same since/epoch) and, after a reset or restart, all fetch the
    same full density. Without this, each of them costs a staging round trip, and each full density
    is gzipped again (1.5 MB) per viewer. Entries live `ttl` seconds, are dropped by any strike or
    reset passing through this proxy, are bounded in bytes, and are never filled from a request that
    started before the last invalidation. 5xx answers are never kept. A viewer that gets a slightly
    old answer just catches up on its next poll.
    """

    def __init__(self, ttl: float = 1.0, max_bytes: int = 16_000_000) -> None:
        self.ttl = ttl
        self.max_bytes = max_bytes
        self._lock = threading.Lock()
        self._entries: dict[tuple, dict] = {}
        self._key_locks: dict[tuple, threading.Lock] = {}
        self._gen = 0
        self.upstream_calls = 0  # for tests and logging

    def invalidate(self) -> None:
        with self._lock:
            self._gen += 1
            self._entries.clear()
            self._key_locks.clear()

    def _fresh(self, key: tuple):
        entry = self._entries.get(key)
        if entry and time.monotonic() - entry["at"] < self.ttl:
            return entry
        return None

    def fetch(self, key: tuple, upstream) -> dict:
        """Return {"status", "body", "media", "headers", "gz"} for key, calling upstream() on a miss."""
        with self._lock:
            hit = self._fresh(key)
            if hit:
                return hit
            gen = self._gen
            key_lock = self._key_locks.setdefault(key, threading.Lock())
        with key_lock:  # concurrent identical requests wait for one upstream call
            with self._lock:
                hit = self._fresh(key)
                if hit:
                    return hit
            self.upstream_calls += 1
            resp = upstream()
            entry = {
                "at": time.monotonic(),
                "status": resp.status_code,
                "body": bytes(resp.body),
                "media": resp.media_type,
                "headers": {
                    k: v for k, v in resp.headers.items() if k.lower() not in {"content-length", "content-type"}
                },
                "gz": None,
            }
            with self._lock:
                if resp.status_code < 500 and gen == self._gen:
                    if sum(len(e["body"]) for e in self._entries.values()) + len(entry["body"]) > self.max_bytes:
                        self._entries.clear()
                    self._entries[key] = entry
            return entry


_READS = _SharedReads()


def _shared_response(entry: dict, accept_gzip: bool, compress: bool = False) -> Response:
    headers = dict(entry["headers"])
    body = entry["body"]
    if compress and accept_gzip and entry["status"] == 200 and len(body) >= _GZIP_MIN_BYTES:
        if entry["gz"] is None:
            entry["gz"] = gzip.compress(body, 5, mtime=0)  # once per entry, not once per viewer
        body = entry["gz"]
        headers["Content-Encoding"] = "gzip"
        headers["Vary"] = "Accept-Encoding"
    return Response(content=body, status_code=entry["status"], media_type=entry["media"], headers=headers)


# Public projection of /staging/health: no asset path, stone/principal ids, uptime.
_HEALTH_PUBLIC = (
    "ok",
    "mode",
    "production",
    "postgres",
    "asset_fingerprint",
    "expected_fingerprint",
    "L0",
    "tools",
    "auth_required",
    "durable_reset_allowed",
    "state_version",
    "life_remaining",
)


# ----------------------------------------------------------------------------
# Delivery: compressed big assets, content-addressed caching
# ----------------------------------------------------------------------------

_CACHE_IMMUTABLE = "public, max-age=31536000, immutable"
_CACHE_REVALIDATE = "no-cache"  # cache it, but check the ETag every time (304 = a few hundred bytes)
_GZ_SUFFIXES = {".bin", ".json"}  # big or text assets under /mesh that compress very well
_COMPRESSIBLE_TYPES = {
    "text/html",
    "text/css",
    "text/javascript",
    "application/javascript",
    "application/json",
    "image/svg+xml",
}
_GZIP_MIN_BYTES = 512

_asset_lock = threading.Lock()
# path -> ((mtime_ns, size), sha256 hex, gzip bytes | None)
_asset_cache: dict[str, tuple[tuple[int, int], str, bytes | None]] = {}


def _asset_info(path: Path, want_gz: bool) -> tuple[str, bytes | None]:
    """(sha256, gzip bytes). Computed once per file version, then served from memory."""
    st = path.stat()
    key = (st.st_mtime_ns, st.st_size)
    with _asset_lock:
        hit = _asset_cache.get(str(path))
        if hit and hit[0] == key and (hit[2] is not None or not want_gz):
            return hit[1], hit[2]
        raw = path.read_bytes()
        sha = hashlib.sha256(raw).hexdigest()
        gz = gzip.compress(raw, 6, mtime=0) if want_gz else (hit[2] if hit and hit[0] == key else None)
        _asset_cache[str(path)] = (key, sha, gz)
        return sha, gz


def _asset_version(name: str) -> str | None:
    """Short content hash used as ?v= so the URL changes exactly when the bytes do."""
    path = MESH_DIR / name
    if not path.is_file():
        return None
    return _asset_info(path, want_gz=False)[0][:12]


def _warm_assets() -> None:
    """Pre-compress the big assets so the first visitor does not pay for it."""
    try:
        for path in sorted(MESH_DIR.iterdir()):
            if path.is_file() and path.suffix.lower() in _GZ_SUFFIXES:
                _asset_info(path, want_gz=True)
    except Exception as exc:  # noqa: BLE001 - warm-up is best effort
        log.warning("asset warm-up failed: %s", exc)


def _cache_policy(request: Request) -> str:
    return _CACHE_IMMUTABLE if "v" in request.query_params else _CACHE_REVALIDATE


def _etag_matches(request: Request, etag: str) -> bool:
    header = request.headers.get("if-none-match", "")
    return bool(header) and etag in {t.strip().removeprefix("W/") for t in header.split(",")}


@app.api_route("/mesh/{name}", methods=["GET", "HEAD"])
def mesh_file(name: str, request: Request):
    """Serve /mesh assets. Replaces a plain StaticFiles mount so big files can go out gzipped."""
    root = MESH_DIR.resolve()
    path = (MESH_DIR / name)
    if name in {".", ".."} or not path.is_file() or path.resolve().parent != root:
        return JSONResponse({"ok": False, "error": "not found"}, status_code=404)
    cache = _cache_policy(request)
    if path.suffix.lower() in _GZ_SUFFIXES and "gzip" in request.headers.get("accept-encoding", "").lower():
        sha, gz = _asset_info(path, want_gz=True)
        etag = f'"{sha[:32]}-gz"'
        headers = {"ETag": etag, "Cache-Control": cache, "Vary": "Accept-Encoding"}
        if _etag_matches(request, etag):
            return Response(status_code=304, headers=headers)
        media = "application/json" if path.suffix.lower() == ".json" else "application/octet-stream"
        return Response(
            content=gz, media_type=media, headers={**headers, "Content-Encoding": "gzip"}
        )
    resp = FileResponse(path)
    resp.headers["Cache-Control"] = cache
    resp.headers["Vary"] = "Accept-Encoding"
    return resp


# ----------------------------------------------------------------------------
# Routes
# ----------------------------------------------------------------------------


@app.get("/api/preview-meta")
def preview_meta(request: Request):
    limited = _rate_limited(request, "read")
    if limited:
        return limited
    identity = MESH_DIR / "asset_identity.json"
    if not identity.exists():
        return JSONResponse(
            {"ok": False, "error": "Assets not generated. Run generate_mesh.py first."},
            status_code=503,
        )
    data = json.loads(identity.read_text(encoding="utf-8"))
    # One upstream call: /staging/health already carries life_remaining and state_version.
    # (/staging/stone also recomputes the full physical fingerprint after each strike.)
    health = _staging_json("/staging/health")
    # Pre-cutover staging refuses production. Wave 7 authorised production
    # enables strikes only when cutover_authorised is truthy on the durable path.
    production = bool(health and health.get("production"))
    cutover_ok = bool(health and health.get("cutover_authorised"))
    strikes_enabled = bool(
        health
        and health.get("ok")
        and ((not production) or cutover_ok)
    )
    life_remaining = data.get("life_remaining")
    if health and "life_remaining" in health:
        life_remaining = health["life_remaining"]
    return {
        "ok": True,
        "read_only": not strikes_enabled,
        "strikes_enabled": strikes_enabled,
        "label": "Physical Rock Preview",
        "L0_lifetime": data.get("L0_lifetime"),
        "life_remaining": life_remaining,
        "physical_fingerprint_sha256": data.get("physical_fingerprint_sha256"),
        "asset_status": data.get("asset_status"),
        "display_method": data.get("display_method"),
        "volume_iso_level": data.get("volume_iso_level"),
        "triangle_count": data.get("triangle_count"),
        "staging_mode": health.get("mode") if health else None,
        "staging_durable": bool(health and health.get("postgres")),
        "staging_state_version": (health or {}).get("state_version"),
        "durable_reset_allowed": bool(health and health.get("durable_reset_allowed")),
        "reset_allowed": _reset_visible_to_page(request),
        "tools": (health or {}).get("tools") or [1, 100, 1000],
        # How often an open, visible tab checks for other people's strikes (0 = never). The viewer
        # backs off while nothing changes; an unchanged check is a ~0.3 KB 204.
        "poll_ms": _poll_ms(),
        # Content hashes: the page requests big assets as ?v=<hash>, so they are cached forever
        # and re-downloaded only when the bytes actually change.
        "assets": {
            "color": _asset_version("dent_color_rgba8.bin"),
            "normal": _asset_version("dent_normal_rgba8.bin"),
            "detail": _asset_version("detail.png"),
        },
    }


@app.get("/api/staging/health")
def proxy_health(request: Request):
    limited = _rate_limited(request, "read")
    if limited:
        return limited
    resp = _staging_request("GET", "/staging/health")
    if resp.status_code != 200:
        return resp
    try:
        body = json.loads(resp.body)
    except ValueError:
        return JSONResponse({"ok": False, "error": "staging unreachable"}, status_code=502)
    return JSONResponse({k: body[k] for k in _HEALTH_PUBLIC if k in body}, headers={"Cache-Control": "no-store"})


@app.get("/api/staging/stone")
def proxy_stone(request: Request):
    limited = _rate_limited(request, "read")
    if limited:
        return limited
    return _staging_request("GET", "/staging/stone")


@app.get("/api/staging/density")
def proxy_density(request: Request):
    limited = _rate_limited(request, "density")
    if limited:
        return limited
    entry = _READS.fetch(("density",), lambda: _staging_request("GET", "/staging/density"))
    return _shared_response(entry, "gzip" in request.headers.get("accept-encoding", "").lower(), compress=True)


_DELTA_SINCE_RE = re.compile(r"^[0-9]{1,15}$")
_DELTA_EPOCH_RE = re.compile(r"^[0-9a-f]{1,32}$")


@app.get("/api/staging/delta")
def proxy_delta(request: Request):
    """Cells changed since the viewer's (version, epoch); 204 = up to date, 410 = fetch density."""
    limited = _rate_limited(request, "read")
    if limited:
        return limited
    since = request.query_params.get("since", "")
    epoch = request.query_params.get("epoch", "")
    # Validated here so nothing but digits / lower-case hex is ever put into the upstream URL.
    if not _DELTA_SINCE_RE.fullmatch(since) or not _DELTA_EPOCH_RE.fullmatch(epoch):
        return JSONResponse({"ok": False, "reason": "bad_query"}, status_code=422)
    entry = _READS.fetch(
        ("delta", since, epoch),
        lambda: _staging_request("GET", f"/staging/delta?since={since}&epoch={epoch}"),
    )
    return _shared_response(entry, False)  # the middleware gzips the (small) body


@app.get("/api/staging/marks")
def proxy_marks(request: Request):
    """Shared display scars (authoritative mark list every viewer paints)."""
    limited = _rate_limited(request, "read")
    if limited:
        return limited
    entry = _READS.fetch(("marks",), lambda: _staging_request("GET", "/staging/marks"))
    return _shared_response(entry, False)


_WALL_LIMIT_RE = re.compile(r"^[0-9]{1,3}$")


@app.get("/api/staging/wall")
def proxy_wall(request: Request):
    """Public physical-rock Wall. Read-rate-limited. Reset/recover stay off this proxy."""
    limited = _rate_limited(request, "read")
    if limited:
        return limited
    raw_limit = request.query_params.get("limit")
    path = "/staging/wall"
    cache_key: tuple = ("wall",)
    if raw_limit is not None and raw_limit != "":
        if not _WALL_LIMIT_RE.fullmatch(raw_limit):
            return JSONResponse({"ok": False, "reason": "bad_query"}, status_code=422)
        path = f"/staging/wall?limit={int(raw_limit)}"
        cache_key = ("wall", int(raw_limit))
    entry = _READS.fetch(cache_key, lambda: _staging_request("GET", path))
    return _shared_response(entry, False)


@app.post("/api/staging/strike_aim")
async def proxy_strike_aim(request: Request):
    limited = _rate_limited(request, "strike")
    if limited:
        return limited
    body = await _read_capped(request, MAX_STRIKE_BODY)
    if body is None:
        return _too_large()
    try:
        return _staging_request(
            "POST",
            "/staging/strike_aim",
            body=body,
            content_type=request.headers.get("content-type") or "application/json",
        )
    finally:
        _READS.invalidate()  # the rock may have changed: nobody gets a pre-strike answer after this


@app.post("/api/staging/reset")
async def proxy_reset(request: Request):
    allowed, reason = _reset_policy(request)
    if not allowed:
        log.warning("reset refused for %s (%s)", _client_key(request), reason)
        return JSONResponse(
            {"ok": False, "reason": reason, "detail": "reset is not available from this client"},
            status_code=403,
            headers={"Cache-Control": "no-store"},
        )
    limited = _rate_limited(request, "reset")
    if limited:
        return limited
    body = await _read_capped(request, MAX_RESET_BODY)
    if body is None:
        return _too_large()
    try:
        return _staging_request(
            "POST",
            "/staging/reset",
            body=body or b"{}",
            content_type=request.headers.get("content-type") or "application/json",
        )
    finally:
        _READS.invalidate()


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


# ----------------------------------------------------------------------------
# Security headers
# ----------------------------------------------------------------------------

_IMPORTMAP_RE = re.compile(r'<script type="importmap">(.*?)</script>', re.S)


def _csp() -> str:
    """CSP for the viewer. The one inline script (import map) is allowed by hash only."""
    script_src = "'self'"
    try:
        m = _IMPORTMAP_RE.search((STATIC / "index.html").read_text(encoding="utf-8"))
        if m:
            digest = base64.b64encode(hashlib.sha256(m.group(1).encode("utf-8")).digest()).decode()
            script_src += f" 'sha256-{digest}'"
    except OSError:
        pass
    return "; ".join(
        [
            "default-src 'self'",
            f"script-src {script_src}",
            "style-src 'self'",
            "font-src 'self'",
            "img-src 'self' data: blob:",
            "connect-src 'self'",
            "worker-src 'self' blob:",
            "object-src 'none'",
            "base-uri 'none'",
            "form-action 'none'",
            "frame-ancestors 'self'",
        ]
    )


_CSP = _csp()


@app.middleware("http")
async def _security_headers(request: Request, call_next):
    response = await call_next(request)
    h = response.headers
    h.setdefault("X-Content-Type-Options", "nosniff")
    h.setdefault("Referrer-Policy", "no-referrer")
    h.setdefault("X-Frame-Options", "SAMEORIGIN")
    h.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=(), payment=()")
    h.setdefault("Cross-Origin-Opener-Policy", "same-origin")
    if request.url.path == "/" or request.url.path.startswith("/api/"):
        h.setdefault("Content-Security-Policy", _CSP)
    if request.url.path.startswith("/api/"):
        h.setdefault("Cache-Control", "no-store")
    return response


@app.middleware("http")
async def _compress_and_cache(request: Request, call_next):
    """Cache policy for the small static files, and gzip for text and API payloads.

    /mesh is handled by its own route (pre-compressed, content-addressed). Everything already
    compressed (png, glb, jpg) is left alone, and nothing under 512 bytes is worth compressing.
    """
    response = await call_next(request)
    path = request.url.path
    h = response.headers
    if response.status_code in (200, 304) and "cache-control" not in h:
        if path.startswith(("/vendor/", "/fonts/")) and "v" in request.query_params:
            h["Cache-Control"] = _CACHE_IMMUTABLE
        elif path == "/" or path.startswith(("/js/", "/css/", "/vendor/", "/fonts/")):
            h["Cache-Control"] = _CACHE_REVALIDATE
    if (
        request.method != "GET"
        or response.status_code != 200
        or "gzip" not in request.headers.get("accept-encoding", "").lower()
        or "content-encoding" in h
    ):
        return response
    ctype = h.get("content-type", "").split(";")[0].strip().lower()
    api_volume = path.startswith("/api/") and ctype == "application/octet-stream"
    if ctype not in _COMPRESSIBLE_TYPES and not api_volume:
        return response
    body = b"".join([chunk async for chunk in response.body_iterator])
    out_headers = {k: v for k, v in h.items() if k.lower() not in {"content-length", "content-encoding"}}
    if len(body) >= _GZIP_MIN_BYTES:
        body = gzip.compress(body, 5 if api_volume else 6, mtime=0)
        out_headers["Content-Encoding"] = "gzip"
        etag = out_headers.get("etag") or out_headers.get("ETag")
        if etag and not etag.startswith("W/"):
            out_headers["etag"] = f"W/{etag}"  # a gzipped body is a different representation
    out_headers["Vary"] = "Accept-Encoding"
    return Response(content=body, status_code=200, headers=out_headers)


app.mount("/css", StaticFiles(directory=str(STATIC / "css")), name="css")
app.mount("/js", StaticFiles(directory=str(STATIC / "js")), name="js")
app.mount("/vendor", StaticFiles(directory=str(STATIC / "vendor")), name="vendor")
app.mount("/fonts", StaticFiles(directory=str(STATIC / "fonts")), name="fonts")


def main() -> None:
    import uvicorn

    host = os.environ.get("HOST", "0.0.0.0")
    port = int(os.environ.get("PORT", "8080"))
    uvicorn.run(app, host=host, port=port)


if __name__ == "__main__":
    main()
