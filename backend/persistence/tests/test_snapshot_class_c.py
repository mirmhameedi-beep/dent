"""Class C — OS process death, then a fresh interpreter recovers the tip.

Process A commits strikes and (when the scenario publishes) a verified snapshot.
The parent then either kills that process or lets it ``os._exit``. Process B is
a new Python interpreter with an empty stone cache. It calls
``recover_stone_state`` and checks the installed tip against
``reconstruct_to_seq`` and against the tip Process A recorded after commit.

The directory-store drills fsync snapshot bytes under a shared directory.
The moto drills use ``S3ObjectStorage`` against one moto HTTP server on
127.0.0.1, shared by process A and process B. ``mock_aws()`` is not used: it
would not survive process death. That server is not a live bucket and these
tests are not marked ``s3_live``.

Marked ``slow`` and ``class_c`` so the PR fast tier does not run the drills.
``stone_snapshots.payload`` stays NULL. Launch p95 and production cutover are
out of scope.

The fast tests below only check the directory-store contract. They are not
Class C stone-recovery evidence.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

import psycopg
import pytest
from psycopg.rows import dict_row

from persistence.migrate import migration_files
from persistence.object_storage import (
    PROBE_OBJECT_KEY_PREFIX,
    SNAPSHOT_OBJECT_KEY_PREFIX,
    build_dentsnp1_metadata,
    snapshot_object_key,
)
from persistence.tests.class_c_directory_storage import (
    CLASS_C_OS_EXIT_CODE,
    PROBE_PAYLOAD,
    PROBE_SEQ,
    PROBE_STONE_ID,
    DirectoryObjectStorage,
    atomic_write_json,
)
from persistence.tests.conftest import ASSET_PATH

_BACKEND = Path(__file__).resolve().parents[2]
_SCHEMA_RE = re.compile(r"^dent_class_c_[0-9a-f]{16}$")
_WRITER_TIMEOUT_S = 300.0
_RECOVER_TIMEOUT_S = 300.0
_BACKEND_GONE_TIMEOUT_S = 20.0


def _child_env() -> dict[str, str]:
    env = os.environ.copy()
    backend = str(_BACKEND)
    previous = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = backend if not previous else backend + os.pathsep + previous
    env["PYTHONUNBUFFERED"] = "1"
    return env


def _tail(path: Path, limit: int = 80) -> str:
    if not path.is_file():
        return f"(missing {path.name})"
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    return "\n".join(lines[-limit:])


def _explain(log_path: Path, error_path: Path | None = None) -> str:
    parts = [f"--- {log_path.name} ---\n{_tail(log_path)}"]
    if error_path is not None and error_path.is_file():
        parts.append(
            f"--- {error_path.name} ---\n{error_path.read_text(encoding='utf-8', errors='replace')}"
        )
    return "\n".join(parts)


def _split_sql(script: str) -> list[str]:
    """Split a migration script on semicolons that are not inside quotes or comments."""
    statements: list[str] = []
    buf: list[str] = []
    i = 0
    n = len(script)
    in_single = False
    in_line = False
    in_block = False
    dollar: str | None = None
    while i < n:
        ch = script[i]
        nxt = script[i + 1] if i + 1 < n else ""
        if in_line:
            buf.append(ch)
            if ch == "\n":
                in_line = False
            i += 1
            continue
        if in_block:
            buf.append(ch)
            if ch == "*" and nxt == "/":
                buf.append(nxt)
                i += 2
                in_block = False
                continue
            i += 1
            continue
        if dollar is not None:
            if script.startswith(dollar, i):
                buf.append(dollar)
                i += len(dollar)
                dollar = None
                continue
            buf.append(ch)
            i += 1
            continue
        if in_single:
            buf.append(ch)
            if ch == "'" and nxt == "'":
                buf.append(nxt)
                i += 2
                continue
            if ch == "'":
                in_single = False
            i += 1
            continue
        if ch == "-" and nxt == "-":
            buf.append("--")
            i += 2
            in_line = True
            continue
        if ch == "/" and nxt == "*":
            buf.append("/*")
            i += 2
            in_block = True
            continue
        if ch == "'":
            in_single = True
            buf.append(ch)
            i += 1
            continue
        if ch == "$":
            matched = re.match(r"\$[A-Za-z0-9_]*\$", script[i:])
            if matched:
                dollar = matched.group(0)
                buf.append(dollar)
                i += len(dollar)
                continue
        if ch == ";":
            statement = "".join(buf).strip()
            if _substantive_sql(statement):
                statements.append(statement)
            buf = []
            i += 1
            continue
        buf.append(ch)
        i += 1
    tail = "".join(buf).strip()
    if _substantive_sql(tail):
        statements.append(tail)
    return statements


def _substantive_sql(statement: str) -> bool:
    without = re.sub(r"/\*.*?\*/", "", statement, flags=re.S)
    without = re.sub(r"--[^\n]*", "", without)
    return bool(without.strip())


def _specialize_dsn(base_dsn: str, schema: str, application_name: str) -> str:
    if not _SCHEMA_RE.fullmatch(schema):
        raise ValueError(f"unsafe schema name {schema!r}")
    from psycopg.conninfo import conninfo_to_dict, make_conninfo

    info = conninfo_to_dict(base_dsn)
    info["application_name"] = application_name
    existing = str(info.get("options") or "")
    if f"search_path={schema}" not in existing:
        info["options"] = f"{existing} -c search_path={schema}".strip()
    cleaned = {key: value for key, value in info.items() if value is not None}
    return make_conninfo(**cleaned)


def _apply_migrations(schema_dsn: str, schema: str) -> None:
    with psycopg.connect(schema_dsn, autocommit=False) as conn:
        current = conn.execute("SELECT current_schema()").fetchone()
        seen = None if current is None else current[0]
        if seen != schema:
            raise RuntimeError(
                f"disposable search_path landed on {seen!r}, expected {schema!r}"
            )
        for path in migration_files():
            for statement in _split_sql(path.read_text(encoding="utf-8")):
                try:
                    conn.execute(statement)
                except Exception as exc:
                    raise RuntimeError(
                        f"{path.name} failed on: {statement[:200]!r}"
                    ) from exc
            conn.commit()
        found = conn.execute(
            """
            SELECT n.nspname
            FROM pg_class c
            JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE c.relname = 'stones' AND n.nspname = %s
            """,
            (schema,),
        ).fetchone()
        if found is None:
            raise RuntimeError(f"stones was not created in schema {schema}")


def _create_disposable(base_dsn: str, schema: str) -> tuple[str, str, str]:
    hex16 = schema.removeprefix("dent_class_c_")
    with psycopg.connect(base_dsn, autocommit=True) as conn:
        conn.execute(
            psycopg.sql.SQL("CREATE SCHEMA {}").format(psycopg.sql.Identifier(schema))
        )
    writer = _specialize_dsn(base_dsn, schema, f"dent_class_c_w_{hex16}")
    recover = _specialize_dsn(base_dsn, schema, f"dent_class_c_r_{hex16}")
    parent = _specialize_dsn(base_dsn, schema, f"dent_class_c_p_{hex16}")
    _apply_migrations(writer, schema)
    return writer, recover, parent


def _drop_schema(base_dsn: str, schema: str) -> None:
    if not _SCHEMA_RE.fullmatch(schema):
        raise ValueError(schema)
    with psycopg.connect(base_dsn, autocommit=True) as conn:
        conn.execute(
            psycopg.sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(
                psycopg.sql.Identifier(schema)
            )
        )


def _public_stone_count(base_dsn: str) -> int | None:
    try:
        with psycopg.connect(base_dsn) as conn:
            row = conn.execute("SELECT count(*) FROM public.stones").fetchone()
    except psycopg.errors.UndefinedTable:
        return None
    if row is None:
        return None
    return int(row[0])


def _wait_until_file(
    path: Path, proc: subprocess.Popen, log_path: Path, timeout: float
) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if path.is_file() and path.stat().st_size > 0:
            return
        if proc.poll() is not None:
            raise AssertionError(
                f"writer exited early rc={proc.returncode}\n{_explain(log_path)}"
            )
        time.sleep(0.1)
    raise AssertionError(f"timed out waiting for {path.name}\n{_explain(log_path)}")


def _wait_application_gone(base_dsn: str, application_name: str) -> None:
    deadline = time.monotonic() + _BACKEND_GONE_TIMEOUT_S
    last = None
    while time.monotonic() < deadline:
        with psycopg.connect(base_dsn) as conn:
            row = conn.execute(
                "SELECT count(*) FROM pg_stat_activity WHERE application_name = %s",
                (application_name,),
            ).fetchone()
        last = 0 if row is None else int(row[0])
        if last == 0:
            return
        time.sleep(0.1)
    raise AssertionError(f"{application_name} still has {last} backends")


def _scenario_fields(scenario: str) -> dict:
    if scenario == "genesis_hang":
        return {
            "publish": False,
            "accept_before": 3,
            "miss_after": 0,
            "accept_after": 0,
            "expect_outcome": "success_genesis",
            "expect_source": "genesis",
            "stop": "kill",
        }
    if scenario in {"durable_hang", "durable_os_exit", "partial_open_tx"}:
        return {
            "publish": True,
            "accept_before": 2,
            "miss_after": 1,
            "accept_after": 2,
            "expect_outcome": "success_snapshot",
            "expect_source": "snapshot",
            "stop": "os_exit" if scenario == "durable_os_exit" else "kill",
        }
    raise AssertionError(f"unknown scenario {scenario}")


def _read_stone(dsn: str, stone_id: str) -> tuple[dict, dict]:
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        registry = conn.execute(
            """
            SELECT count(*)::int AS n,
                   max(seq) AS max_seq,
                   bool_and(payload IS NULL) AS payloads_null
            FROM stone_snapshots
            WHERE stone_id = %s
            """,
            (stone_id,),
        ).fetchone()
        tip = conn.execute(
            """
            SELECT seq, event_chain_digest, quarantined, completed,
                   last_snapshot_seq, last_verified_at_seq, life_spent, mass_dfix,
                   occupied_count, iso_count
            FROM stones WHERE stone_id = %s
            """,
            (stone_id,),
        ).fetchone()
        stone_count = conn.execute(
            "SELECT count(*)::int AS stone_count FROM stones"
        ).fetchone()
    if registry is None or tip is None or stone_count is None:
        raise AssertionError("disposable schema did not return stone rows")
    tip = dict(tip)
    tip["stone_count"] = int(stone_count["stone_count"])
    return dict(registry), tip


def _open_check_store(job: dict, object_dir: Path):
    backend = str(job.get("storage_backend") or "directory")
    if backend == "directory":
        return DirectoryObjectStorage(object_dir)
    if backend == "moto_s3":
        from persistence.tests.class_c_moto_s3 import open_moto_storage

        return open_moto_storage(job["s3"])
    raise AssertionError(f"unknown storage_backend {backend!r}")


def _published_snapshot_keys(store) -> tuple[str, ...]:
    if isinstance(store, DirectoryObjectStorage):
        return store.published_object_keys()
    return store.list_keys(SNAPSHOT_OBJECT_KEY_PREFIX)


def _assert_no_multipart(raw: dict) -> None:
    """The adapter does not start multipart uploads. A halted PutObject leaves none."""
    import boto3
    from botocore.config import Config

    client = boto3.client(
        "s3",
        endpoint_url=str(raw["endpoint_url"]),
        aws_access_key_id=str(raw["access_key_id"]),
        aws_secret_access_key=str(raw["secret_access_key"]),
        region_name=str(raw["region"]),
        config=Config(
            signature_version="s3v4",
            s3={"addressing_style": str(raw["addressing_style"])},
            retries={"max_attempts": 2, "mode": "standard"},
            connect_timeout=2,
            read_timeout=10,
        ),
    )
    response = client.list_multipart_uploads(Bucket=str(raw["bucket"]))
    uploads = response.get("Uploads") or []
    assert list(uploads) == []


def _run_class_c(
    base_dsn: str, scenario: str, *, storage_backend: str = "directory"
) -> None:
    if storage_backend not in {"directory", "moto_s3"}:
        raise AssertionError(f"unknown storage_backend {storage_backend!r}")
    fields = _scenario_fields(scenario)
    schema = f"dent_class_c_{uuid.uuid4().hex[:16]}"
    public_before = _public_stone_count(base_dsn)
    moto = None
    try:
        if storage_backend == "moto_s3":
            from persistence.tests.class_c_moto_s3 import ClassCMotoS3

            moto = ClassCMotoS3()
        try:
            writer_dsn, recover_dsn, parent_dsn = _create_disposable(base_dsn, schema)
        except psycopg.errors.InsufficientPrivilege as exc:
            pytest.skip(f"cannot create disposable schema: {exc}")
        with tempfile.TemporaryDirectory(prefix="dent_class_c_") as raw:
            work = Path(raw)
            object_dir = work / "object_store"
            ready_path = work / "ready.json"
            result_path = work / "result.json"
            clean_path = work / "clean_exit.json"
            halt_path = work / "halt.json"
            lock_path = work / "lock_held.json"
            error_path = work / "writer_error.json"
            lock_error_path = work / "lock_error.json"
            job_path = work / "job.json"
            writer_log = work / "writer.log"
            recover_log = work / "recover.log"
            stone_id = str(uuid.uuid4())
            hex16 = schema.removeprefix("dent_class_c_")
            job = {
                "scenario": scenario,
                "dsn": writer_dsn,
                "schema": schema,
                "stone_id": stone_id,
                "asset_path": str(ASSET_PATH),
                "object_dir": str(object_dir),
                "ready_path": str(ready_path),
                "result_path": str(result_path),
                "clean_exit_path": str(clean_path),
                "halt_path": str(halt_path),
                "lock_path": str(lock_path),
                "error_path": str(error_path),
                "lock_error_path": str(lock_error_path),
                "publish": fields["publish"],
                "accept_before": fields["accept_before"],
                "miss_after": fields["miss_after"],
                "accept_after": fields["accept_after"],
                "storage_backend": storage_backend,
            }
            if moto is not None:
                job["s3"] = moto.settings_dict()
            # Recoverer must use its own DSN so its backends are not mistaken
            # for the writer we just killed. The job file is rewritten below.
            atomic_write_json(job_path, job)
            writer_cmd = [
                sys.executable,
                "-m",
                "persistence.tests.class_c_worker",
                "writer",
                "--job",
                str(job_path),
            ]
            with writer_log.open("w", encoding="utf-8") as handle:
                proc = subprocess.Popen(
                    writer_cmd,
                    cwd=str(_BACKEND),
                    env=_child_env(),
                    stdout=handle,
                    stderr=subprocess.STDOUT,
                )
                try:
                    if scenario == "partial_open_tx":
                        _wait_until_file(
                            halt_path, proc, writer_log, _WRITER_TIMEOUT_S
                        )
                    elif fields["stop"] == "kill":
                        _wait_until_file(
                            ready_path, proc, writer_log, _WRITER_TIMEOUT_S
                        )
                    if fields["stop"] == "os_exit":
                        try:
                            return_code = proc.wait(timeout=_WRITER_TIMEOUT_S)
                        except subprocess.TimeoutExpired:
                            proc.kill()
                            proc.wait(timeout=30)
                            raise AssertionError(
                                "writer did not os._exit\n"
                                + _explain(writer_log, error_path)
                            ) from None
                        if return_code != CLASS_C_OS_EXIT_CODE:
                            raise AssertionError(
                                f"os._exit drill returned {return_code}, "
                                f"want {CLASS_C_OS_EXIT_CODE}\n"
                                + _explain(writer_log, error_path)
                            )
                    else:
                        if proc.poll() is not None:
                            raise AssertionError(
                                f"writer exited before kill rc={proc.returncode}\n"
                                + _explain(writer_log, error_path)
                            )
                        proc.kill()
                        return_code = proc.wait(timeout=30)
                        if return_code == 0 or return_code == CLASS_C_OS_EXIT_CODE:
                            raise AssertionError(
                                f"kill drill returned {return_code}; "
                                "expected OS termination\n"
                                + _explain(writer_log, error_path)
                            )
                finally:
                    if proc.poll() is None:
                        proc.kill()
                        proc.wait(timeout=30)
            if clean_path.exists():
                raise AssertionError(
                    "atexit ran after OS termination; Class C stop was not abrupt\n"
                    + _explain(writer_log, error_path)
                )
            if not ready_path.is_file():
                raise AssertionError(
                    "writer left no ready tip record\n" + _explain(writer_log, error_path)
                )
            ready = json.loads(ready_path.read_text(encoding="utf-8"))
            _wait_application_gone(base_dsn, f"dent_class_c_w_{hex16}")
            registry, tip = _read_stone(parent_dsn, stone_id)
            assert tip["stone_count"] == 1
            assert bool(tip["quarantined"]) is False
            assert int(tip["seq"]) == int(ready["tip_seq"])
            assert str(tip["event_chain_digest"]).strip() == ready["event_chain_digest"]
            assert int(tip["life_spent"]) == int(ready["life_spent"])
            assert int(tip["mass_dfix"]) == int(ready["mass_dfix"])
            pre_verified = int(tip["last_verified_at_seq"])
            pre_snapshot = (
                None
                if tip["last_snapshot_seq"] is None
                else int(tip["last_snapshot_seq"])
            )
            assert pre_snapshot == ready["last_snapshot_seq"]
            store = _open_check_store(job, object_dir)
            published = _published_snapshot_keys(store)
            if storage_backend == "moto_s3":
                assert store.list_keys(PROBE_OBJECT_KEY_PREFIX) == ()
                assert DirectoryObjectStorage(object_dir).published_object_keys() == ()
            if fields["publish"]:
                assert registry["n"] == 1
                assert int(registry["max_seq"]) == int(fields["accept_before"])
                assert registry["payloads_null"] is True
                assert ready["snapshot_object_key"] in published
                stored = store.get(ready["snapshot_object_key"])
                assert stored.metadata.content_sha256 == ready["snapshot_sha256"]
            else:
                assert registry["n"] == 0
                assert published == ()
            if scenario == "partial_open_tx":
                halt = json.loads(halt_path.read_text(encoding="utf-8"))
                assert halt["key"] not in published
                assert lock_path.is_file()
                if storage_backend == "directory":
                    assert store.partial_directory_count() >= 1
                else:
                    assert halt.get("before") == "PutObject"
                    assert store.exists(halt["key"]) is False
                    _assert_no_multipart(job["s3"])
            # Fresh interpreter. Rewrite the job DSN so recovery backends are distinct.
            job["dsn"] = recover_dsn
            atomic_write_json(job_path, job)
            with recover_log.open("w", encoding="utf-8") as handle:
                completed = subprocess.run(
                    [
                        sys.executable,
                        "-m",
                        "persistence.tests.class_c_worker",
                        "recover",
                        "--job",
                        str(job_path),
                    ],
                    cwd=str(_BACKEND),
                    env=_child_env(),
                    stdout=handle,
                    stderr=subprocess.STDOUT,
                    timeout=_RECOVER_TIMEOUT_S,
                    check=False,
                )
            if completed.returncode != 0 or not result_path.is_file():
                raise AssertionError(
                    f"recoverer failed rc={completed.returncode}\n"
                    + _explain(recover_log, result_path if result_path.is_file() else None)
                    + "\n"
                    + _explain(writer_log, error_path)
                )
            result = json.loads(result_path.read_text(encoding="utf-8"))
            assert result["success"] is True
            assert result["matches_independent"] is True
            assert result["matches_ready_tip"] is True
            assert result["outcome"] == fields["expect_outcome"]
            assert result["recovery_source"] == fields["expect_source"]
            assert result["fallback_required"] is False
            assert result["cache_installed"] is True
            assert result["cache_was_empty_before"] is True
            assert result["pid"] != ready["pid"]
            assert result["pid"] != os.getpid()
            assert ready["pid"] != os.getpid()
            assert result["executable"] == ready["executable"] == sys.executable
            assert result["recovered_seq"] == ready["tip_seq"]
            assert result["event_chain_digest"] == ready["event_chain_digest"]
            assert result["physical_fingerprint"] == result["independent_fingerprint"]
            if fields["publish"]:
                assert result["snapshot_seq"] == ready["last_snapshot_seq"]
                assert result["events_replayed"] == (
                    int(ready["tip_seq"]) - int(ready["last_snapshot_seq"])
                )
            else:
                assert result["snapshot_seq"] is None
                assert result["events_replayed"] == int(ready["tip_seq"])
            _registry_after, tip_after = _read_stone(parent_dsn, stone_id)
            assert int(tip_after["seq"]) == int(tip["seq"])
            assert (
                str(tip_after["event_chain_digest"]).strip()
                == str(tip["event_chain_digest"]).strip()
            )
            assert tip_after["last_snapshot_seq"] == tip["last_snapshot_seq"]
            assert int(tip_after["last_verified_at_seq"]) >= pre_verified
            assert bool(tip_after["quarantined"]) is False
            if fields["publish"]:
                assert _registry_after["n"] == 1
                assert _registry_after["payloads_null"] is True
            print(
                f"CLASS_C {scenario} storage={storage_backend} "
                f"writer_pid={ready['pid']} "
                f"recover_pid={result['pid']} outcome={result['outcome']} "
                f"tip={result['recovered_seq']} snapshot={result['snapshot_seq']} "
                f"replayed={result['events_replayed']} "
                f"watermark_advanced={result['watermark_advanced']}"
            )
    finally:
        if moto is not None:
            moto.stop()
        _drop_schema(base_dsn, schema)
        public_after = _public_stone_count(base_dsn)
        if public_before is not None and public_after is not None:
            assert public_after == public_before


def _probe(
    mode: str, root: Path, *, marker: Path | None = None, clean_exit: Path | None = None
) -> subprocess.Popen:
    log_path = root.parent / f"{mode}.log"
    # root may be the store directory; keep the log beside it.
    if root.name == "store":
        log_path = root.parent / f"{mode}.log"
    args = [
        sys.executable,
        "-m",
        "persistence.tests.class_c_directory_storage",
        mode,
        "--root",
        str(root),
    ]
    if marker is not None:
        args.extend(["--marker", str(marker)])
    if clean_exit is not None:
        args.extend(["--clean-exit", str(clean_exit)])
    handle = log_path.open("w", encoding="utf-8")
    proc = subprocess.Popen(
        args,
        cwd=str(_BACKEND),
        env=_child_env(),
        stdout=handle,
        stderr=subprocess.STDOUT,
    )
    proc._dent_log = handle  # type: ignore[attr-defined]
    proc._dent_log_path = log_path  # type: ignore[attr-defined]
    return proc


def _close_probe(proc: subprocess.Popen) -> None:
    handle = getattr(proc, "_dent_log", None)
    if handle is not None:
        handle.close()


# ---------------------------------------------------------------------------
# Fast directory-store contract. Not Class C stone recovery.
# ---------------------------------------------------------------------------


def test_directory_store_roundtrip_hides_partials(tmp_path: Path):
    storage = DirectoryObjectStorage(tmp_path)
    key = snapshot_object_key(PROBE_STONE_ID, seq=PROBE_SEQ, state_version=PROBE_SEQ)
    metadata = build_dentsnp1_metadata(
        stone_id=PROBE_STONE_ID,
        seq=PROBE_SEQ,
        state_version=PROBE_SEQ,
        payload=PROBE_PAYLOAD,
    )
    stored = storage.put_if_absent(key, PROBE_PAYLOAD, metadata)
    assert stored.created is True
    assert storage.get(key).payload == PROBE_PAYLOAD
    assert storage.exists(key) is True
    junk = tmp_path / ".partial" / "not-published"
    junk.mkdir(parents=True)
    (junk / "payload.bin").write_bytes(b"hidden")
    (junk / "meta.json").write_text("{}", encoding="utf-8")
    assert storage.published_object_keys() == (key,)
    assert storage.partial_directory_count() >= 1
    missing = snapshot_object_key(
        PROBE_STONE_ID, seq=PROBE_SEQ + 1, state_version=PROBE_SEQ + 1
    )
    assert storage.exists(missing) is False


def test_directory_store_survives_os_exit(tmp_path: Path):
    root = tmp_path / "store"
    clean = tmp_path / "clean_exit.txt"
    proc = _probe("put-exit", root, clean_exit=clean)
    try:
        return_code = proc.wait(timeout=60)
    finally:
        _close_probe(proc)
    log = _tail(proc._dent_log_path)  # type: ignore[attr-defined]
    assert return_code == CLASS_C_OS_EXIT_CODE, log
    assert not clean.exists(), log
    storage = DirectoryObjectStorage(root)
    key = snapshot_object_key(PROBE_STONE_ID, seq=PROBE_SEQ, state_version=PROBE_SEQ)
    assert storage.get(key).payload == PROBE_PAYLOAD


def test_directory_store_kill_before_rename_is_invisible(tmp_path: Path):
    root = tmp_path / "store"
    marker = tmp_path / "halt.json"
    clean = tmp_path / "clean_exit.txt"
    proc = _probe("halt", root, marker=marker, clean_exit=clean)
    try:
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            if marker.is_file():
                break
            if proc.poll() is not None:
                raise AssertionError(
                    f"probe exited early rc={proc.returncode}\n"
                    + _tail(proc._dent_log_path)  # type: ignore[attr-defined]
                )
            time.sleep(0.05)
        else:
            raise AssertionError(
                "halt marker missing\n" + _tail(proc._dent_log_path)  # type: ignore[attr-defined]
            )
        storage = DirectoryObjectStorage(root)
        assert storage.published_object_keys() == ()
        assert storage.partial_directory_count() >= 1
        assert proc.poll() is None
        proc.kill()
        return_code = proc.wait(timeout=30)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=30)
        _close_probe(proc)
    assert return_code != 0
    assert not clean.exists()
    storage = DirectoryObjectStorage(root)
    assert storage.published_object_keys() == ()
    assert storage.partial_directory_count() >= 1


# ---------------------------------------------------------------------------
# Class C stone recovery. Excluded from the default fast tier.
# ---------------------------------------------------------------------------


@pytest.mark.slow
@pytest.mark.class_c
def test_class_c_terminate_after_snapshot_and_tail(dsn, pg_available):
    """Kill process A after a committed snapshot and event tail; process B recovers."""
    _run_class_c(dsn, "durable_hang")


@pytest.mark.slow
@pytest.mark.class_c
def test_class_c_os_exit_after_snapshot_and_tail(dsn, pg_available):
    """os._exit skips atexit; a new interpreter still recovers the committed tip."""
    _run_class_c(dsn, "durable_os_exit")


@pytest.mark.slow
@pytest.mark.class_c
def test_class_c_kill_during_partial_snapshot_and_open_transaction(dsn, pg_available):
    """Kill during an unpublished object and an uncommitted quarantined update."""
    _run_class_c(dsn, "partial_open_tx")


@pytest.mark.slow
@pytest.mark.class_c
def test_class_c_terminate_genesis_replay_without_snapshot(dsn, pg_available):
    """Kill after committed strikes and no snapshot; process B replays from genesis."""
    _run_class_c(dsn, "genesis_hang")


@pytest.mark.slow
@pytest.mark.class_c
def test_class_c_moto_terminate_after_snapshot_and_tail(dsn, pg_available):
    """Kill process A after a moto S3 snapshot and tail; process B recovers.

    Both interpreters use ``S3ObjectStorage`` on one localhost moto server.
    Not a live bucket and not ``s3_live``.
    """
    _run_class_c(dsn, "durable_hang", storage_backend="moto_s3")


@pytest.mark.slow
@pytest.mark.class_c
def test_class_c_moto_os_exit_after_snapshot_and_tail(dsn, pg_available):
    """``os._exit`` after a moto S3 snapshot; a new interpreter still recovers the tip."""
    _run_class_c(dsn, "durable_os_exit", storage_backend="moto_s3")


@pytest.mark.slow
@pytest.mark.class_c
def test_class_c_moto_kill_during_partial_snapshot_and_open_transaction(
    dsn, pg_available
):
    """Kill before the unpublished ``PutObject`` and during an open transaction.

    The halted key stays absent. No multipart upload is left. Recovery uses the
    last published moto object plus the committed tail.
    """
    _run_class_c(dsn, "partial_open_tx", storage_backend="moto_s3")


@pytest.mark.slow
@pytest.mark.class_c
def test_class_c_moto_terminate_genesis_replay_without_snapshot(dsn, pg_available):
    """Kill with no moto object published; process B replays from genesis."""
    _run_class_c(dsn, "genesis_hang", storage_backend="moto_s3")
