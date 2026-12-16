"""Gate 2.2.4 — immutable object storage contract against the in-memory adapter.

The opt-in S3 adapter is covered by ``test_object_storage_s3.py`` (moto) and,
when explicitly selected, ``test_object_storage_s3_live.py``. This module stays
on ``InMemoryObjectStorage`` and does not read cloud credentials.
"""
from __future__ import annotations

import threading
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import replace

import pytest

from persistence.object_storage import (
    DENTSNP1_CONTENT_TYPE,
    PROBE_OBJECT_KEY_PREFIX,
    ImmutableObjectConflictError,
    ImmutableObjectMetadata,
    InvalidObjectKeyError,
    InvalidObjectMetadataError,
    InvalidObjectPayloadError,
    ObjectIntegrityError,
    ObjectNotFoundError,
    ObjectStorageFailureError,
    build_dentsnp1_metadata,
    snapshot_object_key,
    validate_object_key,
)
from persistence.object_storage_memory import InMemoryObjectStorage
from physics.constants import SNAPSHOT_FORMAT_VERSION, SNAPSHOT_MAGIC


def _stone() -> uuid.UUID:
    return uuid.UUID("aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee")


def _payload(tag: bytes = b"dentsnp1-fixture") -> bytes:
    # Minimal non-empty blob; Gate 2.2.4 stores opaque bytes only.
    return b"DENTSNP1\x00" + tag + b"\x01\x02\x03"


def _meta(stone_id: uuid.UUID, seq: int, payload: bytes) -> ImmutableObjectMetadata:
    return build_dentsnp1_metadata(
        stone_id=stone_id, seq=seq, state_version=seq, payload=payload
    )


def _key(stone_id: uuid.UUID, seq: int) -> str:
    return snapshot_object_key(stone_id, seq=seq, state_version=seq)


# ---------------------------------------------------------------------------
# Key / metadata validation
# ---------------------------------------------------------------------------


def test_snapshot_object_key_deterministic():
    sid = _stone()
    a = snapshot_object_key(sid, seq=7, state_version=7)
    b = snapshot_object_key(sid, seq=7, state_version=7)
    assert a == b
    assert a.startswith("dent/v1/stones/")
    assert f"/{sid}/" in a
    assert "seq_7_sv_7" in a
    assert f"DENTSNP1_v{SNAPSHOT_FORMAT_VERSION}.bin" in a


def test_snapshot_object_key_rejects_seq_state_mismatch():
    with pytest.raises(InvalidObjectKeyError, match="equal"):
        snapshot_object_key(_stone(), seq=1, state_version=2)


def test_reject_unsafe_keys():
    cases = [
        "",
        "/absolute",
        "dent/v1/stones/../escape",
        "dent/v1/stones/foo/./bar",
        "other/prefix/x",
        "dent/v1/stones/x//y",
        "dent/v1/stones/x/y/",
        "dent/v1/stones/bad key/x",
        "dent\\v1\\stones\\x",
    ]
    for key in cases:
        with pytest.raises(InvalidObjectKeyError):
            validate_object_key(key)


def test_reject_invalid_payload_and_metadata():
    store = InMemoryObjectStorage()
    sid = _stone()
    payload = _payload()
    key = _key(sid, 1)
    meta = _meta(sid, 1, payload)

    with pytest.raises(InvalidObjectPayloadError):
        store.put_if_absent(key, b"", meta)
    with pytest.raises(InvalidObjectPayloadError):
        store.put_if_absent(key, bytearray(payload), meta)

    bad_hash = replace(meta, content_sha256="0" * 64)
    with pytest.raises(InvalidObjectMetadataError, match="content_sha256"):
        store.put_if_absent(key, payload, bad_hash)

    bad_type = replace(meta, content_type="application/octet-stream")
    with pytest.raises(InvalidObjectMetadataError, match="content_type"):
        store.put_if_absent(key, payload, bad_type)

    wrong_key = _key(sid, 2)
    with pytest.raises(InvalidObjectKeyError, match="does not match"):
        store.put_if_absent(wrong_key, payload, meta)


# ---------------------------------------------------------------------------
# Create / read / head / idempotency / conflict
# ---------------------------------------------------------------------------


def test_create_and_exact_readback():
    store = InMemoryObjectStorage()
    sid = _stone()
    payload = _payload(b"create")
    key = _key(sid, 3)
    meta = _meta(sid, 3, payload)

    ref = store.put_if_absent(key, payload, meta)
    assert ref.created is True
    assert ref.key == key
    assert ref.metadata == meta

    got = store.get(key)
    assert got.payload == payload
    assert got.metadata == meta
    assert store.exists(key) is True


def test_metadata_lookup_without_payload():
    store = InMemoryObjectStorage()
    sid = _stone()
    payload = _payload(b"head")
    key = _key(sid, 4)
    meta = _meta(sid, 4, payload)
    store.put_if_absent(key, payload, meta)

    head = store.head(key)
    assert head == meta
    assert head.content_type == DENTSNP1_CONTENT_TYPE
    assert head.format_magic == SNAPSHOT_MAGIC.decode("ascii")


def test_idempotent_retry_identical_bytes_and_metadata():
    store = InMemoryObjectStorage()
    sid = _stone()
    payload = _payload(b"idem")
    key = _key(sid, 5)
    meta = _meta(sid, 5, payload)

    first = store.put_if_absent(key, payload, meta)
    second = store.put_if_absent(key, bytes(payload), meta)
    assert first.created is True
    assert second.created is False
    assert second.metadata == first.metadata
    assert store.get(key).payload == payload


def test_conflict_different_bytes_same_key():
    store = InMemoryObjectStorage()
    sid = _stone()
    key = _key(sid, 6)
    p1 = _payload(b"A")
    p2 = _payload(b"B")
    store.put_if_absent(key, p1, _meta(sid, 6, p1))
    with pytest.raises(ImmutableObjectConflictError):
        store.put_if_absent(key, p2, _meta(sid, 6, p2))
    assert store.get(key).payload == p1


def test_conflict_metadata_differs_same_bytes():
    store = InMemoryObjectStorage()
    sid = _stone()
    payload = _payload(b"meta-diff")
    key = _key(sid, 7)
    meta = _meta(sid, 7, payload)
    store.put_if_absent(key, payload, meta)

    # Simulate a divergent stored metadata record (same bytes, different meta).
    from persistence.object_storage_memory import _CompleteObject

    with store._lock:
        obj = store._objects[key]
        forged_meta = replace(obj.metadata, content_type="application/octet-stream")
        store._objects[key] = _CompleteObject(payload=obj.payload, metadata=forged_meta)

    with pytest.raises(ImmutableObjectConflictError):
        store.put_if_absent(key, payload, meta)


def test_missing_object_typed_errors():
    store = InMemoryObjectStorage()
    key = _key(_stone(), 9)
    with pytest.raises(ObjectNotFoundError):
        store.get(key)
    with pytest.raises(ObjectNotFoundError):
        store.head(key)
    assert store.exists(key) is False


def test_storage_failure_typed():
    store = InMemoryObjectStorage()
    sid = _stone()
    payload = _payload()
    key = _key(sid, 10)
    meta = _meta(sid, 10, payload)
    store.force_failure(ObjectStorageFailureError("backend unavailable"))
    with pytest.raises(ObjectStorageFailureError, match="backend unavailable"):
        store.put_if_absent(key, payload, meta)
    # Failure clears after one raise; next create succeeds.
    ref = store.put_if_absent(key, payload, meta)
    assert ref.created is True


# ---------------------------------------------------------------------------
# Integrity
# ---------------------------------------------------------------------------


def test_sha256_and_size_recorded():
    store = InMemoryObjectStorage()
    sid = _stone()
    payload = _payload(b"integrity")
    key = _key(sid, 11)
    meta = _meta(sid, 11, payload)
    store.put_if_absent(key, payload, meta)
    head = store.head(key)
    assert head.size_bytes == len(payload)
    assert head.content_sha256 == meta.content_sha256
    assert len(head.content_sha256) == 64


def test_corruption_detected_on_get():
    store = InMemoryObjectStorage()
    sid = _stone()
    payload = _payload(b"good")
    key = _key(sid, 12)
    meta = _meta(sid, 12, payload)
    store.put_if_absent(key, payload, meta)
    # Same length, different bytes → SHA-256 mismatch (size still matches).
    tampered = bytes((b ^ 0x5A) for b in payload)
    assert len(tampered) == len(payload) and tampered != payload
    store._corrupt_payload_for_tests(key, tampered)
    with pytest.raises(ObjectIntegrityError, match="SHA-256"):
        store.get(key)


# ---------------------------------------------------------------------------
# Atomic visibility
# ---------------------------------------------------------------------------


def test_incomplete_write_never_visible():
    store = InMemoryObjectStorage()
    sid = _stone()
    payload = _payload(b"atomic")
    key = _key(sid, 13)
    meta = _meta(sid, 13, payload)
    observations: list[bool] = []

    def before_commit(s: InMemoryObjectStorage, k: str) -> None:
        observations.append(s.exists(k))
        with pytest.raises(ObjectNotFoundError):
            s.get(k)

    store.before_commit = before_commit
    ref = store.put_if_absent(key, payload, meta)
    assert ref.created is True
    assert observations == [False]
    assert store.get(key).payload == payload


# ---------------------------------------------------------------------------
# Concurrency
# ---------------------------------------------------------------------------


def test_concurrent_identical_creates():
    store = InMemoryObjectStorage()
    sid = _stone()
    payload = _payload(b"concurrent-same")
    key = _key(sid, 14)
    meta = _meta(sid, 14, payload)
    results: list = []
    errors: list[BaseException] = []

    def worker():
        try:
            results.append(store.put_if_absent(key, payload, meta))
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    with ThreadPoolExecutor(max_workers=8) as pool:
        futs = [pool.submit(worker) for _ in range(16)]
        for f in as_completed(futs):
            f.result(timeout=30)

    assert not errors
    assert len(results) == 16
    assert sum(1 for r in results if r.created) == 1
    assert sum(1 for r in results if not r.created) == 15
    assert store.get(key).payload == payload


def test_concurrent_conflicting_writes():
    store = InMemoryObjectStorage()
    sid = _stone()
    key = _key(sid, 15)
    payloads = [_payload(bytes([i])) for i in range(8)]
    barrier = threading.Barrier(8)
    outcomes: list[str] = []

    def worker(p: bytes):
        barrier.wait(timeout=10)
        try:
            store.put_if_absent(key, p, _meta(sid, 15, p))
            outcomes.append("ok")
        except ImmutableObjectConflictError:
            outcomes.append("conflict")

    with ThreadPoolExecutor(max_workers=8) as pool:
        futs = [pool.submit(worker, p) for p in payloads]
        for f in as_completed(futs):
            f.result(timeout=30)

    assert outcomes.count("ok") == 1
    assert outcomes.count("conflict") == 7
    # Winner's bytes must still be one of the candidates.
    assert store.get(key).payload in payloads


def test_concurrent_identical_retries_after_create():
    store = InMemoryObjectStorage()
    sid = _stone()
    payload = _payload(b"retry-race")
    key = _key(sid, 16)
    meta = _meta(sid, 16, payload)
    store.put_if_absent(key, payload, meta)

    def worker():
        return store.put_if_absent(key, payload, meta)

    with ThreadPoolExecutor(max_workers=8) as pool:
        futs = [pool.submit(worker) for _ in range(12)]
        refs = [f.result(timeout=30) for f in futs]
    assert all(r.created is False for r in refs)


def test_list_keys_is_prefix_scoped_and_sorted():
    store = InMemoryObjectStorage()
    sid_a = _stone()
    sid_b = uuid.uuid4()
    later = _payload(b"later")
    earlier = _payload(b"earlier")
    other = _payload(b"other-stone")
    key_later = _key(sid_a, 3)
    key_earlier = _key(sid_a, 1)
    key_other = _key(sid_b, 1)
    store.put_if_absent(key_later, later, _meta(sid_a, 3, later))
    store.put_if_absent(key_earlier, earlier, _meta(sid_a, 1, earlier))
    store.put_if_absent(key_other, other, _meta(sid_b, 1, other))

    listed = store.list_keys("dent/v1/stones")
    assert listed == tuple(sorted((key_later, key_earlier, key_other)))
    stone_prefix = f"dent/v1/stones/{sid_a}"
    assert store.list_keys(stone_prefix) == tuple(sorted((key_later, key_earlier)))
    assert key_other not in store.list_keys(stone_prefix)


def test_list_keys_rejects_unsafe_or_foreign_prefix():
    store = InMemoryObjectStorage()
    for prefix in ("", "other/prefix", "dent/v1/stones/", "dent/v1/stone", "../dent/v1/stones"):
        with pytest.raises(InvalidObjectKeyError):
            store.list_keys(prefix)


def test_list_keys_sees_probe_leftover_only_under_probe_prefix():
    store = InMemoryObjectStorage()
    probe = f"{PROBE_OBJECT_KEY_PREFIX}/{uuid.uuid4()}"
    store._plant_probe_leftover_for_tests(probe)
    assert store.list_keys(PROBE_OBJECT_KEY_PREFIX) == (probe,)
    assert store.list_keys("dent/v1/stones") == ()
