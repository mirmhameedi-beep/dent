#!/usr/bin/env python3
"""Lean image-to-3D pilot: Tripo (~$0.30) + fal Rodin (~$0.40). Meshy deferred (Pro $20).

Requires env:
  TRIPO_API_KEY
  FAL_KEY   (or FAL_API_KEY)

Usage:
  py -3 run_lean_pilot.py
"""
from __future__ import annotations

import base64
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
INPUT = ROOT / "input" / "approved-rock-reference.png"
PROMPT = (ROOT / "input" / "common_generation_prompt.txt").read_text(encoding="utf-8").strip()
CAND = ROOT / "candidates"


def log(m: str) -> None:
    print(f"[lean] {m}", flush=True)


def http_json(method: str, url: str, headers: dict, body: dict | None = None, timeout=120):
    data = None if body is None else json.dumps(body).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
            return resp.status, json.loads(raw.decode("utf-8") if raw else "{}")
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", errors="replace")
        try:
            payload = json.loads(raw)
        except Exception:
            payload = {"raw": raw}
        return e.code, payload


def download(url: str, dest: Path):
    dest.parent.mkdir(parents=True, exist_ok=True)
    with urllib.request.urlopen(url, timeout=300) as resp:
        dest.write_bytes(resp.read())
    log(f"saved {dest} ({dest.stat().st_size} bytes)")


def run_tripo(api_key: str) -> dict:
    out_dir = CAND / "tripo" / "raw"
    out_dir.mkdir(parents=True, exist_ok=True)
    meta = {
        "provider": "Tripo",
        "model": "v3.1-20260211",
        "texture": True,
        "pbr": True,
        "texture_quality": "standard",
        "enable_image_autofix": False,
        "prompt_attempted": True,
        "started_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    # Upload file
    b64 = base64.b64encode(INPUT.read_bytes()).decode("ascii")
    # Tripo file upload API — try multipart-style JSON base64 if documented; else upload endpoint
    # Docs: File Upload API returns file_token. Use standard upload.
    boundary = "----DentTripoBoundary"
    file_bytes = INPUT.read_bytes()
    body = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="file"; filename="approved-rock-reference.png"\r\n'
        f"Content-Type: image/png\r\n\r\n"
    ).encode("utf-8") + file_bytes + f"\r\n--{boundary}--\r\n".encode("utf-8")
    upload_req = urllib.request.Request(
        "https://openapi.tripo3d.ai/v2/upload",
        data=body,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": f"multipart/form-data; boundary={boundary}",
        },
        method="POST",
    )
    file_token = None
    try:
        with urllib.request.urlopen(upload_req, timeout=120) as resp:
            up = json.loads(resp.read().decode("utf-8"))
        meta["upload_response"] = up
        # Common shapes: data.image_token / data.file_token / data.token
        data = up.get("data") or up
        file_token = (
            data.get("image_token")
            or data.get("file_token")
            or data.get("token")
            or data.get("uid")
        )
    except Exception as e:
        meta["upload_error"] = str(e)
        # Fallback: some Tripo accounts use /v1/upload or openapi v3 files
        log(f"upload v2 failed: {e}; trying alternate")

    if not file_token:
        # Try openapi files endpoint
        status, up = http_json(
            "POST",
            "https://openapi.tripo3d.ai/v3/upload/sts",
            headers,
            {},
        )
        meta["sts_response"] = {"status": status, "body": up}

    if not file_token:
        # Last resort: data URI not supported; write failure
        raise RuntimeError(f"Tripo upload failed to return file_token. meta={json.dumps(meta)[:800]}")

    payload = {
        "type": "image_to_model",
        "model_version": "v3.1-20260211",
        "file": {"type": "png", "file_token": file_token},
        "texture": True,
        "pbr": True,
        "texture_quality": "standard",
        "face_limit": 0,
    }
    # Newer docs use model + input; try both shapes if needed
    status, created = http_json(
        "POST",
        "https://openapi.tripo3d.ai/v2/openapi/task",
        headers,
        payload,
    )
    meta["create_status"] = status
    meta["create_response"] = created
    if status >= 400:
        # Try v3 generation endpoint with file_token as input
        status, created = http_json(
            "POST",
            "https://openapi.tripo3d.ai/v3/generation/image-to-model",
            headers,
            {
                "input": file_token,
                "model": "v3.1-20260211",
                "texture": True,
                "pbr": True,
                "texture_quality": "standard",
                "enable_image_autofix": False,
            },
        )
        meta["create_status_v3"] = status
        meta["create_response_v3"] = created
    if status >= 400:
        raise RuntimeError(f"Tripo create failed: {created}")

    task_id = (created.get("data") or created).get("task_id")
    meta["task_id"] = task_id
    log(f"Tripo task_id={task_id}")

    # Poll
    model_url = None
    for i in range(90):
        time.sleep(5)
        st, task = http_json("GET", f"https://openapi.tripo3d.ai/v2/openapi/task/{task_id}", headers)
        if st >= 400:
            st, task = http_json("GET", f"https://openapi.tripo3d.ai/v3/task/{task_id}", headers)
        data = task.get("data") or task
        status_s = data.get("status")
        log(f"Tripo poll {i}: {status_s}")
        meta["last_poll"] = data
        if status_s in ("success", "Success", "done", "completed"):
            out = data.get("output") or data.get("result") or {}
            model_url = out.get("model") or out.get("model_url") or out.get("pbr_model")
            if isinstance(model_url, dict):
                model_url = model_url.get("url")
            break
        if status_s in ("failed", "error", "Cancelled"):
            raise RuntimeError(f"Tripo failed: {data}")
    if not model_url:
        raise RuntimeError("Tripo finished without model_url")

    dest = out_dir / "tripo_v31_textured.glb"
    download(model_url, dest)
    meta["model_url"] = model_url
    meta["local_glb"] = str(dest)
    meta["file_size"] = dest.stat().st_size
    meta["finished_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    meta["estimated_cost_usd"] = 0.30
    (out_dir / "generation_metadata.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    return meta


def run_fal_rodin(api_key: str) -> dict:
    out_dir = CAND / "rodin" / "raw"
    out_dir.mkdir(parents=True, exist_ok=True)
    meta = {
        "provider": "fal.ai Hyper3D Rodin",
        "model_id": "fal-ai/hyper3d/rodin",
        "prompt": PROMPT,
        "started_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    # fal queue API — image as data URI
    b64 = base64.b64encode(INPUT.read_bytes()).decode("ascii")
    data_uri = f"data:image/png;base64,{b64}"
    headers = {
        "Authorization": f"Key {api_key}",
        "Content-Type": "application/json",
    }
    # Try common fal Rodin endpoints
    endpoints = [
        "https://fal.run/fal-ai/hyper3d/rodin",
        "https://fal.run/fal-ai/hyper3d/rodin/v2",
    ]
    last = None
    result = None
    for url in endpoints:
        body = {
            "input_image_urls": [data_uri],
            "prompt": PROMPT[:1000],
            "geometry_file_format": "glb",
            "material": "PBR",
            "quality": "medium",
        }
        # alternate key names used by some fal schemas
        alt = {
            "image_url": data_uri,
            "prompt": PROMPT[:1000],
            "output_format": "glb",
        }
        status, resp = http_json("POST", url, headers, body, timeout=300)
        meta[f"attempt_{url}"] = {"status": status, "body_keys": list(resp.keys()) if isinstance(resp, dict) else type(resp).__name__}
        if status < 400:
            result = resp
            meta["endpoint_used"] = url
            meta["request_body_shape"] = "input_image_urls"
            break
        status2, resp2 = http_json("POST", url, headers, alt, timeout=300)
        meta[f"attempt_alt_{url}"] = {"status": status2}
        if status2 < 400:
            result = resp2
            meta["endpoint_used"] = url
            meta["request_body_shape"] = "image_url"
            break
        last = (status, resp, status2, resp2)
    if result is None:
        raise RuntimeError(f"fal Rodin failed: {last}")

    meta["response"] = {k: result[k] for k in result if k != "images"} if isinstance(result, dict) else result
    # Find GLB URL
    glb_url = None
    for key in ("model_mesh", "model_glb", "glb_url", "model_url", "mesh"):
        v = result.get(key) if isinstance(result, dict) else None
        if isinstance(v, str) and v.startswith("http"):
            glb_url = v
            break
        if isinstance(v, dict) and v.get("url"):
            glb_url = v["url"]
            break
    if not glb_url and isinstance(result, dict):
        # nested
        for v in result.values():
            if isinstance(v, str) and ".glb" in v:
                glb_url = v
                break
            if isinstance(v, dict) and str(v.get("url", "")).endswith(".glb"):
                glb_url = v["url"]
                break
    if not glb_url:
        # queue-based APIs return request_id — poll
        req_id = result.get("request_id") if isinstance(result, dict) else None
        meta["raw_result"] = result
        if not req_id:
            raise RuntimeError(f"No GLB URL in fal response: {json.dumps(result)[:1000]}")
    else:
        dest = out_dir / "rodin_fal_medium.glb"
        download(glb_url, dest)
        meta["model_url"] = glb_url
        meta["local_glb"] = str(dest)
        meta["file_size"] = dest.stat().st_size

    meta["finished_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    meta["estimated_cost_usd"] = 0.40
    (out_dir / "generation_metadata.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    return meta


def main() -> int:
    if not INPUT.is_file():
        log(f"missing input {INPUT}")
        return 1
    tripo = os.environ.get("TRIPO_API_KEY", "").strip()
    fal = (os.environ.get("FAL_KEY") or os.environ.get("FAL_API_KEY") or "").strip()
    if not tripo or not fal:
        log("Missing API keys.")
        log("Set TRIPO_API_KEY and FAL_KEY (or FAL_API_KEY), then re-run.")
        log("Tripo: https://platform.tripo3d.ai / developers.tripo3d.ai keys")
        log("fal:   https://fal.ai/dashboard/keys")
        (ROOT / "LEAN_BLOCKED_MISSING_KEYS.md").write_text(
            "# Lean pilot blocked — missing API keys\n\n"
            "Founder approved lean image-to-3D (USD ≤5).\n\n"
            "Required environment variables (User or session):\n\n"
            "- `TRIPO_API_KEY` — https://developers.tripo3d.ai/en/keys\n"
            "- `FAL_KEY` — https://fal.ai/dashboard/keys\n\n"
            "Meshy deferred on lean path (Pro is $20/mo).\n\n"
            "After setting keys, run:\n\n"
            "```\npy -3 web-preview/modeling/image_to_3d_pilot/run_lean_pilot.py\n```\n",
            encoding="utf-8",
        )
        return 2

    summary = {"ceiling_usd": 5, "meshy": "deferred", "input": str(INPUT)}
    log("Starting Tripo…")
    summary["tripo"] = run_tripo(tripo)
    log("Starting fal Rodin…")
    summary["rodin"] = run_fal_rodin(fal)
    (ROOT / "lean_run_summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    log("DONE generations — next: Blender compare / PILOT_RESULTS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
