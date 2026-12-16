"""Worker process entrypoints fail closed before they touch PostgreSQL."""
from __future__ import annotations

import os
import subprocess
import sys
import uuid
from pathlib import Path

from persistence.snapshot_workers import EXIT_CONFIG, main

_BACKEND = Path(__file__).resolve().parents[2]


def test_worker_refuses_implicit_memory(capsys):
    code = main(["retain-cleanup", "--all"], environ={})
    err = capsys.readouterr().err
    assert code == EXIT_CONFIG
    assert "DENT_OBJECT_STORAGE" in err
    assert "in-memory" in err


def test_worker_refuses_memory_without_explicit_allow(capsys):
    code = main(
        ["retain-cleanup", "--all"],
        environ={"DENT_OBJECT_STORAGE": "memory"},
    )
    err = capsys.readouterr().err
    assert code == EXIT_CONFIG
    assert "DENT_OBJECT_STORAGE_ALLOW_MEMORY" in err


def test_explicit_memory_still_requires_dsn_and_warns(capsys):
    code = main(
        ["retain-cleanup", "--stone-id", str(uuid.uuid4())],
        environ={
            "DENT_OBJECT_STORAGE": "memory",
            "DENT_OBJECT_STORAGE_ALLOW_MEMORY": "1",
        },
    )
    err = capsys.readouterr().err
    assert code == EXIT_CONFIG
    assert "process-local" in err
    assert "DENT_STAGE21_DSN" in err


def test_s3_worker_missing_settings_hides_secret(capsys):
    code = main(
        ["retain-cleanup", "--all"],
        environ={
            "DENT_OBJECT_STORAGE": "s3",
            "DENT_S3_SECRET_ACCESS_KEY": "super-secret-value",
            "DENT_S3_ENDPOINT_URL": "http://127.0.0.1:9000",
        },
    )
    err = capsys.readouterr().err
    assert code == EXIT_CONFIG
    assert "DENT_S3_BUCKET" in err
    assert "super-secret-value" not in err


def test_interval_below_one_second_is_config(capsys):
    code = main(
        ["retain-cleanup", "--all", "--interval", "0.5"],
        environ={},
    )
    err = capsys.readouterr().err
    assert code == EXIT_CONFIG
    assert "--interval" in err


def test_verify_publish_rejects_bad_invocation_without_connecting(tmp_path, capsys):
    asset = tmp_path / "asset.bin"
    asset.write_bytes(b"not-opened")
    code = main(
        [
            "verify-publish",
            "--stone-id",
            str(uuid.uuid4()),
            "--seq",
            "1",
            "--state-version",
            "2",
            "--asset",
            str(asset),
        ],
        environ={
            "DENT_OBJECT_STORAGE": "memory",
            "DENT_OBJECT_STORAGE_ALLOW_MEMORY": "1",
            "DENT_STAGE21_DSN": "postgresql://invalid.example/dent",
        },
    )
    err = capsys.readouterr().err
    assert code == EXIT_CONFIG
    assert "must be equal" in err


def test_verify_publish_missing_asset_does_not_connect(tmp_path, capsys):
    code = main(
        [
            "verify-publish",
            "--stone-id",
            str(uuid.uuid4()),
            "--seq",
            "1",
            "--asset",
            str(tmp_path / "missing.bin"),
        ],
        environ={
            "DENT_OBJECT_STORAGE": "memory",
            "DENT_OBJECT_STORAGE_ALLOW_MEMORY": "1",
            "DENT_STAGE21_DSN": "postgresql://invalid.example/dent",
        },
    )
    err = capsys.readouterr().err
    assert code == EXIT_CONFIG
    assert "not a file" in err


def test_module_entrypoint_is_a_separate_process():
    env = os.environ.copy()
    for key in list(env):
        if (
            key.startswith("DENT_OBJECT_STORAGE")
            or key.startswith("DENT_S3_")
            or key == "DENT_STAGE21_DSN"
        ):
            del env[key]
    env["PYTHONPATH"] = str(_BACKEND) + os.pathsep + env.get("PYTHONPATH", "")
    proc = subprocess.run(
        [sys.executable, "-m", "persistence.snapshot_workers", "retain-cleanup", "--all"],
        cwd=str(_BACKEND),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == EXIT_CONFIG
    assert "DENT_OBJECT_STORAGE" in proc.stderr
    assert "super-secret" not in proc.stderr
