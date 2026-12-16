"""S3-compatible ObjectStorage and lifecycle deleter.

Opt-in via ``DENT_OBJECT_STORAGE=s3``. Not the default and not a production
cutover. Snapshot keys stay on the Gate 2.2.4 layout; this module does not
add a second prefix and does not rewrite published metadata.

Atomicity
---------
Payloads are capped at 64 MiB by the shared contract, under the S3 single
``PutObject`` limit, so this adapter does not use multipart upload. A single
``PutObject`` with ``If-None-Match: *`` is the create. Readers cannot observe
the key until that request succeeds. If the endpoint rejects the header or
overwrites an existing probe object, construction fails and no snapshot key
is written.

There is no overwrite API. A 412 on create re-reads the stored object and
returns an idempotent hit or ``ImmutableObjectConflictError``.

Deletion uses ``DeleteObject`` with ``If-Match`` on the ETag observed after
the metadata comparison. A missing ETag or an unsupported conditional delete
raises ``ObjectStorageFailureError`` and does not fall back to an
unconditional delete. Listing is a read of the snapshot prefix or the
startup-probe prefix. Probe leftover deletion is one exact key, also
conditional on the ETag, and is not a snapshot delete.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any

from .object_lifecycle import (
    ObjectDeleteResult,
    ObjectDeleteStatus,
    ObjectLifecycleDeleter,
    require_exact_delete_match,
)
from .object_storage import (
    PROBE_OBJECT_KEY_PREFIX as PROBE_KEY_PREFIX,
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
    snapshot_object_key,
    validate_immutable_metadata,
    validate_object_key,
    validate_probe_object_key,
)
from .object_storage_config import ObjectStorageConfigError, S3ObjectStorageSettings

# Outside the snapshot key namespace. Startup probes land here and are deleted
# before the adapter accepts snapshot traffic. Leftovers are not snapshots.
_PROBE_BODY = b"dent-conditional-write-probe-v1"
_PROBE_BODY_OTHER = b"dent-conditional-write-probe-v1-other"
_META_VERSION = "1"
_META_VERSION_KEY = "dent-meta-version"

_NOT_FOUND_CODES = frozenset({"404", "NoSuchKey", "NotFound"})
_PRECONDITION_CODES = frozenset(
    {"PreconditionFailed", "412", "ConditionalRequestConflict"}
)
_BUCKET_CODES = frozenset({"NoSuchBucket", "PermanentRedirect", "301", "307"})

_BOTO: tuple[Any, Any, type[BaseException], type[BaseException]] | None = None


def _require_boto3() -> tuple[Any, Any, type[BaseException], type[BaseException]]:
    """Import boto3 or fail closed. Never cache a failed import."""
    global _BOTO
    if _BOTO is not None:
        return _BOTO
    try:
        import boto3
        from botocore.config import Config
        from botocore.exceptions import BotoCoreError, ClientError
    except ImportError as exc:
        raise ObjectStorageConfigError(
            "DENT_OBJECT_STORAGE=s3 requires boto3. Install "
            "backend/persistence/requirements.txt. "
            "Refusing to fall back to in-memory storage."
        ) from exc
    _BOTO = (boto3, Config, BotoCoreError, ClientError)
    return _BOTO


def build_s3_client(
    settings: S3ObjectStorageSettings,
    *,
    connect_timeout: float = 5,
    read_timeout: float = 60,
    max_attempts: int = 3,
) -> Any:
    """Construct a path-or-virtual-hosted S3 client. Does not log credentials."""
    boto3, Config, _, _ = _require_boto3()
    return boto3.client(
        "s3",
        endpoint_url=settings.endpoint_url,
        aws_access_key_id=settings.access_key_id,
        aws_secret_access_key=settings.secret_access_key,
        region_name=settings.region,
        config=Config(
            signature_version="s3v4",
            s3={"addressing_style": settings.addressing_style},
            retries={"max_attempts": max_attempts, "mode": "standard"},
            connect_timeout=connect_timeout,
            read_timeout=read_timeout,
        ),
    )


def _metadata_to_s3(metadata: ImmutableObjectMetadata) -> dict[str, str]:
    return {
        _META_VERSION_KEY: _META_VERSION,
        "content-sha256": metadata.content_sha256,
        "size-bytes": str(metadata.size_bytes),
        "stone-id": str(metadata.stone_id),
        "seq": str(metadata.seq),
        "state-version": str(metadata.state_version),
        "format-magic": metadata.format_magic,
        "format-version": str(metadata.format_version),
    }


def _error_code(exc: BaseException) -> str:
    response = getattr(exc, "response", None) or {}
    error = response.get("Error") or {}
    return str(error.get("Code") or "")


def _error_status(exc: BaseException) -> int | None:
    response = getattr(exc, "response", None) or {}
    status = (response.get("ResponseMetadata") or {}).get("HTTPStatusCode")
    if status is None:
        return None
    return int(status)


def _error_summary(exc: BaseException) -> str:
    response = getattr(exc, "response", None) or {}
    error = response.get("Error") or {}
    message = str(error.get("Message") or "")
    text = (
        f"code={error.get('Code')} status={_error_status(exc)} message={message}"
    )
    return text[:400]


def _is_not_found(exc: BaseException) -> bool:
    return _error_code(exc) in _NOT_FOUND_CODES or _error_status(exc) == 404


def _is_precondition(exc: BaseException) -> bool:
    return _error_code(exc) in _PRECONDITION_CODES or _error_status(exc) == 412


class S3ObjectStorage(ObjectStorage, ObjectLifecycleDeleter):
    """Immutable DENTSNP1 objects in one S3-compatible bucket.

    Construction checks the bucket and proves ``If-None-Match: *`` with a
    throwaway key under ``dent-internal/conditional-write-probe/``. Failure
    refuses the instance. Snapshot methods never issue an unconditional put
    or an unconditional delete.
    """

    def __init__(
        self,
        settings: S3ObjectStorageSettings,
        *,
        client: Any | None = None,
    ) -> None:
        if not isinstance(settings, S3ObjectStorageSettings):
            raise ObjectStorageConfigError(
                "S3ObjectStorage requires S3ObjectStorageSettings."
            )
        _require_boto3()
        self._settings = settings
        self._bucket = settings.bucket
        self._client = client if client is not None else build_s3_client(settings)
        self._assert_bucket()
        self._assert_conditional_puts()

    def put_if_absent(
        self,
        key: str,
        payload: bytes,
        metadata: ImmutableObjectMetadata,
    ) -> StoredObjectRef:
        prepare_create(key, payload, metadata)
        _, _, boto_core_error, client_error = _require_boto3()
        try:
            self._client.put_object(
                Bucket=self._bucket,
                Key=key,
                Body=payload,
                ContentLength=len(payload),
                ContentType=metadata.content_type,
                Metadata=_metadata_to_s3(metadata),
                IfNoneMatch="*",
            )
        except client_error as exc:
            if _is_precondition(exc):
                return self._resolve_existing(key, payload, metadata)
            if _is_not_found(exc) or _error_code(exc) in _BUCKET_CODES:
                raise ObjectStorageFailureError(
                    f"S3 create failed closed for key={key!r}: {_error_summary(exc)}"
                ) from exc
            raise ObjectStorageFailureError(
                f"S3 create failed for key={key!r}: {_error_summary(exc)}. "
                "Unconditional overwrite was not attempted."
            ) from exc
        except boto_core_error as exc:
            raise ObjectStorageFailureError(
                f"S3 create failed for key={key!r} ({type(exc).__name__})."
            ) from exc
        return StoredObjectRef(key=key, metadata=metadata, created=True)

    def get(self, key: str) -> RetrievedObject:
        validate_object_key(key)
        _, _, boto_core_error, client_error = _require_boto3()
        try:
            response = self._client.get_object(Bucket=self._bucket, Key=key)
        except client_error as exc:
            self._raise_read_error(key, exc)
        except boto_core_error as exc:
            raise ObjectStorageFailureError(
                f"S3 get failed for key={key!r} ({type(exc).__name__})."
            ) from exc
        body = response["Body"]
        try:
            payload = body.read()
        finally:
            close = getattr(body, "close", None)
            if close is not None:
                close()
        if not isinstance(payload, bytes):
            payload = bytes(payload)
        metadata = self._metadata_from_response(key, response)
        self._assert_bytes(key, payload, metadata, response.get("ContentLength"))
        return RetrievedObject(key=key, payload=payload, metadata=metadata)

    def head(self, key: str) -> ImmutableObjectMetadata:
        validate_object_key(key)
        _, _, boto_core_error, client_error = _require_boto3()
        try:
            response = self._client.head_object(Bucket=self._bucket, Key=key)
        except client_error as exc:
            self._raise_read_error(key, exc)
        except boto_core_error as exc:
            raise ObjectStorageFailureError(
                f"S3 head failed for key={key!r} ({type(exc).__name__})."
            ) from exc
        metadata = self._metadata_from_response(key, response)
        content_length = response.get("ContentLength")
        if content_length is None:
            raise ObjectIntegrityError(
                f"S3 head for {key!r} omitted ContentLength; refusing to trust metadata."
            )
        if int(content_length) != metadata.size_bytes:
            raise ObjectIntegrityError(
                f"size mismatch for {key}: content_length={content_length} "
                f"meta={metadata.size_bytes}"
            )
        return metadata

    def stored_at(self, key: str) -> datetime | None:
        """S3 ``LastModified`` for the orphan-sweep grace window.

        Not part of exact-match identity. ``None`` when the head omits
        ``LastModified``; ``--apply`` then refuses to delete that key.
        """
        validate_object_key(key)
        _, _, boto_core_error, client_error = _require_boto3()
        try:
            response = self._client.head_object(Bucket=self._bucket, Key=key)
        except client_error as exc:
            self._raise_read_error(key, exc)
        except boto_core_error as exc:
            raise ObjectStorageFailureError(
                f"S3 head failed for key={key!r} ({type(exc).__name__})."
            ) from exc
        raw = response.get("LastModified")
        if raw is None:
            return None
        if not isinstance(raw, datetime):
            raise ObjectIntegrityError(
                f"S3 head for {key!r} returned LastModified of "
                f"type {type(raw).__name__}"
            )
        if raw.tzinfo is None:
            return raw.replace(tzinfo=timezone.utc)
        return raw.astimezone(timezone.utc)

    def exists(self, key: str) -> bool:
        """True only when ``head`` accepts the object as a complete snapshot.

        A confirmed 404 is False. Integrity failures and access errors propagate
        so callers cannot treat a broken or forbidden object as already absent.
        """
        try:
            self.head(key)
        except ObjectNotFoundError:
            return False
        return True

    def list_keys(self, prefix: str) -> tuple[str, ...]:
        """List complete keys under a snapshot or startup-probe prefix.

        Uses ``ListObjectsV2`` pagination. Does not delete. A truncated page
        without a continuation token fails closed.
        """
        bound = list_prefix_bound(prefix)
        _, _, boto_core_error, client_error = _require_boto3()
        found: list[str] = []
        token: str | None = None
        while True:
            kwargs: dict[str, Any] = {
                "Bucket": self._bucket,
                "Prefix": bound,
                "MaxKeys": 1000,
            }
            if token is not None:
                kwargs["ContinuationToken"] = token
            try:
                response = self._client.list_objects_v2(**kwargs)
            except client_error as exc:
                raise ObjectStorageFailureError(
                    f"S3 list failed for prefix={prefix!r}: {_error_summary(exc)}"
                ) from exc
            except boto_core_error as exc:
                raise ObjectStorageFailureError(
                    f"S3 list failed for prefix={prefix!r} ({type(exc).__name__})."
                ) from exc
            for item in response.get("Contents") or []:
                key = item.get("Key") if isinstance(item, dict) else None
                if isinstance(key, str) and key.startswith(bound) and not key.endswith("/"):
                    found.append(key)
            if not response.get("IsTruncated"):
                break
            token = response.get("NextContinuationToken")
            if not isinstance(token, str) or not token:
                raise ObjectStorageFailureError(
                    f"S3 list for prefix={prefix!r} was truncated without a "
                    "continuation token"
                )
        return tuple(sorted(set(found)))

    def delete_if_matches(
        self,
        key: str,
        expected: ImmutableObjectMetadata,
    ) -> ObjectDeleteResult:
        validate_object_key(key)
        _, _, boto_core_error, client_error = _require_boto3()
        try:
            response = self._client.head_object(Bucket=self._bucket, Key=key)
        except client_error as exc:
            if _is_not_found(exc):
                return ObjectDeleteResult(
                    key=key, status=ObjectDeleteStatus.ALREADY_ABSENT
                )
            raise ObjectStorageFailureError(
                f"S3 head before delete failed for key={key!r}: {_error_summary(exc)}"
            ) from exc
        except boto_core_error as exc:
            raise ObjectStorageFailureError(
                f"S3 head before delete failed for key={key!r} ({type(exc).__name__})."
            ) from exc

        stored = self._metadata_from_response(key, response)
        content_length = response.get("ContentLength")
        if content_length is None or int(content_length) != stored.size_bytes:
            raise ObjectIntegrityError(
                f"refusing to delete {key!r}: ContentLength does not match metadata"
            )
        status = require_exact_delete_match(
            key=key, expected=expected, stored=stored
        )
        if status is ObjectDeleteStatus.ALREADY_ABSENT:
            return ObjectDeleteResult(key=key, status=status)

        etag = response.get("ETag")
        if not isinstance(etag, str) or not etag:
            raise ObjectStorageFailureError(
                f"refusing to delete {key!r}: head response has no ETag, "
                "so a conditional delete is impossible"
            )
        try:
            self._client.delete_object(Bucket=self._bucket, Key=key, IfMatch=etag)
        except client_error as exc:
            if _is_not_found(exc):
                return ObjectDeleteResult(
                    key=key, status=ObjectDeleteStatus.ALREADY_ABSENT
                )
            if _is_precondition(exc):
                raise ObjectStorageFailureError(
                    f"conditional delete lost a race for key={key!r}; "
                    "object was not unconditionally deleted"
                ) from exc
            raise ObjectStorageFailureError(
                f"S3 conditional delete failed for key={key!r}: {_error_summary(exc)}. "
                "Unconditional delete was not attempted."
            ) from exc
        except boto_core_error as exc:
            raise ObjectStorageFailureError(
                f"S3 conditional delete failed for key={key!r} ({type(exc).__name__})."
            ) from exc
        return ObjectDeleteResult(key=key, status=ObjectDeleteStatus.DELETED)

    def delete_probe_leftover(self, key: str) -> ObjectDeleteResult:
        """Delete one exact startup-probe key with ``If-Match``.

        Not a snapshot delete and not a prefix delete. A missing ETag fails
        closed rather than falling back to an unconditional delete.
        """
        validate_probe_object_key(key)
        _, _, boto_core_error, client_error = _require_boto3()
        try:
            response = self._client.head_object(Bucket=self._bucket, Key=key)
        except client_error as exc:
            if _is_not_found(exc):
                return ObjectDeleteResult(
                    key=key, status=ObjectDeleteStatus.ALREADY_ABSENT
                )
            raise ObjectStorageFailureError(
                f"S3 head before probe delete failed for key={key!r}: "
                f"{_error_summary(exc)}"
            ) from exc
        except boto_core_error as exc:
            raise ObjectStorageFailureError(
                f"S3 head before probe delete failed for key={key!r} "
                f"({type(exc).__name__})."
            ) from exc
        etag = response.get("ETag")
        if not isinstance(etag, str) or not etag:
            raise ObjectStorageFailureError(
                f"refusing to delete probe {key!r}: head response has no ETag, "
                "so a conditional delete is impossible"
            )
        try:
            self._client.delete_object(Bucket=self._bucket, Key=key, IfMatch=etag)
        except client_error as exc:
            if _is_not_found(exc):
                return ObjectDeleteResult(
                    key=key, status=ObjectDeleteStatus.ALREADY_ABSENT
                )
            if _is_precondition(exc):
                raise ObjectStorageFailureError(
                    f"conditional probe delete lost a race for key={key!r}; "
                    "object was not unconditionally deleted"
                ) from exc
            raise ObjectStorageFailureError(
                f"S3 conditional probe delete failed for key={key!r}: "
                f"{_error_summary(exc)}. Unconditional delete was not attempted."
            ) from exc
        except boto_core_error as exc:
            raise ObjectStorageFailureError(
                f"S3 conditional probe delete failed for key={key!r} "
                f"({type(exc).__name__})."
            ) from exc
        return ObjectDeleteResult(key=key, status=ObjectDeleteStatus.DELETED)

    def _resolve_existing(
        self,
        key: str,
        payload: bytes,
        metadata: ImmutableObjectMetadata,
    ) -> StoredObjectRef:
        try:
            existing = self.get(key)
        except ObjectNotFoundError as exc:
            raise ObjectStorageFailureError(
                "conditional create was rejected but the object is no longer "
                f"visible for key={key!r}; retry"
            ) from exc
        resolved = resolve_put_if_absent(
            key=key,
            payload=payload,
            metadata=metadata,
            existing=None,
            existing_entry=(existing.payload, existing.metadata),
        )
        if resolved is None:
            raise ObjectStorageFailureError(
                f"conditional create raced for key={key!r}; retry"
            )
        return resolved

    def _raise_read_error(self, key: str, exc: BaseException) -> None:
        if _is_not_found(exc):
            raise ObjectNotFoundError(f"object not found: {key}") from exc
        raise ObjectStorageFailureError(
            f"S3 read failed for key={key!r}: {_error_summary(exc)}"
        ) from exc

    def _metadata_from_response(
        self, key: str, response: dict[str, Any]
    ) -> ImmutableObjectMetadata:
        raw = response.get("Metadata") or {}
        if not isinstance(raw, dict):
            raise ObjectIntegrityError(f"S3 metadata for {key!r} is not a map")
        lowered = {str(name).lower(): str(value) for name, value in raw.items()}
        version = lowered.get(_META_VERSION_KEY)
        if version != _META_VERSION:
            raise ObjectIntegrityError(
                f"S3 object {key!r} has dent-meta-version={version!r}; "
                f"expected {_META_VERSION!r}"
            )
        try:
            metadata = ImmutableObjectMetadata(
                content_type=str(response.get("ContentType") or ""),
                content_sha256=lowered["content-sha256"],
                size_bytes=int(lowered["size-bytes"]),
                stone_id=uuid.UUID(lowered["stone-id"]),
                seq=int(lowered["seq"]),
                state_version=int(lowered["state-version"]),
                format_magic=lowered["format-magic"],
                format_version=int(lowered["format-version"]),
            )
        except (KeyError, ValueError) as exc:
            raise ObjectIntegrityError(
                f"S3 object {key!r} is missing canonical immutable metadata"
            ) from exc
        try:
            validate_immutable_metadata(metadata)
        except ObjectStorageFailureError:
            raise
        except Exception as exc:
            raise ObjectIntegrityError(
                f"S3 object {key!r} metadata failed validation: {exc}"
            ) from exc
        expected_key = snapshot_object_key(
            metadata.stone_id,
            seq=metadata.seq,
            state_version=metadata.state_version,
            format_version=metadata.format_version,
        )
        if key != expected_key:
            raise ObjectIntegrityError(
                f"S3 object key {key!r} does not match stored metadata identity "
                f"{expected_key!r}"
            )
        return metadata

    def _assert_bytes(
        self,
        key: str,
        payload: bytes,
        metadata: ImmutableObjectMetadata,
        content_length: Any,
    ) -> None:
        if content_length is not None and int(content_length) != len(payload):
            raise ObjectIntegrityError(
                f"size mismatch for {key}: content_length={content_length} "
                f"body={len(payload)}"
            )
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

    def _assert_bucket(self) -> None:
        _, _, boto_core_error, client_error = _require_boto3()
        try:
            self._client.head_bucket(Bucket=self._bucket)
        except client_error as exc:
            raise ObjectStorageConfigError(
                f"S3 bucket {self._bucket!r} is not usable at the configured "
                f"endpoint ({_error_summary(exc)}). Refusing to start."
            ) from exc
        except boto_core_error as exc:
            raise ObjectStorageConfigError(
                f"S3 bucket {self._bucket!r} could not be confirmed "
                f"({type(exc).__name__}). Refusing to start."
            ) from exc

    def _assert_conditional_puts(self) -> None:
        """Prove If-None-Match is honored. Leave no probe object behind on success."""
        _, _, boto_core_error, client_error = _require_boto3()
        key = f"{PROBE_KEY_PREFIX}/{uuid.uuid4()}"
        probe_ok = False
        try:
            try:
                self._client.put_object(
                    Bucket=self._bucket,
                    Key=key,
                    Body=_PROBE_BODY,
                    IfNoneMatch="*",
                )
            except client_error as exc:
                raise ObjectStorageConfigError(
                    "S3 endpoint rejected conditional PutObject "
                    "(If-None-Match: *). This adapter will not fall back to "
                    f"unconditional overwrite. {_error_summary(exc)}"
                ) from exc
            except boto_core_error as exc:
                raise ObjectStorageConfigError(
                    "S3 endpoint could not prove conditional writes "
                    f"({type(exc).__name__})."
                ) from exc
            try:
                self._client.put_object(
                    Bucket=self._bucket,
                    Key=key,
                    Body=_PROBE_BODY_OTHER,
                    IfNoneMatch="*",
                )
            except client_error as exc:
                if not _is_precondition(exc):
                    raise ObjectStorageConfigError(
                        "S3 conditional-write probe failed closed. "
                        f"{_error_summary(exc)}"
                    ) from exc
            except boto_core_error as exc:
                raise ObjectStorageConfigError(
                    "S3 conditional-write probe failed "
                    f"({type(exc).__name__})."
                ) from exc
            else:
                raise ObjectStorageConfigError(
                    "S3 endpoint ignored If-None-Match and overwrote an existing "
                    "object. Refusing to use this endpoint."
                )
            probe_ok = True
        finally:
            if probe_ok:
                self._delete_probe(key)
            else:
                self._delete_probe_quiet(key)

    def _delete_probe(self, key: str) -> None:
        _, _, boto_core_error, client_error = _require_boto3()
        try:
            self._client.delete_object(Bucket=self._bucket, Key=key)
        except client_error as exc:
            raise ObjectStorageConfigError(
                "Conditional writes succeeded but the startup probe object "
                f"could not be deleted under {PROBE_KEY_PREFIX}/. "
                f"{_error_summary(exc)}"
            ) from exc
        except boto_core_error as exc:
            raise ObjectStorageConfigError(
                "Conditional writes succeeded but the startup probe object "
                f"could not be deleted ({type(exc).__name__})."
            ) from exc

    def _delete_probe_quiet(self, key: str) -> None:
        try:
            self._client.delete_object(Bucket=self._bucket, Key=key)
        except Exception:
            return
