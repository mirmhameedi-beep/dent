"""Worker process entrypoints fail closed before they touch PostgreSQL."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import uuid
from pathlib import Path

import psycopg

from persistence.object_storage_config import build_worker_object_storage
from persistence.snapshot_recovery import (
    RecoveryOutcome,
    RecoveryResult,
    RecoverySource,
)
from persistence.snapshot_retention import OrphanSweepResult
from persistence.snapshot_workers import EXIT_CONFIG, EXIT_OK, EXIT_OPERATIONAL, main
from persistence.stone_service import StoneCache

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


_MEMORY_ENV = {
    "DENT_OBJECT_STORAGE": "memory",
    "DENT_OBJECT_STORAGE_ALLOW_MEMORY": "1",
    "DENT_STAGE21_DSN": "postgresql://invalid.example/dent",
}


def _recovery_result(stone_id: uuid.UUID, *, success: bool) -> RecoveryResult:
    return RecoveryResult(
        stone_id=stone_id,
        outcome=(
            RecoveryOutcome.SUCCESS_SNAPSHOT
            if success
            else RecoveryOutcome.DATABASE_FAILURE
        ),
        success=success,
        original_tip_seq=3,
        original_tip_state_version=3,
        recovered_seq=3 if success else None,
        recovered_state_version=3 if success else None,
        recovery_source=RecoverySource.SNAPSHOT if success else None,
        snapshot_seq=2 if success else None,
        snapshot_id=uuid.uuid4() if success else None,
        snapshot_object_key="stones/example" if success else None,
        events_replayed=1 if success else 0,
        life_spent=1 if success else None,
        life_remaining=9 if success else None,
        consumed_ordinary=0 if success else None,
        terminal_disposal=0 if success else None,
        mass_dfix=1 if success else None,
        occupied_count=1 if success else None,
        iso_count=0 if success else None,
        completed=False if success else None,
        physical_fingerprint="fp" if success else None,
        event_chain_digest="dig" if success else None,
        fallback_required=False,
        watermark_advanced=success,
        cache_installed=success,
        detail="recovery installed" if success else "database down",
    )


def _forbid_publish(*_args, **_kwargs):
    raise AssertionError("capture, publish, or cleanup must not run")


def _must_not_recover(**_kwargs):
    raise AssertionError("recovery must not run")


def _must_not_connect(*_args, **_kwargs):
    raise AssertionError("recover must not connect")


def test_recover_refuses_implicit_memory(capsys, monkeypatch):
    monkeypatch.setattr(
        "persistence.snapshot_workers.recover_stone_state",
        _must_not_recover,
    )
    code = main(["recover", "--all", "--asset", "unused.bin"], environ={})
    err = capsys.readouterr().err
    assert code == EXIT_CONFIG
    assert "DENT_OBJECT_STORAGE" in err
    assert "in-memory" in err


def test_recover_refuses_memory_without_explicit_allow(capsys, monkeypatch):
    monkeypatch.setattr(
        "persistence.snapshot_workers.recover_stone_state",
        _must_not_recover,
    )
    code = main(
        ["recover", "--all", "--asset", "unused.bin"],
        environ={"DENT_OBJECT_STORAGE": "memory"},
    )
    err = capsys.readouterr().err
    assert code == EXIT_CONFIG
    assert "DENT_OBJECT_STORAGE_ALLOW_MEMORY" in err


def test_recover_explicit_memory_still_requires_dsn_and_warns(capsys):
    code = main(
        ["recover", "--stone-id", str(uuid.uuid4()), "--asset", "unused.bin"],
        environ={
            "DENT_OBJECT_STORAGE": "memory",
            "DENT_OBJECT_STORAGE_ALLOW_MEMORY": "1",
        },
    )
    err = capsys.readouterr().err
    assert code == EXIT_CONFIG
    assert "process-local" in err
    assert "DENT_STAGE21_DSN" in err


def test_recover_help_states_publication_pointer_is_not_moved(capsys):
    code = main(["recover", "--help"])
    out = capsys.readouterr().out
    assert code == 0
    assert "last_snapshot" in out
    assert "--stone-id" in out
    assert "--all" in out
    assert "--asset" in out
    assert "cutover" in out


def test_recover_requires_a_stone_or_all(capsys):
    code = main(["recover", "--asset", "unused.bin"])
    err = capsys.readouterr().err
    assert code == EXIT_CONFIG
    assert "--all" in err


def test_recover_rejects_stone_id_and_all_together(capsys, monkeypatch):
    monkeypatch.setattr(
        "persistence.snapshot_workers.recover_stone_state",
        _must_not_recover,
    )
    code = main(
        [
            "recover",
            "--stone-id",
            str(uuid.uuid4()),
            "--all",
            "--asset",
            "unused.bin",
        ],
        environ=dict(_MEMORY_ENV),
    )
    assert code == EXIT_CONFIG


def test_recover_bad_stone_id_does_not_load_or_connect(tmp_path, capsys, monkeypatch):
    def _load(_path):
        raise AssertionError("must not load asset")

    monkeypatch.setattr("persistence.snapshot_workers.psycopg.connect", _must_not_connect)
    monkeypatch.setattr("persistence.snapshot_workers.load_canonical_asset", _load)
    monkeypatch.setattr(
        "persistence.snapshot_workers.recover_stone_state",
        _must_not_recover,
    )
    code = main(
        [
            "recover",
            "--stone-id",
            "not-a-uuid",
            "--asset",
            str(tmp_path / "missing.bin"),
        ],
        environ=dict(_MEMORY_ENV),
    )
    err = capsys.readouterr().err
    assert code == EXIT_CONFIG
    assert "UUID" in err


def test_recover_missing_asset_does_not_connect(tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(
        "persistence.snapshot_workers.psycopg.connect",
        _must_not_connect,
    )
    monkeypatch.setattr(
        "persistence.snapshot_workers.recover_stone_state",
        _must_not_recover,
    )
    code = main(
        [
            "recover",
            "--stone-id",
            str(uuid.uuid4()),
            "--asset",
            str(tmp_path / "missing.bin"),
        ],
        environ=dict(_MEMORY_ENV),
    )
    err = capsys.readouterr().err
    assert code == EXIT_CONFIG
    assert "not a file" in err


def test_recover_truncated_asset_is_config_and_does_not_connect(tmp_path, capsys, monkeypatch):
    asset = tmp_path / "asset.bin"
    asset.write_bytes(b"nope")
    monkeypatch.setattr(
        "persistence.snapshot_workers.psycopg.connect",
        _must_not_connect,
    )
    monkeypatch.setattr(
        "persistence.snapshot_recovery.psycopg.connect",
        _must_not_connect,
    )
    code = main(
        ["recover", "--stone-id", str(uuid.uuid4()), "--asset", str(asset)],
        environ=dict(_MEMORY_ENV),
    )
    err = capsys.readouterr().err
    assert code == EXIT_CONFIG
    assert "integrity" in err


def test_recover_one_stone_uses_worker_storage_and_skips_publish(
    tmp_path, capsys, monkeypatch
):
    asset_path = tmp_path / "asset.bin"
    asset_path.write_bytes(b"placeholder")
    stone_id = uuid.uuid4()
    sentinel = object()
    calls: list[dict] = []
    built: list[object] = []

    def _build(env):
        storage = build_worker_object_storage(env)
        built.append(storage)
        return storage

    def _recover(**kwargs):
        calls.append(kwargs)
        return _recovery_result(kwargs["stone_id"], success=True)

    monkeypatch.setattr("persistence.snapshot_workers.build_worker_object_storage", _build)

    def _load(path):
        if Path(path) != asset_path:
            raise AssertionError("unexpected asset path")
        return sentinel

    monkeypatch.setattr("persistence.snapshot_workers.load_canonical_asset", _load)
    monkeypatch.setattr("persistence.snapshot_workers.recover_stone_state", _recover)
    monkeypatch.setattr(
        "persistence.snapshot_workers.verify_and_publish_snapshot", _forbid_publish
    )
    monkeypatch.setattr("persistence.snapshot_workers.cleanup_snapshot", _forbid_publish)
    monkeypatch.setattr("persistence.snapshot_workers.list_stone_ids", _forbid_publish)

    code = main(
        ["recover", "--stone-id", str(stone_id), "--asset", str(asset_path)],
        environ=dict(_MEMORY_ENV),
    )
    captured = capsys.readouterr()
    assert code == EXIT_OK
    assert "process-local" in captured.err
    payload = json.loads(captured.out)
    assert payload["command"] == "recover"
    assert payload["ok"] is True
    assert payload["cache_scope"] == "process-local"
    assert payload["count"] == 1
    row = payload["results"][0]
    assert row["stone_id"] == str(stone_id)
    assert row["success"] is True
    assert row["outcome"] == RecoveryOutcome.SUCCESS_SNAPSHOT.value
    assert "last_snapshot_seq" not in row
    assert len(calls) == 1
    assert calls[0]["stone_id"] == stone_id
    assert calls[0]["dsn"] == _MEMORY_ENV["DENT_STAGE21_DSN"]
    assert calls[0]["asset"] is sentinel
    assert calls[0]["storage"] is built[0]
    assert isinstance(calls[0]["cache"], StoneCache)
    assert calls[0]["cache"].get(stone_id) is None
    for hook in (
        "pre_install_hook",
        "after_private_reconstruct_hook",
        "mid_replay_hook",
    ):
        assert hook not in calls[0]


def test_recover_all_reports_each_stone_and_fails_closed_on_one(
    tmp_path, capsys, monkeypatch
):
    asset_path = tmp_path / "asset.bin"
    asset_path.write_bytes(b"placeholder")
    stone_ids = [uuid.uuid4(), uuid.uuid4()]
    seen: list[uuid.UUID] = []

    monkeypatch.setattr(
        "persistence.snapshot_workers.load_canonical_asset", lambda _path: object()
    )
    monkeypatch.setattr(
        "persistence.snapshot_workers.list_stone_ids", lambda _dsn: list(stone_ids)
    )

    def _recover(**kwargs):
        seen.append(kwargs["stone_id"])
        return _recovery_result(
            kwargs["stone_id"], success=kwargs["stone_id"] == stone_ids[0]
        )

    monkeypatch.setattr("persistence.snapshot_workers.recover_stone_state", _recover)
    monkeypatch.setattr(
        "persistence.snapshot_workers.verify_and_publish_snapshot", _forbid_publish
    )
    monkeypatch.setattr("persistence.snapshot_workers.cleanup_snapshot", _forbid_publish)

    code = main(
        ["recover", "--all", "--asset", str(asset_path)],
        environ=dict(_MEMORY_ENV),
    )
    payload = json.loads(capsys.readouterr().out)
    assert code == EXIT_OPERATIONAL
    assert payload["ok"] is False
    assert payload["count"] == 2
    assert seen == stone_ids
    assert payload["results"][0]["success"] is True
    assert payload["results"][1]["success"] is False
    assert payload["results"][1]["outcome"] == RecoveryOutcome.DATABASE_FAILURE.value


def test_recover_all_with_no_stones_is_ok(tmp_path, capsys, monkeypatch):
    asset_path = tmp_path / "asset.bin"
    asset_path.write_bytes(b"placeholder")
    monkeypatch.setattr(
        "persistence.snapshot_workers.load_canonical_asset", lambda _path: object()
    )
    monkeypatch.setattr("persistence.snapshot_workers.list_stone_ids", lambda _dsn: [])
    monkeypatch.setattr(
        "persistence.snapshot_workers.recover_stone_state",
        _must_not_recover,
    )
    code = main(
        ["recover", "--all", "--asset", str(asset_path)],
        environ=dict(_MEMORY_ENV),
    )
    payload = json.loads(capsys.readouterr().out)
    assert code == EXIT_OK
    assert payload["ok"] is True
    assert payload["count"] == 0
    assert payload["results"] == []


def test_recover_all_database_outage_is_operational(tmp_path, capsys, monkeypatch):
    asset_path = tmp_path / "asset.bin"
    asset_path.write_bytes(b"placeholder")
    monkeypatch.setattr(
        "persistence.snapshot_workers.load_canonical_asset", lambda _path: object()
    )

    def _list(_dsn):
        raise psycopg.OperationalError("connection refused")

    monkeypatch.setattr("persistence.snapshot_workers.list_stone_ids", _list)
    monkeypatch.setattr(
        "persistence.snapshot_workers.recover_stone_state",
        _must_not_recover,
    )
    code = main(
        ["recover", "--all", "--asset", str(asset_path)],
        environ=dict(_MEMORY_ENV),
    )
    captured = capsys.readouterr()
    assert code == EXIT_OPERATIONAL
    assert captured.out == ""
    assert "OperationalError" in captured.err
    assert "postgresql://" not in captured.err
    assert "invalid.example" not in captured.err


def test_recover_module_entrypoint_is_a_separate_process():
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
        [
            sys.executable,
            "-m",
            "persistence.snapshot_workers",
            "recover",
            "--all",
            "--asset",
            "unused.bin",
        ],
        cwd=str(_BACKEND),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == EXIT_CONFIG
    assert "DENT_OBJECT_STORAGE" in proc.stderr


def test_sweep_orphans_requires_dry_run_or_apply(capsys, monkeypatch):
    monkeypatch.setattr(
        "persistence.snapshot_workers.psycopg.connect",
        _must_not_connect,
    )
    monkeypatch.setattr(
        "persistence.snapshot_workers.sweep_unregistered_objects",
        _must_not_connect,
    )
    code = main(["sweep-orphans"], environ=dict(_MEMORY_ENV))
    err = capsys.readouterr().err
    assert code == EXIT_CONFIG
    assert "--dry-run" in err or "--apply" in err


def test_sweep_orphans_refuses_implicit_memory(capsys, monkeypatch):
    monkeypatch.setattr(
        "persistence.snapshot_workers.sweep_unregistered_objects",
        _must_not_connect,
    )
    code = main(["sweep-orphans", "--dry-run"], environ={})
    err = capsys.readouterr().err
    assert code == EXIT_CONFIG
    assert "DENT_OBJECT_STORAGE" in err


def test_sweep_orphans_help_states_it_is_not_a_cutover(capsys):
    code = main(["sweep-orphans", "--help"])
    out = capsys.readouterr().out
    assert code == 0
    assert "--dry-run" in out
    assert "--apply" in out
    assert "grace" in out
    assert "cutover" in out


def _sweep_result(*, dry_run: bool, ok: bool = True) -> OrphanSweepResult:
    return OrphanSweepResult(
        dry_run=dry_run,
        orphan_keys=("dent/v1/stones/orphan",) if dry_run else (),
        deleted_orphan_keys=() if dry_run or not ok else ("dent/v1/stones/orphan",),
        probe_keys=(),
        deleted_probe_keys=(),
        skipped=(),
        errors=() if ok else ("head failed",),
    )


def test_sweep_dry_run_wires_storage_and_does_not_apply(capsys, monkeypatch):
    calls: list[dict] = []

    def _sweep(**kwargs):
        calls.append(kwargs)
        return _sweep_result(dry_run=True)

    monkeypatch.setattr(
        "persistence.snapshot_workers.sweep_unregistered_objects",
        _sweep,
    )
    monkeypatch.setattr(
        "persistence.snapshot_workers.cleanup_snapshot",
        _forbid_publish,
    )
    monkeypatch.setattr(
        "persistence.snapshot_workers.verify_and_publish_snapshot",
        _forbid_publish,
    )
    code = main(["sweep-orphans", "--dry-run"], environ=dict(_MEMORY_ENV))
    payload = json.loads(capsys.readouterr().out)
    assert code == EXIT_OK
    assert payload["command"] == "sweep-orphans"
    assert payload["dry_run"] is True
    assert payload["deleted_orphan_keys"] == []
    assert len(calls) == 1
    assert calls[0]["dry_run"] is True
    assert calls[0]["dsn"] == _MEMORY_ENV["DENT_STAGE21_DSN"]
    assert calls[0]["storage"] is calls[0]["lifecycle"]


def test_sweep_apply_is_opt_in(capsys, monkeypatch):
    calls: list[dict] = []

    def _sweep(**kwargs):
        calls.append(kwargs)
        return _sweep_result(dry_run=False)

    monkeypatch.setattr(
        "persistence.snapshot_workers.sweep_unregistered_objects",
        _sweep,
    )
    code = main(["sweep-orphans", "--apply"], environ=dict(_MEMORY_ENV))
    payload = json.loads(capsys.readouterr().out)
    assert code == EXIT_OK
    assert payload["dry_run"] is False
    assert calls[0]["dry_run"] is False


def test_sweep_storage_error_is_operational(capsys, monkeypatch):
    monkeypatch.setattr(
        "persistence.snapshot_workers.sweep_unregistered_objects",
        lambda **_kwargs: _sweep_result(dry_run=False, ok=False),
    )
    code = main(["sweep-orphans", "--apply"], environ=dict(_MEMORY_ENV))
    payload = json.loads(capsys.readouterr().out)
    assert code == EXIT_OPERATIONAL
    assert payload["ok"] is False
    assert payload["errors"] == ["head failed"]


def test_prep_pass_refuses_production_without_allow(capsys, monkeypatch):
    """Production mode requires an explicit --allow-production gate."""
    monkeypatch.setenv("DENT_DEPLOYMENT_MODE", "production")
    monkeypatch.setenv("DENT_OBJECT_STORAGE", "s3")
    monkeypatch.setenv("DENT_CUTOVER_AUTHORISED", "false")
    monkeypatch.setenv("DENT_STAGE21_DSN", "postgresql://invalid.example/dent")
    monkeypatch.delenv("DENT_OBJECT_STORAGE_ALLOW_MEMORY", raising=False)
    # Avoid constructing a real S3 client before the allow-production gate.
    monkeypatch.setattr(
        "persistence.snapshot_workers.build_worker_object_storage",
        lambda _env: object(),
    )
    code = main(
        [
            "prep-pass",
            "--asset",
            str(_BACKEND / "physics" / "assets" / "dent_stone_v1.bin"),
        ],
        environ={
            "DENT_DEPLOYMENT_MODE": "production",
            "DENT_OBJECT_STORAGE": "s3",
            "DENT_CUTOVER_AUTHORISED": "false",
            "DENT_STAGE21_DSN": "postgresql://invalid.example/dent",
        },
    )
    err = capsys.readouterr().err
    assert code == EXIT_CONFIG
    assert "--allow-production" in err


def test_prep_pass_production_live_emits_prod_pass_json(
    tmp_path, capsys, monkeypatch
):
    """Wave 7 live path: --allow-production + no dry-run → prod-pass / live."""
    asset = _BACKEND / "physics" / "assets" / "dent_stone_v1.bin"
    monkeypatch.setenv("DENT_DEPLOYMENT_MODE", "production")
    monkeypatch.setenv("DENT_OBJECT_STORAGE", "s3")
    monkeypatch.setenv("DENT_CUTOVER_AUTHORISED", "false")
    monkeypatch.setenv("DENT_STAGE21_DSN", "postgresql://invalid.example/dent")
    monkeypatch.setattr(
        "persistence.snapshot_workers.build_worker_object_storage",
        lambda _env: object(),
    )
    monkeypatch.setattr(
        "persistence.snapshot_workers.assert_deployment_ready",
        lambda _env, dsn=None: {
            "deployment_mode": "production",
            "object_storage": "s3",
            "durability": {
                "synchronous_commit": "on",
                "fsync": "on",
                "wal_level": "replica",
            },
            "cutover_authorised": False,
            "cutover_env": "false",
        },
    )
    monkeypatch.setattr(
        "persistence.snapshot_workers.run_reconcile_schedule",
        lambda *_a, **_k: EXIT_OK,
    )
    monkeypatch.setattr(
        "persistence.snapshot_workers.run_claim_capture_upload",
        lambda *_a, **_k: EXIT_OK,
    )
    monkeypatch.setattr(
        "persistence.snapshot_workers.run_recover_publication",
        lambda *_a, **_k: EXIT_OK,
    )
    code = main(
        [
            "prep-pass",
            "--allow-production",
            "--asset",
            str(asset),
        ],
        environ={
            "DENT_DEPLOYMENT_MODE": "production",
            "DENT_OBJECT_STORAGE": "s3",
            "DENT_CUTOVER_AUTHORISED": "false",
            "DENT_STAGE21_DSN": "postgresql://invalid.example/dent",
        },
    )
    out = capsys.readouterr().out
    assert code == EXIT_OK
    payload = json.loads(out.strip().splitlines()[-1])
    assert payload["command"] == "prod-pass"
    assert payload["live"] is True
    assert payload["dry_run"] is False
    assert payload["worker_role"] == "production"
    assert payload["url_flip"] is False
    assert payload["cutover_authorised"] is False


def test_prod_worker_scripts_and_toml_exist():
    workers = _BACKEND.parent / "deploy" / "workers"
    assert (workers / "run_prod_pass.sh").is_file()
    assert (workers / "railway.prod.toml").is_file()
    text = (workers / "run_prod_pass.sh").read_text(encoding="utf-8")
    assert "--allow-production" in text
    assert "DENT_WORKERS_AWAIT_DATA_PLANE" in text
    assert "url_flip" in text
    toml = (workers / "railway.prod.toml").read_text(encoding="utf-8")
    assert "run_prod_pass.sh" in toml
    assert "dent-snapshot-workers" in toml
