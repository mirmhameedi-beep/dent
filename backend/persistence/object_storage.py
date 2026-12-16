"""Gate 2.2.4 — provider-independent immutable object storage contract.

This module defines create-only object semantics for DENTSNP1 snapshot
artifacts. It does not choose a provider. The opt-in S3-compatible adapter
lives in ``object_storage_s3`` and is not the default (see
``object_storage_config``). Publication, CAS, recovery, and retention stay
in their own modules. Selecting the S3 adapter is not a production cutover.

Atomicity contract for adapters
-------------------------------
A provider adapter MUST ensure that an object key is never observable via
``get`` / ``head`` until the full payload and immutable metadata are durable
and consistent. Partial / multipart uploads must use a private staging name
(or equivalent) and publish with an atomic rename / conditional create.
Readers must never observe truncated bytes under the final key.

The S3 adapter satisfies this with a single conditional ``PutObject``
(``If-None-Match: *``). Snapshot payloads are capped below the single-PUT
limit, so it does not use multipart upload.
"""
from __future__ import annotations

import hashlib
import re
import uuid
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Mapping

from physics.constants import SNAPSHOT_FORMAT_VERSION, SNAPSHOT_MAGIC

# Provider-independent content type for DENTSNP1 snapshot blobs.
DENTSNP1_CONTENT_TYPE: str = "application/vnd.dent.snapshot.dentsnp1"

# Key namespace prefix — all snapshot object keys must live under this root.
SNAPSHOT_OBJECT_KEY_PREFIX: str = "dent/v1/stones"

# Startup conditional-write probes. Not snapshot keys. Listing and an exact
# leftover delete are allowed; create-if-absent still rejects this prefix.
PROBE_OBJECT_KEY_PREFIX: str = "dent-internal/conditional-write-probe"

_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
_KEY_SEGMENT_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_MAX_KEY_LEN: int = 512
_MAX_PAYLOAD_BYTES: int = 64 * 1024 * 1024  # hard safety cap for this gate


class ObjectStorageError(Exception):
    """Base class for object-storage failures."""


class ObjectNotFoundError(ObjectStorageError):
    """Requested object key does not exist."""


class ImmutableObjectConflictError(ObjectStorageError):
    """Create-if-absent rejected: key exists with different bytes or metadata."""


class ObjectIntegrityError(ObjectStorageError):
    """Stored bytes failed size or SHA-256 verification."""


class ObjectStorageFailureError(ObjectStorageError):
    """Transient or backend storage failure (provider-agnostic)."""


class InvalidObjectKeyError(ObjectStorageError):
    """Object key is malformed, empty, or escapes the allowed namespace."""


class InvalidObjectMetadataError(ObjectStorageError):
    """Immutable metadata is missing, inconsistent, or unsupported."""


class InvalidObjectPayloadError(ObjectStorageError):
    """Payload is empty, oversized, or not raw bytes."""


@dataclass(frozen=True, slots=True)
class ImmutableObjectMetadata:
    """Canonical immutable metadata bound to a stored object.

    Comparison is deterministic field-by-field. Retries must supply identical
    values; silent mutation is forbidden.
    """

    content_type: str
    content_sha256: str
    size_bytes: int
    stone_id: uuid.UUID
    seq: int
    state_version: int
    format_magic: str
    format_version: int

    def canonical_items(self) -> tuple[tuple[str, str], ...]:
        """Stable ordered (name, value) pairs for equality / logging."""
        return (
            ("content_type", self.content_type),
            ("content_sha256", self.content_sha256),
            ("size_bytes", str(self.size_bytes)),
            ("stone_id", str(self.stone_id)),
            ("seq", str(self.seq)),
            ("state_version", str(self.state_version)),
            ("format_magic", self.format_magic),
            ("format_version", str(self.format_version)),
        )


@dataclass(frozen=True, slots=True)
class StoredObjectRef:
    """Typed reference to an immutable stored object (no mutable aliases)."""

    key: str
    metadata: ImmutableObjectMetadata
    created: bool  # True if this call created the object; False if idempotent hit


@dataclass(frozen=True, slots=True)
class RetrievedObject:
    """Payload + metadata returned by ``get`` after integrity verification."""

    key: str
    payload: bytes
    metadata: ImmutableObjectMetadata


def sha256_hex(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def snapshot_object_key(
    stone_id: uuid.UUID,
    *,
    seq: int,
    state_version: int,
    format_version: int = SNAPSHOT_FORMAT_VERSION,
) -> str:
    """Deterministic immutable key for one DENTSNP1 artifact at exact P.

    Layout::

        dent/v1/stones/{stone_id}/snapshots/seq_{seq}_sv_{state_version}/DENTSNP1_v{format_version}.bin

    The key identifies one immutable artifact. It is not a mutable "latest"
    pointer. ``seq`` must equal ``state_version`` (Stage 2 contract).
    """
    if not isinstance(stone_id, uuid.UUID):
        raise InvalidObjectKeyError("stone_id must be a UUID")
    if seq < 0 or state_version < 0:
        raise InvalidObjectKeyError("seq and state_version must be >= 0")
    if seq != state_version:
        raise InvalidObjectKeyError(
            f"seq ({seq}) must equal state_version ({state_version})"
        )
    if format_version < 1:
        raise InvalidObjectKeyError("format_version must be >= 1")

    key = (
        f"{SNAPSHOT_OBJECT_KEY_PREFIX}/{stone_id}/snapshots/"
        f"seq_{seq}_sv_{state_version}/"
        f"DENTSNP1_v{format_version}.bin"
    )
    validate_object_key(key)
    return key


def _reject_unsafe_path(value: str, *, kind: str) -> None:
    """Reject empty, oversized, or traversable key text. Does not check namespace."""
    if not isinstance(value, str) or not value:
        raise InvalidObjectKeyError(f"{kind} must be a non-empty string")
    if len(value) > _MAX_KEY_LEN:
        raise InvalidObjectKeyError(f"{kind} exceeds {_MAX_KEY_LEN} characters")
    if value.startswith("/") or value.endswith("/"):
        raise InvalidObjectKeyError(f"{kind} must not start or end with '/'")
    if "\\" in value or "\0" in value:
        raise InvalidObjectKeyError(f"{kind} contains illegal characters")
    if "//" in value or "/./" in value or "/../" in value or value in (".", ".."):
        raise InvalidObjectKeyError(f"{kind} path traversal is forbidden")
    segments = value.split("/")
    if any(seg in ("", ".", "..") for seg in segments):
        raise InvalidObjectKeyError(f"{kind} has empty or relative segments")
    for seg in segments:
        if not _KEY_SEGMENT_RE.fullmatch(seg):
            raise InvalidObjectKeyError(
                f"{kind} segment {seg!r} is not in the allowed charset"
            )


def validate_object_key(key: str) -> None:
    """Reject unsafe / malformed snapshot object keys."""
    _reject_unsafe_path(key, kind="object key")
    if not key.startswith(f"{SNAPSHOT_OBJECT_KEY_PREFIX}/"):
        raise InvalidObjectKeyError(
            f"object key must start with {SNAPSHOT_OBJECT_KEY_PREFIX}/"
        )


def _under_root(prefix: str, root: str) -> bool:
    return prefix == root or prefix.startswith(root + "/")


def list_prefix_bound(prefix: str) -> str:
    """Validate a list prefix and return the descendant bound, with a trailing slash.

    Listing is a read. The snapshot namespace and the startup-probe namespace
    are the only roots. The bound itself is not an object key.
    """
    _reject_unsafe_path(prefix, kind="list prefix")
    if not (
        _under_root(prefix, SNAPSHOT_OBJECT_KEY_PREFIX)
        or _under_root(prefix, PROBE_OBJECT_KEY_PREFIX)
    ):
        raise InvalidObjectKeyError(
            "list prefix must be the snapshot namespace, the startup-probe "
            "namespace, or a prefix under one of them"
        )
    return prefix + "/"


def validate_probe_object_key(key: str) -> None:
    """Exact startup-probe key: ``dent-internal/conditional-write-probe/<uuid>``."""
    _reject_unsafe_path(key, kind="probe object key")
    marker = f"{PROBE_OBJECT_KEY_PREFIX}/"
    if not key.startswith(marker):
        raise InvalidObjectKeyError(f"probe object key must start with {marker}")
    segment = key[len(marker) :]
    if "/" in segment:
        raise InvalidObjectKeyError("probe object key must have one uuid segment")
    try:
        parsed = uuid.UUID(segment)
    except ValueError as exc:
        raise InvalidObjectKeyError(
            "probe object key segment must be a UUID"
        ) from exc
    if segment != str(parsed):
        raise InvalidObjectKeyError(
            "probe object key uuid must be canonical lowercase"
        )


def validate_immutable_metadata(metadata: ImmutableObjectMetadata) -> None:
    if not isinstance(metadata, ImmutableObjectMetadata):
        raise InvalidObjectMetadataError("metadata must be ImmutableObjectMetadata")
    if metadata.content_type != DENTSNP1_CONTENT_TYPE:
        raise InvalidObjectMetadataError(
            f"unsupported content_type {metadata.content_type!r}; "
            f"expected {DENTSNP1_CONTENT_TYPE!r}"
        )
    if not _HEX64_RE.fullmatch(metadata.content_sha256):
        raise InvalidObjectMetadataError(
            "content_sha256 must be a 64-char lowercase hex digest"
        )
    if metadata.size_bytes < 1:
        raise InvalidObjectMetadataError("size_bytes must be >= 1")
    if metadata.size_bytes > _MAX_PAYLOAD_BYTES:
        raise InvalidObjectMetadataError(
            f"size_bytes exceeds {_MAX_PAYLOAD_BYTES} safety cap"
        )
    if not isinstance(metadata.stone_id, uuid.UUID):
        raise InvalidObjectMetadataError("stone_id must be a UUID")
    if metadata.seq < 0 or metadata.state_version < 0:
        raise InvalidObjectMetadataError("seq/state_version must be >= 0")
    if metadata.seq != metadata.state_version:
        raise InvalidObjectMetadataError("seq must equal state_version")
    expected_magic = SNAPSHOT_MAGIC.decode("ascii")
    if metadata.format_magic != expected_magic:
        raise InvalidObjectMetadataError(
            f"format_magic must be {expected_magic!r}, got {metadata.format_magic!r}"
        )
    if metadata.format_version != SNAPSHOT_FORMAT_VERSION:
        raise InvalidObjectMetadataError(
            f"format_version must be {SNAPSHOT_FORMAT_VERSION}, "
            f"got {metadata.format_version}"
        )


def validate_payload(payload: bytes) -> None:
    if not isinstance(payload, (bytes, bytearray)):
        raise InvalidObjectPayloadError("payload must be bytes")
    if isinstance(payload, bytearray):
        raise InvalidObjectPayloadError("payload must be immutable bytes, not bytearray")
    if len(payload) < 1:
        raise InvalidObjectPayloadError("payload must be non-empty")
    if len(payload) > _MAX_PAYLOAD_BYTES:
        raise InvalidObjectPayloadError(
            f"payload exceeds {_MAX_PAYLOAD_BYTES} safety cap"
        )


def build_dentsnp1_metadata(
    *,
    stone_id: uuid.UUID,
    seq: int,
    state_version: int,
    payload: bytes,
) -> ImmutableObjectMetadata:
    """Construct canonical metadata for a DENTSNP1 payload (hash from exact bytes)."""
    validate_payload(payload)
    if seq != state_version:
        raise InvalidObjectMetadataError("seq must equal state_version")
    meta = ImmutableObjectMetadata(
        content_type=DENTSNP1_CONTENT_TYPE,
        content_sha256=sha256_hex(payload),
        size_bytes=len(payload),
        stone_id=stone_id,
        seq=int(seq),
        state_version=int(state_version),
        format_magic=SNAPSHOT_MAGIC.decode("ascii"),
        format_version=SNAPSHOT_FORMAT_VERSION,
    )
    validate_immutable_metadata(meta)
    return meta


def metadata_matches(
    stored: ImmutableObjectMetadata, requested: ImmutableObjectMetadata
) -> bool:
    return stored.canonical_items() == requested.canonical_items()


def prepare_create(
    key: str,
    payload: bytes,
    metadata: ImmutableObjectMetadata,
) -> None:
    """Shared preflight for create-if-absent (key, payload, metadata consistency)."""
    validate_object_key(key)
    validate_payload(payload)
    validate_immutable_metadata(metadata)
    actual_sha = sha256_hex(payload)
    if metadata.content_sha256 != actual_sha:
        raise InvalidObjectMetadataError(
            "content_sha256 does not match SHA-256 of payload bytes"
        )
    if metadata.size_bytes != len(payload):
        raise InvalidObjectMetadataError(
            "size_bytes does not match payload length"
        )
    expected_key = snapshot_object_key(
        metadata.stone_id,
        seq=metadata.seq,
        state_version=metadata.state_version,
        format_version=metadata.format_version,
    )
    if key != expected_key:
        raise InvalidObjectKeyError(
            "object key does not match metadata identity "
            f"(got {key!r}, expected {expected_key!r})"
        )


class ObjectStorage(ABC):
    """Provider-independent immutable object store.

    Writes are create-if-absent only. Overwrite APIs are intentionally absent.
    """

    @abstractmethod
    def put_if_absent(
        self,
        key: str,
        payload: bytes,
        metadata: ImmutableObjectMetadata,
    ) -> StoredObjectRef:
        """Create object if absent; idempotent if identical; conflict if different."""

    @abstractmethod
    def get(self, key: str) -> RetrievedObject:
        """Fetch payload + metadata; verify size and SHA-256 of stored bytes."""

    @abstractmethod
    def head(self, key: str) -> ImmutableObjectMetadata:
        """Return immutable metadata without transferring the payload."""

    @abstractmethod
    def exists(self, key: str) -> bool:
        """Return True if a complete object is visible under ``key``."""

    @abstractmethod
    def list_keys(self, prefix: str) -> tuple[str, ...]:
        """Return complete object keys under ``prefix``, sorted and unique.

        ``prefix`` is validated by ``list_prefix_bound``. This does not delete
        and does not authorise a provider cutover.
        """


def resolve_put_if_absent(
    *,
    key: str,
    payload: bytes,
    metadata: ImmutableObjectMetadata,
    existing: Mapping[str, tuple[bytes, ImmutableObjectMetadata]] | None,
    existing_entry: tuple[bytes, ImmutableObjectMetadata] | None = None,
) -> StoredObjectRef | None:
    """Shared idempotent / conflict resolution helper.

    Returns ``None`` when the caller should proceed with a fresh create.
    Returns a ``StoredObjectRef(created=False)`` on identical retry.
    Raises ``ImmutableObjectConflictError`` on mismatch.
    """
    prepare_create(key, payload, metadata)
    entry = existing_entry
    if entry is None and existing is not None and key in existing:
        entry = existing[key]
    if entry is None:
        return None
    stored_payload, stored_meta = entry
    if stored_payload == payload and metadata_matches(stored_meta, metadata):
        return StoredObjectRef(key=key, metadata=stored_meta, created=False)
    raise ImmutableObjectConflictError(
        f"immutable object conflict for key={key!r}: "
        "existing payload or metadata differs from request"
    )
