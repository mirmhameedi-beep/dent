"""Local validation that mesh generation matches the provisional asset."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# Mesh generation needs numpy + scikit-image (not in the preview's runtime requirements).
# Skip the module cleanly instead of failing collection when they are absent.
pytest.importorskip("numpy")
pytest.importorskip("skimage")

from dent_preview.generate import generate_physical_rock_mesh  # noqa: E402
from dent_preview.paths import DEFAULT_GLB_PATH, DEFAULT_IDENTITY_PATH, DEFAULT_REPORT_PATH


@pytest.mark.slow
def test_generate_physical_rock_mesh(tmp_path: Path):
    glb = tmp_path / "rock.glb"
    identity = tmp_path / "identity.json"
    report = tmp_path / "report.json"
    result = generate_physical_rock_mesh(
        glb_path=glb,
        identity_path=identity,
        report_path=report,
    )
    assert result["report"]["ok"] is True
    assert glb.exists() and glb.stat().st_size > 1000
    data = json.loads(identity.read_text(encoding="utf-8"))
    assert data["L0_lifetime"] == 1_000_000_000
    assert data["physical_fingerprint_sha256"].startswith("0deede75")
    assert data["strikes_enabled"] is False
