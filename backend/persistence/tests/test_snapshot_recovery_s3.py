"""Class A/B snapshot recovery against moto's in-process S3 adapter.

Parallel to the InMemoryObjectStorage cases in ``test_snapshot_recovery.py``.
These tests construct ``S3ObjectStorage`` directly inside ``mock_aws``. They
do not call ``build_object_storage`` to obtain the store under test, do not
select ``DENT_OBJECT_STORAGE=s3``, and do not contact a live bucket.

A green run is not a production cutover. The library default remains a fresh
in-memory store. The three cases are the same shape as the in-memory
published-snapshot, older-snapshot fallback, and bad-artifact skip tests, and
they stay on the default fast tier (not ``slow``, not ``s3_live``).
"""
from __future__ import annotations

import boto3
import pytest
from moto import mock_aws

from persistence.object_storage import ObjectIntegrityError
from persistence.object_storage_config import (
    S3ObjectStorageSettings,
    build_object_storage,
)
from persistence.object_storage_memory import InMemoryObjectStorage
from persistence.object_storage_s3 import S3ObjectStorage, _metadata_to_s3
from persistence.snapshot_recovery import RecoveryOutcome
from persistence.tests.test_snapshot_recovery import (
    _accept_n,
    _clear_cache,
    _pointer,
    _publish_at,
    _recover,
)

ENDPOINT = "https://s3.us-east-1.amazonaws.com"
BUCKET = "dent-snapshot-test"
REGION = "us-east-1"


def _settings() -> S3ObjectStorageSettings:
    return S3ObjectStorageSettings(
        endpoint_url=ENDPOINT,
        bucket=BUCKET,
        access_key_id="test-access-key",
        secret_access_key="test-secret-key",
        region=REGION,
        addressing_style="path",
    )


@pytest.fixture
def moto_s3():
    """In-process moto bucket and an S3 adapter that is not the default factory."""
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


def _assert_default_factory_stays_memory() -> None:
    store = build_object_storage({})
    assert isinstance(store, InMemoryObjectStorage)
    assert not isinstance(store, S3ObjectStorage)


def _overwrite_keeping_metadata(store: S3ObjectStorage, raw, key: str, payload: bytes) -> None:
    """Replace object bytes the way a raw client can, without updating metadata."""
    meta = store.head(key)
    raw.put_object(
        Bucket=BUCKET,
        Key=key,
        Body=payload,
        ContentType=meta.content_type,
        Metadata=_metadata_to_s3(meta),
    )


def test_moto_published_snapshot_recovery(service, stone_id, principal, asset, moto_s3):
    """A published DENTSNP1 in moto restores the durable tip with no replay."""
    _assert_default_factory_stays_memory()
    store, raw = moto_s3
    assert isinstance(store, S3ObjectStorage)

    _accept_n(service, stone_id, principal, 3)
    key, _published = _publish_at(service, store, asset, stone_id, 3)
    tip = _pointer(service.dsn, stone_id)
    published = raw.get_object(Bucket=BUCKET, Key=key)["Body"].read()
    assert published == store.get(key).payload

    _clear_cache(service)
    result = _recover(service, store, asset, stone_id)

    assert result.success
    assert result.outcome == RecoveryOutcome.SUCCESS_SNAPSHOT
    assert result.fallback_required is False
    assert result.snapshot_seq == 3
    assert result.snapshot_object_key == key
    assert result.events_replayed == 0
    assert result.recovered_seq == 3
    assert result.event_chain_digest == tip["event_chain_digest"]
    assert result.mass_dfix == tip["mass_dfix"]
    assert result.occupied_count == tip["occupied_count"]
    assert result.iso_count == tip["iso_count"]
    assert result.physical_fingerprint is not None
    # A second adapter in the same moto process reads the published bytes.
    assert S3ObjectStorage(_settings()).get(key).payload == published
    assert raw.get_object(Bucket=BUCKET, Key=key)["Body"].read() == published


def test_moto_older_snapshot_fallback(service, stone_id, principal, asset, moto_s3):
    """A missing newest object is skipped; the older published snapshot recovers the tip."""
    _assert_default_factory_stays_memory()
    store, raw = moto_s3

    _accept_n(service, stone_id, principal, 4)
    key_old, _old = _publish_at(service, store, asset, stone_id, 2)
    key_new, _new = _publish_at(service, store, asset, stone_id, 4)
    older_bytes = raw.get_object(Bucket=BUCKET, Key=key_old)["Body"].read()
    raw.delete_object(Bucket=BUCKET, Key=key_new)
    assert store.exists(key_new) is False

    _clear_cache(service)
    result = _recover(service, store, asset, stone_id)

    assert result.success
    assert result.outcome == RecoveryOutcome.SUCCESS_FALLBACK_SNAPSHOT
    assert result.fallback_required is True
    assert result.snapshot_seq == 2
    assert result.snapshot_object_key == key_old
    assert result.recovered_seq == 4
    assert any(
        a.seq == 4
        and a.object_key == key_new
        and a.outcome == RecoveryOutcome.SNAPSHOT_OBJECT_MISSING
        and a.permanent_failure
        for a in result.attempts
    )
    assert store.get(key_old).payload == older_bytes
    assert store.exists(key_new) is False


def test_moto_bad_artifact_skipped(service, stone_id, principal, asset, moto_s3):
    """Tampered newest bytes fail integrity and are skipped for the older snapshot."""
    _assert_default_factory_stays_memory()
    store, raw = moto_s3

    _accept_n(service, stone_id, principal, 3)
    key_old, _old = _publish_at(service, store, asset, stone_id, 1)
    key_new, _new = _publish_at(service, store, asset, stone_id, 3)
    original = raw.get_object(Bucket=BUCKET, Key=key_new)["Body"].read()
    tampered = original[:-1] + bytes([(original[-1] + 1) % 256])
    assert tampered != original
    _overwrite_keeping_metadata(store, raw, key_new, tampered)
    with pytest.raises(ObjectIntegrityError):
        store.get(key_new)

    _clear_cache(service)
    result = _recover(service, store, asset, stone_id)

    assert result.success
    assert result.outcome == RecoveryOutcome.SUCCESS_FALLBACK_SNAPSHOT
    assert result.fallback_required is True
    assert result.snapshot_seq == 1
    assert result.snapshot_object_key == key_old
    assert result.recovered_seq == 3
    assert any(
        a.seq == 3
        and a.object_key == key_new
        and a.outcome == RecoveryOutcome.SNAPSHOT_BYTE_INTEGRITY_FAILURE
        and a.permanent_failure
        for a in result.attempts
    )
    # Recovery does not heal or replace the bad artifact.
    assert raw.get_object(Bucket=BUCKET, Key=key_new)["Body"].read() == tampered
    assert store.get(key_old).payload
