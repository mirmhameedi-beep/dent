"""In-memory ObjectStorage adapter for Gate 2.2.4 contract tests.

NOT production-grade durable object storage.
The opt-in S3-compatible adapter is ``object_storage_s3``; this module stays
the default for unit tests and for ``build_object_storage()`` when
``DENT_OBJECT_STORAGE`` is unset.
Data is process-local, volatile, and single-process only.
"""
from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone

from .object_lifecycle import (
    ObjectDeleteResult,
    ObjectDeleteStatus,
    ObjectLifecycleDeleter,
    require_exact_delete_match,
)
from .object_storage import (
    ImmutableObjectMetadata,
    ObjectIntegrityError,
    ObjectNotFoundError,
    ObjectStorage,
    ObjectStorageFailureError,
    RetrievedObject,
    StoredObjectRef,
    list_prefix_bound,
    prepare_create,
    resolve_put_if_absent,
    sha256_hex,
    validate_object_key,
    validate_probe_object_key,
)


@dataclass
class _CompleteObject:
    payload: bytes
    metadata: ImmutableObjectMetadata
    # Publish time for the orphan-sweep grace window. Not part of content identity.
    stored_at: datetime | None = None


class InMemoryObjectStorage(ObjectStorage, ObjectLifecycleDeleter):
    """Test-only immutable object store with create-if-absent semantics.

    Also implements Gate 2.2.7 ``ObjectLifecycleDeleter`` for retention tests.
    Lifecycle deletion is not part of the ``ObjectStorage`` create-only contract.

    Atomicity model
    ---------------
    Payload + metadata are assembled privately. The final key is published
    with a single dict assignment under a lock. Incomplete writes are never
    inserted into the visible map. A ``before_commit`` hook (test only) runs
    after staging and before publish so readers can observe that the key is
    still absent. A ``before_get`` hook (test only) runs outside the store
    lock so concurrent lifecycle deletes can proceed while a reader is paused.
    """

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._objects: dict[str, _CompleteObject] = {}
        self._probe_leftovers: dict[str, bytes] = {}
        self._forced_failure: BaseException | None = None
        self.before_commit: Callable[["InMemoryObjectStorage", str], None] | None = None
        self.before_get: Callable[[str], None] | None = None

    def force_failure(self, exc: BaseException | None) -> None:
        """Arm / clear a synthetic storage failure for the next mutating/read op."""
        self._forced_failure = exc

    def _raise_if_forced(self) -> None:
        if self._forced_failure is not None:
            exc = self._forced_failure
            self._forced_failure = None
            if isinstance(exc, ObjectStorageFailureError):
                raise exc
            raise ObjectStorageFailureError(str(exc)) from exc

    def put_if_absent(
        self,
        key: str,
        payload: bytes,
        metadata: ImmutableObjectMetadata,
    ) -> StoredObjectRef:
        prepare_create(key, payload, metadata)
        stored_payload = bytes(payload)
        staged = _CompleteObject(payload=stored_payload, metadata=metadata)

        with self._lock:
            self._raise_if_forced()
            existing = self._objects.get(key)
            if existing is not None:
                resolved = resolve_put_if_absent(
                    key=key,
                    payload=stored_payload,
                    metadata=metadata,
                    existing=None,
                    existing_entry=(existing.payload, existing.metadata),
                )
                assert resolved is not None
                return resolved

        # Staged but not published — visible map must not contain ``key``.
        if self.before_commit is not None:
            self.before_commit(self, key)

        with self._lock:
            self._raise_if_forced()
            existing = self._objects.get(key)
            if existing is not None:
                resolved = resolve_put_if_absent(
                    key=key,
                    payload=stored_payload,
                    metadata=metadata,
                    existing=None,
                    existing_entry=(existing.payload, existing.metadata),
                )
                assert resolved is not None
                return resolved
            # Atomic publish of a complete object only. The grace clock starts
            # when the key becomes visible, not when staging began.
            staged.stored_at = datetime.now(timezone.utc)
            self._objects[key] = staged
            return StoredObjectRef(key=key, metadata=metadata, created=True)

    def get(self, key: str) -> RetrievedObject:
        validate_object_key(key)
        if self.before_get is not None:
            self.before_get(key)
        with self._lock:
            self._raise_if_forced()
            obj = self._objects.get(key)
            if obj is None:
                raise ObjectNotFoundError(f"object not found: {key}")
            payload = obj.payload
            metadata = obj.metadata

        if len(payload) != metadata.size_bytes:
            raise ObjectIntegrityError(
                f"size mismatch for {key}: stored={len(payload)} "
                f"meta={metadata.size_bytes}"
            )
        digest = sha256_hex(payload)
        if digest != metadata.content_sha256:
            raise ObjectIntegrityError(
                f"SHA-256 mismatch for {key}: stored={digest} "
                f"meta={metadata.content_sha256}"
            )
        return RetrievedObject(key=key, payload=payload, metadata=metadata)

    def stored_at(self, key: str) -> datetime | None:
        """When this key became visible. None if the record has no publish time.

        Idempotent retries do not refresh it. The orphan sweep treats None as
        unknown age and refuses to delete.
        """
        validate_object_key(key)
        with self._lock:
            self._raise_if_forced()
            obj = self._objects.get(key)
            if obj is None:
                raise ObjectNotFoundError(f"object not found: {key}")
            return obj.stored_at

    def head(self, key: str) -> ImmutableObjectMetadata:
        validate_object_key(key)
        with self._lock:
            self._raise_if_forced()
            obj = self._objects.get(key)
            if obj is None:
                raise ObjectNotFoundError(f"object not found: {key}")
            return obj.metadata

    def exists(self, key: str) -> bool:
        validate_object_key(key)
        with self._lock:
            return key in self._objects

    def list_keys(self, prefix: str) -> tuple[str, ...]:
        bound = list_prefix_bound(prefix)
        with self._lock:
            self._raise_if_forced()
            keys = [key for key in self._objects if key.startswith(bound)]
            keys.extend(key for key in self._probe_leftovers if key.startswith(bound))
        return tuple(sorted(set(keys)))

    def _plant_probe_leftover_for_tests(self, key: str) -> None:
        """Insert one startup-probe leftover. Not a snapshot create."""
        validate_probe_object_key(key)
        with self._lock:
            self._probe_leftovers[key] = b"dent-conditional-write-probe-leftover"

    def _corrupt_payload_for_tests(self, key: str, new_payload: bytes) -> None:
        """Mutate stored bytes without updating metadata (test-only corruption)."""
        with self._lock:
            obj = self._objects.get(key)
            if obj is None:
                raise ObjectNotFoundError(f"object not found: {key}")
            self._objects[key] = _CompleteObject(
                payload=bytes(new_payload),
                metadata=obj.metadata,
                stored_at=obj.stored_at,
            )

    def _delete_for_tests(self, key: str) -> None:
        """Remove a published object (test-only missing-object simulation)."""
        with self._lock:
            self._objects.pop(key, None)

    def delete_if_matches(
        self,
        key: str,
        expected: ImmutableObjectMetadata,
    ) -> ObjectDeleteResult:
        """Conditional exact-identity delete for Gate 2.2.7 retention tests."""
        validate_object_key(key)
        with self._lock:
            self._raise_if_forced()
            obj = self._objects.get(key)
            status = require_exact_delete_match(
                key=key,
                expected=expected,
                stored=None if obj is None else obj.metadata,
            )
            if status is ObjectDeleteStatus.ALREADY_ABSENT:
                return ObjectDeleteResult(key=key, status=status)
            del self._objects[key]
            return ObjectDeleteResult(key=key, status=ObjectDeleteStatus.DELETED)

    def delete_probe_leftover(self, key: str) -> ObjectDeleteResult:
        """Delete one exact planted startup-probe key. Not a snapshot delete."""
        validate_probe_object_key(key)
        with self._lock:
            self._raise_if_forced()
            if key not in self._probe_leftovers:
                return ObjectDeleteResult(
                    key=key, status=ObjectDeleteStatus.ALREADY_ABSENT
                )
            del self._probe_leftovers[key]
            return ObjectDeleteResult(key=key, status=ObjectDeleteStatus.DELETED)
