"""Opt-in live round-trip for an S3-compatible endpoint.

Excluded from the default suite by the ``s3_live`` marker. Deselection is not
coverage. The moto tests in ``test_object_storage_s3.py`` are the automated
contract. Selecting this marker without ``DENT_S3_INTEGRATION=1`` and a
reachable bucket fails; it does not skip.

The test writes one snapshot-shaped object and deletes it. It does not touch
PostgreSQL. Point it at a disposable bucket.

Manual MinIO / LocalStack example (PowerShell), from ``backend``::

    $env:DENT_S3_INTEGRATION = "1"
    $env:DENT_S3_ENDPOINT_URL = "http://127.0.0.1:9000"
    $env:DENT_S3_BUCKET = "dent-snapshots"
    $env:DENT_S3_ACCESS_KEY_ID = "minio"
    $env:DENT_S3_SECRET_ACCESS_KEY = "minio-secret"
    $env:DENT_S3_REGION = "us-east-1"
    $env:DENT_S3_ADDRESSING_STYLE = "path"
    pytest -o addopts= -m s3_live persistence/tests/test_object_storage_s3_live.py -q

The endpoint must honor ``PutObject`` ``If-None-Match: *`` and ``DeleteObject``
``If-Match``. An endpoint that overwrites or rejects those headers fails
construction or the delete. That failure is the result.
"""
from __future__ import annotations

import os
import uuid

import pytest

from persistence.object_storage import build_dentsnp1_metadata, snapshot_object_key
from persistence.object_storage_config import S3ObjectStorageSettings
from persistence.object_storage_s3 import S3ObjectStorage
from persistence.object_lifecycle import ObjectDeleteStatus

pytestmark = pytest.mark.s3_live


def test_live_s3_conditional_roundtrip():
    if os.environ.get("DENT_S3_INTEGRATION") != "1":
        pytest.fail(
            "s3_live was selected but DENT_S3_INTEGRATION is not 1. "
            "Refusing to report a pass. Set DENT_S3_INTEGRATION=1 and the "
            "DENT_S3_* endpoint settings, or do not select -m s3_live. "
            "Default pytest covers the adapter with moto and does not claim "
            "this live test ran."
        )
    settings = S3ObjectStorageSettings.from_env(os.environ)
    store = S3ObjectStorage(settings)
    stone_id = uuid.uuid4()
    payload = b"DENTSNP1-live-probe\x00" + uuid.uuid4().bytes
    seq = 1
    key = snapshot_object_key(stone_id, seq=seq, state_version=seq)
    meta = build_dentsnp1_metadata(
        stone_id=stone_id, seq=seq, state_version=seq, payload=payload
    )
    try:
        created = store.put_if_absent(key, payload, meta)
        assert created.created is True
        assert store.get(key).payload == payload
        again = store.put_if_absent(key, payload, meta)
        assert again.created is False
        deleted = store.delete_if_matches(key, meta)
        assert deleted.status is ObjectDeleteStatus.DELETED
        assert store.exists(key) is False
    finally:
        if store.exists(key):
            store.delete_if_matches(key, meta)
