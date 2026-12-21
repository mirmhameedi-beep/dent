#!/usr/bin/env python3
"""Assemble the exact files the combined image needs into a clean folder.

    python deploy/bundle.py <dest>
    railway up <dest> --path-as-root --service <service> --environment <env>

Why: uploading the repository root would ship hundreds of MB of modeling history and would also
pick up the repository's root railway.toml (which belongs to the read-only preview service). The
bundle has the same layout the Dockerfile expects, plus deploy/railway.toml as its own root config.
It is host-neutral: any platform that builds a Dockerfile from a folder can use it.
"""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

SKIP = shutil.ignore_patterns(
    "__pycache__", ".pytest_cache", "*.pyc", "*.log", "tests", "benchmarks", "tools", "archive", "candidates",
    "*.pdb", "*.so", "*.pyd", "build", "pyproject.toml", "_fast_core.c",
)


def main(dest_arg: str) -> int:
    dest = Path(dest_arg).resolve()
    if ROOT in dest.parents or dest == ROOT:
        raise SystemExit("choose a destination outside the repository")
    if dest.exists():
        shutil.rmtree(dest)
    (dest / "backend").mkdir(parents=True)
    (dest / "web-preview").mkdir()
    (dest / "deploy").mkdir()

    for name in ("staging_api.py", "staging_delta.py", "staging_marks.py", "staging_mark_store.py", "staging_wall.py"):
        shutil.copy2(ROOT / "backend" / name, dest / "backend" / name)
    shutil.copytree(ROOT / "backend" / "physics", dest / "backend" / "physics", ignore=SKIP)
    shutil.copytree(ROOT / "backend" / "persistence", dest / "backend" / "persistence", ignore=SKIP)
    shutil.copy2(ROOT / "web-preview" / "server.py", dest / "web-preview" / "server.py")
    shutil.copytree(
        ROOT / "web-preview" / "static",
        dest / "web-preview" / "static",
        ignore=shutil.ignore_patterns("mesh_archive_tripo_v2", "dent_rock_genesis.glb", "__pycache__"),
    )
    for name in ("requirements.txt", "run.py"):
        shutil.copy2(ROOT / "deploy" / name, dest / "deploy" / name)
    # Platforms that auto-detect a Dockerfile only look at the folder root, so it lives there in the bundle.
    shutil.copy2(ROOT / "deploy" / "Dockerfile", dest / "Dockerfile")
    toml = (ROOT / "deploy" / "railway.toml").read_text(encoding="utf-8")
    (dest / "railway.toml").write_text(toml.replace('dockerfilePath = "deploy/Dockerfile"', 'dockerfilePath = "Dockerfile"'), encoding="utf-8")

    size = sum(f.stat().st_size for f in dest.rglob("*") if f.is_file())
    print(f"bundle ready: {dest}  ({size / 1e6:.1f} MB, {sum(1 for f in dest.rglob('*') if f.is_file())} files)")
    return 0


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit(__doc__)
    raise SystemExit(main(sys.argv[1]))
