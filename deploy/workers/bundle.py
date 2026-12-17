#!/usr/bin/env python3
"""Assemble snapshot-worker prep image inputs into a clean folder.

    python deploy/workers/bundle.py <dest>
    railway up <dest> --path-as-root --service dent-snapshot-workers-prep \\
      --environment rock-preview --ci

Uploading the repo root would pick up the preview railway.toml. This bundle
puts deploy/workers/railway.toml (rewritten) at the archive root and keeps
only backend physics/persistence + the worker entrypoint.
"""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

SKIP = shutil.ignore_patterns(
    "__pycache__",
    ".pytest_cache",
    "*.pyc",
    "*.log",
    "tests",
    "benchmarks",
    "tools",
    "archive",
    "candidates",
    "*.pdb",
    "*.so",
    "*.pyd",
    "build",
    "pyproject.toml",
    "_fast_core.c",
)


def main(dest_arg: str) -> int:
    dest = Path(dest_arg).resolve()
    if ROOT in dest.parents or dest == ROOT:
        raise SystemExit("choose a destination outside the repository")
    if dest.exists():
        shutil.rmtree(dest)
    (dest / "backend").mkdir(parents=True)
    (dest / "deploy" / "workers").mkdir(parents=True)

    shutil.copytree(
        ROOT / "backend" / "physics", dest / "backend" / "physics", ignore=SKIP
    )
    shutil.copytree(
        ROOT / "backend" / "persistence",
        dest / "backend" / "persistence",
        ignore=SKIP,
    )
    for name in ("requirements.txt", "run_prep_pass.sh"):
        shutil.copy2(
            ROOT / "deploy" / "workers" / name,
            dest / "deploy" / "workers" / name,
        )
    # Platforms that auto-detect a Dockerfile look at the folder root.
    shutil.copy2(ROOT / "deploy" / "workers" / "Dockerfile", dest / "Dockerfile")
    toml = (ROOT / "deploy" / "workers" / "railway.toml").read_text(encoding="utf-8")
    (dest / "railway.toml").write_text(
        toml.replace(
            'dockerfilePath = "deploy/workers/Dockerfile"',
            'dockerfilePath = "Dockerfile"',
        ),
        encoding="utf-8",
    )
    # Entrypoint path inside the image still expects deploy/workers/...
    size = sum(f.stat().st_size for f in dest.rglob("*") if f.is_file())
    print(
        f"worker prep bundle ready: {dest}  "
        f"({size / 1e6:.1f} MB, {sum(1 for f in dest.rglob('*') if f.is_file())} files)"
    )
    return 0


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    raise SystemExit(main(sys.argv[1]))
