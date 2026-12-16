"""S3-compatible object storage adapter.

Default suite talks to moto's in-process S3 (conditional PutObject and
DeleteObject over the AWS endpoint moto intercepts). That is real adapter
code, not a skipped placeholder. It is not a live MinIO, LocalStack, or AWS
bucket. Live endpoints are ``test_object_storage_s3_live.py`` (marker
``s3_live``), which fails closed when selected without a working endpoint.

A green default run of this file does not mean a cloud bucket was used.
"""
from __future__ import annotations

import threading
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import replace

import boto3
import pytest
from botocore.exceptions import ClientError, EndpointConnectionError
from moto import mock_aws

from persistence.object_lifecycle import (
    ObjectDeleteStatus,
    ObjectLifecycleConflictError,
)
from persistence.object_storage import (
    ImmutableObjectConflictError,
    ImmutableObjectMetadata,
    ObjectIntegrityError,
    ObjectNotFoundError,
    ObjectStorageFailureError,
    build_dentsnp1_metadata,
    snapshot_object_key,
)
from persistence.object_storage_config import (
    ObjectStorageConfigError,
    S3ObjectStorageSettings,
    build_object_storage,
)
from persistence.object_storage_memory import InMemoryObjectStorage
from persistence.object_storage_s3 import (
    PROBE_KEY_PREFIX,
    S3ObjectStorage,
    _metadata_to_s3,
    build_s3_client,
)

ENDPOINT = "https://s3.us-east-1.amazonaws.com"
BUCKET = "dent-snapshot-test"
REGION = "us-east-1"


def _stone() -> uuid.UUID:
    return uuid.UUID("aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee")


def _payload(tag: bytes = b"dentsnp1-fixture") -> bytes:
    return b"DENTSNP1\x00" + tag + b"\x01\x02\x03"


def _meta(stone_id: uuid.UUID, seq: int, payload: bytes) -> ImmutableObjectMetadata:
    return build_dentsnp1_metadata(
        stone_id=stone_id, seq=seq, state_version=seq, payload=payload
    )


def _key(stone_id: uuid.UUID, seq: int) -> str:
    return snapshot_object_key(stone_id, seq=seq, state_version=seq)


def _settings(**overrides: str) -> S3ObjectStorageSettings:
    data = {
        "endpoint_url": ENDPOINT,
        "bucket": BUCKET,
        "access_key_id": "test-access-key",
        "secret_access_key": "test-secret-key",
        "region": REGION,
        "addressing_style": "path",
    }
    data.update(overrides)
    return S3ObjectStorageSettings(**data)


def _client_error(code: str, status: int, operation: str = "PutObject") -> ClientError:
    return ClientError(
        {
            "Error": {"Code": code, "Message": code},
            "ResponseMetadata": {"HTTPStatusCode": status},
        },
        operation,
    )


@pytest.fixture
def moto_s3():
    with mock_aws():
        raw = boto3.client(
            "s3",
            region_name=REGION,
            endpoint_url=ENDPOINT,
            aws_access_key_id="test-access-key",
            aws_secret_access_key="test-secret-key",
        )
        raw.create_bucket(Bucket=BUCKET)
        store = S3ObjectStorage(_settings())
        yield store, raw


# ---------------------------------------------------------------------------
# Configuration fails closed
# ---------------------------------------------------------------------------


def test_default_backend_is_fresh_memory():
    store = build_object_storage({})
    assert isinstance(store, InMemoryObjectStorage)
    sid = _stone()
    payload = _payload(b"default")
    key = _key(sid, 1)
    meta = _meta(sid, 1, payload)
    assert store.put_if_absent(key, payload, meta).created is True
    other = build_object_storage({})
    assert other.exists(key) is False


def test_blank_backend_is_memory_for_library_call():
    assert isinstance(build_object_storage({"DENT_OBJECT_STORAGE": "  "}), InMemoryObjectStorage)


def test_unknown_backend_does_not_fall_back():
    with pytest.raises(ObjectStorageConfigError, match="not supported"):
        build_object_storage({"DENT_OBJECT_STORAGE": "redis"})


def test_s3_missing_fields_do_not_fall_back():
    env = {
        "DENT_OBJECT_STORAGE": "s3",
        "DENT_S3_ENDPOINT_URL": "http://127.0.0.1:9000",
        "DENT_S3_ACCESS_KEY_ID": "key",
        "DENT_S3_SECRET_ACCESS_KEY": "super-secret-value",
    }
    with pytest.raises(ObjectStorageConfigError, match="DENT_S3_BUCKET") as ei:
        build_object_storage(env)
    assert "super-secret-value" not in str(ei.value)


def test_settings_repr_hides_secret():
    settings = S3ObjectStorageSettings(
        endpoint_url="http://127.0.0.1:9000",
        bucket="dent-snapshots",
        access_key_id="AKIATEST",
        secret_access_key="super-secret-value",
        region="us-east-1",
        addressing_style="path",
    )
    assert "super-secret-value" not in repr(settings)
    assert "super-secret-value" not in str(settings)


@pytest.mark.parametrize(
    "env_update, match",
    [
        ({"DENT_S3_ENDPOINT_URL": "ftp://127.0.0.1/s3"}, "http or https"),
        (
            {"DENT_S3_ENDPOINT_URL": "http://user:super-secret-value@127.0.0.1:9000"},
            "must not embed credentials",
        ),
        ({"DENT_S3_BUCKET": "Dent-Snapshots"}, "lowercase"),
        ({"DENT_S3_BUCKET": "dent/snapshots"}, "not a path"),
        ({"DENT_S3_REGION": "US-EAST-1"}, "lowercase"),
        ({"DENT_S3_ADDRESSING_STYLE": "auto"}, "path"),
    ],
)
def test_s3_settings_reject_unsafe_values(env_update, match):
    env = {
        "DENT_OBJECT_STORAGE": "S3",
        "DENT_S3_ENDPOINT_URL": "https://s3.us-east-1.amazonaws.com",
        "DENT_S3_BUCKET": "dent-snapshots",
        "DENT_S3_ACCESS_KEY_ID": "AKIATEST",
        "DENT_S3_SECRET_ACCESS_KEY": "super-secret-value",
        "DENT_S3_REGION": "us-east-1",
        "DENT_S3_ADDRESSING_STYLE": "path",
    }
    env.update(env_update)
    with pytest.raises(ObjectStorageConfigError, match=match) as ei:
        S3ObjectStorageSettings.from_env(env)
    assert "super-secret-value" not in str(ei.value)


def test_missing_boto3_does_not_fall_back(monkeypatch):
    import persistence.object_storage_s3 as s3mod

    def boom():
        raise ObjectStorageConfigError(
            "DENT_OBJECT_STORAGE=s3 requires boto3. Refusing to fall back to in-memory storage."
        )

    monkeypatch.setattr(s3mod, "_require_boto3", boom)
    env = {
        "DENT_OBJECT_STORAGE": "s3",
        "DENT_S3_ENDPOINT_URL": ENDPOINT,
        "DENT_S3_BUCKET": BUCKET,
        "DENT_S3_ACCESS_KEY_ID": "AKIATEST",
        "DENT_S3_SECRET_ACCESS_KEY": "super-secret-value",
    }
    with pytest.raises(ObjectStorageConfigError, match="boto3") as ei:
        build_object_storage(env)
    assert "super-secret-value" not in str(ei.value)


def test_missing_bucket_fails_closed():
    with mock_aws():
        with pytest.raises(ObjectStorageConfigError, match="not usable"):
            S3ObjectStorage(_settings())


def test_unreachable_endpoint_fails_closed():
    settings = S3ObjectStorageSettings(
        endpoint_url="http://127.0.0.1:9",
        bucket="dent-snapshots",
        access_key_id="AKIATEST",
        secret_access_key="super-secret-value",
        region="us-east-1",
        addressing_style="path",
    )
    client = build_s3_client(
        settings, connect_timeout=1, read_timeout=1, max_attempts=1
    )
    with pytest.raises(ObjectStorageConfigError) as ei:
        S3ObjectStorage(settings, client=client)
    assert "super-secret-value" not in str(ei.value)


class _IgnoringConditionalClient:
    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}
        self.deleted: list[str] = []

    def head_bucket(self, **kwargs):
        return {"ResponseMetadata": {"HTTPStatusCode": 200}}

    def put_object(self, **kwargs):
        self.objects[kwargs["Key"]] = kwargs["Body"]
        return {"ResponseMetadata": {"HTTPStatusCode": 200}, "ETag": '"abc"'}

    def delete_object(self, **kwargs):
        self.deleted.append(kwargs["Key"])
        self.objects.pop(kwargs["Key"], None)
        return {"ResponseMetadata": {"HTTPStatusCode": 204}}


def test_endpoint_that_ignores_if_none_match_is_refused():
    client = _IgnoringConditionalClient()
    with pytest.raises(ObjectStorageConfigError, match="If-None-Match"):
        S3ObjectStorage(_settings(), client=client)
    assert client.deleted
    assert all(key.startswith(PROBE_KEY_PREFIX + "/") for key in client.deleted)
    assert client.objects == {}


class _HonoringProbeClient:
    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}

    def head_bucket(self, **kwargs):
        return {"ResponseMetadata": {"HTTPStatusCode": 200}}

    def put_object(self, **kwargs):
        key = kwargs["Key"]
        if key in self.objects and kwargs.get("IfNoneMatch") == "*":
            raise _client_error("PreconditionFailed", 412)
        self.objects[key] = kwargs["Body"]
        return {"ResponseMetadata": {"HTTPStatusCode": 200}, "ETag": '"abc"'}

    def delete_object(self, **kwargs):
        self.objects.pop(kwargs["Key"], None)
        return {"ResponseMetadata": {"HTTPStatusCode": 204}}


def test_conditional_probe_deletes_its_key():
    client = _HonoringProbeClient()
    store = S3ObjectStorage(_settings(), client=client)
    assert isinstance(store, S3ObjectStorage)
    assert client.objects == {}


class _FailAfterProbe:
    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}

    def head_bucket(self, **kwargs):
        return {}

    def put_object(self, **kwargs):
        key = kwargs["Key"]
        if not key.startswith(PROBE_KEY_PREFIX + "/"):
            raise EndpointConnectionError(endpoint_url="http://127.0.0.1:9")
        if key in self.objects and kwargs.get("IfNoneMatch") == "*":
            raise _client_error("PreconditionFailed", 412)
        self.objects[key] = kwargs["Body"]
        return {"ETag": '"probe"', "ResponseMetadata": {"HTTPStatusCode": 200}}

    def delete_object(self, **kwargs):
        self.objects.pop(kwargs["Key"], None)
        return {}

    def head_object(self, **kwargs):
        raise _client_error("NoSuchKey", 404, "HeadObject")


def test_failed_put_does_not_publish_key():
    client = _FailAfterProbe()
    store = S3ObjectStorage(_settings(), client=client)
    sid = _stone()
    payload = _payload(b"fail")
    key = _key(sid, 2)
    meta = _meta(sid, 2, payload)
    with pytest.raises(ObjectStorageFailureError):
        store.put_if_absent(key, payload, meta)
    assert store.exists(key) is False
    assert key not in client.objects


# ---------------------------------------------------------------------------
# moto contract
# ---------------------------------------------------------------------------


def test_create_read_head_and_second_client_sees_it(moto_s3):
    store, _raw = moto_s3
    sid = _stone()
    payload = _payload(b"create")
    key = _key(sid, 3)
    meta = _meta(sid, 3, payload)
    ref = store.put_if_absent(key, payload, meta)
    assert ref.created is True
    assert ref.metadata == meta
    got = store.get(key)
    assert got.payload == payload
    assert got.metadata == meta
    assert store.head(key) == meta
    assert store.exists(key) is True
    other = S3ObjectStorage(_settings())
    assert other.get(key).payload == payload


def test_idempotent_retry(moto_s3):
    store, _raw = moto_s3
    sid = _stone()
    payload = _payload(b"idem")
    key = _key(sid, 4)
    meta = _meta(sid, 4, payload)
    first = store.put_if_absent(key, payload, meta)
    second = store.put_if_absent(key, bytes(payload), meta)
    assert first.created is True
    assert second.created is False
    assert store.get(key).payload == payload


def test_conflict_keeps_original_bytes(moto_s3):
    store, _raw = moto_s3
    sid = _stone()
    key = _key(sid, 5)
    first = _payload(b"A")
    second = _payload(b"B")
    store.put_if_absent(key, first, _meta(sid, 5, first))
    with pytest.raises(ImmutableObjectConflictError):
        store.put_if_absent(key, second, _meta(sid, 5, second))
    assert store.get(key).payload == first


def test_raw_overwrite_is_not_healed(moto_s3):
    store, raw = moto_s3
    sid = _stone()
    key = _key(sid, 6)
    original = _payload(b"original")
    forged = _payload(b"forged")
    store.put_if_absent(key, original, _meta(sid, 6, original))
    forged_meta = _meta(sid, 6, forged)
    raw.put_object(
        Bucket=BUCKET,
        Key=key,
        Body=forged,
        ContentType=forged_meta.content_type,
        Metadata=_metadata_to_s3(forged_meta),
    )
    with pytest.raises(ImmutableObjectConflictError):
        store.put_if_absent(key, original, _meta(sid, 6, original))
    assert store.get(key).payload == forged


def test_tampered_bytes_fail_integrity_and_are_not_replaced(moto_s3):
    store, raw = moto_s3
    sid = _stone()
    key = _key(sid, 7)
    payload = _payload(b"good")
    meta = _meta(sid, 7, payload)
    store.put_if_absent(key, payload, meta)
    tampered = bytes((byte ^ 0x5A) for byte in payload)
    raw.put_object(
        Bucket=BUCKET,
        Key=key,
        Body=tampered,
        ContentType=meta.content_type,
        Metadata=_metadata_to_s3(meta),
    )
    with pytest.raises(ObjectIntegrityError, match="SHA-256"):
        store.get(key)
    with pytest.raises(ObjectIntegrityError):
        store.put_if_absent(key, payload, meta)
    assert raw.get_object(Bucket=BUCKET, Key=key)["Body"].read() == tampered


def test_missing_object(moto_s3):
    store, _raw = moto_s3
    key = _key(_stone(), 8)
    with pytest.raises(ObjectNotFoundError):
        store.get(key)
    with pytest.raises(ObjectNotFoundError):
        store.head(key)
    assert store.exists(key) is False


def test_delete_if_matches_and_idempotent_absence(moto_s3):
    store, _raw = moto_s3
    sid = _stone()
    payload = _payload(b"delete")
    key = _key(sid, 9)
    meta = _meta(sid, 9, payload)
    store.put_if_absent(key, payload, meta)
    deleted = store.delete_if_matches(key, meta)
    assert deleted.status is ObjectDeleteStatus.DELETED
    assert store.exists(key) is False
    again = store.delete_if_matches(key, meta)
    assert again.status is ObjectDeleteStatus.ALREADY_ABSENT


def test_delete_mismatch_keeps_object(moto_s3):
    store, _raw = moto_s3
    sid = _stone()
    payload = _payload(b"keep")
    key = _key(sid, 10)
    meta = _meta(sid, 10, payload)
    store.put_if_absent(key, payload, meta)
    wrong = replace(meta, content_sha256="ab" * 32)
    with pytest.raises(ObjectLifecycleConflictError):
        store.delete_if_matches(key, wrong)
    assert store.get(key).payload == payload


def test_concurrent_identical_creates(moto_s3):
    store, _raw = moto_s3
    sid = _stone()
    payload = _payload(b"concurrent-same")
    key = _key(sid, 11)
    meta = _meta(sid, 11, payload)
    results: list = []
    errors: list[BaseException] = []
    barrier = threading.Barrier(8)

    def worker():
        barrier.wait(timeout=10)
        try:
            results.append(store.put_if_absent(key, payload, meta))
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = [pool.submit(worker) for _ in range(8)]
        for future in as_completed(futures):
            future.result(timeout=30)

    assert not errors
    assert sum(1 for ref in results if ref.created) == 1
    assert sum(1 for ref in results if not ref.created) == 7
    assert store.get(key).payload == payload


def test_concurrent_conflicting_writes(moto_s3):
    store, _raw = moto_s3
    sid = _stone()
    key = _key(sid, 12)
    payloads = [_payload(bytes([i])) for i in range(6)]
    barrier = threading.Barrier(6)
    outcomes: list[str] = []
    errors: list[BaseException] = []

    def worker(payload: bytes):
        barrier.wait(timeout=10)
        try:
            store.put_if_absent(key, payload, _meta(sid, 12, payload))
            outcomes.append("ok")
        except ImmutableObjectConflictError:
            outcomes.append("conflict")
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    with ThreadPoolExecutor(max_workers=6) as pool:
        futures = [pool.submit(worker, payload) for payload in payloads]
        for future in as_completed(futures):
            future.result(timeout=30)

    assert not errors
    assert outcomes.count("ok") == 1
    assert outcomes.count("conflict") == 5
    assert store.get(key).payload in payloads


def test_list_keys_returns_snapshot_keys_and_probe_leftovers(moto_s3):
    store, raw = moto_s3
    assert store.list_keys(PROBE_KEY_PREFIX) == ()
    sid = _stone()
    other = uuid.uuid4()
    first = _payload(b"list-a")
    second = _payload(b"list-b")
    key_a = _key(sid, 20)
    key_b = _key(other, 1)
    store.put_if_absent(key_a, first, _meta(sid, 20, first))
    store.put_if_absent(key_b, second, _meta(other, 1, second))
    probe = f"{PROBE_KEY_PREFIX}/{uuid.uuid4()}"
    raw.put_object(Bucket=BUCKET, Key=probe, Body=b"leftover-probe")
    assert store.list_keys("dent/v1/stones") == tuple(sorted((key_a, key_b)))
    assert store.list_keys(f"dent/v1/stones/{sid}") == (key_a,)
    assert store.list_keys(PROBE_KEY_PREFIX) == (probe,)


class _PagingProbeClient(_HonoringProbeClient):
    def __init__(self, *, truncate_without_token: bool = False) -> None:
        super().__init__()
        self.truncate_without_token = truncate_without_token
        self.tokens: list[str | None] = []

    def list_objects_v2(self, **kwargs):
        token = kwargs.get("ContinuationToken")
        self.tokens.append(token)
        if self.truncate_without_token:
            return {
                "IsTruncated": True,
                "Contents": [{"Key": f"{PROBE_KEY_PREFIX}/ignored"}],
            }
        prefix = kwargs["Prefix"]
        keys = sorted(key for key in self.objects if key.startswith(prefix))
        if token is None:
            page = keys[:1]
            truncated = len(keys) > 1
            body = {
                "IsTruncated": truncated,
                "Contents": [{"Key": key} for key in page],
            }
            if truncated:
                body["NextContinuationToken"] = "page-2"
            return body
        assert token == "page-2"
        return {
            "IsTruncated": False,
            "Contents": [{"Key": key} for key in keys[1:]],
        }


def test_list_keys_follows_continuation_tokens():
    client = _PagingProbeClient()
    store = S3ObjectStorage(_settings(), client=client)
    client.objects["dent/v1/stones/bbbb"] = b"b"
    client.objects["dent/v1/stones/aaaa"] = b"a"
    client.objects["other/ignored"] = b"no"
    listed = store.list_keys("dent/v1/stones")
    assert listed == ("dent/v1/stones/aaaa", "dent/v1/stones/bbbb")
    assert client.tokens == [None, "page-2"]


def test_list_keys_fails_closed_when_truncation_has_no_token():
    client = _PagingProbeClient(truncate_without_token=True)
    store = S3ObjectStorage(_settings(), client=client)
    with pytest.raises(ObjectStorageFailureError, match="continuation token"):
        store.list_keys("dent/v1/stones")
