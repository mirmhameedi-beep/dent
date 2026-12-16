"""Make a seamless-by-mirroring high-pass luminance detail map from rock 2's own base-colour texture.

Output: static/mesh/rock2/detail.png (1024^2 grey, 0.5 = neutral).  Display-only.
"""
import io
import json
import struct
from pathlib import Path

import numpy as np
from PIL import Image, ImageFilter

ROOT = Path(__file__).resolve().parents[3]  # web-preview
GLB = ROOT / "modeling" / "current_rock" / "dent_rock.glb"
OUT = ROOT / "static" / "mesh" / "rock2" / "detail.png"

d = GLB.read_bytes()
cl, _ = struct.unpack_from("<I4s", d, 12)
js = json.loads(d[20:20 + cl])
off = 20 + cl
bl, _ = struct.unpack_from("<I4s", d, off)
blob = d[off + 8:off + 8 + bl]
tex_index = js["materials"][0]["pbrMetallicRoughness"]["baseColorTexture"]["index"]
img_index = js["textures"][tex_index]["source"]
bv = js["bufferViews"][js["images"][img_index]["bufferView"]]
img = Image.open(io.BytesIO(blob[bv.get("byteOffset", 0):bv.get("byteOffset", 0) + bv["byteLength"]])).convert("RGB")
print("base colour texture", img.size)

N = 1024
g = img.convert("L").resize((N, N), Image.LANCZOS)


def blur(arr, r):
    """Separable gaussian (reflect padding) on float32."""
    k = int(max(1, round(3 * r)))
    x = np.arange(-k, k + 1, dtype=np.float32)
    w = np.exp(-0.5 * (x / r) ** 2)
    w /= w.sum()
    out = np.pad(arr, ((k, k), (0, 0)), mode="reflect")
    out = sum(w[i] * out[i:i + arr.shape[0]] for i in range(2 * k + 1))
    out = np.pad(out, ((0, 0), (k, k)), mode="reflect")
    out = sum(w[i] * out[:, i:i + arr.shape[1]] for i in range(2 * k + 1))
    return out.astype(np.float32)


a = np.asarray(g, dtype=np.float32) / 255.0
# v2 polish: the atlas's fine band-pass showed worm/fingerprint crack lines at close range.
# Use (a) isotropic multi-octave stone grain (wrap-blurred noise, so it tiles) plus
# (b) a soft, wide band-pass of rock 2's own texture (blobby, no thin lines).
rng = np.random.default_rng(20261212)


def wrap_blur(arr, r):
    k = int(max(1, round(3 * r)))
    x = np.arange(-k, k + 1, dtype=np.float32)
    w = np.exp(-0.5 * (x / r) ** 2)
    w /= w.sum()
    out = sum(w[i] * np.roll(arr, i - k, axis=0) for i in range(2 * k + 1))
    out = sum(w[i] * np.roll(out, i - k, axis=1) for i in range(2 * k + 1))
    return out.astype(np.float32)


def norm(x):
    return (x - x.mean()) / (x.std() + 1e-8)


grain = np.zeros((N, N), np.float32)
for r, wgt in ((0.9, 0.45), (1.9, 0.35), (4.0, 0.20)):
    grain += wgt * norm(wrap_blur(rng.standard_normal((N, N)).astype(np.float32), r))
grain = norm(grain)
soft = norm(blur(a, 4.0) - blur(a, 16.0))
sig = 0.75 * grain + 0.25 * soft
sig = norm(sig)
hp = np.tanh(sig / 2.2) * 0.5 + 0.5
sd = float(sig.std())
OUT.parent.mkdir(parents=True, exist_ok=True)
Image.fromarray((hp * 255.0 + 0.5).astype(np.uint8), "L").save(OUT)
print("wrote", OUT, "hp std (raw)", round(sd, 4), "out mean", round(float(hp.mean()), 3), "out std", round(float(hp.std()), 3))
