"""Gate 2.2.7 — conditional lifecycle deletion for immutable snapshot objects.

This is intentionally separate from ``ObjectStorage``. Create-only immutable
storage remains create-only. Retention cleanup authorises exact-key deletion
through this lifecycle capability after durable PostgreSQL intent.

``InMemoryObjectStorage`` implements this for tests. ``S3ObjectStorage``
implements it for the opt-in S3-compatible adapter. Neither is a production
cutover.

Startup-probe leftovers are not snapshots. ``delete_probe_leftover`` deletes
one exact ``dent-internal/conditional-write-probe/<uuid>`` key. It is not a
prefix delete and it is not part of snapshot retention.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from enum import Enum

from .object_storage import (
    ImmutableObjectMetadata,
    ObjectNotFoundError,
    ObjectStorageError,
    ObjectStorageFailureError,
    metadata_matches,
    validate_object_key,
    validate_probe_object_key,
)


class ObjectLifecycleError(ObjectStorageError):
    """Base class for retention lifecycle deletion failures."""


class ObjectLifecycleConflictError(ObjectLifecycleError):
    """Stored object exists but does not match the expected immutable identity."""


class ObjectDeleteStatus(str, Enum):
    DELETED = "deleted"
    ALREADY_ABSENT = "already_absent"


@dataclass(frozen=True, slots=True)
class ObjectDeleteResult:
    key: str
    status: ObjectDeleteStatus


class ObjectLifecycleDeleter(ABC):
    """Provider-independent conditional deletion of an exact immutable object.

    Callers must supply the full expected ``ImmutableObjectMetadata``. Prefix
    or filename-only deletion is forbidden.
    """

    @abstractmethod
    def delete_if_matches(
        self,
        key: str,
        expected: ImmutableObjectMetadata,
    ) -> ObjectDeleteResult:
        """Delete ``key`` iff stored metadata matches ``expected``.

        Returns ``ALREADY_ABSENT`` when the key is already gone (idempotent).
        Raises ``ObjectLifecycleConflictError`` when the key exists with
        different immutable metadata.
        Raises ``ObjectStorageFailureError`` for transient backend failures.
        """

    def delete_probe_leftover(self, key: str) -> ObjectDeleteResult:
        """Delete one exact startup-probe key.

        Not a snapshot delete. Adapters that do not store probe leftovers raise
        ``ObjectLifecycleError``. There is no prefix delete.
        """
        validate_probe_object_key(key)
        raise ObjectLifecycleError(
            "this lifecycle adapter does not delete startup probe leftovers"
        )


def require_exact_delete_match(
    *,
    key: str,
    expected: ImmutableObjectMetadata,
    stored: ImmutableObjectMetadata | None,
) -> ObjectDeleteStatus | None:
    """Shared match helper for lifecycle adapters.

    Returns ``ALREADY_ABSENT`` when missing, ``None`` when match (caller deletes),
    or raises conflict.
    """
    validate_object_key(key)
    if stored is None:
        return ObjectDeleteStatus.ALREADY_ABSENT
    if not metadata_matches(stored, expected):
        raise ObjectLifecycleConflictError(
            f"lifecycle delete refused for key={key!r}: "
            "stored immutable metadata does not match expected reference"
        )
    if stored.content_sha256 != expected.content_sha256:
        raise ObjectLifecycleConflictError(
            f"lifecycle delete refused for key={key!r}: content_sha256 mismatch"
        )
    return None
