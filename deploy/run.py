"""One-container launcher: staging API (private) + preview proxy (public).

Why a launcher and not supervisord/two services: one small Python process keeps
the image light, the staging API never leaves localhost, and if either child dies the
container exits so the platform restarts it (no half-alive state).

  staging  127.0.0.1:$STAGING_PORT   backend/staging_api.py   (never exposed)
  proxy    0.0.0.0:$PORT             web-preview/server.py    (the only public port)

The proxy starts only after staging reports healthy, so the platform health check
(/api/preview-meta) goes green only when the whole rock is ready.
"""
from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(os.environ.get("DENT_APP_ROOT") or Path(__file__).resolve().parent.parent)
STAGING_PORT = os.environ.get("STAGING_PORT", "8090")
STAGING_URL = f"http://127.0.0.1:{STAGING_PORT}"
BOOT_TIMEOUT_S = float(os.environ.get("DENT_BOOT_TIMEOUT_S", "120"))  # durable boot migrates + hydrates

children: list[subprocess.Popen] = []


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


def main() -> int:
    signal.signal(signal.SIGTERM, lambda *_: (stop_all(), sys.exit(0)))
    signal.signal(signal.SIGINT, lambda *_: (stop_all(), sys.exit(0)))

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
