"""Test-only local directory object store for the Class C restart drill.

A published key becomes visible only after payload and metadata are fsynced
and the staging directory is atomically renamed into ``objects/``. A killed
process may leave a private ``.partial`` directory. Readers never treat that
as a published object.

This is not a cloud object-storage adapter and not a production provider.
The publish path still stores ``stone_snapshots.payload`` as NULL. The Class C
drill uses this directory so a second OS process can read snapshot bytes the
first process fsynced before it was killed.
"""
from __future__ import annotations

import argparse
import atexit
import json
import os
import shutil
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from persistence.object_storage import (
    ImmutableObjectMetadata,
    InvalidObjectKeyError,
    ObjectIntegrityError,
    ObjectNotFoundError,
    ObjectStorage,
    ObjectStorageFailureError,
    RetrievedObject,
    StoredObjectRef,
    build_dentsnp1_metadata,
    list_prefix_bound,
    prepare_create,
    resolve_put_if_absent,
    sha256_hex,
    snapshot_object_key,
    validate_immutable_metadata,
    validate_object_key,
)

# Shared with the fast directory-store probes and the Class C os._exit drill.
CLASS_C_OS_EXIT_CODE = 91

PROBE_STONE_ID = uuid.UUID("00000000-0000-4000-8000-0000000000c1")
PROBE_PAYLOAD = b"class-c-directory-probe-v1"
PROBE_SEQ = 1


def atomic_write_json(path: Path, payload: Any) -> None:
    """Write JSON via temp file, fsync, then replace. Readers see the old file or the new one."""
    path.parent.mkdir(parents=True, exist_ok=True)
    data = (json.dumps(payload, sort_keys=True, default=str) + "\n").encode("utf-8")
    tmp = path.with_name(f"{path.name}.{os.getpid()}.partial")
    with tmp.open("wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, path)
    _fsync_dir(path.parent)


def _fsync_dir(path: Path) -> None:
    """Best-effort directory fsync. Windows often refuses to open a directory."""
    try:
        fd = os.open(str(path), os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def _write_fsynced(path: Path, data: bytes) -> None:
    with path.open("wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())


def _meta_to_dict(metadata: ImmutableObjectMetadata) -> dict[str, Any]:
    return {
        "content_type": metadata.content_type,
        "content_sha256": metadata.content_sha256,
        "size_bytes": metadata.size_bytes,
        "stone_id": str(metadata.stone_id),
        "seq": metadata.seq,
        "state_version": metadata.state_version,
        "format_magic": metadata.format_magic,
        "format_version": metadata.format_version,
    }


def _meta_from_dict(raw: dict[str, Any]) -> ImmutableObjectMetadata:
    metadata = ImmutableObjectMetadata(
        content_type=str(raw["content_type"]),
        content_sha256=str(raw["content_sha256"]),
        size_bytes=int(raw["size_bytes"]),
        stone_id=uuid.UUID(str(raw["stone_id"])),
        seq=int(raw["seq"]),
        state_version=int(raw["state_version"]),
        format_magic=str(raw["format_magic"]),
        format_version=int(raw["format_version"]),
    )
    validate_immutable_metadata(metadata)
    return metadata


class DirectoryObjectStorage(ObjectStorage):
    """Fsynced create-if-absent store rooted at a directory shared by processes."""

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        # When set, the next ``put_if_absent`` fsyncs a partial object, writes
        # this marker, and sleeps forever without renaming into ``objects/``.
        self.halt_before_rename_marker: Path | None = None

    def published_object_keys(self) -> tuple[str, ...]:
        base = self.root / "objects"
        if not base.is_dir():
            return ()
        keys: list[str] = []
        for payload in base.rglob("payload.bin"):
            if not (payload.parent / "meta.json").is_file():
                continue
            keys.append(payload.parent.relative_to(base).as_posix())
        return tuple(sorted(keys))

    def partial_directory_count(self) -> int:
        base = self.root / ".partial"
        if not base.is_dir():
            return 0
        return sum(1 for child in base.iterdir() if child.is_dir())

    def put_if_absent(
        self,
        key: str,
        payload: bytes,
        metadata: ImmutableObjectMetadata,
    ) -> StoredObjectRef:
        prepare_create(key, payload, metadata)
        stored_payload = bytes(payload)
        with self._lock:
            existing = self._read_published(key)
            if existing is not None:
                return _idempotent_or_conflict(key, stored_payload, metadata, existing)

        stage = self._stage_dir(stored_payload, metadata)
        try:
            if self.halt_before_rename_marker is not None:
                atomic_write_json(
                    self.halt_before_rename_marker,
                    {"halted": True, "key": key, "pid": os.getpid()},
                )
                while True:
                    time.sleep(0.25)
            with self._lock:
                existing = self._read_published(key)
                if existing is not None:
                    return _idempotent_or_conflict(
                        key, stored_payload, metadata, existing
                    )
                dest = self._published_dir(key)
                dest.parent.mkdir(parents=True, exist_ok=True)
                _rename_dir(stage, dest)
                stage = None
                _fsync_dir(dest.parent)
                return StoredObjectRef(key=key, metadata=metadata, created=True)
        finally:
            if stage is not None and stage.exists():
                shutil.rmtree(stage, ignore_errors=True)

    def get(self, key: str) -> RetrievedObject:
        loaded = self._read_published(key)
        if loaded is None:
            raise ObjectNotFoundError(f"object not found: {key}")
        payload, metadata = loaded
        digest = sha256_hex(payload)
        if len(payload) != metadata.size_bytes or digest != metadata.content_sha256:
            raise ObjectIntegrityError(
                f"stored bytes for {key} failed size or SHA-256 verification"
            )
        return RetrievedObject(key=key, payload=payload, metadata=metadata)

    def head(self, key: str) -> ImmutableObjectMetadata:
        loaded = self._read_published(key)
        if loaded is None:
            raise ObjectNotFoundError(f"object not found: {key}")
        return loaded[1]

    def exists(self, key: str) -> bool:
        return self._read_published(key) is not None

    def list_keys(self, prefix: str) -> tuple[str, ...]:
        bound = list_prefix_bound(prefix)
        return tuple(
            key for key in self.published_object_keys() if key.startswith(bound)
        )

    def _published_dir(self, key: str) -> Path:
        validate_object_key(key)
        base = (self.root / "objects").resolve()
        dest = (base / key).resolve()
        if dest != base and base not in dest.parents:
            raise InvalidObjectKeyError(f"object key escapes store root: {key}")
        return dest

    def _read_published(
        self, key: str
    ) -> tuple[bytes, ImmutableObjectMetadata] | None:
        directory = self._published_dir(key)
        payload_path = directory / "payload.bin"
        meta_path = directory / "meta.json"
        if not payload_path.is_file() or not meta_path.is_file():
            return None
        payload = payload_path.read_bytes()
        metadata = _meta_from_dict(json.loads(meta_path.read_text(encoding="utf-8")))
        return payload, metadata

    def _stage_dir(self, payload: bytes, metadata: ImmutableObjectMetadata) -> Path:
        stage = self.root / ".partial" / uuid.uuid4().hex
        stage.mkdir(parents=True, exist_ok=False)
        _write_fsynced(stage / "payload.bin", payload)
        _write_fsynced(
            stage / "meta.json",
            (json.dumps(_meta_to_dict(metadata), sort_keys=True) + "\n").encode("utf-8"),
        )
        _fsync_dir(stage)
        return stage


def _idempotent_or_conflict(
    key: str,
    payload: bytes,
    metadata: ImmutableObjectMetadata,
    existing: tuple[bytes, ImmutableObjectMetadata],
) -> StoredObjectRef:
    resolved = resolve_put_if_absent(
        key=key,
        payload=payload,
        metadata=metadata,
        existing=None,
        existing_entry=existing,
    )
    if resolved is None:
        raise ObjectStorageFailureError(f"existing object {key} did not resolve")
    return resolved


def _rename_dir(src: Path, dest: Path) -> None:
    last: Exception | None = None
    for _ in range(10):
        try:
            os.rename(src, dest)
            return
        except PermissionError as exc:
            last = exc
            time.sleep(0.05)
    raise ObjectStorageFailureError(f"could not publish directory {dest}") from last


def _probe_main(argv: list[str]) -> int:
    """Tiny subprocess used by the fast directory-store checks. Does not load a stone."""
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=("put-exit", "halt"))
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--marker", type=Path, default=None)
    parser.add_argument("--clean-exit", type=Path, default=None)
    args = parser.parse_args(argv)
    if args.clean_exit is not None:
        clean_path = args.clean_exit

        def _mark_clean() -> None:
            clean_path.write_text("clean\n", encoding="utf-8")

        atexit.register(_mark_clean)
    key = snapshot_object_key(
        PROBE_STONE_ID, seq=PROBE_SEQ, state_version=PROBE_SEQ
    )
    metadata = build_dentsnp1_metadata(
        stone_id=PROBE_STONE_ID,
        seq=PROBE_SEQ,
        state_version=PROBE_SEQ,
        payload=PROBE_PAYLOAD,
    )
    storage = DirectoryObjectStorage(args.root)
    if args.mode == "halt":
        if args.marker is None:
            raise SystemExit("halt requires --marker")
        storage.halt_before_rename_marker = args.marker
    storage.put_if_absent(key, PROBE_PAYLOAD, metadata)
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(CLASS_C_OS_EXIT_CODE)


if __name__ == "__main__":
    raise SystemExit(_probe_main(sys.argv[1:]))
