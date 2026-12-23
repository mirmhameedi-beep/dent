"""Class C worker roles. Each invocation is one OS process.

``writer`` commits a durable PostgreSQL tip (and, when asked, a published
snapshot) then stops via ``os._exit`` or an infinite sleep so the parent can
``TerminateProcess`` / ``SIGKILL`` it. Snapshot bytes go to the test directory
store, or to ``S3ObjectStorage`` on the parent's moto HTTP server when the job
says ``moto_s3``. That server is not a live bucket.

``recover`` is a new interpreter: empty ``StoneCache``, ``recover_stone_state``,
then an independent ``reconstruct_to_seq``. It writes a result file and exits
0 only when both agree with the pre-death tip record.
"""
from __future__ import annotations

import argparse
import atexit
import json
import os
import sys
import threading
import time
import traceback
import uuid
from pathlib import Path
from typing import Any

import psycopg
from psycopg.pq import TransactionStatus
from psycopg.rows import dict_row

from persistence.contracts import AuthenticatedPrincipal, StrikeRequest
from persistence.object_storage import build_dentsnp1_metadata, snapshot_object_key
from persistence.pinned_capture import export_dentsnp1_from_capture
from persistence.reconstruction import hardness_lut_sha256, reconstruct_to_seq
from persistence.snapshot_publish import PublishStatus, verify_and_publish_snapshot
from persistence.snapshot_recovery import recover_stone_state
from persistence.stone_service import StoneCache, StrikeService
from persistence.tests.class_c_directory_storage import (
    CLASS_C_OS_EXIT_CODE,
    DirectoryObjectStorage,
    atomic_write_json,
)
from persistence.tests.conftest import face_ray, miss_ray
from persistence.tests.db_guard import assert_test_dsn
from physics.asset import load_stone_binary

_SCENARIOS = frozenset(
    {"durable_hang", "durable_os_exit", "partial_open_tx", "genesis_hang"}
)
_SNAPSHOT_KEY_PREFIX = "dent/v1/stones/"


def _storage_backend(job: dict) -> str:
    backend = str(job.get("storage_backend") or "directory")
    if backend not in {"directory", "moto_s3"}:
        raise RuntimeError(f"unknown storage_backend {backend!r}")
    return backend


def _open_storage(job: dict):
    """Directory store, or S3ObjectStorage pointed at the shared moto server.

    ``mock_aws()`` is not used. A fresh interpreter only sees objects the moto
    HTTP server kept after the writer process died.
    """
    backend = _storage_backend(job)
    if backend == "directory":
        return DirectoryObjectStorage(job["object_dir"])
    from persistence.tests.class_c_moto_s3 import open_moto_storage

    return open_moto_storage(job["s3"])


class _HaltBeforeSnapshotPut:
    """Sleep inside the production ``PutObject`` call, before HTTP is sent.

    Probe keys are forwarded so adapter startup can still prove conditional
    writes. A snapshot key is recorded and then this process waits to be
    killed. The adapter's single ``PutObject`` has no multipart leftover, so
    the key must stay absent. This is not a live bucket.
    """

    def __init__(self, inner: Any, marker: Path) -> None:
        self._inner = inner
        self._marker = marker

    def put_object(self, **kwargs: Any) -> Any:
        key = str(kwargs.get("Key") or "")
        if key.startswith("dent-internal/"):
            return self._inner.put_object(**kwargs)
        if not key.startswith(_SNAPSHOT_KEY_PREFIX):
            raise RuntimeError(f"refusing to halt unexpected key {key!r}")
        atomic_write_json(
            self._marker,
            {
                "halted": True,
                "key": key,
                "pid": os.getpid(),
                "before": "PutObject",
            },
        )
        while True:
            time.sleep(0.25)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


def _guard_schema(dsn: str, schema: str) -> None:
    if not schema.startswith("dent_class_c_") or schema == "public":
        raise RuntimeError(f"refusing Class C work on schema {schema!r}")
    with psycopg.connect(assert_test_dsn(dsn)) as conn:
        current = conn.execute("SELECT current_schema()").fetchone()
        if current is None or current[0] != schema:
            seen = None if current is None else current[0]
            raise RuntimeError(
                f"refusing to write: current_schema={seen!r} expected {schema!r}"
            )
        found = conn.execute(
            """
            SELECT 1
            FROM information_schema.tables
            WHERE table_schema = %s AND table_name = 'stones'
            """,
            (schema,),
        ).fetchone()
        if found is None:
            raise RuntimeError(f"stones is missing from schema {schema}")


def _request(stone_id: uuid.UUID, *, miss: bool) -> StrikeRequest:
    origin, direction = miss_ray() if miss else face_ray()
    return StrikeRequest(
        stone_id=stone_id,
        client_strike_uuid=uuid.uuid4(),
        origin_fix=origin,
        dir_fix=direction,
        tool_class="chisel",
    )


def _accept(service: StrikeService, stone_id: uuid.UUID, principal, n: int) -> None:
    for _ in range(n):
        result = service.process_strike(principal, _request(stone_id, miss=False))
        if result.outcome_kind != "accepted":
            raise RuntimeError(f"expected accepted strike, got {result!r}")


def _reject(service: StrikeService, stone_id: uuid.UUID, principal, n: int) -> None:
    for _ in range(n):
        result = service.process_strike(principal, _request(stone_id, miss=True))
        if result.outcome_kind not in {
            "miss",
            "topology_reject",
            "insufficient_local_capacity",
        }:
            raise RuntimeError(f"expected rejected strike, got {result!r}")


def _read_tip(dsn: str, stone_id: uuid.UUID) -> dict:
    with psycopg.connect(dsn, row_factory=dict_row) as conn:
        row = conn.execute(
            """
            SELECT seq, state_version, life_spent, action_count, "L0",
                   mass_dfix, consumed_ordinary_dfix, terminal_disposal_dfix,
                   occupied_count, iso_count, completed, quarantined,
                   event_chain_digest, last_snapshot_id, last_snapshot_seq,
                   last_verified_at_seq, engine_version,
                   asset_binary_sha256, hardness_lut_sha256
            FROM stones WHERE stone_id = %s
            """,
            (stone_id,),
        ).fetchone()
    if row is None:
        raise RuntimeError(f"stone {stone_id} disappeared")
    return {
        "tip_seq": int(row["seq"]),
        "state_version": int(row["state_version"]),
        "life_spent": int(row["life_spent"]),
        "action_count": int(row["action_count"]),
        "L0": int(row["L0"]),
        "mass_dfix": int(row["mass_dfix"]),
        "consumed_ordinary_dfix": int(row["consumed_ordinary_dfix"]),
        "terminal_disposal_dfix": int(row["terminal_disposal_dfix"]),
        "occupied_count": int(row["occupied_count"]),
        "iso_count": int(row["iso_count"]),
        "completed": bool(row["completed"]),
        "quarantined": bool(row["quarantined"]),
        "event_chain_digest": str(row["event_chain_digest"]).strip(),
        "last_snapshot_id": (
            None if row["last_snapshot_id"] is None else str(row["last_snapshot_id"])
        ),
        "last_snapshot_seq": (
            None if row["last_snapshot_seq"] is None else int(row["last_snapshot_seq"])
        ),
        "last_verified_at_seq": int(row["last_verified_at_seq"]),
        "engine_version": str(row["engine_version"]),
        "asset_binary_sha256": str(row["asset_binary_sha256"]).strip(),
        "hardness_lut_sha256": str(row["hardness_lut_sha256"]).strip(),
    }


def _publish(service, storage, asset, stone_id: uuid.UUID, seq: int) -> tuple[str, str]:
    capture = service.capture_pinned_state(
        stone_id, target_seq=seq, use_fast_core=False
    )
    if int(capture.seq) != seq:
        raise RuntimeError(f"capture seq {capture.seq} != target {seq}")
    payload = export_dentsnp1_from_capture(capture)
    key = snapshot_object_key(stone_id, seq=seq, state_version=seq)
    metadata = build_dentsnp1_metadata(
        stone_id=stone_id, seq=seq, state_version=seq, payload=payload
    )
    storage.put_if_absent(key, payload, metadata)
    published = verify_and_publish_snapshot(
        dsn=service.dsn,
        storage=storage,
        object_key=key,
        asset=asset,
        expected_stone_id=stone_id,
        expected_seq=seq,
        use_fast_core=False,
    )
    if published.status not in (PublishStatus.PUBLISHED, PublishStatus.IDEMPOTENT):
        raise RuntimeError(f"publish status {published.status}")
    return key, metadata.content_sha256


def _hold_open_transaction(
    dsn: str, stone_id: uuid.UUID, marker: Path, error_path: Path
) -> None:
    """UPDATE quarantined and leave the transaction open until the process dies."""
    try:
        conn = psycopg.connect(dsn, autocommit=False)
        conn.execute(
            "UPDATE stones SET quarantined = true WHERE stone_id = %s",
            (stone_id,),
        )
        if conn.info.transaction_status != TransactionStatus.INTRANS:
            raise RuntimeError(
                f"expected an open transaction, got {conn.info.transaction_status}"
            )
        with psycopg.connect(dsn, row_factory=dict_row) as other:
            visible = other.execute(
                "SELECT quarantined FROM stones WHERE stone_id = %s",
                (stone_id,),
            ).fetchone()
        if visible is None or bool(visible["quarantined"]) is not False:
            raise RuntimeError(f"uncommitted quarantined update was visible: {visible}")
        atomic_write_json(marker, {"held": True, "pid": os.getpid()})
        while True:
            time.sleep(0.25)
            if conn.closed:
                raise RuntimeError("open transaction connection closed")
    except Exception as exc:
        atomic_write_json(error_path, {"error": f"{type(exc).__name__}: {exc}"})
        raise


def _wait_file(path: Path, error_path: Path, timeout: float) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if error_path.is_file():
            raise RuntimeError(error_path.read_text(encoding="utf-8"))
        if path.is_file():
            return
        time.sleep(0.05)
    raise TimeoutError(f"timed out waiting for {path}")


def _halt_with_open_transaction(job: dict, service, storage, asset, stone_id) -> None:
    tip = _read_tip(job["dsn"], stone_id)
    capture = service.capture_pinned_state(
        stone_id, target_seq=tip["tip_seq"], use_fast_core=False
    )
    payload = export_dentsnp1_from_capture(capture)
    key = snapshot_object_key(
        stone_id, seq=tip["tip_seq"], state_version=tip["tip_seq"]
    )
    metadata = build_dentsnp1_metadata(
        stone_id=stone_id,
        seq=tip["tip_seq"],
        state_version=tip["tip_seq"],
        payload=payload,
    )
    marker = Path(job["lock_path"])
    error_path = Path(job["lock_error_path"])
    thread = threading.Thread(
        target=_hold_open_transaction,
        args=(job["dsn"], stone_id, marker, error_path),
        name="class-c-open-tx",
        daemon=True,
    )
    thread.start()
    _wait_file(marker, error_path, timeout=60)
    if not thread.is_alive():
        raise RuntimeError("open-transaction thread exited before the halt point")
    backend = _storage_backend(job)
    if backend == "directory":
        # Fsyncs the unpublished object, writes the halt marker, then sleeps.
        storage.halt_before_rename_marker = Path(job["halt_path"])
    else:
        # Production put_if_absent issues one PutObject. Sleep before that
        # request is sent so the killed process leaves no visible key.
        client = getattr(storage, "_client", None)
        if client is None:
            raise RuntimeError(
                "S3ObjectStorage has no _client; cannot halt before PutObject"
            )
        storage._client = _HaltBeforeSnapshotPut(client, Path(job["halt_path"]))
    storage.put_if_absent(key, payload, metadata)
    raise RuntimeError("halted put_if_absent returned")


def _run_writer(job: dict) -> None:
    clean_path = Path(job["clean_exit_path"])

    def _mark_clean() -> None:
        clean_path.write_text(json.dumps({"pid": os.getpid()}) + "\n", encoding="utf-8")

    atexit.register(_mark_clean)
    scenario = str(job["scenario"])
    if scenario not in _SCENARIOS:
        raise RuntimeError(f"unknown scenario {scenario}")
    print(f"class_c writer scenario={scenario} pid={os.getpid()}", flush=True)
    _guard_schema(job["dsn"], job["schema"])
    stone_id = uuid.UUID(str(job["stone_id"]))
    asset_path = Path(job["asset_path"])
    asset = load_stone_binary(asset_path, verify_connectivity=True)
    storage = _open_storage(job)
    service = StrikeService(
        job["dsn"],
        asset,
        asset_path,
        cache=StoneCache(),
        use_pool=False,
    )
    principal = AuthenticatedPrincipal(principal_id=uuid.uuid4())
    service.bootstrap_stone(stone_id)
    accept_before = int(job["accept_before"])
    _accept(service, stone_id, principal, accept_before)
    midpoint = _read_tip(job["dsn"], stone_id)
    if midpoint["tip_seq"] != accept_before:
        raise RuntimeError(
            f"tip after initial strikes is {midpoint['tip_seq']}, want {accept_before}"
        )
    snapshot_key = None
    snapshot_sha = None
    if job["publish"]:
        snapshot_key, snapshot_sha = _publish(
            service, storage, asset, stone_id, accept_before
        )
    _reject(service, stone_id, principal, int(job["miss_after"]))
    _accept(service, stone_id, principal, int(job["accept_after"]))
    record = _read_tip(job["dsn"], stone_id)
    expect_tip = accept_before + int(job["accept_after"])
    if record["tip_seq"] != expect_tip:
        raise RuntimeError(f"committed tip {record['tip_seq']} != {expect_tip}")
    if record["quarantined"]:
        raise RuntimeError("committed tip is quarantined before the crash point")
    if job["publish"]:
        if record["last_snapshot_seq"] != accept_before:
            raise RuntimeError(
                f"last_snapshot_seq {record['last_snapshot_seq']} != {accept_before}"
            )
    elif record["last_snapshot_seq"] is not None:
        raise RuntimeError("genesis scenario published a snapshot pointer")
    record.update(
        {
            "pid": os.getpid(),
            "executable": sys.executable,
            "scenario": scenario,
            "snapshot_object_key": snapshot_key,
            "snapshot_sha256": snapshot_sha,
            "publish": bool(job["publish"]),
        }
    )
    atomic_write_json(Path(job["ready_path"]), record)
    print(
        f"class_c writer ready tip={record['tip_seq']} "
        f"snapshot={record['last_snapshot_seq']}",
        flush=True,
    )
    if scenario == "durable_os_exit":
        sys.stdout.flush()
        sys.stderr.flush()
        os._exit(CLASS_C_OS_EXIT_CODE)
    if scenario == "partial_open_tx":
        _halt_with_open_transaction(job, service, storage, asset, stone_id)
        return
    while True:
        time.sleep(0.25)


def _run_recover(job: dict) -> int:
    print(f"class_c recover pid={os.getpid()}", flush=True)
    _guard_schema(job["dsn"], job["schema"])
    ready = json.loads(Path(job["ready_path"]).read_text(encoding="utf-8"))
    stone_id = uuid.UUID(str(job["stone_id"]))
    asset = load_stone_binary(job["asset_path"], verify_connectivity=True)
    cache = StoneCache()
    cache_was_empty = cache.get(stone_id) is None
    storage = _open_storage(job)
    result = recover_stone_state(
        dsn=job["dsn"],
        storage=storage,
        asset=asset,
        stone_id=stone_id,
        cache=cache,
        use_fast_core=False,
    )
    with psycopg.connect(job["dsn"], row_factory=dict_row) as conn:
        live = conn.execute(
            """
            SELECT seq, state_version, life_spent, action_count, "L0",
                   mass_dfix, consumed_ordinary_dfix, terminal_disposal_dfix,
                   occupied_count, iso_count, completed, quarantined,
                   event_chain_digest, last_snapshot_seq, last_verified_at_seq,
                   engine_version, asset_binary_sha256, hardness_lut_sha256
            FROM stones WHERE stone_id = %s
            """,
            (stone_id,),
        ).fetchone()
        if live is None:
            raise RuntimeError("stone missing during independent reconstruct")
        recon = reconstruct_to_seq(
            conn,
            stone_id=stone_id,
            asset=asset,
            target_seq=int(live["seq"]),
            expected_engine_version=str(live["engine_version"]),
            asset_binary_sha256=str(live["asset_binary_sha256"]).strip(),
            hardness_sha256=str(live["hardness_lut_sha256"]).strip(),
            compute_tip_fingerprint=True,
        )
    installed = cache.get(stone_id)
    live_digest = str(live["event_chain_digest"]).strip()
    ready_digest = str(ready["event_chain_digest"]).strip()
    independent_fp = recon.tip_physical_fingerprint
    matches_independent = bool(
        result.success
        and result.recovered_seq == int(live["seq"])
        and result.recovered_state_version == int(live["state_version"])
        and result.event_chain_digest == live_digest
        and result.event_chain_digest == recon.tip_event_chain_digest
        and result.life_spent == int(live["life_spent"])
        and result.life_remaining == int(live["L0"]) - int(live["life_spent"])
        and result.consumed_ordinary == int(live["consumed_ordinary_dfix"])
        and result.terminal_disposal == int(live["terminal_disposal_dfix"])
        and result.mass_dfix == int(live["mass_dfix"])
        and result.occupied_count == int(live["occupied_count"])
        and result.iso_count == int(live["iso_count"])
        and result.completed == bool(live["completed"])
        and result.physical_fingerprint == independent_fp
        and installed is not None
        and installed.state_version == int(live["seq"])
        and installed.physical_fingerprint() == independent_fp
        and installed.action_count == int(live["action_count"])
        and int(recon.state.action_count) == int(live["action_count"])
        and bool(live["quarantined"]) is False
        and str(live["asset_binary_sha256"]).strip() == asset.binary_file_sha256
        and str(live["hardness_lut_sha256"]).strip() == hardness_lut_sha256(asset)
    )
    live_snapshot = (
        None if live["last_snapshot_seq"] is None else int(live["last_snapshot_seq"])
    )
    matches_ready = bool(
        matches_independent
        and int(live["seq"]) == int(ready["tip_seq"])
        and live_digest == ready_digest
        and int(live["life_spent"]) == int(ready["life_spent"])
        and int(live["mass_dfix"]) == int(ready["mass_dfix"])
        and int(live["occupied_count"]) == int(ready["occupied_count"])
        and int(live["iso_count"]) == int(ready["iso_count"])
        and bool(live["completed"]) == bool(ready["completed"])
        and int(live["action_count"]) == int(ready["action_count"])
        and live_snapshot == ready["last_snapshot_seq"]
        and result.recovered_seq == int(ready["tip_seq"])
        and result.event_chain_digest == ready_digest
    )
    payload = {
        "pid": os.getpid(),
        "executable": sys.executable,
        "success": bool(result.success),
        "outcome": result.outcome.value,
        "recovery_source": (
            None if result.recovery_source is None else result.recovery_source.value
        ),
        "recovered_seq": result.recovered_seq,
        "snapshot_seq": result.snapshot_seq,
        "events_replayed": result.events_replayed,
        "event_chain_digest": result.event_chain_digest,
        "physical_fingerprint": result.physical_fingerprint,
        "independent_fingerprint": independent_fp,
        "independent_digest": recon.tip_event_chain_digest,
        "life_spent": result.life_spent,
        "mass_dfix": result.mass_dfix,
        "occupied_count": result.occupied_count,
        "iso_count": result.iso_count,
        "completed": result.completed,
        "cache_installed": bool(result.cache_installed),
        "cache_was_empty_before": cache_was_empty,
        "cache_state_version": None if installed is None else int(installed.state_version),
        "fallback_required": bool(result.fallback_required),
        "watermark_advanced": bool(result.watermark_advanced),
        "last_snapshot_seq_after": live_snapshot,
        "quarantined_after": bool(live["quarantined"]),
        "matches_independent": matches_independent,
        "matches_ready_tip": matches_ready,
        "detail": result.detail,
        "error": None,
    }
    atomic_write_json(Path(job["result_path"]), payload)
    if not matches_ready or not result.success:
        print(f"class_c recover mismatch detail={result.detail}", flush=True)
        return 1
    print(
        f"class_c recover ok outcome={result.outcome.value} "
        f"tip={result.recovered_seq} snapshot={result.snapshot_seq}",
        flush=True,
    )
    return 0


def _load_job(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("role", choices=("writer", "recover"))
    parser.add_argument("--job", type=Path, required=True)
    args = parser.parse_args(argv)
    job = _load_job(args.job)
    if args.role == "writer":
        try:
            _run_writer(job)
        except SystemExit:
            raise
        except Exception as exc:
            traceback.print_exc()
            try:
                atomic_write_json(
                    Path(job["error_path"]),
                    {"error": f"{type(exc).__name__}: {exc}"},
                )
            except Exception:
                traceback.print_exc()
            return 2
        return 0
    try:
        return _run_recover(job)
    except Exception as exc:
        traceback.print_exc()
        try:
            atomic_write_json(
                Path(job["result_path"]),
                {
                    "success": False,
                    "matches_independent": False,
                    "matches_ready_tip": False,
                    "error": f"{type(exc).__name__}: {exc}",
                    "pid": os.getpid(),
                },
            )
        except Exception:
            traceback.print_exc()
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
