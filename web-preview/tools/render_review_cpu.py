#!/usr/bin/env python3
"""CPU Option-A review renders from the exported density bin (no WebGL).

Authentic ISO=120 isosurface — no display sculpt. Material follows
research/v1-decision-baseline render_approved_rock.py charcoal/copper studio.
"""
from __future__ import annotations

import json
import math
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[1]
MESH = ROOT / "static" / "mesh"
OUT = ROOT / "review"
APPROVED = Path(
    r"c:\Users\DELL\Documents\dent\dent\research\v1-decision-baseline"
    r"\approved_rock_v2_final_check\individual"
)


def load_volume():
    meta = json.loads((MESH / "volume_meta.json").read_text(encoding="utf-8"))
    L = int(meta["grid_l"])
    raw = np.frombuffer((MESH / meta["filename"]).read_bytes(), dtype="<f4")
    assert raw.size == L**3
    # tex layout: x + y*L + z*L*L with x=i, y=j, z=k
    dens = raw.reshape((L, L, L), order="F")  # dens[i,j,k]
    # Actually x-fastest C reshape would be dens[z,y,x]; use explicit:
    dens = raw.reshape((L, L, L))  # dens[z, y, x] if C order with x fastest
    # index = x + y*L + z*L*L → dens_c[z,y,x]
    dens = dens.transpose(2, 1, 0)  # dens[i,j,k]
    origin = np.array(meta["origin"], dtype=np.float64)
    span = np.array(meta["span"], dtype=np.float64)
    iso = float(meta["iso_level"])
    return dens, origin, span, iso, L


def trilinear(dens, origin, span, L, p):
    t = (p - origin) / span
    if np.any(t < 0.0) or np.any(t > 1.0 - 1e-9):
        return 0.0
    g = t * (L - 1)
    i0 = np.floor(g).astype(np.int32)
    i1 = np.minimum(i0 + 1, L - 1)
    f = g - i0
    c000 = dens[i0[0], i0[1], i0[2]]
    c100 = dens[i1[0], i0[1], i0[2]]
    c010 = dens[i0[0], i1[1], i0[2]]
    c110 = dens[i1[0], i1[1], i0[2]]
    c001 = dens[i0[0], i0[1], i1[2]]
    c101 = dens[i1[0], i0[1], i1[2]]
    c011 = dens[i0[0], i1[1], i1[2]]
    c111 = dens[i1[0], i1[1], i1[2]]
    c00 = c000 * (1 - f[0]) + c100 * f[0]
    c10 = c010 * (1 - f[0]) + c110 * f[0]
    c01 = c001 * (1 - f[0]) + c101 * f[0]
    c11 = c011 * (1 - f[0]) + c111 * f[0]
    c0 = c00 * (1 - f[1]) + c10 * f[1]
    c1 = c01 * (1 - f[1]) + c11 * f[1]
    return float(c0 * (1 - f[2]) + c1 * f[2])


def hash_noise(p, freq, seed):
    xs = p * freq + np.array([seed * 13.7, seed * 29.3, seed * 47.1])
    i = np.floor(xs)
    f = xs - i

    def lat(c):
        v = np.dot(c, np.array([374761.393, 668265.263, 2147483.647])) + seed * 1597334.677
        v = math.sin(v) * 43758.5453
        v = v - math.floor(v)
        return v * 2.0 - 1.0

    u = f * f * f * (f * (f * 6.0 - 15.0) + 10.0)
    c000 = lat(i + np.array([0, 0, 0]))
    c100 = lat(i + np.array([1, 0, 0]))
    c010 = lat(i + np.array([0, 1, 0]))
    c110 = lat(i + np.array([1, 1, 0]))
    c001 = lat(i + np.array([0, 0, 1]))
    c101 = lat(i + np.array([1, 0, 1]))
    c011 = lat(i + np.array([0, 1, 1]))
    c111 = lat(i + np.array([1, 1, 1]))
    c00 = c000 * (1 - u[0]) + c100 * u[0]
    c10 = c010 * (1 - u[0]) + c110 * u[0]
    c01 = c001 * (1 - u[0]) + c101 * u[0]
    c11 = c011 * (1 - u[0]) + c111 * u[0]
    c0 = c00 * (1 - u[1]) + c10 * u[1]
    c1 = c01 * (1 - u[1]) + c11 * u[1]
    return c0 * (1 - u[2]) + c1 * u[2]


def eval_albedo(w, ao):
    X, Y, Z = w
    u = 0.78 * X + 0.44 * Y - 0.44 * Z
    v = -0.34 * X + 0.88 * Y + 0.33 * Z
    ww = 0.52 * X - 0.12 * Y + 0.85 * Z
    p = np.array([u, v, ww])
    pw = np.array([X, Y, Z])
    n_broad = hash_noise(p, 2.8, 401.0)
    n_med = hash_noise(p, 8.5, 509.0)
    n_fine = hash_noise(p, 24.0, 617.0)
    n_grain = hash_noise(pw, 62.0, 733.0)
    n_micro = hash_noise(p, 115.0, 857.0)
    base_tone = 0.5 + 0.5 * n_broad
    grain_var = 5.0 * n_med + 5.5 * n_fine + 4.5 * n_grain + 3.0 * n_micro
    albedo = np.array(
        [
            21.0 + 16.0 * base_tone + grain_var,
            21.0 + 15.0 * base_tone + grain_var * 0.96,
            23.0 + 16.0 * base_tone + grain_var * 0.94,
        ]
    )
    warp = hash_noise(p, 5.2, 821.0)
    ox_zone = np.clip(
        0.5
        + 0.65
        * hash_noise(p + np.array([0.25 * warp, -0.20 * warp, 0.22 * warp]), 3.4, 443.0),
        0.0,
        1.0,
    )
    seam_field = math.exp(-((abs(n_med + 0.42 * n_fine + 0.18 * warp) / 0.22) ** 2))
    crevice_bias = np.clip((0.92 - ao) * 2.1, 0.0, 1.0)
    height_bias = np.clip(1.05 - (Y + 0.20) / 0.95, 0.22, 1.0)
    rust_raw = (
        0.52 * ox_zone * (0.35 + 0.65 * crevice_bias) * height_bias
        + 0.42 * seam_field * ox_zone * (0.40 + 0.60 * height_bias)
        + 0.18 * n_fine
    )
    rust_mask = np.clip((rust_raw - 0.36) * 2.5, 0.0, 1.0)
    rust_mask = np.clip(rust_mask * (0.68 + 0.45 * np.clip(0.5 + 0.5 * n_grain, 0.0, 1.0)), 0.0, 0.88)
    rv = np.clip(0.5 + 0.45 * n_med + 0.35 * n_fine + 0.20 * n_grain, 0.0, 1.0)
    copper = np.array([96.0 + 74.0 * rv, 44.0 + 44.0 * rv, 18.0 + 22.0 * rv])
    albedo = albedo * (1 - rust_mask) + copper * rust_mask
    deep = np.clip((0.76 - ao) * 3.8, 0.0, 1.0)
    qpocket = np.clip(0.55 + 0.70 * hash_noise(p, 5.2, 661.0), 0.0, 1.0)
    qgrains = np.clip(0.45 + 0.65 * n_grain + 0.45 * n_micro, 0.0, 1.0)
    qmask = np.clip((deep * qpocket * qgrains - 0.12) * 2.8, 0.0, 0.92)
    quartz = np.array([202.0 + 26.0 * n_grain, 192.0 + 24.0 * n_grain, 178.0 + 22.0 * n_grain])
    albedo = albedo * (1 - qmask) + quartz * qmask
    ridge = np.clip((ao - 0.80) * 4.6, 0.0, 1.0) * np.clip(0.45 + 0.60 * n_fine, 0.0, 1.0)
    albedo = albedo * (1 - 0.42 * ridge) + np.array([114.0, 110.0, 108.0]) * (0.42 * ridge)
    return np.clip(albedo, 10.0, 240.0) / 255.0


def shade(w, n, rd, t_hit, dens, origin, span, L, iso, geo_only):
    ao = 0.0
    for i in range(6):
        fi = float(i + 1)
        jitter = np.array(
            [
                hash_noise(w + fi, 3.1, 11.0),
                hash_noise(w + fi, 3.1, 23.0),
                hash_noise(w + fi, 3.1, 37.0),
            ]
        )
        dirc = n + 0.55 * jitter
        dirc /= max(np.linalg.norm(dirc), 1e-9)
        d = trilinear(dens, origin, span, L, w + dirc * (0.035 * fi))
        ao += 1.0 if d < iso else 0.25
    ao = np.clip(ao / 6.0, 0.2, 1.0)
    ao = 0.65 * ao + 0.35 * np.clip(0.45 + 0.55 * n[1], 0.2, 1.0)

    albedo = np.array([190.0, 187.0, 182.0]) / 255.0 if geo_only else eval_albedo(w, ao)
    key = np.array([-0.62, 0.72, 0.31])
    key /= np.linalg.norm(key)
    rim = np.array([0.64, 0.66, -0.39])
    rim /= np.linalg.norm(rim)
    fill = np.array([0.45, 0.25, 0.85])
    fill /= np.linalg.norm(fill)
    view = -rd
    view /= np.linalg.norm(view)
    ndotl_key = max(0.0, float(np.dot(n, key)))
    ndotl_fill = max(0.0, float(np.dot(n, fill)))
    ndotl_rim = max(0.0, float(np.dot(n, rim)))
    key_col = np.array([1.18, 1.09, 0.96])
    fill_col = np.array([0.70, 0.76, 0.88])
    rim_col = np.array([0.96, 0.98, 1.08])
    amb_col = np.array([0.72, 0.75, 0.82])
    ao_deep = ao**1.65
    if geo_only:
        diff = (
            0.20 * amb_col * ao
            + 0.78 * ndotl_key * key_col * (0.30 + 0.70 * ao)
            + 0.15 * ndotl_fill * fill_col * ao
            + 0.16 * ndotl_rim * rim_col * ao
        )
        rgb = albedo * diff
    else:
        diff = (
            0.18 * amb_col * ao_deep
            + 1.65 * ndotl_key * key_col * (0.18 + 0.82 * ao)
            + 0.22 * ndotl_fill * fill_col * ao_deep
            + 0.62 * ndotl_rim * rim_col * (0.35 + 0.65 * ao)
        )
        rgb = albedo * diff
    rgb *= 1.05 - 0.10 * np.clip(t_hit / 4.0, 0.0, 1.0)
    rgb = np.clip(rgb, 0.0, 4.5)
    rgb = (rgb * (2.51 * rgb + 0.03)) / (rgb * (2.43 * rgb + 0.59) + 0.14)
    return np.clip(rgb, 0.0, 1.0) ** 1.06


def render_view(dens, origin, span, iso, L, azim_deg, elev_deg, radius_scale, W=640, H=480, geo_only=False, closeup=False):
    center = origin + span * np.array([0.5, 0.38, 0.5])
    if closeup:
        center = center + span * np.array([0.08, 0.12, 0.0])
    R = float(np.max(span)) * radius_scale
    az = math.radians(azim_deg)
    el = math.radians(elev_deg)
    eye = center + np.array(
        [
            R * math.sin(az) * math.cos(el),
            R * math.sin(el),
            R * math.cos(az) * math.cos(el),
        ]
    )
    fwd = center - eye
    fwd /= np.linalg.norm(fwd)
    right = np.cross(fwd, np.array([0.0, 1.0, 0.0]))
    right /= max(np.linalg.norm(right), 1e-9)
    up = np.cross(right, fwd)
    up /= np.linalg.norm(up)
    fov = math.radians(32.0)
    img = np.zeros((H, W, 3), dtype=np.float64)
    bg = np.array([18.0, 18.0, 20.0]) / 255.0
    bmin = origin
    bmax = origin + span
    for y in range(H):
        sy = 1.0 - 2.0 * ((y + 0.5) / H)
        for x in range(W):
            sx = 2.0 * ((x + 0.5) / W) - 1.0
            sx *= (W / H) * math.tan(fov * 0.5)
            sy2 = sy * math.tan(fov * 0.5)
            rd = fwd + sx * right + sy2 * up
            rd /= np.linalg.norm(rd)
            # AABB
            inv = 1.0 / np.where(np.abs(rd) < 1e-12, 1e-12, rd)
            t0 = (bmin - eye) * inv
            t1 = (bmax - eye) * inv
            tmin = np.minimum(t0, t1)
            tmax = np.maximum(t0, t1)
            t_enter = float(np.max(tmin))
            t_exit = float(np.min(tmax))
            if t_exit < max(t_enter, 0.0):
                img[y, x] = bg
                continue
            t = max(t_enter, 0.0)
            dt = float(np.linalg.norm(span)) / 220.0
            prev = trilinear(dens, origin, span, L, eye + rd * t)
            hit = False
            t_hit = t
            while t < t_exit:
                t += dt
                d = trilinear(dens, origin, span, L, eye + rd * t)
                if prev < iso <= d:
                    a, b = t - dt, t
                    for _ in range(10):
                        m = 0.5 * (a + b)
                        if trilinear(dens, origin, span, L, eye + rd * m) >= iso:
                            b = m
                        else:
                            a = m
                    t_hit = b
                    hit = True
                    break
                prev = d
            if not hit:
                img[y, x] = bg
                continue
            pos = eye + rd * t_hit
            e = float(np.linalg.norm(span)) * 0.002
            g = np.array(
                [
                    trilinear(dens, origin, span, L, pos + np.array([e, 0, 0]))
                    - trilinear(dens, origin, span, L, pos - np.array([e, 0, 0])),
                    trilinear(dens, origin, span, L, pos + np.array([0, e, 0]))
                    - trilinear(dens, origin, span, L, pos - np.array([0, e, 0])),
                    trilinear(dens, origin, span, L, pos + np.array([0, 0, e]))
                    - trilinear(dens, origin, span, L, pos - np.array([0, 0, e])),
                ]
            ) / (2 * e)
            n = -g
            ln = np.linalg.norm(n)
            n = (-rd if ln < 1e-6 else n / ln)
            img[y, x] = shade(pos, n, rd, t_hit, dens, origin, span, L, iso, geo_only)
        if y % 80 == 0:
            print(f"  row {y}/{H}", flush=True)
    return (np.clip(img, 0, 1) * 255).astype(np.uint8)


def side_by_side(left_path: Path, right_img: np.ndarray, label_l: str, label_r: str, out: Path):
    left = Image.open(left_path).convert("RGB")
    right = Image.fromarray(right_img)
    # match heights
    h = 480
    left = left.resize((int(left.width * h / left.height), h), Image.Resampling.LANCZOS)
    right = right.resize((int(right.width * h / right.height), h), Image.Resampling.LANCZOS)
    canvas = Image.new("RGB", (left.width + right.width + 24, h + 48), (12, 12, 14))
    canvas.paste(left, (8, 36))
    canvas.paste(right, (left.width + 16, 36))
    draw = ImageDraw.Draw(canvas)
    draw.text((12, 8), label_l, fill=(200, 198, 190))
    draw.text((left.width + 20, 8), label_r, fill=(200, 198, 190))
    canvas.save(out)


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    dens, origin, span, iso, L = load_volume()
    print("volume", dens.shape, "iso", iso, "occupied_ge_iso", int((dens >= iso).sum()))

    views = [
        ("cpu_front", 0, 12, 1.55, False, False),
        ("cpu_rear", 180, 12, 1.55, False, False),
        ("cpu_left", -90, 12, 1.55, False, False),
        ("cpu_right", 90, 12, 1.55, False, False),
        ("cpu_three_quarter", 36, 18, 1.48, False, False),
        ("cpu_closeup", 28, 8, 0.72, False, True),
        ("cpu_geometry", 36, 18, 1.48, True, False),
    ]
    rendered = {}
    for name, az, el, rs, geo, close in views:
        print("rendering", name)
        img = render_view(
            dens, origin, span, iso, L, az, el, rs, W=720, H=540, geo_only=geo, closeup=close
        )
        path = OUT / f"{name}.png"
        Image.fromarray(img).save(path)
        rendered[name] = img
        print("wrote", path)

    # Side-by-side vs approved research frames
    pairs = [
        (APPROVED / "hero_34__optA_material.png", "cpu_three_quarter", "Approved research hero", "Corrected CPU preview (authentic density)"),
        (APPROVED / "front__optA_material.png", "cpu_front", "Approved research front", "Corrected CPU preview front"),
        (APPROVED / "hero_34__optA_geometry_only.png", "cpu_geometry", "Approved geometry-only", "Corrected CPU geometry-only"),
    ]
    for left, key, ll, lr in pairs:
        if left.exists():
            out = OUT / f"compare_{key}.png"
            side_by_side(left, rendered[key], ll, lr, out)
            print("wrote", out)


if __name__ == "__main__":
    main()
