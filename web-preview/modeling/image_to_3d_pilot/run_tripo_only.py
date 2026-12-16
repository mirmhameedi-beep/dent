#!/usr/bin/env python3
"""Tripo-only lean pilot: upload approved rock → textured GLB → metadata.

Requires TRIPO_API_KEY in environment. Does not print the key.
"""
from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
INPUT = ROOT / "input" / "approved-rock-reference.png"
PROMPT_FILE = ROOT / "input" / "common_generation_prompt.txt"
OUT = ROOT / "candidates" / "tripo" / "raw"
BASE = "https://openapi.tripo3d.ai/v3"


def log(msg: str) -> None:
    print(f"[tripo] {msg}", flush=True)


def api(method: str, path: str, key: str, data: bytes | None = None, content_type: str | None = None):
    headers = {"Authorization": f"Bearer {key}"}
    if content_type:
        headers["Content-Type"] = content_type
    req = urllib.request.Request(BASE + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=180) as resp:
            raw = resp.read()
            return resp.status, json.loads(raw.decode("utf-8") if raw else "{}")
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", errors="replace")
        try:
            body = json.loads(raw)
        except Exception:
            body = {"raw": raw}
        return e.code, body


def multipart_file(path: Path) -> tuple[bytes, str]:
    boundary = "----DentTripoFormBoundary7MA4YWxkTrZu0gW"
    filename = path.name
    file_bytes = path.read_bytes()
    parts = [
        f"--{boundary}\r\n".encode(),
        f'Content-Disposition: form-data; name="file"; filename="{filename}"\r\n'.encode(),
        b"Content-Type: image/png\r\n\r\n",
        file_bytes,
        f"\r\n--{boundary}--\r\n".encode(),
    ]
    return b"".join(parts), f"multipart/form-data; boundary={boundary}"


def download(url: str, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    req = urllib.request.Request(url, method="GET")
    with urllib.request.urlopen(req, timeout=300) as resp:
        dest.write_bytes(resp.read())
    log(f"downloaded {dest.name} ({dest.stat().st_size} bytes)")


def main() -> int:
    key = os.environ.get("TRIPO_API_KEY", "").strip()
    if not key:
        log("TRIPO_API_KEY missing")
        return 2
    if not INPUT.is_file():
        log(f"missing input {INPUT}")
        return 1

    OUT.mkdir(parents=True, exist_ok=True)
    prompt = PROMPT_FILE.read_text(encoding="utf-8").strip() if PROMPT_FILE.is_file() else ""
    meta: dict = {
        "provider": "Tripo",
        "api_base": BASE,
        "model": "v3.1-20260211",
        "input_file": str(INPUT),
        "input_bytes": INPUT.stat().st_size,
        "settings": {
            "texture": True,
            "pbr": True,
            "texture_quality": "standard",
            "enable_image_autofix": False,
            "prompt_supplied": bool(prompt),
            "prompt_note": "prompt field may be ignored by image-to-model; recorded for protocol",
        },
        "prompt": prompt,
        "started_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "estimated_cost_usd": 0.30,
    }

    t0 = time.time()
    log("uploading image via POST /v3/files …")
    body, ctype = multipart_file(INPUT)
    status, up = api("POST", "/files", key, data=body, content_type=ctype)
    meta["upload"] = {"http_status": status, "response": up}
    if status >= 400 or (up.get("code", 0) not in (0, None) and up.get("code") != 0):
        # some APIs use code 0 success
        if up.get("code") not in (0, "0", None) and "data" not in up:
            log(f"upload failed: {up}")
            (OUT / "generation_metadata.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
            return 1
    file_token = (up.get("data") or {}).get("file_token")
    if not file_token:
        log(f"no file_token in upload response: {up}")
        (OUT / "generation_metadata.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
        return 1
    meta["file_token"] = file_token
    log(f"file_token={file_token}")

    payload = {
        "input": file_token,
        "model": "v3.1-20260211",
        "texture": True,
        "pbr": True,
        "texture_quality": "standard",
        "enable_image_autofix": False,
    }
    # Attach prompt if schema allows unknown fields (harmless if ignored)
    if prompt:
        payload["prompt"] = prompt

    log("creating image-to-model task …")
    status, created = api(
        "POST",
        "/generation/image-to-model",
        key,
        data=json.dumps(payload).encode("utf-8"),
        content_type="application/json",
    )
    meta["create"] = {"http_status": status, "response": created}
    if status >= 400 or created.get("code", 0) not in (0, "0", None):
        if created.get("code") not in (0, "0"):
            log(f"create failed: {created}")
            (OUT / "generation_metadata.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
            return 1
    task_id = (created.get("data") or {}).get("task_id")
    if not task_id:
        log(f"no task_id: {created}")
        (OUT / "generation_metadata.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
        return 1
    meta["task_id"] = task_id
    log(f"task_id={task_id}")

    model_url = None
    rendered_url = None
    final = None
    for i in range(120):
        time.sleep(5)
        st, task = api("GET", f"/task/{task_id}", key)
        data = task.get("data") or task
        status_s = data.get("status")
        prog = data.get("progress")
        log(f"poll {i+1}: status={status_s} progress={prog}")
        meta["last_poll"] = {"http_status": st, "status": status_s, "progress": prog}
        if status_s in ("success", "Success", "completed", "done"):
            final = data
            out = data.get("output") or {}
            model_url = out.get("model_url") or out.get("pbr_model") or out.get("model")
            if isinstance(model_url, dict):
                model_url = model_url.get("url")
            rendered_url = out.get("rendered_image_url")
            break
        if status_s in ("failed", "error", "Cancelled", "canceled"):
            meta["failed_task"] = data
            (OUT / "generation_metadata.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
            log(f"task failed: {data}")
            return 1

    if not model_url:
        log("no model_url after polling")
        (OUT / "generation_metadata.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
        return 1

    glb_path = OUT / "tripo_v31_textured.glb"
    download(model_url, glb_path)
    if rendered_url:
        try:
            download(rendered_url, OUT / "tripo_preview.png")
        except Exception as e:
            meta["preview_download_error"] = str(e)

    meta["output"] = final.get("output") if final else {}
    meta["credits_consumed"] = final.get("credits_consumed") if final else None
    meta["model_url"] = model_url
    meta["local_glb"] = str(glb_path)
    meta["file_size"] = glb_path.stat().st_size
    meta["elapsed_sec"] = round(time.time() - t0, 1)
    meta["finished_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    (OUT / "generation_metadata.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    log(f"DONE elapsed={meta['elapsed_sec']}s size={meta['file_size']} credits={meta['credits_consumed']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
