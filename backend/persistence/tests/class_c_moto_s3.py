"""Moto HTTP server shared by Class C process A and process B.

``mock_aws()`` lives inside one interpreter. It is gone after ``os._exit`` or
``TerminateProcess``, so the other process would see an empty bucket. This
helper binds moto's standalone S3 server to 127.0.0.1 and both children
construct ``S3ObjectStorage`` against that endpoint.

This is not AWS, MinIO, LocalStack, or any other live bucket. It is not the
``s3_live`` marker. It does not authorise cutover.
"""
from __future__ import annotations

import time
import uuid
from typing import Any

from persistence.object_storage_config import S3ObjectStorageSettings
from persistence.object_storage_s3 import S3ObjectStorage

_REGION = "us-east-1"
_ACCESS_KEY = "testing"
_SECRET_KEY = "testing"


def s3_settings_from_mapping(raw: dict[str, Any]) -> S3ObjectStorageSettings:
    """Build adapter settings from the job file. The secret is the moto test pair."""
    return S3ObjectStorageSettings(
        endpoint_url=str(raw["endpoint_url"]),
        bucket=str(raw["bucket"]),
        access_key_id=str(raw["access_key_id"]),
        secret_access_key=str(raw["secret_access_key"]),
        region=str(raw["region"]),
        addressing_style=str(raw["addressing_style"]),
    )


def open_moto_storage(raw: dict[str, Any]) -> S3ObjectStorage:
    """Real ``S3ObjectStorage`` against the shared moto server. Not ``mock_aws()``."""
    return S3ObjectStorage(s3_settings_from_mapping(raw))


class ClassCMotoS3:
    """One moto S3 server and one bucket for a single Class C scenario."""

    def __init__(self) -> None:
        from moto.server import ThreadedMotoServer

        self._server = ThreadedMotoServer(
            ip_address="127.0.0.1", port=0, verbose=False
        )
        self._stopped = False
        try:
            self._server.start()
            host, port = self._server.get_host_and_port()
            if host in {"0.0.0.0", "::"}:
                host = "127.0.0.1"
            self.endpoint_url = f"http://{host}:{int(port)}"
            self.bucket = f"dent-class-c-{uuid.uuid4().hex[:16]}"
            self.region = _REGION
            self.access_key_id = _ACCESS_KEY
            self.secret_access_key = _SECRET_KEY
            self.addressing_style = "path"
            self._create_bucket()
        except Exception:
            self.stop()
            raise

    def settings_dict(self) -> dict[str, str]:
        return {
            "endpoint_url": self.endpoint_url,
            "bucket": self.bucket,
            "access_key_id": self.access_key_id,
            "secret_access_key": self.secret_access_key,
            "region": self.region,
            "addressing_style": self.addressing_style,
        }

    def stop(self) -> None:
        if self._stopped:
            return
        self._stopped = True
        try:
            self._server.stop()
        except Exception:
            server = getattr(self._server, "_server", None)
            shutdown = getattr(server, "shutdown", None)
            if shutdown is not None:
                shutdown()

    def _create_bucket(self) -> None:
        import boto3
        from botocore.config import Config
        from botocore.exceptions import BotoCoreError, ClientError

        client = boto3.client(
            "s3",
            endpoint_url=self.endpoint_url,
            aws_access_key_id=self.access_key_id,
            aws_secret_access_key=self.secret_access_key,
            region_name=self.region,
            config=Config(
                signature_version="s3v4",
                s3={"addressing_style": self.addressing_style},
                retries={"max_attempts": 2, "mode": "standard"},
                connect_timeout=2,
                read_timeout=10,
            ),
        )
        deadline = time.monotonic() + 10
        last: Exception | None = None
        while time.monotonic() < deadline:
            try:
                client.create_bucket(Bucket=self.bucket)
                client.head_bucket(Bucket=self.bucket)
                return
            except (BotoCoreError, ClientError, OSError) as exc:
                last = exc
                time.sleep(0.05)
        raise RuntimeError(
            f"moto server at {self.endpoint_url} did not accept bucket "
            f"{self.bucket}: {type(last).__name__ if last else 'timeout'}"
        ) from last
