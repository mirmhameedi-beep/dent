"""Select the snapshot object-storage adapter from the environment.

The default is a new in-memory store so unit tests stay hermetic. Selecting
``s3`` never falls back to memory: missing settings, an unusable bucket, or an
endpoint that will not honor conditional creates raise
``ObjectStorageConfigError`` before any snapshot key is written.

This module does not import boto3. The S3 adapter is imported only after
``s3`` is selected and its settings have already been validated.
"""
from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from urllib.parse import urlparse

from .object_storage import ObjectStorage, ObjectStorageError
from .object_storage_memory import InMemoryObjectStorage

_MEMORY_BACKENDS = frozenset({"memory", "in-memory", "inmemory"})
_S3_BACKENDS = frozenset({"s3", "s3-compatible", "s3compatible"})

_ENV_ENDPOINT = "DENT_S3_ENDPOINT_URL"
_ENV_BUCKET = "DENT_S3_BUCKET"
_ENV_ACCESS_KEY = "DENT_S3_ACCESS_KEY_ID"
_ENV_SECRET_KEY = "DENT_S3_SECRET_ACCESS_KEY"
_ENV_REGION = "DENT_S3_REGION"
_ENV_ADDRESSING = "DENT_S3_ADDRESSING_STYLE"

_REQUIRED_S3_ENV = (
    _ENV_ENDPOINT,
    _ENV_BUCKET,
    _ENV_ACCESS_KEY,
    _ENV_SECRET_KEY,
)


class ObjectStorageConfigError(ObjectStorageError):
    """Selected backend is missing or inconsistent.

    Permanent until configuration changes. Callers must not retry this as a
    transient storage failure and must not substitute another backend.
    """


def resolve_object_storage_backend(
    environ: Mapping[str, str],
    *,
    default_memory: bool,
) -> str:
    """Return ``memory`` or ``s3``.

    Unknown names always fail closed. An unset variable is memory only when
    ``default_memory`` is true (library / unit-test default). Snapshot worker
    processes pass ``default_memory=False`` so an empty process cannot pretend
    every cloud object is already absent.
    """
    raw = environ.get("DENT_OBJECT_STORAGE")
    if raw is None or raw.strip() == "":
        if default_memory:
            return "memory"
        raise ObjectStorageConfigError(
            "DENT_OBJECT_STORAGE must be set explicitly for snapshot workers. "
            "Implicit in-memory storage is refused: a fresh process would treat "
            "every object as absent and can complete PostgreSQL cleanup without "
            "deleting the durable object. Set DENT_OBJECT_STORAGE=s3 for an "
            "S3-compatible bucket, or DENT_OBJECT_STORAGE=memory together with "
            "DENT_OBJECT_STORAGE_ALLOW_MEMORY=1 for an explicit disposable "
            "process-local store."
        )
    value = raw.strip().lower()
    if value in _MEMORY_BACKENDS:
        return "memory"
    if value in _S3_BACKENDS:
        return "s3"
    raise ObjectStorageConfigError(
        f"DENT_OBJECT_STORAGE={raw.strip()!r} is not supported. "
        "Use 'memory' or 's3'. No other backend is assumed."
    )


@dataclass(frozen=True, slots=True)
class S3ObjectStorageSettings:
    """Non-secret-safe view of the S3 adapter configuration.

    ``repr`` hides key material. Do not log the instance via ``dataclasses.asdict``.
    """

    endpoint_url: str
    bucket: str
    access_key_id: str
    secret_access_key: str
    region: str
    addressing_style: str

    def __repr__(self) -> str:
        return (
            "S3ObjectStorageSettings("
            f"endpoint_url={self.endpoint_url!r}, "
            f"bucket={self.bucket!r}, "
            f"region={self.region!r}, "
            f"addressing_style={self.addressing_style!r}, "
            f"access_key_id={'set' if self.access_key_id else 'missing'}, "
            f"secret_access_key={'set' if self.secret_access_key else 'missing'})"
        )

    @classmethod
    def from_env(cls, environ: Mapping[str, str]) -> S3ObjectStorageSettings:
        missing = [
            name
            for name in _REQUIRED_S3_ENV
            if not (environ.get(name) or "").strip()
        ]
        if missing:
            raise ObjectStorageConfigError(
                "DENT_OBJECT_STORAGE=s3 is selected but required settings are "
                "missing or blank: "
                + ", ".join(missing)
                + ". Refusing to start and refusing to fall back to in-memory storage."
            )
        endpoint = environ[_ENV_ENDPOINT].strip()
        bucket = environ[_ENV_BUCKET].strip()
        access_key = environ[_ENV_ACCESS_KEY].strip()
        secret = environ[_ENV_SECRET_KEY].strip()
        region_raw = environ.get(_ENV_REGION)
        region = "us-east-1" if region_raw is None or region_raw.strip() == "" else region_raw.strip()
        addressing_raw = environ.get(_ENV_ADDRESSING)
        addressing = (
            "path"
            if addressing_raw is None or addressing_raw.strip() == ""
            else addressing_raw.strip().lower()
        )
        _validate_endpoint(endpoint)
        _validate_bucket(bucket)
        _validate_region(region)
        if addressing not in {"path", "virtual"}:
            raise ObjectStorageConfigError(
                "DENT_S3_ADDRESSING_STYLE must be 'path' or 'virtual' "
                f"(got {addressing_raw.strip()!r})."
            )
        return cls(
            endpoint_url=endpoint,
            bucket=bucket,
            access_key_id=access_key,
            secret_access_key=secret,
            region=region,
            addressing_style=addressing,
        )


def _validate_endpoint(endpoint: str) -> None:
    parsed = urlparse(endpoint)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc or parsed.netloc.startswith("."):
        raise ObjectStorageConfigError(
            "DENT_S3_ENDPOINT_URL must be an absolute http or https URL."
        )
    # Reject embedded userinfo without echoing the URL (it may contain a password).
    if parsed.username or parsed.password or "@" in parsed.netloc:
        raise ObjectStorageConfigError(
            "DENT_S3_ENDPOINT_URL must not embed credentials. "
            "Set DENT_S3_ACCESS_KEY_ID and DENT_S3_SECRET_ACCESS_KEY instead."
        )


def _validate_bucket(bucket: str) -> None:
    if "/" in bucket or "\\" in bucket or " " in bucket:
        raise ObjectStorageConfigError(
            "DENT_S3_BUCKET must be a single bucket name, not a path."
        )
    # S3 bucket naming, without silently lowercasing (that could select a different bucket).
    if len(bucket) < 3 or len(bucket) > 63:
        raise ObjectStorageConfigError(
            "DENT_S3_BUCKET must be between 3 and 63 characters."
        )
    allowed = set("abcdefghijklmnopqrstuvwxyz0123456789.-")
    if any(ch not in allowed for ch in bucket) or bucket[0] not in set(
        "abcdefghijklmnopqrstuvwxyz0123456789"
    ) or bucket[-1] not in set("abcdefghijklmnopqrstuvwxyz0123456789"):
        raise ObjectStorageConfigError(
            "DENT_S3_BUCKET must be a lowercase DNS-style name. "
            "Uppercase is rejected so the adapter cannot guess a different bucket."
        )
    if ".." in bucket or ".-" in bucket or "-." in bucket:
        raise ObjectStorageConfigError("DENT_S3_BUCKET is not a valid S3 bucket name.")


def _validate_region(region: str) -> None:
    allowed = set("abcdefghijklmnopqrstuvwxyz0123456789-")
    if not region or any(ch not in allowed for ch in region):
        raise ObjectStorageConfigError(
            "DENT_S3_REGION must be a non-empty lowercase region code "
            "(default us-east-1 when unset)."
        )


def build_object_storage(
    environ: Mapping[str, str] | None = None,
) -> ObjectStorage:
    """Build the adapter selected by ``DENT_OBJECT_STORAGE``.

    Unset or blank selects a new empty ``InMemoryObjectStorage``. That store
    is process-local and volatile. ``s3`` validates settings and constructs
    ``S3ObjectStorage``, which itself refuses an endpoint that cannot prove
    conditional creates. A misconfigured ``s3`` selection raises; it does not
    return the in-memory adapter.
    """
    env = os.environ if environ is None else environ
    backend = resolve_object_storage_backend(env, default_memory=True)
    if backend == "memory":
        return InMemoryObjectStorage()
    return _build_s3(env)


def build_worker_object_storage(
    environ: Mapping[str, str] | None = None,
) -> ObjectStorage:
    """Build storage for a separate snapshot worker process.

    ``DENT_OBJECT_STORAGE`` is required. Memory is accepted only when
    ``DENT_OBJECT_STORAGE_ALLOW_MEMORY=1`` is also set, because an accidental
    in-memory worker can mark PostgreSQL objects purged while the durable
    bytes are still in the bucket.
    """
    env = os.environ if environ is None else environ
    backend = resolve_object_storage_backend(env, default_memory=False)
    if backend == "memory":
        if (env.get("DENT_OBJECT_STORAGE_ALLOW_MEMORY") or "").strip() != "1":
            raise ObjectStorageConfigError(
                "DENT_OBJECT_STORAGE=memory is refused for snapshot workers "
                "unless DENT_OBJECT_STORAGE_ALLOW_MEMORY=1 is also set. "
                "In-memory storage is process-local. Cleanup treats a missing "
                "key as already absent and will still update PostgreSQL."
            )
        return InMemoryObjectStorage()
    return _build_s3(env)


def _build_s3(environ: Mapping[str, str]) -> ObjectStorage:
    settings = S3ObjectStorageSettings.from_env(environ)
    # Imported lazily so unit tests and the default memory path do not need boto3.
    from .object_storage_s3 import S3ObjectStorage

    return S3ObjectStorage(settings)
