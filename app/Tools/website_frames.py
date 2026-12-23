"""Website frames at the exact cameras of the iOS render tests, plus side-by-sides.

    pip install playwright pillow numpy -r web-preview/requirements.txt
    python app/Tools/website_frames.py <ios-render-frames dir> <output dir>

Starts web-preview from this checkout on localhost. Every /api call is answered here with the
bundled genesis density and the marks from cameras.json, so no staging host is contacted and
nothing can be struck. Uses installed Chrome; the WebGL renderer is recorded in website.json.
"""
from __future__ import annotations

import base64
import io
import json
import os
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw
from playwright.sync_api import Route, sync_playwright

ROOT = Path(__file__).resolve().parents[2]
WEB = ROOT / "web-preview"
L0 = 1_000_000_000


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def answer_api(route: Route, meta: dict, marks: list) -> None:
    request = route.request
    path = request.url.split("?")[0].split("/api/", 1)[1]
    if request.method != "GET":
        route.abort()
    elif path == "preview-meta":
        route.fulfill(json={**meta, "ok": True, "strikes_enabled": True, "life_remaining": L0,
                            "staging_state_version": 0, "poll_ms": 0})
    elif path == "staging/density":
        route.fulfill(
            body=(WEB / "static/mesh/dent_density_f32.bin").read_bytes(),
            content_type="application/octet-stream",
            headers={"X-Dent-State-Version": "0", "X-Dent-Epoch": "0", "X-Dent-Life-Remaining": str(L0)},
        )
    elif path == "staging/marks":
        route.fulfill(json={"marks": marks})
    elif path == "staging/wall":
        route.fulfill(json={"ok": True, "limit": 50, "contributor_count": 0, "unattributed_strikes": 0, "entries": []})
    else:
        route.fulfill(status=404, json={"ok": False})


SET_CAMERA = """async ([position, target, width, height]) => {
  const canvas = document.getElementById("viewer");
  canvas.style.cssText = `position:fixed;left:0;top:0;width:${width}px;height:${height}px;max-width:none;max-height:none`;
  window.dispatchEvent(new Event("resize"));
  const p = window.__dentPreview;
  p.target.set(...target);
  p.camera.position.set(...position);
  const until = p.frames() + 4;
  while (p.frames() < until) await new Promise(requestAnimationFrame);
  const gl = canvas.getContext("webgl2");
  const info = gl.getExtension("WEBGL_debug_renderer_info");
  return {
    png: p.captureDataUrl(), position: p.camera.position.toArray(), target: p.target.toArray(),
    fov: p.camera.fov, aspect: p.camera.aspect, size: [canvas.width, canvas.height],
    marks: p.dentField()?.marks.length ?? 0,
    renderer: gl.getParameter(info ? info.UNMASKED_RENDERER_WEBGL : gl.RENDERER),
  };
}"""


def capture(browser, base: str, meta: dict, shot: dict, no_normals: bool) -> tuple[Image.Image, dict]:
    context = browser.new_context(viewport={"width": 1000, "height": 900}, device_scale_factor=1, bypass_csp=True)
    page = context.new_page()
    page.route("**/api/**", lambda route: answer_api(route, meta, shot["marks"]))
    if no_normals:
        page.route("**/mesh/dent_normal_rgba8.bin*", lambda route: route.abort())
    page.goto(base + ("/?detail=1" if no_normals else "/"))
    page.wait_for_function("window.__dentPreview !== undefined", timeout=120_000)
    state = page.evaluate(SET_CAMERA, [shot["position"], shot["target"], shot["width"], shot["height"]])
    context.close()
    image = Image.open(io.BytesIO(base64.b64decode(state.pop("png").split(",", 1)[1]))).convert("RGB")
    error = max(abs(a - b) for a, b in zip(state["position"] + state["target"], shot["position"] + shot["target"]))
    if error > 1e-4 or image.size != (shot["width"], shot["height"]) or state["fov"] != shot["fov_y_degrees"]:
        raise SystemExit(f"camera mismatch for {shot['name']}: {state}")
    if state["marks"] != len(shot["marks"]):
        raise SystemExit(f"{shot['name']}: website shows {state['marks']} marks, expected {len(shot['marks'])}")
    return image, {**state, "camera_error": error}


def compare(web: Image.Image, ios: Image.Image) -> dict:
    a = np.asarray(web, dtype=np.int16)
    b = np.asarray(ios, dtype=np.int16)
    delta = np.abs(a - b).max(axis=2)
    return {
        "mean_delta": round(float(delta.mean()), 3),
        "p99_delta": int(np.percentile(delta, 99)),
        "max_delta": int(delta.max()),
        "fraction_over_8": round(float((delta > 8).mean()), 5),
        "mean_rgb_website": [round(float(v), 2) for v in a.reshape(-1, 3).mean(axis=0)],
        "mean_rgb_ios": [round(float(v), 2) for v in b.reshape(-1, 3).mean(axis=0)],
    }


def side_by_side(web: Image.Image, ios: Image.Image, label: str) -> Image.Image:
    gain = Image.fromarray(
        np.clip(np.abs(np.asarray(web, np.int16) - np.asarray(ios, np.int16)) * 8, 0, 255).astype(np.uint8)
    )
    panels = [("website", web), (label, ios), ("difference x8", gain)]
    w, h = web.size
    sheet = Image.new("RGB", (w * 3, h + 24), "black")
    draw = ImageDraw.Draw(sheet)
    for i, (text, panel) in enumerate(panels):
        sheet.paste(panel, (i * w, 24))
        draw.text((i * w + 8, 6), text, fill="white")
    return sheet


def main() -> None:
    ios_dir, out = Path(sys.argv[1]), Path(sys.argv[2])
    out.mkdir(parents=True, exist_ok=True)
    shots = json.loads((ios_dir / "cameras.json").read_text())
    port = free_port()
    base = f"http://127.0.0.1:{port}"
    # Port 9 is unassigned: even an unrouted call could not reach a staging service.
    env = {**os.environ, "HOST": "127.0.0.1", "PORT": str(port), "DENT_STAGING_URL": "http://127.0.0.1:9"}
    server = subprocess.Popen([sys.executable, str(WEB / "server.py")], env=env, cwd=WEB)
    results: dict = {}
    try:
        for _ in range(60):
            try:
                meta = json.load(urllib.request.urlopen(base + "/api/preview-meta", timeout=30))
                break
            except OSError:
                time.sleep(1)
        else:
            raise SystemExit("web-preview did not start")
        with sync_playwright() as p:
            browser = p.chromium.launch(channel="chrome", args=["--use-angle=default", "--ignore-gpu-blocklist"])
            hero = next(s for s in shots if s["name"] == "hero")
            for shot, no_normals in [(s, False) for s in shots] + [(hero, True)]:
                name = "hero_nonormals" if no_normals else shot["name"]
                web, state = capture(browser, base, meta, shot, no_normals)
                web.save(out / f"website_{name}.png")
                results[name] = {"website": state, "ios": {}}
                pattern = f"ios_{name}_*.png" if no_normals else f"ios_{name}_pbr_*.png"
                for path in sorted(ios_dir.glob(pattern)):
                    ios = Image.open(path).convert("RGB")
                    results[name]["ios"][path.stem] = compare(web, ios)
                    side_by_side(web, ios, path.stem).save(out / f"side_by_side_{path.stem}.png")
                print(name, state["renderer"], json.dumps(results[name]["ios"]))
            browser.close()
    finally:
        server.terminate()
    (out / "website.json").write_text(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
