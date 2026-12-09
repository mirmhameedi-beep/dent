#!/usr/bin/env python3
"""Isolated read-only preview server for the physical rock viewer.

Serves the density-volume raymarch preview. No SQLite/Postgres.
"""
from __future__ import annotations

import json
import mimetypes
import os
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse, JSONResponse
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


@app.get("/api/preview-meta")
def preview_meta():
    identity = MESH_DIR / "asset_identity.json"
    if not identity.exists():
        return JSONResponse(
            {"ok": False, "error": "Assets not generated. Run generate_mesh.py first."},
            status_code=503,
        )
    data = json.loads(identity.read_text(encoding="utf-8"))
    return {
        "ok": True,
        "read_only": True,
        "strikes_enabled": False,
        "label": "Physical Rock Preview",
        "L0_lifetime": data.get("L0_lifetime"),
        "life_remaining": data.get("life_remaining"),
        "physical_fingerprint_sha256": data.get("physical_fingerprint_sha256"),
        "asset_status": data.get("asset_status"),
        "display_method": data.get("display_method"),
        "volume_iso_level": data.get("volume_iso_level"),
        "triangle_count": data.get("triangle_count"),
    }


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
