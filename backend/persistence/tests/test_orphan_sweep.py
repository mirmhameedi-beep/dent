"""Opt-in listing and exact delete of unregistered keys and probe leftovers.

Memory cases stand in for the registry with an explicit protected-key set.
The moto case talks to in-process S3, not a live bucket and not ``s3_live``.
The PostgreSQL case is the real ``stone_snapshots`` / intent / job check.
Default object storage stays in memory. This is not a cutover.

``--apply`` refuses a just-uploaded key with no registry row and no active
job. Tests that expect a delete pass a clock past ``ORPHAN_APPLY_GRACE``.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import boto3
import psycopg
import pytest
from moto import mock_aws

from persistence.object_lifecycle import ObjectLifecycleConflictError
from persistence.object_storage import (
    PROBE_OBJECT_KEY_PREFIX,
    InvalidObjectKeyError,
    ObjectIntegrityError,
    ObjectStorageFailureError,
    build_dentsnp1_metadata,
    snapshot_object_key,
)
from persistence.object_storage_config import S3ObjectStorageSettings, build_object_storage
from persistence.object_storage_memory import InMemoryObjectStorage
from persistence.object_storage_s3 import PROBE_KEY_PREFIX, S3ObjectStorage
from persistence.snapshot_retention import (
    ORPHAN_APPLY_GRACE,
    ORPHAN_APPLY_RECHECK_DELAY,
    canonical_job_object_keys,
    load_protected_object_keys,
    sweep_unregistered_objects,
)

ENDPOINT = "https://s3.us-east-1.amazonaws.com"
BUCKET = "dent-snapshot-test"
REGION = "us-east-1"


def _stone() -> uuid.UUID:
    return uuid.UUID("aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee")


def _put(storage, stone_id: uuid.UUID, seq: int, tag: bytes) -> str:
    payload = b"DENTSNP1-ORPHAN-" + tag
    meta = build_dentsnp1_metadata(
        stone_id=stone_id, seq=seq, state_version=seq, payload=payload
    )
    key = snapshot_object_key(stone_id, seq=seq, state_version=seq)
    storage.put_if_absent(key, payload, meta)
    return key


def _probe() -> str:
    return f"{PROBE_OBJECT_KEY_PREFIX}/{uuid.uuid4()}"


def _after_grace() -> datetime:
    """Clock reading that makes a just-published object strictly older than the grace."""
    return datetime.now(timezone.utc) + ORPHAN_APPLY_GRACE + timedelta(seconds=5)


def test_default_store_stays_in_memory():
    store = build_object_storage({})
    assert isinstance(store, InMemoryObjectStorage)
    assert not isinstance(store, S3ObjectStorage)


def test_active_job_keys_cover_requested_and_pin_seq():
    stone_id = _stone()
    keys = canonical_job_object_keys(
        (
            {"stone_id": stone_id, "requested_seq": 4, "pin_seq": 5},
            {"stone_id": str(stone_id), "requested_seq": 4, "pin_seq": None},
        )
    )
    assert keys == frozenset(
        {
            snapshot_object_key(stone_id, seq=4, state_version=4),
            snapshot_object_key(stone_id, seq=5, state_version=5),
        }
    )


def test_dry_run_lists_orphans_and_does_not_delete():
    store = InMemoryObjectStorage()
    stone_id = _stone()
    registered = _put(store, stone_id, 1, b"registered")
    orphan = _put(store, stone_id, 2, b"orphan")
    probe = _probe()
    store._plant_probe_leftover_for_tests(probe)

    result = sweep_unregistered_objects(
        storage=store,
        lifecycle=store,
        dry_run=True,
        protected_keys={registered},
    )
    assert result.dry_run is True
    assert result.ok is True
    assert result.orphan_keys == (orphan,)
    assert result.deleted_orphan_keys == ()
    assert result.probe_keys == (probe,)
    assert result.deleted_probe_keys == ()
    assert store.exists(registered)
    assert store.exists(orphan)
    assert store.list_keys(PROBE_OBJECT_KEY_PREFIX) == (probe,)


def test_apply_deletes_exact_orphan_and_probe_and_keeps_registered():
    store = InMemoryObjectStorage()
    stone_id = _stone()
    registered = _put(store, stone_id, 1, b"keep")
    orphan = _put(store, stone_id, 2, b"drop")
    probe = _probe()
    store._plant_probe_leftover_for_tests(probe)
    junk = f"{PROBE_OBJECT_KEY_PREFIX}/not-a-uuid"

    class _Listed(InMemoryObjectStorage):
        def list_keys(self, prefix: str) -> tuple[str, ...]:
            found = super().list_keys(prefix)
            if prefix == PROBE_OBJECT_KEY_PREFIX:
                return tuple(sorted((*found, junk)))
            return found

    listed = _Listed()
    listed._objects = store._objects
    listed._probe_leftovers = store._probe_leftovers

    result = sweep_unregistered_objects(
        storage=listed,
        lifecycle=listed,
        dry_run=False,
        protected_keys={registered},
        now=_after_grace(),
        recheck_delay_s=0,
    )
    assert result.ok is True
    assert result.dry_run is False
    assert result.deleted_orphan_keys == (orphan,)
    assert result.deleted_probe_keys == (probe,)
    assert listed.exists(registered)
    assert not listed.exists(orphan)
    assert probe not in listed._probe_leftovers
    assert any(
        item.key == junk and "not a startup probe key" in item.reason
        for item in result.skipped
    )

    again = sweep_unregistered_objects(
        storage=listed,
        lifecycle=listed,
        dry_run=False,
        protected_keys={registered},
        now=_after_grace(),
        recheck_delay_s=0,
    )
    assert again.deleted_orphan_keys == ()
    assert again.deleted_probe_keys == ()
    assert again.ok is True
    assert listed.exists(registered)


def test_apply_grace_and_recheck_delay_stay_positive():
    assert ORPHAN_APPLY_GRACE >= timedelta(minutes=15)
    assert ORPHAN_APPLY_RECHECK_DELAY >= 0.2


def test_apply_refuses_just_uploaded_object_with_no_registry_or_job():
    """Object is in the bucket; stone_snapshots.object_key is not; no job covers it."""
    store = InMemoryObjectStorage()
    uploaded = _put(store, _stone(), 8, b"inflight")

    dry = sweep_unregistered_objects(
        storage=store,
        lifecycle=store,
        dry_run=True,
        protected_keys=set(),
    )
    assert dry.dry_run is True
    assert dry.orphan_keys == (uploaded,)
    assert dry.deleted_orphan_keys == ()
    assert store.exists(uploaded)

    applied = sweep_unregistered_objects(
        storage=store,
        lifecycle=store,
        dry_run=False,
        protected_keys=set(),
    )
    assert applied.ok is True
    assert applied.orphan_keys == (uploaded,)
    assert applied.deleted_orphan_keys == ()
    assert store.exists(uploaded)
    assert any(
        item.key == uploaded and "within apply grace" in item.reason
        for item in applied.skipped
    )


def test_apply_refuses_object_exactly_at_grace_boundary():
    store = InMemoryObjectStorage()
    key = _put(store, _stone(), 11, b"boundary")
    published = store.stored_at(key)
    assert published is not None
    held = sweep_unregistered_objects(
        storage=store,
        lifecycle=store,
        dry_run=False,
        protected_keys=set(),
        now=published + ORPHAN_APPLY_GRACE,
        recheck_delay_s=0,
    )
    assert held.deleted_orphan_keys == ()
    assert store.exists(key)
    assert any("within apply grace" in item.reason for item in held.skipped)


def test_apply_recheck_after_pause_sees_registry_insert():
    """Aged object, still unprotected on the early reads; the row lands in the pause."""
    store = InMemoryObjectStorage()
    key = _put(store, _stone(), 12, b"lands-late")
    protected: set[str] = set()

    def land(seen: str) -> None:
        assert seen == key
        protected.add(seen)

    result = sweep_unregistered_objects(
        storage=store,
        lifecycle=store,
        dry_run=False,
        protected_keys=protected,
        now=_after_grace(),
        recheck_delay_s=0,
        before_apply_recheck=land,
    )
    assert result.ok is True
    assert result.deleted_orphan_keys == ()
    assert store.exists(key)
    assert any(
        item.key == key and item.reason == "registered before delete"
        for item in result.skipped
    )


def test_apply_refuses_when_publish_time_is_missing():
    store = InMemoryObjectStorage()
    key = _put(store, _stone(), 13, b"untimed")
    with store._lock:
        store._objects[key].stored_at = None
    result = sweep_unregistered_objects(
        storage=store,
        lifecycle=store,
        dry_run=False,
        protected_keys=set(),
        now=_after_grace(),
        recheck_delay_s=0,
    )
    assert result.deleted_orphan_keys == ()
    assert store.exists(key)
    assert any(
        item.key == key and item.reason == "object age unknown; refusing delete"
        for item in result.skipped
    )


def test_apply_rejects_a_disabled_grace_or_naive_clock():
    store = InMemoryObjectStorage()
    with pytest.raises(Exception, match="grace must be positive"):
        sweep_unregistered_objects(
            storage=store,
            lifecycle=store,
            dry_run=True,
            protected_keys=set(),
            grace=timedelta(0),
        )
    with pytest.raises(Exception, match="timezone-aware"):
        sweep_unregistered_objects(
            storage=store,
            lifecycle=store,
            dry_run=True,
            protected_keys=set(),
            now=datetime(2026, 1, 1, 0, 0, 0),
        )


def test_apply_skips_metadata_mismatch_and_corrupt_heads():
    stone_id = _stone()

    class _Conflict(InMemoryObjectStorage):
        def delete_if_matches(self, key, expected):
            raise ObjectLifecycleConflictError("metadata differs")

    conflict = _Conflict()
    orphan = _put(conflict, stone_id, 3, b"conflict")
    refused = sweep_unregistered_objects(
        storage=conflict,
        lifecycle=conflict,
        dry_run=False,
        protected_keys=set(),
        now=_after_grace(),
        recheck_delay_s=0,
    )
    assert refused.ok is True
    assert refused.deleted_orphan_keys == ()
    assert conflict.exists(orphan)
    assert any("exact match refused" in item.reason for item in refused.skipped)

    class _Corrupt(InMemoryObjectStorage):
        def head(self, key):
            raise ObjectIntegrityError("corrupt metadata")

    corrupt = _Corrupt()
    kept = _put(corrupt, stone_id, 4, b"corrupt")
    skipped = sweep_unregistered_objects(
        storage=corrupt,
        lifecycle=corrupt,
        dry_run=False,
        protected_keys=set(),
    )
    assert skipped.deleted_orphan_keys == ()
    assert corrupt.exists(kept)
    assert any("not exact-deletable" in item.reason for item in skipped.skipped)


def test_storage_failure_stops_before_probe_delete():
    store = InMemoryObjectStorage()
    stone_id = _stone()
    orphan = _put(store, stone_id, 5, b"outage")
    probe = _probe()
    store._plant_probe_leftover_for_tests(probe)

    class _Down(InMemoryObjectStorage):
        def head(self, key):
            raise ObjectStorageFailureError("storage down")

    down = _Down()
    down._objects = store._objects
    down._probe_leftovers = store._probe_leftovers
    result = sweep_unregistered_objects(
        storage=down,
        lifecycle=down,
        dry_run=False,
        protected_keys=set(),
    )
    assert result.ok is False
    assert result.deleted_orphan_keys == ()
    assert result.deleted_probe_keys == ()
    assert down.exists(orphan)
    assert probe in down.list_keys(PROBE_OBJECT_KEY_PREFIX)
    assert result.errors


def test_sweep_requires_a_registry_source():
    store = InMemoryObjectStorage()
    with pytest.raises(Exception, match="DSN or an explicit protected"):
        sweep_unregistered_objects(storage=store, lifecycle=store, dry_run=True)


def test_bad_probe_key_is_rejected():
    store = InMemoryObjectStorage()
    with pytest.raises(InvalidObjectKeyError):
        store._plant_probe_leftover_for_tests(f"{PROBE_OBJECT_KEY_PREFIX}/not-a-uuid")
    with pytest.raises(InvalidObjectKeyError):
        store.delete_probe_leftover("dent/v1/stones/not-a-probe")


def _s3_settings() -> S3ObjectStorageSettings:
    return S3ObjectStorageSettings(
        endpoint_url=ENDPOINT,
        bucket=BUCKET,
        access_key_id="test-access-key",
        secret_access_key="test-secret-key",
        region=REGION,
        addressing_style="path",
    )


def test_moto_sweep_deletes_unregistered_key_and_probe_leftover():
    """In-process moto. Not a live endpoint and not s3_live."""
    with mock_aws():
        raw = boto3.client(
            "s3",
            region_name=REGION,
            endpoint_url=ENDPOINT,
            aws_access_key_id="test-access-key",
            aws_secret_access_key="test-secret-key",
        )
        raw.create_bucket(Bucket=BUCKET)
        store = S3ObjectStorage(_s3_settings())
        assert isinstance(store, S3ObjectStorage)
        stone_id = _stone()
        registered = _put(store, stone_id, 1, b"moto-keep")
        orphan = _put(store, stone_id, 2, b"moto-drop")
        probe = f"{PROBE_KEY_PREFIX}/{uuid.uuid4()}"
        junk = f"{PROBE_KEY_PREFIX}/not-a-uuid"
        raw.put_object(Bucket=BUCKET, Key=probe, Body=b"leftover-probe")
        raw.put_object(Bucket=BUCKET, Key=junk, Body=b"not-our-probe")

        preview = sweep_unregistered_objects(
            storage=store,
            lifecycle=store,
            dry_run=True,
            protected_keys={registered},
        )
        assert preview.orphan_keys == (orphan,)
        assert preview.probe_keys == (probe,)
        assert store.exists(orphan)
        assert any(item.key == junk for item in preview.skipped)

        applied = sweep_unregistered_objects(
            storage=store,
            lifecycle=store,
            dry_run=False,
            protected_keys={registered},
            now=_after_grace(),
            recheck_delay_s=0,
        )
        assert applied.ok is True
        assert applied.deleted_orphan_keys == (orphan,)
        assert applied.deleted_probe_keys == (probe,)
        assert store.exists(registered)
        assert store.exists(orphan) is False
        assert store.list_keys(PROBE_KEY_PREFIX) == (junk,)
        raw.head_object(Bucket=BUCKET, Key=junk)


def test_moto_apply_refuses_just_uploaded_unregistered_object():
    """In-process moto. Uploaded key, no registry row, no active job."""
    with mock_aws():
        raw = boto3.client(
            "s3",
            region_name=REGION,
            endpoint_url=ENDPOINT,
            aws_access_key_id="test-access-key",
            aws_secret_access_key="test-secret-key",
        )
        raw.create_bucket(Bucket=BUCKET)
        store = S3ObjectStorage(_s3_settings())
        uploaded = _put(store, _stone(), 8, b"moto-inflight")
        assert store.stored_at(uploaded) is not None

        dry = sweep_unregistered_objects(
            storage=store,
            lifecycle=store,
            dry_run=True,
            protected_keys=set(),
        )
        assert dry.orphan_keys == (uploaded,)
        assert dry.deleted_orphan_keys == ()
        assert store.exists(uploaded)

        applied = sweep_unregistered_objects(
            storage=store,
            lifecycle=store,
            dry_run=False,
            protected_keys=set(),
        )
        assert applied.ok is True
        assert applied.deleted_orphan_keys == ()
        assert store.exists(uploaded)
        assert any(
            item.key == uploaded and "within apply grace" in item.reason
            for item in applied.skipped
        )


def test_moto_apply_recheck_keeps_object_when_registry_appears_during_pause():
    """In-process moto. The protecting key appears only on the post-pause re-read."""
    with mock_aws():
        raw = boto3.client(
            "s3",
            region_name=REGION,
            endpoint_url=ENDPOINT,
            aws_access_key_id="test-access-key",
            aws_secret_access_key="test-secret-key",
        )
        raw.create_bucket(Bucket=BUCKET)
        store = S3ObjectStorage(_s3_settings())
        uploaded = _put(store, _stone(), 9, b"moto-lands-late")
        protected: set[str] = set()

        def land(seen: str) -> None:
            assert seen == uploaded
            protected.add(seen)

        applied = sweep_unregistered_objects(
            storage=store,
            lifecycle=store,
            dry_run=False,
            protected_keys=protected,
            now=_after_grace(),
            recheck_delay_s=0,
            before_apply_recheck=land,
        )
        assert applied.ok is True
        assert applied.deleted_orphan_keys == ()
        assert store.exists(uploaded)
        assert any(
            item.key == uploaded and item.reason == "registered before delete"
            for item in applied.skipped
        )


def _sha(n: int) -> str:
    return f"{n:064x}"[-64:]


def _insert_snapshot(conn, *, snapshot_id, stone_id, seq, key, content_sha256, content_type):
    conn.execute(
        """
        INSERT INTO stone_snapshots (
          snapshot_id, stone_id, seq, state_version,
          life_spent, action_count, mass_dfix, engine_version,
          asset_binary_sha256, hardness_lut_sha256,
          event_chain_digest, physical_fingerprint,
          payload, payload_sha256, object_key, content_type
        ) VALUES (
          %s,%s,%s,%s,
          %s,%s,%s,%s,
          %s,%s,
          %s,%s,
          NULL,%s,%s,%s
        )
        """,
        (
            snapshot_id,
            stone_id,
            seq,
            seq,
            seq,
            seq,
            1,
            "stage1-physics-core",
            _sha(1),
            _sha(2),
            _sha(30 + seq),
            _sha(40 + seq),
            content_sha256,
            key,
            content_type,
        ),
    )


def test_postgres_registry_protects_rows_intents_and_active_jobs(service, stone_id, clean_db):
    """Real stone_snapshots rows. Skips when PostgreSQL is down."""
    store = InMemoryObjectStorage()
    keys = {}
    metas = {}
    for seq, tag in (
        (1, b"registered"),
        (2, b"completed-intent"),
        (3, b"cancelled-intent"),
        (4, b"job-requested"),
        (5, b"job-pin"),
        (6, b"failed-job"),
        (9, b"plain-orphan"),
    ):
        payload = b"DENTSNP1-ORPHAN-" + tag
        meta = build_dentsnp1_metadata(
            stone_id=stone_id, seq=seq, state_version=seq, payload=payload
        )
        key = snapshot_object_key(stone_id, seq=seq, state_version=seq)
        store.put_if_absent(key, payload, meta)
        keys[seq] = key
        metas[seq] = meta
    probe = _probe()
    store._plant_probe_leftover_for_tests(probe)

    ids = {seq: uuid.uuid4() for seq in (1, 2, 3)}
    with psycopg.connect(clean_db) as conn:
        for seq in (1, 2, 3):
            _insert_snapshot(
                conn,
                snapshot_id=ids[seq],
                stone_id=stone_id,
                seq=seq,
                key=keys[seq],
                content_sha256=metas[seq].content_sha256,
                content_type=metas[seq].content_type,
            )
        conn.execute(
            """
            INSERT INTO snapshot_cleanup_intents (
              snapshot_id, stone_id, seq, object_key, payload_sha256,
              content_type, status
            ) VALUES (%s,%s,%s,%s,%s,%s,'completed')
            """,
            (
                ids[2],
                stone_id,
                2,
                keys[2],
                metas[2].content_sha256,
                metas[2].content_type,
            ),
        )
        conn.execute(
            """
            INSERT INTO snapshot_cleanup_intents (
              snapshot_id, stone_id, seq, object_key, payload_sha256,
              content_type, status
            ) VALUES (%s,%s,%s,%s,%s,%s,'cancelled')
            """,
            (
                ids[3],
                stone_id,
                3,
                keys[3],
                metas[3].content_sha256,
                metas[3].content_type,
            ),
        )
        conn.execute(
            """
            UPDATE stone_snapshots
            SET object_key = NULL, object_purged_at = now()
            WHERE snapshot_id = ANY(%s)
            """,
            ([ids[2], ids[3]],),
        )
        conn.execute(
            """
            INSERT INTO snapshot_jobs (
              job_id, stone_id, requested_seq, pin_seq, status
            ) VALUES (%s,%s,4,5,'uploading')
            """,
            (uuid.uuid4(), stone_id),
        )
        conn.execute(
            """
            INSERT INTO snapshot_jobs (job_id, stone_id, requested_seq, status)
            VALUES (%s,%s,6,'failed')
            """,
            (uuid.uuid4(), stone_id),
        )
        conn.commit()

    with psycopg.connect(clean_db) as conn:
        protected = load_protected_object_keys(conn)
    assert keys[1] in protected
    assert keys[3] in protected
    assert keys[4] in protected
    assert keys[5] in protected
    assert keys[2] not in protected
    assert keys[6] not in protected
    assert keys[9] not in protected

    dry = sweep_unregistered_objects(
        storage=store, lifecycle=store, dry_run=True, dsn=clean_db
    )
    assert dry.orphan_keys == tuple(sorted((keys[2], keys[6], keys[9])))
    assert dry.probe_keys == (probe,)
    assert store.exists(keys[9])

    applied = sweep_unregistered_objects(
        storage=store,
        lifecycle=store,
        dry_run=False,
        dsn=clean_db,
        now=_after_grace(),
        recheck_delay_s=0,
    )
    assert applied.ok is True
    assert applied.deleted_orphan_keys == tuple(sorted((keys[2], keys[6], keys[9])))
    assert applied.deleted_probe_keys == (probe,)
    for seq in (1, 3, 4, 5):
        assert store.exists(keys[seq])
    for seq in (2, 6, 9):
        assert store.exists(keys[seq]) is False

    with psycopg.connect(clean_db) as conn:
        row = conn.execute(
            """
            SELECT last_snapshot_id, last_snapshot_seq
            FROM stones WHERE stone_id = %s
            """,
            (stone_id,),
        ).fetchone()
    assert row[0] is None
    assert row[1] is None
