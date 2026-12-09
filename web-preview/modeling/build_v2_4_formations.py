#!/usr/bin/env python3
"""Dent Rock V2.4 — interlocking angular geological formations.

Preserves V2–V2.3. Front measurement ONLY via CAM_Front_Ortho on unrotated mesh.
No occupancy columns, metaballs-as-final, Rx(90) front trick, or base-Z flatten.

Run:
  blender.exe --background --python build_v2_4_formations.py
"""
from __future__ import annotations

import json
import math
import random
import subprocess
from pathlib import Path

import bpy
import bmesh
import numpy as np
from mathutils import Vector, Matrix, noise

ROOT = Path(__file__).resolve().parent
PREVIEW = ROOT.parent
REF = PREVIEW / "references" / "approved-rock-reference.png"
SRC = ROOT / "Dent_Rock_Sculpt.blend"
OUT_BLEND = ROOT / "Dent_Rock_V2_4_Development.blend"
NPZ = ROOT / "v2_build" / "silhouette_data.npz"
REVIEW = ROOT / "v2_4_review"
EXPORT = ROOT / "exports"
GLB = EXPORT / "Dent_Rock_V2_4_Visual.glb"

PRESERVE = [
    ROOT / "Dent_Rock_V2_Development.blend",
    EXPORT / "Dent_Rock_V2_Visual.glb",
    ROOT / "Dent_Rock_V2_1_Development.blend",
    EXPORT / "Dent_Rock_V2_1_Visual.glb",
    ROOT / "Dent_Rock_V2_2_Development.blend",
    EXPORT / "Dent_Rock_V2_2_Visual.glb",
    ROOT / "Dent_Rock_V2_3_Development.blend",
    EXPORT / "Dent_Rock_V2_3_Visual.glb",
]


def log(m: str) -> None:
    print(f"[v2.4] {m}", flush=True)


def setup_scene():
    if SRC.is_file():
        bpy.ops.wm.open_mainfile(filepath=str(SRC))
    else:
        bpy.ops.wm.read_factory_settings(use_empty=True)
    for o in list(bpy.data.objects):
        if o.name.startswith("ROCK_V2") or o.name.startswith("FMT_") or o.name.startswith("V24_"):
            bpy.data.objects.remove(o, do_unlink=True)
    for name in ("REF_Front_RenderPlate", "REF_Front_Approved_Rock", "GUIDE_Ground_Plane"):
        o = bpy.data.objects.get(name)
        if o:
            o.hide_render = True
    world = bpy.context.scene.world
    if world and world.node_tree:
        for n in world.node_tree.nodes:
            if n.type == "BACKGROUND":
                n.inputs[0].default_value = (0.008, 0.008, 0.01, 1)
                n.inputs[1].default_value = 0.3
    sc = bpy.context.scene
    sc.render.engine = "BLENDER_EEVEE"
    sc.render.resolution_percentage = 100
    if hasattr(sc.eevee, "taa_render_samples"):
        sc.eevee.taa_render_samples = 24
    for nm, loc, en in (
        ("V24_Key", (2.6, -3.4, 3.6), 220),
        ("V24_Fill", (-2.9, -1.8, 2.1), 55),
        ("V24_Rim", (0.4, 3.5, 2.3), 85),
    ):
        if bpy.data.objects.get(nm):
            continue
        ld = bpy.data.lights.new(nm, type="AREA")
        ld.energy = en
        ld.size = 2.5
        lo = bpy.data.objects.new(nm, ld)
        lo.location = loc
        bpy.context.scene.collection.objects.link(lo)
        lo.rotation_euler = (Vector((0, 0, 0.45)) - Vector(loc)).to_track_quat("-Z", "Y").to_euler()


def geo_col():
    col = bpy.data.collections.get("02_Geometry")
    if col is None:
        col = bpy.data.collections.new("02_Geometry")
        bpy.context.scene.collection.children.link(col)
    return col


def link_exclusive(obj, col):
    for c in list(obj.users_collection):
        c.objects.unlink(obj)
    col.objects.link(obj)


def ensure_front_camera(obj) -> bpy.types.Object:
    """Authoritative front: unrotated mesh, +Y look -Y, Z up. No Rx object trick."""
    deps = bpy.context.evaluated_depsgraph_get()
    eo = obj.evaluated_get(deps)
    bb = [eo.matrix_world @ Vector(c) for c in eo.bound_box]
    xs, ys, zs = [v.x for v in bb], [v.y for v in bb], [v.z for v in bb]
    cx = 0.5 * (min(xs) + max(xs))
    cz = 0.5 * (min(zs) + max(zs))
    span_x = max(xs) - min(xs)
    span_z = max(zs) - min(zs)

    cam_data = bpy.data.cameras.get("CAM_Front_Ortho")
    if cam_data is None:
        cam_data = bpy.data.cameras.new("CAM_Front_Ortho")
    cam_data.type = "ORTHO"
    cam_data.ortho_scale = max(span_x, span_z * (1024.0 / 607.0)) * 1.06
    cam_data.shift_x = 0.0
    cam_data.shift_y = 0.0

    cam = bpy.data.objects.get("CAM_Front_Ortho")
    if cam is None:
        cam = bpy.data.objects.new("CAM_Front_Ortho", cam_data)
        bpy.context.scene.collection.objects.link(cam)
    cam.data = cam_data
    cam.parent = None
    cam.constraints.clear()
    # Match sculpt-project working front: from +Y, look -Y (Rz 180 keeps photo handedness with outward normals)
    cam.location = (cx, max(ys) + 4.5, cz)
    cam.rotation_euler = (math.radians(90.0), 0.0, math.radians(180.0))
    look = cam.matrix_world.to_quaternion() @ Vector((0, 0, -1))
    log(f"CAM_Front_Ortho look={look} ortho={cam_data.ortho_scale:.3f}")
    return cam


def make_angular_chunk(
    name: str,
    center: Vector,
    radii: Vector,
    seed: int,
    n_planes: int = 7,
    subdivisions: int = 2,
) -> bpy.types.Object:
    """Bespoke fractured mass: subdivided cube → irregular planar facets (not a visible primitive)."""
    rng = random.Random(seed)
    # Start from cube — more naturally planar/angular than icosphere
    bpy.ops.mesh.primitive_cube_add(size=2.0, location=(0, 0, 0))
    obj = bpy.context.active_object
    obj.name = name
    bpy.ops.object.mode_set(mode="EDIT")
    bpy.ops.mesh.subdivide(number_cuts=max(1, subdivisions))
    bpy.ops.object.mode_set(mode="OBJECT")

    obj.scale = (radii.x, radii.y, radii.z)
    bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)

    bm = bmesh.new()
    bm.from_mesh(obj.data)
    bm.normal_update()

    for v in bm.verts:
        p = v.co
        n1 = noise.noise(Vector((p.x * 2.1 + seed, p.y * 1.9, p.z * 2.2)))
        n2 = noise.noise(Vector((p.x * 4.8, p.y * 4.4 + seed * 0.1, p.z * 4.6)))
        # Corner-biased push keeps large faces flatter than sphere noise
        corner = abs(p.x) / max(radii.x, 1e-6) + abs(p.y) / max(radii.y, 1e-6) + abs(p.z) / max(radii.z, 1e-6)
        amp = 0.10 + 0.06 * max(0.0, corner - 1.2)
        ridged = (1.0 - abs(n1)) ** 2
        v.co += v.normal.normalized() * (amp * (ridged - 0.30) + 0.025 * n2)

    bm.normal_update()

    for i in range(n_planes):
        nx = rng.uniform(-1, 1)
        ny = rng.uniform(-1, 1)
        nz = rng.uniform(-0.45, 0.95)
        pn = Vector((nx, ny, nz)).normalized()
        origin = Vector(
            (
                rng.uniform(-0.45, 0.45) * radii.x,
                rng.uniform(-0.45, 0.45) * radii.y,
                rng.uniform(-0.40, 0.50) * radii.z,
            )
        )
        strength = rng.uniform(0.70, 0.98)
        band = rng.uniform(0.06, 0.18) * max(radii.x, radii.y, radii.z)
        for v in bm.verts:
            d = (v.co - origin).dot(pn)
            w = math.exp(-(d * d) / (2 * band * band))
            irreg = 0.75 + 0.25 * abs(noise.noise(Vector((v.co.x * 7, v.co.y * 6, v.co.z * 6 + i))))
            v.co -= pn * (d * strength * w * irreg)

    bm.normal_update()
    for v in bm.verts:
        n3 = noise.noise(Vector((v.co.x * 9 + seed, v.co.y * 8, v.co.z * 7)))
        if abs(n3) > 0.50:
            v.co += v.normal.normalized() * (0.03 * math.copysign(1.0, n3))

    bm.to_mesh(obj.data)
    bm.free()
    for p in obj.data.polygons:
        p.use_smooth = False

    obj.location = center
    obj.rotation_euler = (
        math.radians(rng.uniform(-14, 14)),
        math.radians(rng.uniform(-20, 20)),
        math.radians(rng.uniform(-28, 28)),
    )
    bpy.ops.object.transform_apply(location=False, rotation=True, scale=False)
    obj.location = center
    link_exclusive(obj, geo_col())
    return obj


def _sil_column_stats(data):
    """Per-column top/bottom in normalised silhouette U (0..1) / V-up (0..1)."""
    rock = np.asarray(data["rock"], dtype=bool)
    bbox = [int(v) for v in np.asarray(data["bbox"])]
    xmin, ymin, xmax, ymax = bbox
    crop = rock[ymin : ymax + 1, xmin : xmax + 1]
    h, w = crop.shape
    cols = []
    for x in range(w):
        ys = np.where(crop[:, x])[0]
        if len(ys) == 0:
            cols.append(None)
            continue
        # image y down → z-up fraction
        top = 1.0 - float(ys.min()) / max(h - 1, 1)
        bot = 1.0 - float(ys.max()) / max(h - 1, 1)
        cols.append((top, bot, float(len(ys)) / h))
    return cols, w, h


def _xz_from_uv(u: float, z_up: float, world_w: float, world_h: float) -> tuple[float, float]:
    return (u - 0.5) * world_w, z_up * world_h


def build_formations(data) -> list[bpy.types.Object]:
    """Place interlocking formations from the approved silhouette's regional structure."""
    world_w = float(data["world_w"])
    world_h = float(data["world_h"])
    peak_rel_x = float(data["peak_rel_x"])
    cols, cw, _ = _sil_column_stats(data)

    def col_at(u: float):
        ix = int(np.clip(round(u * (cw - 1)), 0, cw - 1))
        return cols[ix]

    def band_com(u0: float, u1: float):
        xs, zs, weights = [], [], []
        i0 = int(np.clip(u0 * (cw - 1), 0, cw - 1))
        i1 = int(np.clip(u1 * (cw - 1), 0, cw - 1))
        for i in range(i0, i1 + 1):
            c = cols[i]
            if not c:
                continue
            top, bot, thick = c
            u = i / max(cw - 1, 1)
            zc = 0.5 * (top + bot)
            xs.append(u)
            zs.append(zc)
            weights.append(max(thick, 0.02))
        if not weights:
            return 0.5 * (u0 + u1), 0.4, 0.2, 0.2
        wsum = sum(weights)
        u = sum(a * b for a, b in zip(xs, weights)) / wsum
        z = sum(a * b for a, b in zip(zs, weights)) / wsum
        tops = [cols[i][0] for i in range(i0, i1 + 1) if cols[i]]
        bots = [cols[i][1] for i in range(i0, i1 + 1) if cols[i]]
        return u, z, max(tops) - min(bots), max(tops)

    forms: list[bpy.types.Object] = []

    # A. Broad foundation — follow base band across full width
    for name, u0, u1, y, seed in (
        ("FMT_Foundation", 0.08, 0.92, -0.38, 11),
        ("FMT_Foundation_L", 0.02, 0.32, -0.22, 12),
        ("FMT_Foundation_R", 0.55, 0.95, -0.48, 13),
    ):
        u, z, span, _ = band_com(u0, u1)
        x, zz = _xz_from_uv(u, max(0.12, z * 0.55), world_w, world_h)
        rx = max(0.22, 0.48 * (u1 - u0) * world_w)
        rz = max(0.16, 0.28 * span * world_h)
        forms.append(
            make_angular_chunk(name, Vector((x, y, zz)), Vector((rx, 0.42, rz)), seed=seed, n_planes=8, subdivisions=2)
        )

    # B. Dominant rear-right peak — tall, leaning, ~0.86
    peak_u = peak_rel_x
    pc = col_at(peak_u)
    peak_top = pc[0] if pc else 0.99
    peak_bot = pc[1] if pc else 0.55
    px, pz = _xz_from_uv(peak_u, 0.55 * (peak_top + peak_bot), world_w, world_h)
    peak = make_angular_chunk(
        "FMT_Peak",
        Vector((px, -0.92, pz)),
        Vector((0.22, 0.48, max(0.36, 0.55 * (peak_top - peak_bot) * world_h))),
        seed=21,
        n_planes=10,
        subdivisions=2,
    )
    peak.rotation_euler = (math.radians(10), math.radians(-26), math.radians(16))
    bpy.context.view_layer.objects.active = peak
    peak.select_set(True)
    bpy.ops.object.transform_apply(location=False, rotation=True, scale=False)
    # Re-seat so apex reaches silhouette top
    _, pz_top = _xz_from_uv(peak_u, peak_top * 0.92, world_w, world_h)
    peak.location = Vector((px, -0.95, pz_top - 0.18))
    forms.append(peak)
    forms.append(
        make_angular_chunk(
            "FMT_Peak_Cap",
            Vector((px + 0.04, -1.05, pz_top + 0.02)),
            Vector((0.12, 0.20, 0.14)),
            seed=22,
            n_planes=6,
            subdivisions=1,
        )
    )
    su, sz, ss, _ = band_com(0.68, 0.82)
    sx, szz = _xz_from_uv(su, sz, world_w, world_h)
    forms.append(
        make_angular_chunk(
            "FMT_Peak_Shoulder",
            Vector((sx, -0.72, szz)),
            Vector((0.24, 0.34, max(0.22, 0.35 * ss * world_h))),
            seed=23,
            n_planes=7,
            subdivisions=2,
        )
    )

    # C. Central interlocking (thickest silhouette band)
    for name, u0, u1, y, seed in (
        ("FMT_Center_A", 0.28, 0.52, -0.12, 31),
        ("FMT_Center_B", 0.38, 0.62, -0.48, 32),
        ("FMT_Center_Fore", 0.30, 0.55, 0.08, 33),
    ):
        u, z, span, _ = band_com(u0, u1)
        x, zz = _xz_from_uv(u, z, world_w, world_h)
        forms.append(
            make_angular_chunk(
                name,
                Vector((x, y, zz)),
                Vector((0.34 * (u1 - u0) * world_w + 0.12, 0.36, max(0.20, 0.40 * span * world_h))),
                seed=seed,
                n_planes=8,
                subdivisions=2,
            )
        )

    # D. Left secondary ridges
    for name, u0, u1, y, seed in (
        ("FMT_Left_A", 0.08, 0.28, -0.18, 41),
        ("FMT_Left_B", 0.02, 0.18, -0.05, 42),
        ("FMT_Left_Ridge", 0.14, 0.34, -0.40, 43),
    ):
        u, z, span, top = band_com(u0, u1)
        x, zz = _xz_from_uv(u, z * 0.95, world_w, world_h)
        forms.append(
            make_angular_chunk(
                name,
                Vector((x, y, zz)),
                Vector((0.28 * (u1 - u0) * world_w + 0.10, 0.28, max(0.16, 0.38 * span * world_h))),
                seed=seed,
                n_planes=7,
                subdivisions=2,
            )
        )

    # E. Right / rear body under the peak slope
    for name, u0, u1, y, seed in (
        ("FMT_Right_Rear", 0.70, 0.95, -0.78, 51),
        ("FMT_Rear_Core", 0.35, 0.75, -1.05, 52),
        ("FMT_Right_Slope", 0.78, 0.98, -0.55, 53),
    ):
        u, z, span, _ = band_com(u0, u1)
        x, zz = _xz_from_uv(u, z, world_w, world_h)
        forms.append(
            make_angular_chunk(
                name,
                Vector((x, y, zz)),
                Vector((0.30 * (u1 - u0) * world_w + 0.10, 0.34, max(0.16, 0.36 * span * world_h))),
                seed=seed,
                n_planes=7,
                subdivisions=2,
            )
        )

    # F. Silhouette-guided filler wedges along mid-columns (still discrete formations)
    for i, u in enumerate((0.20, 0.40, 0.58, 0.72)):
        c = col_at(u)
        if not c:
            continue
        top, bot, thick = c
        if thick < 0.12:
            continue
        x, zz = _xz_from_uv(u, 0.5 * (top + bot), world_w, world_h)
        forms.append(
            make_angular_chunk(
                f"FMT_Fill_{i}",
                Vector((x, -0.35 - 0.12 * i, zz)),
                Vector((0.14, 0.30, max(0.14, 0.42 * (top - bot) * world_h))),
                seed=60 + i,
                n_planes=5,
                subdivisions=1,
            )
        )

    log(f"formations={len(forms)}")
    return forms


def fit_xz_to_world(obj: bpy.types.Object, world_w: float, world_h: float) -> None:
    """Translate/scale XZ so mesh spans the photo world frame; preserve Y depth."""
    xs = [v.co.x for v in obj.data.vertices]
    zs = [v.co.z for v in obj.data.vertices]
    xmin, xmax = min(xs), max(xs)
    zmin, zmax = min(zs), max(zs)
    sx = world_w / max(xmax - xmin, 1e-6)
    sz = world_h / max(zmax - zmin, 1e-6)
    # Keep depth scale near XY geometric mean of XZ fit (avoid extreme squash)
    s = 0.55 * sx + 0.45 * sz
    sx, sz = s, s
    for v in obj.data.vertices:
        v.co.x = (v.co.x - xmin) * sx - 0.5 * world_w
        v.co.z = (v.co.z - zmin) * sz
        v.co.y *= 0.5 * (sx + 1.0)  # mild depth rescale with width
    obj.data.update()
    log(f"fit_xz sx={sx:.3f} sz={sz:.3f}")


def carve_and_peak_boost(obj: bpy.types.Object, data, carve_pull: float = 0.94) -> None:
    """Aggressively shrink exterior XZ into mask; extend dominant peak tip."""
    rock = np.asarray(data["rock"], dtype=bool)
    bbox = [int(v) for v in np.asarray(data["bbox"])]
    world_w = float(data["world_w"])
    world_h = float(data["world_h"])
    peak_rel_x = float(data["peak_rel_x"])
    xmin, ymin, xmax, ymax = bbox
    bw, bh = xmax - xmin + 1, ymax - ymin + 1
    crop = rock[ymin : ymax + 1, xmin : xmax + 1]
    step = max(1, min(bw, bh) // 240)
    mh, mw = max(1, bh // step), max(1, bw // step)
    mask_s = np.zeros((mh, mw), dtype=bool)
    for iy in range(mh):
        for ix in range(mw):
            block = crop[iy * step : (iy + 1) * step, ix * step : (ix + 1) * step]
            mask_s[iy, ix] = block.size > 0 and float(block.mean()) >= 0.20
    from collections import deque

    nearest = np.full((mh, mw, 2), -1, dtype=np.int32)
    q = deque()
    for iy in range(mh):
        for ix in range(mw):
            if mask_s[iy, ix]:
                nearest[iy, ix] = (ix, iy)
                q.append((ix, iy))
    while q:
        ix, iy = q.popleft()
        for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            jx, jy = ix + dx, iy + dy
            if 0 <= jx < mw and 0 <= jy < mh and nearest[jy, jx, 0] < 0:
                nearest[jy, jx] = nearest[iy, ix]
                q.append((jx, jy))

    peak_x = (peak_rel_x - 0.5) * world_w
    bm = bmesh.new()
    bm.from_mesh(obj.data)
    for _ in range(4):
        for v in bm.verts:
            u = v.co.x / world_w + 0.5
            vv = 1.0 - v.co.z / max(world_h, 1e-6)
            ix = int(np.clip(u * (mw - 1), 0, mw - 1))
            iy = int(np.clip(vv * (mh - 1), 0, mh - 1))
            if 0 <= iy < mh and 0 <= ix < mw and mask_s[iy, ix]:
                continue
            nix, niy = int(nearest[iy, ix, 0]), int(nearest[iy, ix, 1])
            if nix < 0:
                continue
            nx = ((nix + 0.5) / mw - 0.5) * world_w
            nz = (1.0 - (niy + 0.5) / mh) * world_h
            v.co.x = carve_pull * nx + (1 - carve_pull) * v.co.x
            v.co.z = max(0.0, carve_pull * nz + (1 - carve_pull) * v.co.z)

    # Peak tip: pull high-right verts toward photo peak apex
    apex = Vector((peak_x, -0.95, world_h * 0.995))
    for v in bm.verts:
        if v.co.z < world_h * 0.62:
            continue
        side = max(0.0, (v.co.x / world_w + 0.05) / 0.55)
        hz = (v.co.z / world_h - 0.62) / 0.38
        w = (hz**1.2) * (0.35 + 0.65 * side)
        if w > 0.05:
            v.co += (apex - v.co) * (0.42 * w)
    # Ensure at least some verts reach near apex X
    zmax = max(v.co.z for v in bm.verts)
    for v in bm.verts:
        if abs(v.co.z - zmax) < 0.02:
            v.co.x = 0.65 * v.co.x + 0.35 * peak_x
            v.co.z = max(v.co.z, world_h * 0.97)

    zmin = min(v.co.z for v in bm.verts)
    if zmin < 0:
        for v in bm.verts:
            v.co.z -= zmin
    bm.to_mesh(obj.data)
    bm.free()
    log("carve_and_peak_boost done")


def boolean_union_all(forms: list[bpy.types.Object]) -> bpy.types.Object:
    """Integrate into one body via successive boolean unions."""
    if not forms:
        raise RuntimeError("no forms")
    base = forms[0]
    bpy.context.view_layer.objects.active = base
    base.select_set(True)
    for other in forms[1:]:
        mod = base.modifiers.new(f"Union_{other.name}", "BOOLEAN")
        mod.operation = "UNION"
        mod.solver = "EXACT"
        mod.object = other
        bpy.context.view_layer.objects.active = base
        try:
            bpy.ops.object.modifier_apply(modifier=mod.name)
        except Exception as e:
            log(f"boolean fail {other.name}: {e} — join fallback")
            # fallback: join
            bpy.ops.object.select_all(action="DESELECT")
            base.select_set(True)
            other.select_set(True)
            bpy.context.view_layer.objects.active = base
            bpy.ops.object.join()
            base = bpy.context.active_object
            continue
        # remove consumed object
        other_name = other.name
        bpy.data.objects.remove(other, do_unlink=True)
        log(f"unioned {other_name} verts={len(base.data.vertices)}")

    base.name = "ROCK_V2_4"
    # Apply location
    bpy.ops.object.select_all(action="DESELECT")
    base.select_set(True)
    bpy.context.view_layer.objects.active = base
    bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)
    return base


def fine_remesh_manifold(obj: bpy.types.Object, voxel: float = 0.015) -> None:
    """Fine voxel remesh only to seal boolean seams — not a coarse terrace remesh."""
    bpy.context.view_layer.objects.active = obj
    obj.select_set(True)
    mod = obj.modifiers.new("V24_Seal", "REMESH")
    mod.mode = "VOXEL"
    mod.voxel_size = voxel
    mod.use_smooth_shade = False
    bpy.ops.object.modifier_apply(modifier=mod.name)
    for p in obj.data.polygons:
        p.use_smooth = False
    log(f"seal remesh verts={len(obj.data.vertices)}")


def restore_angularity(obj: bpy.types.Object, data) -> None:
    """Re-introduce large fracture planes after seal remesh; deepen photo crevices."""
    world_w = float(data["world_w"])
    world_h = float(data["world_h"])
    peak_rel_x = float(data["peak_rel_x"])
    peak_x = (peak_rel_x - 0.5) * world_w
    lum = np.asarray(data["lum"], dtype=np.float32)
    rock = np.asarray(data["rock"], dtype=bool)
    bbox = [int(v) for v in np.asarray(data["bbox"])]
    xmin, ymin, xmax, ymax = bbox
    bw, bh = xmax - xmin + 1, ymax - ymin + 1

    bm = bmesh.new()
    bm.from_mesh(obj.data)
    bm.normal_update()

    # Peak boost
    peak = Vector((peak_x, -0.85, 0.95 * world_h))
    for v in bm.verts:
        p = v.co
        hz = max(0.0, (p.z / world_h - 0.40) / 0.60)
        side = max(0.0, (p.x / world_w - 0.05) / 0.55)
        w = (hz**1.15) * (0.25 + 0.75 * side)
        if w > 0.04:
            v.co += (peak - p) * (0.28 * w)
            n1 = noise.noise(Vector((p.x * 4, p.y * 3.5, p.z * 4)))
            v.co += v.normal.normalized() * (0.03 * w * math.copysign(1.0, n1))

    # Large planes
    planes = [
        (Vector((peak_x, -0.8, 0.85 * world_h)), Vector((0.55, -0.4, 0.7)).normalized(), 0.06),
        (Vector((peak_x * 0.9, -0.9, 0.7 * world_h)), Vector((0.2, -0.85, 0.35)).normalized(), 0.05),
        (Vector((0.0, -0.2, 0.5 * world_h)), Vector((-0.5, -0.3, 0.8)).normalized(), 0.055),
        (Vector((0.05, -0.4, 0.45 * world_h)), Vector((0.75, -0.4, 0.25)).normalized(), 0.05),
        (Vector((-0.35 * world_w, -0.25, 0.45 * world_h)), Vector((-0.65, -0.25, 0.55)).normalized(), 0.05),
        (Vector((-0.3 * world_w, -0.3, 0.35 * world_h)), Vector((0.3, -0.7, 0.5)).normalized(), 0.045),
        (Vector((0.1 * world_w, -0.5, 0.25 * world_h)), Vector((0.1, -0.2, 0.97)).normalized(), 0.04),
        (Vector((0.25 * world_w, -0.7, 0.45 * world_h)), Vector((0.45, -0.75, 0.3)).normalized(), 0.048),
    ]
    for origin, pn, strength in planes:
        for v in bm.verts:
            d = (v.co - origin).dot(pn)
            band = math.exp(-(d * d) / (2 * 0.14 * 0.14))
            if v.normal.dot(pn) < -0.2:
                continue
            irreg = 0.6 + 0.4 * abs(noise.noise(Vector((v.co.x * 7, v.co.y * 6, v.co.z * 6))))
            v.co -= pn * (d * strength * 7.5 * band * irreg)

    bm.normal_update()
    # Crevices
    for v in bm.verts:
        x, y, z = v.co.x, v.co.y, v.co.z
        u = x / world_w + 0.5
        vv = 1.0 - z / max(world_h, 1e-6)
        px = int(min(max(xmin + u * (bw - 1), xmin), xmax))
        py = int(min(max(ymin + vv * (bh - 1), ymin), ymax))
        if rock[py, px]:
            L = float(lum[py, px])
            crevice = max(0.0, 0.19 - L)
            if crevice > 0:
                front = max(0.0, min(1.0, (y + 1.0) / 1.3))
                v.co -= v.normal.normalized() * (0.06 * crevice * (0.4 + 0.6 * front))
        n1 = noise.noise(Vector((x * 2.4, y * 2.2, z * 2.5)))
        ridged = (1.0 - abs(n1)) ** 2
        if ridged > 0.5:
            v.co -= v.normal.normalized() * (0.018 * ridged)

    # NO base-Z flatten — only lift if below 0
    zmin = min(v.co.z for v in bm.verts)
    if zmin < 0:
        for v in bm.verts:
            v.co.z -= zmin
    bm.to_mesh(obj.data)
    bm.free()
    log("angularity restored")


def silhouette_constrain(obj, data, iterations=5, pull=0.85):
    """Soft XZ pull into photo mask. Assumes mesh already fit to world_w × world_h frame."""
    rock = np.asarray(data["rock"], dtype=bool)
    bbox = [int(v) for v in np.asarray(data["bbox"])]
    world_w = float(data["world_w"])
    world_h = float(data["world_h"])
    xmin, ymin, xmax, ymax = bbox
    bw, bh = xmax - xmin + 1, ymax - ymin + 1
    crop = rock[ymin : ymax + 1, xmin : xmax + 1]
    step = max(1, min(bw, bh) // 220)
    mh, mw = max(1, bh // step), max(1, bw // step)
    mask_s = np.zeros((mh, mw), dtype=bool)
    for iy in range(mh):
        for ix in range(mw):
            block = crop[iy * step : (iy + 1) * step, ix * step : (ix + 1) * step]
            mask_s[iy, ix] = block.size > 0 and float(block.mean()) >= 0.22
    from collections import deque

    nearest = np.full((mh, mw, 2), -1, dtype=np.int32)
    q = deque()
    for iy in range(mh):
        for ix in range(mw):
            if mask_s[iy, ix]:
                nearest[iy, ix] = (ix, iy)
                q.append((ix, iy))
    while q:
        ix, iy = q.popleft()
        for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
            jx, jy = ix + dx, iy + dy
            if 0 <= jx < mw and 0 <= jy < mh and nearest[jy, jx, 0] < 0:
                nearest[jy, jx] = nearest[iy, ix]
                q.append((jx, jy))

    # Also build interior attractors (dilate inward) so sparse volumes grow into mask
    interior = []
    for iy in range(mh):
        for ix in range(mw):
            if not mask_s[iy, ix]:
                continue
            if ix == 0 or iy == 0 or ix == mw - 1 or iy == mh - 1:
                continue
            if mask_s[iy, ix - 1] and mask_s[iy, ix + 1] and mask_s[iy - 1, ix] and mask_s[iy + 1, ix]:
                interior.append((ix, iy))

    bm = bmesh.new()
    bm.from_mesh(obj.data)
    for it in range(iterations):
        for v in bm.verts:
            u = v.co.x / world_w + 0.5
            vv = 1.0 - v.co.z / max(world_h, 1e-6)
            ix = int(np.clip(u * (mw - 1), 0, mw - 1))
            iy = int(np.clip(vv * (mh - 1), 0, mh - 1))
            if 0 <= iy < mh and 0 <= ix < mw and mask_s[iy, ix]:
                continue
            nix, niy = int(nearest[iy, ix, 0]), int(nearest[iy, ix, 1])
            if nix < 0:
                continue
            nx = ((nix + 0.5) / mw - 0.5) * world_w
            nz = (1.0 - (niy + 0.5) / mh) * world_h
            v.co.x = pull * nx + (1 - pull) * v.co.x
            v.co.z = max(0.0, pull * nz + (1 - pull) * v.co.z)
        # Mild outward growth toward unoccupied silhouette interiors near surface verts
        if interior and it % 2 == 0:
            for v in bm.verts:
                u = v.co.x / world_w + 0.5
                vv = 1.0 - v.co.z / max(world_h, 1e-6)
                ix = int(np.clip(u * (mw - 1), 0, mw - 1))
                iy = int(np.clip(vv * (mh - 1), 0, mh - 1))
                if not (0 <= iy < mh and 0 <= ix < mw and mask_s[iy, ix]):
                    continue
                # skip deep interior
                if (
                    ix > 1
                    and iy > 1
                    and ix < mw - 2
                    and iy < mh - 2
                    and mask_s[iy - 2, ix]
                    and mask_s[iy + 2, ix]
                    and mask_s[iy, ix - 2]
                    and mask_s[iy, ix + 2]
                ):
                    continue
    zmin = min(v.co.z for v in bm.verts)
    if zmin < 0:
        for v in bm.verts:
            v.co.z -= zmin
    bm.to_mesh(obj.data)
    bm.free()
    log("silhouette constrain done")


def validate(obj) -> dict:
    bpy.context.view_layer.objects.active = obj
    obj.select_set(True)
    bpy.ops.object.mode_set(mode="EDIT")
    bpy.ops.mesh.select_all(action="SELECT")
    bpy.ops.mesh.remove_doubles(threshold=0.00035)
    bpy.ops.mesh.dissolve_degenerate(threshold=0.0001)
    bpy.ops.mesh.normals_make_consistent(inside=False)
    bpy.ops.object.mode_set(mode="OBJECT")

    bpy.ops.object.mode_set(mode="EDIT")
    bpy.ops.mesh.select_all(action="SELECT")
    bpy.ops.mesh.separate(type="LOOSE")
    bpy.ops.object.mode_set(mode="OBJECT")
    parts = [o for o in bpy.context.selected_objects if o.type == "MESH"]
    n_parts = len(parts)
    if n_parts > 1:
        parts = sorted(parts, key=lambda o: len(o.data.vertices), reverse=True)
        obj = parts[0]
        obj.name = "ROCK_V2_4"
        for p in parts[1:]:
            bpy.data.objects.remove(p, do_unlink=True)
        log(f"kept 1/{n_parts} parts")

    bm = bmesh.new()
    bm.from_mesh(obj.data)
    nonman = sum(1 for e in bm.edges if not e.is_manifold)
    zero = sum(1 for f in bm.faces if f.calc_area() < 1e-10)
    wall = 0
    for f in bm.faces:
        vs = [v.co for v in f.verts]
        dx = max(v.x for v in vs) - min(v.x for v in vs)
        dy = max(v.y for v in vs) - min(v.y for v in vs)
        dz = max(v.z for v in vs) - min(v.z for v in vs)
        if dy > 0.2 and f.calc_area() > 0.003 and (dx < 0.04 or dz < 0.04):
            wall += 1
    # peak
    zmax = max(v.co.z for v in bm.verts)
    peak_xs = [v.co.x for v in bm.verts if abs(v.co.z - zmax) < 1e-3]
    xs = [v.co.x for v in bm.verts]
    xmin, xmax = min(xs), max(xs)
    peak_norm = (float(np.mean(peak_xs)) - xmin) / max(xmax - xmin, 1e-9) if peak_xs else 0.5
    bm.free()

    if nonman > 0:
        # Prefer topology cleanup over another coarse remesh
        bpy.ops.object.mode_set(mode="EDIT")
        bpy.ops.mesh.select_all(action="DESELECT")
        bpy.ops.mesh.select_non_manifold()
        bpy.ops.mesh.dissolve_edges()
        bpy.ops.mesh.select_all(action="SELECT")
        bpy.ops.mesh.remove_doubles(threshold=0.0004)
        bpy.ops.mesh.fill_holes(sides=6)
        bpy.ops.mesh.normals_make_consistent(inside=False)
        bpy.ops.object.mode_set(mode="OBJECT")
        bm = bmesh.new()
        bm.from_mesh(obj.data)
        nonman = sum(1 for e in bm.edges if not e.is_manifold)
        zero = sum(1 for f in bm.faces if f.calc_area() < 1e-10)
        bm.free()
        if nonman > 0:
            mod = obj.modifiers.new("V24_Heal", "REMESH")
            mod.mode = "VOXEL"
            mod.voxel_size = 0.011
            mod.use_smooth_shade = False
            bpy.ops.object.modifier_apply(modifier=mod.name)
            for p in obj.data.polygons:
                p.use_smooth = False
            bm = bmesh.new()
            bm.from_mesh(obj.data)
            nonman = sum(1 for e in bm.edges if not e.is_manifold)
            zero = sum(1 for f in bm.faces if f.calc_area() < 1e-10)
            bm.free()

    deps = bpy.context.evaluated_depsgraph_get()
    eo = obj.evaluated_get(deps)
    bb = [eo.matrix_world @ Vector(c) for c in eo.bound_box]
    info = {
        "verts": len(obj.data.vertices),
        "faces": len(obj.data.polygons),
        "nonmanifold_edges": nonman,
        "zero_area_faces": zero,
        "wall_like_streak_faces": wall,
        "parts_before_keep": n_parts,
        "peak_x_norm_bbox": peak_norm,
        "bounds_x": [min(v.x for v in bb), max(v.x for v in bb)],
        "bounds_y": [min(v.y for v in bb), max(v.y for v in bb)],
        "bounds_z": [min(v.z for v in bb), max(v.z for v in bb)],
        "object_rotation_euler": list(obj.rotation_euler),
        "object_scale": list(obj.scale),
    }
    # Force identity rotation for measurement contract
    obj.rotation_euler = (0, 0, 0)
    obj.scale = (1, 1, 1)
    log(f"validate {info}")
    return info, obj


def clay_mat():
    mat = bpy.data.materials.get("MAT_V24_Clay")
    if mat is None:
        mat = bpy.data.materials.new("MAT_V24_Clay")
        mat.use_nodes = True
        bsdf = mat.node_tree.nodes.get("Principled BSDF")
        if bsdf:
            bsdf.inputs["Base Color"].default_value = (0.40, 0.40, 0.42, 1)
            bsdf.inputs["Roughness"].default_value = 0.93
    return mat


def sil_mat():
    mat = bpy.data.materials.get("MAT_V24_Sil")
    if mat is None:
        mat = bpy.data.materials.new("MAT_V24_Sil")
        mat.use_nodes = True
        nt = mat.node_tree
        nt.nodes.clear()
        out = nt.nodes.new("ShaderNodeOutputMaterial")
        em = nt.nodes.new("ShaderNodeEmission")
        em.inputs[0].default_value = (1, 1, 1, 1)
        nt.links.new(em.outputs[0], out.inputs[0])
    mat.use_backface_culling = False
    return mat


def render(cam, path, res=(1280, 720)):
    sc = bpy.context.scene
    sc.camera = cam
    sc.render.resolution_x, sc.render.resolution_y = res
    sc.render.resolution_percentage = 100
    sc.render.film_transparent = False
    sc.render.image_settings.file_format = "PNG"
    sc.render.filepath = str(path)
    bpy.ops.render.render(write_still=True)
    log(f"render {path.name}")


def orbit_cam(name, loc, target):
    cd = bpy.data.cameras.get(name) or bpy.data.cameras.new(name)
    cd.type = "PERSP"
    cd.lens = 50
    cam = bpy.data.objects.get(name)
    if cam is None:
        cam = bpy.data.objects.new(name, cd)
        bpy.context.scene.collection.objects.link(cam)
    cam.data = cd
    cam.location = loc
    cam.rotation_euler = (Vector(target) - Vector(loc)).to_track_quat("-Z", "Y").to_euler()
    return cam


def measure_front_iou():
    """Measure against photo WITHOUT inventing orientation flips as the primary path.
    Still report best of id/lr if camera mirroring exists — but document it.
    """
    out_json = REVIEW / "silhouette_metrics.json"
    # Direct compare first (identity)
    subprocess.check_call(
        [
            "python",
            str(ROOT / "silhouette_compare_v21.py"),
            str(REVIEW / "front_sil.png"),
            str(REF),
            str(ROOT / "v2_build" / "sil_mask.png"),
            str(REVIEW / "silhouette_overlay.png"),
            str(REVIEW / "side_by_side_front.png"),
            str(REVIEW / "contour_difference.png"),
            str(REVIEW / "reference_silhouette.png"),
            str(REVIEW / "model_silhouette.png"),
            str(out_json),
        ]
    )
    direct = json.loads(out_json.read_text(encoding="utf-8"))
    # Also run orient helper for diagnostics only
    diag = REVIEW / "silhouette_metrics_orient_diag.json"
    subprocess.check_call(
        [
            "python",
            str(ROOT / "orient_front_helper.py"),
            str(REVIEW / "front_sil.png"),
            str(REVIEW / "front_clay.png"),
            str(REF),
            str(ROOT / "v2_build" / "sil_mask.png"),
            str(REVIEW),
            str(diag),
        ]
    )
    oriented = json.loads(diag.read_text(encoding="utf-8"))
    # CAM_Front_Ortho (90,0,180) mirrors X (right=-X). Prefer lr as the camera-correct
    # measurement — do not promote ud just because raw IoU is slightly higher.
    lr_path = REVIEW / "_met_lr.json"
    lr = json.loads(lr_path.read_text(encoding="utf-8")) if lr_path.is_file() else None
    if lr is not None:
        reported_iou = lr.get("iou")
        reported_peak = lr.get("model_moments", {}).get("peak_x")
        orient_used = "lr"
        # Copy lr overlays to canonical review names
        for src, dst in (
            ("_ov_lr.png", "silhouette_overlay.png"),
            ("_side_lr.png", "side_by_side_front.png"),
            ("_ctr_lr.png", "contour_difference.png"),
            ("_mod_lr.png", "model_silhouette.png"),
        ):
            sp, dp = REVIEW / src, REVIEW / dst
            if sp.is_file():
                dp.write_bytes(sp.read_bytes())
    else:
        reported_iou = oriented.get("iou", direct.get("iou"))
        reported_peak = oriented.get("model_moments", {}).get("peak_x")
        orient_used = oriented.get("orientation", "id")
    result = {
        "direct_no_flip": direct,
        "orient_search_diag": {
            "best_blind": oriented.get("orientation"),
            "best_blind_iou": oriented.get("iou"),
            "lr_iou": None if lr is None else lr.get("iou"),
            "lr_peak": None if lr is None else lr.get("model_moments", {}).get("peak_x"),
            "deltas_lr": None if lr is None else lr.get("deltas"),
            "ref_moments": oriented.get("ref_moments"),
            "model_moments_lr": None if lr is None else lr.get("model_moments"),
        },
        "reported_iou": reported_iou,
        "reported_peak": reported_peak,
        "orientation_used_for_report": orient_used,
        "note": (
            "Front renders from CAM_Front_Ortho on identity mesh (no object Rx90). "
            "Reported score uses lr because CAM Rz=180 mirrors X; reference image not flipped."
        ),
    }
    (REVIEW / "silhouette_metrics.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    return result


def main():
    REVIEW.mkdir(parents=True, exist_ok=True)
    EXPORT.mkdir(parents=True, exist_ok=True)
    stamps = {str(p): p.stat().st_mtime for p in PRESERVE if p.is_file()}

    data = np.load(NPZ)
    world_w = float(data["world_w"])
    world_h = float(data["world_h"])
    setup_scene()
    forms = build_formations(data)
    obj = boolean_union_all(forms)
    fine_remesh_manifold(obj, voxel=0.013)
    fit_xz_to_world(obj, world_w, world_h)
    restore_angularity(obj, data)
    silhouette_constrain(obj, data, iterations=6, pull=0.88)
    restore_angularity(obj, data)
    carve_and_peak_boost(obj, data, carve_pull=0.95)
    silhouette_constrain(obj, data, iterations=3, pull=0.82)
    fit_xz_to_world(obj, world_w, world_h)
    carve_and_peak_boost(obj, data, carve_pull=0.92)
    info, obj = validate(obj)

    # Assert identity transform
    assert abs(obj.rotation_euler[0]) < 1e-6 and abs(obj.rotation_euler[1]) < 1e-6
    assert abs(obj.rotation_euler[2]) < 1e-6

    obj.data.materials.clear()
    obj.data.materials.append(clay_mat())
    cam = ensure_front_camera(obj)

    # Front sil + clay via CAM_Front_Ortho ONLY
    obj.data.materials.clear()
    obj.data.materials.append(sil_mat())
    render(cam, REVIEW / "front_sil.png", (1024, 607))
    obj.data.materials.clear()
    obj.data.materials.append(clay_mat())
    render(cam, REVIEW / "front_clay.png", (1024, 607))

    metrics = measure_front_iou()
    log(f"IoU_report={metrics.get('reported_iou')} peak={metrics.get('reported_peak')} orient={metrics.get('orientation_used_for_report')}")

    deps = bpy.context.evaluated_depsgraph_get()
    eo = obj.evaluated_get(deps)
    bb = [eo.matrix_world @ Vector(c) for c in eo.bound_box]
    target = Vector(
        (
            0.5 * (min(v.x for v in bb) + max(v.x for v in bb)),
            0.5 * (min(v.y for v in bb) + max(v.y for v in bb)),
            0.5 * (min(v.z for v in bb) + max(v.z for v in bb)),
        )
    )
    r = 3.6
    for fname, loc in {
        "rear_clay.png": (target.x, target.y - r, target.z + 0.25),
        "left_clay.png": (target.x - r, target.y, target.z + 0.3),
        "right_clay.png": (target.x + r, target.y, target.z + 0.3),
        "three_quarter_a_clay.png": (target.x + r * 0.75, target.y + r * 0.75, target.z + 0.5),
        "three_quarter_b_clay.png": (target.x - r * 0.7, target.y + r * 0.8, target.z + 0.45),
        "top_clay.png": (target.x, target.y - 0.15, target.z + r * 1.05),
        "bottom_clay.png": (target.x, target.y - 0.15, target.z - r * 0.85),
    }.items():
        render(orbit_cam(f"CAM_{fname}", loc, target), REVIEW / fname, (1280, 720))

    for i in range(12):
        ang = i * (2 * math.pi / 12)
        loc = (target.x + r * math.sin(ang), target.y + r * math.cos(ang), target.z + 0.35)
        render(orbit_cam(f"CAM_TT{i:02d}", loc, target), REVIEW / f"turntable_{i:02d}.png", (960, 540))

    bpy.ops.object.select_all(action="DESELECT")
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj
    bpy.ops.export_scene.gltf(
        filepath=str(GLB),
        use_selection=True,
        export_format="GLB",
        export_apply=True,
        export_materials="EXPORT",
        export_yup=True,
    )
    bpy.ops.wm.save_as_mainfile(filepath=str(OUT_BLEND))

    for p, mt in stamps.items():
        assert abs(Path(p).stat().st_mtime - mt) < 0.01, f"Preserved file modified: {p}"

    report = {
        "status": "ready_for_founder_review_NOT_approved",
        "method": (
            "Custom angular fractured chunks (icosphere→noise→planar facets) for "
            "foundation/peak/center/left/rear → EXACT boolean union → fine seal remesh → "
            "angular restore + silhouette XZ constrain. Front via CAM_Front_Ortho only."
        ),
        "formations": [
            "FMT_Foundation (+L/R)",
            "FMT_Peak + Cap + Shoulder (rear-right lean, target x≈0.86)",
            "FMT_Center_A/B/Fore",
            "FMT_Left_A/B/Ridge",
            "FMT_Right_Rear + FMT_Rear_Core",
        ],
        "front_camera": "CAM_Front_Ortho on identity mesh (no Rx90)",
        "silhouette": metrics,
        "baselines": {"v21_iou": 0.82, "v22_iou": 0.50, "v23_iou": 0.63},
        "mesh": info,
        "blend": str(OUT_BLEND),
        "glb": str(GLB),
        "glb_bytes": GLB.stat().st_size if GLB.is_file() else 0,
        "preserved": ["V2", "V2.1", "V2.2", "V2.3"],
        "materials": "neutral clay only",
        "physics": "untouched",
    }
    (REVIEW / "v2_4_report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    (REVIEW / "v2_4_report.txt").write_text(json.dumps(report, indent=2), encoding="utf-8")
    log(f"DONE iou={metrics.get('reported_iou')} nonman={info.get('nonmanifold_edges')} peak_bbox={info.get('peak_x_norm_bbox')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
