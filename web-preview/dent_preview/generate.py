"""Load the provisional canonical asset and export GPU volume + validation mesh."""
from __future__ import annotations

import hashlib
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .export_volume import export_density_volume_f32
from .glb import write_glb
from .option_a_mc import extract_option_a_mesh
from .paths import (
    ASSET_BIN_PATH,
    ASSET_MANIFEST_PATH,
    BACKEND_DIR,
    DEFAULT_GLB_PATH,
    DEFAULT_IDENTITY_PATH,
    DEFAULT_REPORT_PATH,
    DEFAULT_VOLUME_META_PATH,
    DEFAULT_VOLUME_PATH,
    MESH_OUT_DIR,
)
from .validate import validate_geometry


def _ensure_physics_importable() -> None:
    backend = str(BACKEND_DIR)
    if backend not in sys.path:
        sys.path.insert(0, backend)


def _resolve_asset_paths(
    asset_path: Path | None = None,
    manifest_path: Path | None = None,
) -> tuple[Path, Path, bool]:
    """Resolve preview asset paths.

    Env overrides (preview-only, never production):
      DENT_PREVIEW_ASSET_BIN
      DENT_PREVIEW_ASSET_MANIFEST
    """
    env_bin = os.environ.get("DENT_PREVIEW_ASSET_BIN")
    env_man = os.environ.get("DENT_PREVIEW_ASSET_MANIFEST")
    bin_path = Path(env_bin) if env_bin else (asset_path or ASSET_BIN_PATH)
    if not bin_path.is_absolute():
        bin_path = (BACKEND_DIR.parent / bin_path).resolve()
    if manifest_path is not None:
        man_path = Path(manifest_path)
    elif env_man:
        man_path = Path(env_man)
    else:
        man_path = bin_path.with_suffix(".manifest.json")
        if not man_path.is_file():
            man_path = ASSET_MANIFEST_PATH
    if not man_path.is_absolute():
        man_path = (BACKEND_DIR.parent / man_path).resolve()
    require_v1_fingerprint = bin_path.resolve() == ASSET_BIN_PATH.resolve()
    return bin_path, man_path, require_v1_fingerprint


def generate_physical_rock_mesh(
    *,
    asset_path: Path | None = None,
    manifest_path: Path | None = None,
    glb_path: Path = DEFAULT_GLB_PATH,
    volume_path: Path = DEFAULT_VOLUME_PATH,
    volume_meta_path: Path = DEFAULT_VOLUME_META_PATH,
    identity_path: Path = DEFAULT_IDENTITY_PATH,
    report_path: Path = DEFAULT_REPORT_PATH,
) -> dict[str, Any]:
    _ensure_physics_importable()
    from physics.asset import load_stone_binary
    from physics.constants import (
        DFIX,
        EXPECTED_FINGERPRINT_HEX,
        EXPECTED_ISO_COUNT,
        FIX,
        GRID_L,
        ISO_THRESH_DFIX,
        L0_LIFETIME,
        ORIGIN_FIX,
        SPAN_FIX,
    )
    from physics.state import StoneState

    asset_path, manifest_file, require_v1_fingerprint = _resolve_asset_paths(
        asset_path, manifest_path
    )
    asset = load_stone_binary(asset_path, verify_connectivity=True, use_fast_core=False)
    state = StoneState.from_asset(asset, verify_invariants=True, use_fast_core=False)

    if require_v1_fingerprint:
        if state.physical_fingerprint() != EXPECTED_FINGERPRINT_HEX:
            raise RuntimeError("Genesis fingerprint mismatch against Stage 1 expected constant")
        expected_iso = EXPECTED_ISO_COUNT
    else:
        expected_iso = int(asset.iso_count)
    if state.L0 != L0_LIFETIME:
        raise RuntimeError(f"Unexpected L0={state.L0}")

    density = state.density_view
    MESH_OUT_DIR.mkdir(parents=True, exist_ok=True)

    volume_meta = export_density_volume_f32(
        density,
        grid_l=GRID_L,
        dfix=DFIX,
        origin_fix=ORIGIN_FIX,
        span_fix=SPAN_FIX,
        fix=FIX,
        iso_thresh_dfix=ISO_THRESH_DFIX,
        out_bin=volume_path,
        out_meta=volume_meta_path,
    )

    # Keep MC mesh as a geometry validation artifact (not the primary display path).
    mesh = extract_option_a_mesh(
        density,
        grid_l=GRID_L,
        iso_thresh_dfix=ISO_THRESH_DFIX,
        origin_fix=ORIGIN_FIX,
        span_fix=SPAN_FIX,
        fix=FIX,
    )
    report = validate_geometry(
        mesh,
        density,
        grid_l=GRID_L,
        iso_thresh=ISO_THRESH_DFIX,
        origin_fix=ORIGIN_FIX,
        span_fix=SPAN_FIX,
        fix=FIX,
        expected_iso_count=expected_iso,
    )
    if not report["ok"]:
        raise RuntimeError(f"Geometry validation failed: {json.dumps(report['checks'], indent=2)}")

    glb_stats = write_glb(mesh, glb_path, include_colors=True)
    glb_sha = hashlib.sha256(Path(glb_path).read_bytes()).hexdigest()

    if manifest_file.is_file():
        manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
    else:
        manifest = {"asset_status": "PROVISIONAL", "asset_approval_boundary": None}
    identity = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "asset_status": manifest.get("asset_status", "PROVISIONAL"),
        "asset_approval_boundary": manifest.get("asset_approval_boundary"),
        "binary_filename": asset_path.name,
        "binary_file_sha256": asset.binary_file_sha256,
        "payload_sha256": asset.payload_sha256,
        "physical_fingerprint_sha256": asset.physical_fingerprint,
        "L0_lifetime": state.L0,
        "life_remaining": state.life_remaining,
        "state_version": state.state_version,
        "occupied_count": state.occupied_count,
        "iso_count": state.iso_count,
        "M0_dfix": state.M0_dfix,
        "display_method": "option_a_volume_raymarch_iso120",
        "display_method_note": (
            "Browser raymarches the exact provisional density volume with trilinear "
            "ISO=120 sampling and the approved studio material. Density is unchanged."
        ),
        "validation_mesh_method": report["method"],
        "volume_filename": volume_meta["filename"],
        "volume_sha256": volume_meta["sha256"],
        "volume_iso_level": volume_meta["iso_level"],
        "glb_filename": Path(glb_path).name,
        "glb_sha256": glb_sha,
        "triangle_count": glb_stats["triangle_count"],
        "read_only_preview": True,
        "strikes_enabled": False,
        "require_v1_fingerprint": require_v1_fingerprint,
    }
    identity_path.write_text(json.dumps(identity, indent=2) + "\n", encoding="utf-8")
    report["display_method"] = identity["display_method"]
    report_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

    return {
        "identity": identity,
        "report": report,
        "volume": volume_meta,
        "glb": glb_stats,
    }
