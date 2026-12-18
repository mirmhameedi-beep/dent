"""One-container launcher: optional embedded MinIO + staging API + preview proxy.

Why a launcher and not supervisord/two services: one small Python process keeps
the image light, the staging API never leaves localhost, and if either child dies the
container exits so the platform restarts it (no half-alive state).

  minio    127.0.0.1:9000            optional (DENT_S3_EMBEDDED=1) on volume
  staging  127.0.0.1:$STAGING_PORT   backend/staging_api.py   (never exposed)
  proxy    0.0.0.0:$PORT             web-preview/server.py    (the only public port)

The proxy starts only after staging reports healthy, so the platform health check
(/api/preview-meta) goes green only when the whole rock is ready.

Embedded MinIO is the free-plan production object-store path: S3-compatible,
volume-backed under DENT_S3_DATA_DIR (default /data/minio). External S3/R2 is
preferred when credentials exist; set DENT_S3_EMBEDDED=0 and point DENT_S3_*.
"""
from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(os.environ.get("DENT_APP_ROOT") or Path(__file__).resolve().parent.parent)
STAGING_PORT = os.environ.get("STAGING_PORT", "8090")
STAGING_URL = f"http://127.0.0.1:{STAGING_PORT}"
BOOT_TIMEOUT_S = float(os.environ.get("DENT_BOOT_TIMEOUT_S", "120"))  # durable boot migrates + hydrates
MINIO_PORT = os.environ.get("DENT_S3_EMBEDDED_PORT", "9000")
MINIO_URL = f"http://127.0.0.1:{MINIO_PORT}"

children: list[subprocess.Popen] = []


def _truthy(name: str) -> bool:
    return os.environ.get(name, "").strip().lower() in {"1", "true", "yes", "on"}


def stop_all(*_args: object) -> None:
    for child in children:
        if child.poll() is None:
            child.terminate()
    deadline = time.monotonic() + 8
    for child in children:
        try:
            child.wait(max(0.1, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            child.kill()


def staging_ready() -> bool:
    try:
        with urllib.request.urlopen(f"{STAGING_URL}/staging/health", timeout=2) as resp:
            return resp.status == 200
    except Exception:
        return False


def minio_ready() -> bool:
    try:
        with urllib.request.urlopen(f"{MINIO_URL}/minio/health/live", timeout=2) as resp:
            return resp.status == 200
    except Exception:
        return False


def _ensure_bucket() -> None:
    """Create the configured bucket if missing (idempotent)."""
    import boto3
    from botocore.client import Config
    from botocore.exceptions import ClientError

    endpoint = os.environ.get("DENT_S3_ENDPOINT_URL", MINIO_URL).strip()
    bucket = os.environ["DENT_S3_BUCKET"].strip()
    access = os.environ["DENT_S3_ACCESS_KEY_ID"].strip()
    secret = os.environ["DENT_S3_SECRET_ACCESS_KEY"].strip()
    region = (os.environ.get("DENT_S3_REGION") or "us-east-1").strip()
    addressing = (os.environ.get("DENT_S3_ADDRESSING_STYLE") or "path").strip()
    client = boto3.client(
        "s3",
        endpoint_url=endpoint,
        aws_access_key_id=access,
        aws_secret_access_key=secret,
        region_name=region,
        config=Config(s3={"addressing_style": addressing}),
    )
    try:
        client.head_bucket(Bucket=bucket)
    except ClientError:
        client.create_bucket(Bucket=bucket)
        print(f"embedded minio: created bucket {bucket!r}", flush=True)


def start_embedded_minio() -> None:
    """Start volume-backed MinIO for production S3 when DENT_S3_EMBEDDED=1."""
    if not _truthy("DENT_S3_EMBEDDED"):
        return
    for key in (
        "DENT_S3_ACCESS_KEY_ID",
        "DENT_S3_SECRET_ACCESS_KEY",
        "DENT_S3_BUCKET",
    ):
        if not (os.environ.get(key) or "").strip():
            raise SystemExit(f"DENT_S3_EMBEDDED=1 requires {key}")

    data_dir = Path(os.environ.get("DENT_S3_DATA_DIR", "/data/minio"))
    data_dir.mkdir(parents=True, exist_ok=True)

    # Fail closed: production must talk to this loopback endpoint.
    os.environ.setdefault("DENT_OBJECT_STORAGE", "s3")
    os.environ.setdefault("DENT_S3_ENDPOINT_URL", MINIO_URL)
    os.environ.setdefault("DENT_S3_REGION", "us-east-1")
    os.environ.setdefault("DENT_S3_ADDRESSING_STYLE", "path")

    minio_bin = os.environ.get("DENT_MINIO_BIN", "minio")
    env = {
        **os.environ,
        "MINIO_ROOT_USER": os.environ["DENT_S3_ACCESS_KEY_ID"].strip(),
        "MINIO_ROOT_PASSWORD": os.environ["DENT_S3_SECRET_ACCESS_KEY"].strip(),
    }
    proc = subprocess.Popen(
        [
            minio_bin,
            "server",
            str(data_dir),
            "--address",
            f"127.0.0.1:{MINIO_PORT}",
            "--quiet",
        ],
        env=env,
    )
    children.append(proc)

    deadline = time.monotonic() + min(60.0, BOOT_TIMEOUT_S)
    while not minio_ready():
        if proc.poll() is not None:
            print("embedded minio exited during boot", file=sys.stderr)
            raise SystemExit(proc.returncode or 1)
        if time.monotonic() > deadline:
            print("embedded minio not healthy in time", file=sys.stderr)
            stop_all()
            raise SystemExit(1)
        time.sleep(0.25)
    _ensure_bucket()
    print("embedded minio: ready", flush=True)


def main() -> int:
    signal.signal(signal.SIGTERM, lambda *_: (stop_all(), sys.exit(0)))
    signal.signal(signal.SIGINT, lambda *_: (stop_all(), sys.exit(0)))

    try:
        start_embedded_minio()
    except SystemExit as exc:
        return int(exc.code or 1)

    staging = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "staging_api:app",
         "--host", "127.0.0.1", "--port", STAGING_PORT, "--no-access-log"],
        cwd=ROOT / "backend",
    )
    children.append(staging)

    deadline = time.monotonic() + BOOT_TIMEOUT_S
    while not staging_ready():
        if staging.poll() is not None:
            print("staging exited during boot", file=sys.stderr)
            return staging.returncode or 1
        if time.monotonic() > deadline:
            print(f"staging not healthy after {BOOT_TIMEOUT_S:.0f}s", file=sys.stderr)
            stop_all()
            return 1
        time.sleep(0.5)

    env = {**os.environ, "DENT_STAGING_URL": os.environ.get("DENT_STAGING_URL", STAGING_URL)}
    proxy = subprocess.Popen([sys.executable, "server.py"], cwd=ROOT / "web-preview", env=env)
    children.append(proxy)

    # Exit as soon as either child dies so the platform restarts the whole container.
    while all(child.poll() is None for child in children):
        time.sleep(1)
    code = next((c.returncode for c in children if c.poll() is not None), 1)
    stop_all()
    return code or 1


if __name__ == "__main__":
    sys.exit(main())
