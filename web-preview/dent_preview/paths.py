"""Filesystem paths for the isolated physical-rock preview."""
from __future__ import annotations

from pathlib import Path

PREVIEW_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = PREVIEW_ROOT.parent
BACKEND_DIR = REPO_ROOT / "backend"
PHYSICS_DIR = BACKEND_DIR / "physics"
ASSET_BIN_PATH = PHYSICS_DIR / "assets" / "dent_stone_v1.bin"
ASSET_MANIFEST_PATH = PHYSICS_DIR / "assets" / "dent_stone_v1.manifest.json"
STATIC_DIR = PREVIEW_ROOT / "static"
MESH_OUT_DIR = STATIC_DIR / "mesh"
DEFAULT_GLB_PATH = MESH_OUT_DIR / "dent_rock_genesis.glb"
DEFAULT_VOLUME_PATH = MESH_OUT_DIR / "dent_density_f32.bin"
DEFAULT_VOLUME_META_PATH = MESH_OUT_DIR / "volume_meta.json"
DEFAULT_IDENTITY_PATH = MESH_OUT_DIR / "asset_identity.json"
DEFAULT_REPORT_PATH = MESH_OUT_DIR / "geometry_report.json"
