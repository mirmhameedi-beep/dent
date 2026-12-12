#!/usr/bin/env python3
"""Isolated preview server for the physical rock viewer.

Serves the density-volume raymarch preview and proxies staging strike routes
so the browser can hit durable staging on the same origin. No production DB.
"""
from __future__ import annotations

import json
import mimetypes
import os
import urllib.error
import urllib.request
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

mimetypes.add_type("model/gltf-binary", ".glb")
mimetypes.add_type("application/javascript", ".js")
mimetypes.add_type("text/css", ".css")
mimetypes.add_type("application/octet-stream", ".bin")

ROOT = Path(__file__).resolve().parent
STATIC = ROOT / "static"
MESH_DIR = STATIC / "mesh"

app = FastAPI(
    title="Dent Physical Rock Preview",
    docs_url=None,
    redoc_url=None,
    openapi_url=None,
)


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
            for key in ("X-Dent-Grid-L", "X-Dent-State-Version", "Cache-Control"):
                val = resp.headers.get(key)
                if val:
                    out_headers[key] = val
            return Response(content=data, status_code=resp.status, media_type=media, headers=out_headers)
    except urllib.error.HTTPError as exc:
        data = exc.read()
        media = exc.headers.get_content_type() if exc.headers else "application/json"
        return Response(content=data, status_code=exc.code, media_type=media)
    except Exception as exc:
        return JSONResponse(
            {"ok": False, "error": f"staging unreachable: {exc}"},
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


@app.get("/api/preview-meta")
def preview_meta():
    identity = MESH_DIR / "asset_identity.json"
    if not identity.exists():
        return JSONResponse(
            {"ok": False, "error": "Assets not generated. Run generate_mesh.py first."},
            status_code=503,
        )
    data = json.loads(identity.read_text(encoding="utf-8"))
    health = _staging_json("/staging/health")
    stone = _staging_json("/staging/stone") if health and health.get("ok") else None
    strikes_enabled = bool(health and health.get("ok") and health.get("production") is False)
    life_remaining = data.get("life_remaining")
    if stone and "life_remaining" in stone:
        life_remaining = stone["life_remaining"]
    elif health and "life_remaining" in health:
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
        "staging_state_version": (stone or health or {}).get("state_version"),
        "durable_reset_allowed": bool(health and health.get("durable_reset_allowed")),
        "tools": (health or {}).get("tools") or [1, 100, 1000],
    }


@app.get("/api/staging/health")
def proxy_health():
    return _staging_request("GET", "/staging/health")


@app.get("/api/staging/stone")
def proxy_stone():
    return _staging_request("GET", "/staging/stone")


@app.get("/api/staging/density")
def proxy_density():
    return _staging_request("GET", "/staging/density")


@app.post("/api/staging/strike_aim")
async def proxy_strike_aim(request: Request):
    body = await request.body()
    return _staging_request(
        "POST",
        "/staging/strike_aim",
        body=body,
        content_type=request.headers.get("content-type") or "application/json",
    )


@app.post("/api/staging/reset")
async def proxy_reset(request: Request):
    body = await request.body()
    return _staging_request(
        "POST",
        "/staging/reset",
        body=body or b"{}",
        content_type=request.headers.get("content-type") or "application/json",
    )


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


@app.get("/mesh/dent_density_f32.bin")
def density_bin():
    path = MESH_DIR / "dent_density_f32.bin"
    if not path.exists():
        return JSONResponse({"ok": False, "error": "volume missing"}, status_code=404)
    return FileResponse(path, media_type="application/octet-stream", filename=path.name)


app.mount("/css", StaticFiles(directory=str(STATIC / "css")), name="css")
app.mount("/js", StaticFiles(directory=str(STATIC / "js")), name="js")
app.mount("/mesh", StaticFiles(directory=str(MESH_DIR)), name="mesh")


def main() -> None:
    import uvicorn

    host = os.environ.get("HOST", "0.0.0.0")
    port = int(os.environ.get("PORT", "8080"))
    uvicorn.run(app, host=host, port=port)


if __name__ == "__main__":
    main()
