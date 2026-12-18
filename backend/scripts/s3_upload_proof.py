"""Prove put/get against production DENT_S3_* (no secrets printed)."""
from __future__ import annotations

import os
import sys
import uuid
from urllib.parse import urlparse


def _redact_endpoint(url: str) -> str:
    parsed = urlparse(url)
    host = parsed.hostname or "?"
    return f"{parsed.scheme}://{host}"


def main() -> int:
    required = (
        "DENT_OBJECT_STORAGE",
        "DENT_S3_ENDPOINT_URL",
        "DENT_S3_BUCKET",
        "DENT_S3_ACCESS_KEY_ID",
        "DENT_S3_SECRET_ACCESS_KEY",
    )
    missing = [k for k in required if not (os.environ.get(k) or "").strip()]
    if missing:
        print(f"FAIL missing_env={missing}")
        return 2

    endpoint = os.environ["DENT_S3_ENDPOINT_URL"].strip()
    bucket = os.environ["DENT_S3_BUCKET"].strip()
    embedded = (os.environ.get("DENT_S3_EMBEDDED") or "").strip()
    region = (os.environ.get("DENT_S3_REGION") or "").strip()
    addressing = (os.environ.get("DENT_S3_ADDRESSING_STYLE") or "").strip()
    host = (urlparse(endpoint).hostname or "").lower()
    if host in {"127.0.0.1", "localhost", "::1"} and embedded not in {
        "1",
        "true",
        "yes",
        "on",
    }:
        print(f"FAIL loopback_endpoint host={host} embedded={embedded!r}")
        return 3

    print(
        "config "
        f"object_storage={os.environ.get('DENT_OBJECT_STORAGE')!r} "
        f"embedded={embedded!r} "
        f"endpoint={_redact_endpoint(endpoint)} "
        f"bucket={bucket} "
        f"region={region!r} "
        f"addressing={addressing!r}"
    )

    from persistence.object_storage import build_dentsnp1_metadata, snapshot_object_key
    from persistence.object_storage_config import S3ObjectStorageSettings
    from persistence.object_storage_s3 import S3ObjectStorage
    from persistence.object_lifecycle import ObjectDeleteStatus

    settings = S3ObjectStorageSettings.from_env(os.environ)
    store = S3ObjectStorage(settings)  # head_bucket + If-None-Match probe
    print("adapter_ready conditional_put_probe=ok")

    stone_id = uuid.uuid4()
    payload = b"DENTSNP1-w8-prod-proof\x00" + uuid.uuid4().bytes
    seq = 1
    key = snapshot_object_key(stone_id, seq=seq, state_version=seq)
    meta = build_dentsnp1_metadata(
        stone_id=stone_id, seq=seq, state_version=seq, payload=payload
    )
    created = store.put_if_absent(key, payload, meta)
    print(f"put_if_absent key={key} created={created.created}")
    got = store.get(key)
    print(
        f"get key={key} bytes={len(got.payload)} "
        f"payload_match={got.payload == payload}"
    )
    again = store.put_if_absent(key, payload, meta)
    print(f"put_if_absent_again created={again.created}")
    deleted = store.delete_if_matches(key, meta)
    print(f"delete status={deleted.status.name} exists={store.exists(key)}")
    if (
        created.created
        and got.payload == payload
        and again.created is False
        and deleted.status is ObjectDeleteStatus.DELETED
        and store.exists(key) is False
    ):
        print("PROOF_OK")
        return 0
    print("PROOF_FAIL")
    return 1


if __name__ == "__main__":
    sys.exit(main())
