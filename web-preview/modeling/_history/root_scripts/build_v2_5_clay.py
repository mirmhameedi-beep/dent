#!/usr/bin/env python3
"""Dent Rock V2.5 — founder-approved F1–F6 neutral-clay blockout.

Arrangement controlled by reference_landmarks.json + approved photograph.
F6 = continuous irregular underlying mass (never a rectangular platform).
Front measurement: CAM_Front_Ortho on identity mesh only.

Run:
  blender.exe --background --python build_v2_5_clay.py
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
from mathutils import Vector, noise

ROOT = Path(__file__).resolve().parent
PREVIEW = ROOT.parent
REF = PREVIEW / "references" / "approved-rock-reference.png"
SRC = ROOT / "Dent_Rock_Sculpt.blend"
OUT_BLEND = ROOT / "Dent_Rock_V2_5_Development.blend"
NPZ = ROOT / "v2_build" / "silhouette_data.npz"
LANDMARKS = ROOT / "v2_5_review" / "reference_landmarks.json"
REVIEW = ROOT / "v2_5_review"
EXPORT = ROOT / "exports"
GLB = EXPORT / "Dent_Rock_V2_5_Visual.glb"

PRESERVE = [
    ROOT / "Dent_Rock_V2_Development.blend",
    EXPORT / "Dent_Rock_V2_Visual.glb",
    ROOT / "Dent_Rock_V2_1_Development.blend",
    EXPORT / "Dent_Rock_V2_1_Visual.glb",
    ROOT / "Dent_Rock_V2_2_Development.blend",
    EXPORT / "Dent_Rock_V2_2_Visual.glb",
    ROOT / "Dent_Rock_V2_3_Development.blend",
    EXPORT / "Dent_Rock_V2_3_Visual.glb",
    ROOT / "Dent_Rock_V2_4_Development.blend",
    EXPORT / "Dent_Rock_V2_4_Visual.glb",
]


def log(m: str) -> None:
    print(f"[v2.5] {m}", flush=True)


def setup_scene():
    if SRC.is_file():
        bpy.ops.wm.open_mainfile(filepath=str(SRC))
    else:
        bpy.ops.wm.read_factory_settings(use_empty=True)
    for o in list(bpy.data.objects):
        if o.name.startswith(("ROCK_V2", "FMT_", "F1_", "F2_", "F3_", "F4_", "F5_", "F6_", "V25_")):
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
        ("V25_Key", (2.6, -3.4, 3.6), 220),
        ("V25_Fill", (-2.9, -1.8, 2.1), 55),
        ("V25_Rim", (0.4, 3.5, 2.3), 85),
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


def bb_to_world(u_bb: float, v_bb: float, world_w: float, world_h: float) -> tuple[float, float]:
    """bbox-normalised (origin top-left of rock) → Blender XZ (Z up)."""
    x = (u_bb - 0.5) * world_w
    z = (1.0 - v_bb) * world_h
    return x, z


def contour_bounds(contour_bbox_uv, world_w, world_h):
    xs, zs = [], []
    for u, v in contour_bbox_uv:
        x, z = bb_to_world(u, v, world_w, world_h)
        xs.append(x)
        zs.append(z)
    return min(xs), max(xs), min(zs), max(zs), sum(xs) / len(xs), sum(zs) / len(zs)


def make_fractured_mass(
    name: str,
    center: Vector,
    radii: Vector,
    seed: int,
    n_planes: int = 8,
    subdivisions: int = 2,
    lean_euler_deg=None,
) -> bpy.types.Object:
    """Bespoke angular geological mass — not an unmodified primitive."""
    rng = random.Random(seed)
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
        n1 = noise.noise(Vector((p.x * 2.0 + seed, p.y * 1.8, p.z * 2.1)))
        n2 = noise.noise(Vector((p.x * 4.5, p.y * 4.2 + seed * 0.07, p.z * 4.4)))
        corner = (
            abs(p.x) / max(radii.x, 1e-6)
            + abs(p.y) / max(radii.y, 1e-6)
            + abs(p.z) / max(radii.z, 1e-6)
        )
        amp = 0.09 + 0.07 * max(0.0, corner - 1.15)
        ridged = (1.0 - abs(n1)) ** 2
        v.co += v.normal.normalized() * (amp * (ridged - 0.28) + 0.02 * n2)

    bm.normal_update()
    for i in range(n_planes):
        pn = Vector((rng.uniform(-1, 1), rng.uniform(-1, 1), rng.uniform(-0.4, 0.95))).normalized()
        origin = Vector(
            (
                rng.uniform(-0.42, 0.42) * radii.x,
                rng.uniform(-0.42, 0.42) * radii.y,
                rng.uniform(-0.38, 0.48) * radii.z,
            )
        )
        strength = rng.uniform(0.72, 0.98)
        band = rng.uniform(0.055, 0.16) * max(radii.x, radii.y, radii.z)
        for v in bm.verts:
            d = (v.co - origin).dot(pn)
            w = math.exp(-(d * d) / (2 * band * band))
            irreg = 0.78 + 0.22 * abs(noise.noise(Vector((v.co.x * 7, v.co.y * 6, v.co.z * 6 + i))))
            v.co -= pn * (d * strength * w * irreg)
    bm.to_mesh(obj.data)
    bm.free()
    for p in obj.data.polygons:
        p.use_smooth = False

    if lean_euler_deg:
        obj.rotation_euler = tuple(math.radians(a) for a in lean_euler_deg)
        bpy.ops.object.transform_apply(location=False, rotation=True, scale=False)
    else:
        obj.rotation_euler = (
            math.radians(rng.uniform(-10, 10)),
            math.radians(rng.uniform(-14, 14)),
            math.radians(rng.uniform(-18, 18)),
        )
        bpy.ops.object.transform_apply(location=False, rotation=True, scale=False)
    obj.location = center
    link_exclusive(obj, geo_col())
    return obj


def build_formations(lm: dict, data) -> list[bpy.types.Object]:
    """Place F1–F6 from founder-approved landmarks (not V2.4 chunk centres)."""
    world_w = float(data["world_w"])
    world_h = float(data["world_h"])
    forms = lm["formations"]
    out: list[bpy.types.Object] = []

    # --- F6 continuous underlying mass FIRST (irregular chain, never a box) ---
    f6 = forms["F6_broad_base"]
    # Sample several interlocking irregular masses along F6 contour
    contour = f6["contour_bbox_uv"]
    # Use every Nth point as local centre
    idxs = list(range(0, len(contour), 3))
    for i, ix in enumerate(idxs):
        u, v = contour[ix]
        x, z = bb_to_world(u, v, world_w, world_h)
        # Vary depth so F6 has natural thickness, not a slab
        y = -0.35 - 0.08 * (i % 3) - 0.12 * abs((u - 0.5))
        rx = 0.18 + 0.06 * math.sin(i * 1.7)
        ry = 0.28 + 0.08 * math.cos(i * 1.3)
        rz = 0.14 + 0.05 * math.sin(i * 2.1)
        # Keep lower: clamp z somewhat toward base band
        z = min(z, world_h * 0.55) * 0.85 + world_h * 0.08
        out.append(
            make_fractured_mass(
                f"F6_Core_{i}",
                Vector((x, y, max(0.08, z))),
                Vector((rx, ry, rz)),
                seed=100 + i,
                n_planes=6,
                subdivisions=2,
            )
        )
    # Extra F6 bridging masses for continuity under F2/F3
    for i, (u_bb, v_bb, y, rx, ry, rz, seed) in enumerate(
        (
            (0.25, 0.72, -0.40, 0.32, 0.36, 0.22, 120),
            (0.45, 0.62, -0.30, 0.30, 0.34, 0.20, 121),
            (0.62, 0.52, -0.48, 0.26, 0.32, 0.18, 122),
        )
    ):
        x, z = bb_to_world(u_bb, v_bb, world_w, world_h)
        out.append(
            make_fractured_mass(
                f"F6_Bridge_{i}",
                Vector((x, y, z)),
                Vector((rx, ry, rz)),
                seed=seed,
                n_planes=7,
                subdivisions=2,
            )
        )

    # --- F3 left secondary (two sub-masses) ---
    for name, u_bb, v_bb, y, rx, ry, rz, seed in (
        ("F3a_Left_Outer", 0.12, 0.62, -0.12, 0.20, 0.26, 0.22, 41),
        ("F3b_Left_Shoulder", 0.24, 0.48, -0.22, 0.22, 0.28, 0.26, 42),
        ("F3_Left_Link", 0.18, 0.58, -0.18, 0.16, 0.24, 0.18, 43),
    ):
        x, z = bb_to_world(u_bb, v_bb, world_w, world_h)
        out.append(
            make_fractured_mass(name, Vector((x, y, z)), Vector((rx, ry, rz)), seed=seed, n_planes=7, subdivisions=2)
        )

    # --- F2 central foreground slab (front-most, large planar character) ---
    xmin, xmax, zmin, zmax, cx, cz = contour_bounds(forms["F2_central_foreground_slab"]["contour_bbox_uv"], world_w, world_h)
    # Overlap F6 in Y so boolean can seal (not a floating front plate)
    f2 = make_fractured_mass(
        "F2_Foreground_Slab",
        Vector((cx, -0.12, 0.5 * (zmin + zmax))),
        Vector((0.55 * (xmax - xmin), 0.42, 0.48 * (zmax - zmin))),
        seed=31,
        n_planes=9,
        subdivisions=2,
        lean_euler_deg=(6, -12, 8),  # tilted face like photo
    )
    out.append(f2)
    # Extra forward lip for leading edge
    x, z = bb_to_world(0.46, 0.58, world_w, world_h)
    out.append(
        make_fractured_mass(
            "F2_Leading_Edge",
            Vector((x, 0.02, z)),
            Vector((0.22, 0.20, 0.12)),
            seed=32,
            n_planes=5,
            subdivisions=1,
        )
    )

    # --- F4 mid-ridge (behind F2, left of F1) ---
    xmin, xmax, zmin, zmax, cx, cz = contour_bounds(forms["F4_central_upper"]["contour_bbox_uv"], world_w, world_h)
    out.append(
        make_fractured_mass(
            "F4_Mid_Ridge",
            Vector((cx, -0.48, 0.5 * (zmin + zmax))),
            Vector((0.50 * (xmax - xmin), 0.34, 0.48 * (zmax - zmin))),
            seed=51,
            n_planes=8,
            subdivisions=2,
        )
    )
    x, z = bb_to_world(0.55, 0.22, world_w, world_h)
    out.append(
        make_fractured_mass(
            "F4_To_Peak_Shoulder",
            Vector((x, -0.62, z)),
            Vector((0.18, 0.28, 0.16)),
            seed=52,
            n_planes=6,
            subdivisions=1,
        )
    )

    # --- F5 right lower buttress ---
    xmin, xmax, zmin, zmax, cx, cz = contour_bounds(forms["F5_right_lower"]["contour_bbox_uv"], world_w, world_h)
    out.append(
        make_fractured_mass(
            "F5_Right_Lower",
            Vector((cx, -0.58, 0.5 * (zmin + zmax))),
            Vector((0.55 * (xmax - xmin), 0.36, 0.50 * (zmax - zmin))),
            seed=61,
            n_planes=7,
            subdivisions=2,
        )
    )

    # --- F1 dominant rear-right peak (substantial, leaning) ---
    apex_bb = forms["F1_dominant_rear_right_peak"]["apex_bbox_uv"]
    ax, az = bb_to_world(apex_bb[0], apex_bb[1], world_w, world_h)
    # Mass centre below apex
    bx, bz = bb_to_world(0.70, 0.28, world_w, world_h)
    peak = make_fractured_mass(
        "F1_Dominant_Peak",
        Vector((bx, -0.92, bz)),
        Vector((0.28, 0.48, 0.42)),
        seed=21,
        n_planes=10,
        subdivisions=2,
        lean_euler_deg=(10, -24, 14),
    )
    out.append(peak)
    # Apex cap toward recorded apex
    out.append(
        make_fractured_mass(
            "F1_Apex_Cap",
            Vector((ax, -1.02, az - 0.04)),
            Vector((0.14, 0.22, 0.16)),
            seed=22,
            n_planes=6,
            subdivisions=1,
            lean_euler_deg=(8, -20, 10),
        )
    )
    # Outer-right face mass (steep) — supports C4
    ox, oz = bb_to_world(0.76, 0.22, world_w, world_h)
    out.append(
        make_fractured_mass(
            "F1_Outer_Face",
            Vector((ox, -0.85, oz)),
            Vector((0.12, 0.36, 0.28)),
            seed=23,
            n_planes=7,
            subdivisions=1,
            lean_euler_deg=(4, -8, 22),
        )
    )
    # Inner stepped ridge toward F4
    ix, iz = bb_to_world(0.62, 0.24, world_w, world_h)
    out.append(
        make_fractured_mass(
            "F1_Inner_Ridge",
            Vector((ix, -0.78, iz)),
            Vector((0.16, 0.32, 0.22)),
            seed=24,
            n_planes=6,
            subdivisions=1,
        )
    )

    log(f"formations_objects={len(out)}")
    return out


def _join_pair(base, other):
    bpy.ops.object.select_all(action="DESELECT")
    base.select_set(True)
    other.select_set(True)
    bpy.context.view_layer.objects.active = base
    bpy.ops.object.join()
    return bpy.context.active_object


def boolean_union_all(forms: list[bpy.types.Object]) -> bpy.types.Object:
    if not forms:
        raise RuntimeError("no forms")
    base = forms[0]
    bpy.context.view_layer.objects.active = base
    base.select_set(True)
    for other in forms[1:]:
        other_name = other.name
        before = len(base.data.vertices)
        # Snapshot mesh so a collapsing boolean can be reverted
        snap = base.data.copy()
        mod = base.modifiers.new(f"Union_{other_name}", "BOOLEAN")
        mod.operation = "UNION"
        mod.solver = "EXACT"
        mod.object = other
        bpy.context.view_layer.objects.active = base
        try:
            bpy.ops.object.modifier_apply(modifier=mod.name)
            after = len(base.data.vertices)
            if after < max(48, before * 0.40):
                log(f"boolean collapse {other_name}: {before}->{after} — revert+join")
                base.data = snap
                if other.name in bpy.data.objects:
                    base = _join_pair(base, other)
            else:
                bpy.data.meshes.remove(snap)
                bpy.data.objects.remove(other, do_unlink=True)
        except Exception as e:
            log(f"boolean fail {other_name}: {e} — revert+join")
            if mod.name in base.modifiers:
                base.modifiers.remove(mod)
            base.data = snap
            if other.name in bpy.data.objects:
                base = _join_pair(base, other)
        log(f"unioned {other_name} verts={len(base.data.vertices)}")
    # After joins, remesh will seal; first weld close verts
    bpy.ops.object.select_all(action="DESELECT")
    base.select_set(True)
    bpy.context.view_layer.objects.active = base
    bpy.ops.object.mode_set(mode="EDIT")
    bpy.ops.mesh.select_all(action="SELECT")
    bpy.ops.mesh.remove_doubles(threshold=0.002)
    bpy.ops.object.mode_set(mode="OBJECT")
    base.name = "ROCK_V2_5"
    bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)
    return base


def fine_remesh_manifold(obj, voxel=0.013):
    bpy.context.view_layer.objects.active = obj
    obj.select_set(True)
    mod = obj.modifiers.new("V25_Seal", "REMESH")
    mod.mode = "VOXEL"
    mod.voxel_size = voxel
    mod.use_smooth_shade = False
    bpy.ops.object.modifier_apply(modifier=mod.name)
    for p in obj.data.polygons:
        p.use_smooth = False
    # If remesh left islands, join significant pieces then reseal once
    bpy.ops.object.mode_set(mode="EDIT")
    bpy.ops.mesh.select_all(action="SELECT")
    bpy.ops.mesh.separate(type="LOOSE")
    bpy.ops.object.mode_set(mode="OBJECT")
    parts = [o for o in bpy.context.selected_objects if o.type == "MESH"]
    if len(parts) > 1:
        parts = sorted(parts, key=lambda o: len(o.data.vertices), reverse=True)
        # Keep parts with at least 2% of largest (drop dust)
        thresh = max(50, int(0.02 * len(parts[0].data.vertices)))
        keep = [p for p in parts if len(p.data.vertices) >= thresh]
        drop = [p for p in parts if p not in keep]
        for p in drop:
            bpy.data.objects.remove(p, do_unlink=True)
        if len(keep) > 1:
            bpy.ops.object.select_all(action="DESELECT")
            for p in keep:
                p.select_set(True)
            bpy.context.view_layer.objects.active = keep[0]
            bpy.ops.object.join()
            obj = bpy.context.active_object
            obj.name = "ROCK_V2_5"
            mod = obj.modifiers.new("V25_Reseal", "REMESH")
            mod.mode = "VOXEL"
            mod.voxel_size = voxel
            mod.use_smooth_shade = False
            bpy.ops.object.modifier_apply(modifier=mod.name)
            for p in obj.data.polygons:
                p.use_smooth = False
            log(f"resealed after joining {len(keep)} parts")
        else:
            obj = keep[0]
            obj.name = "ROCK_V2_5"
            bpy.context.view_layer.objects.active = obj
    log(f"seal remesh verts={len(obj.data.vertices)}")
    return obj


def fit_xz_to_world(obj, world_w, world_h):
    xs = [v.co.x for v in obj.data.vertices]
    zs = [v.co.z for v in obj.data.vertices]
    xmin, xmax = min(xs), max(xs)
    zmin, zmax = min(zs), max(zs)
    sx = world_w / max(xmax - xmin, 1e-6)
    sz = world_h / max(zmax - zmin, 1e-6)
    s = 0.55 * sx + 0.45 * sz
    for v in obj.data.vertices:
        v.co.x = (v.co.x - xmin) * s - 0.5 * world_w
        v.co.z = (v.co.z - zmin) * s
        v.co.y *= 0.5 * (s + 1.0)
    obj.data.update()
    log(f"fit_xz s={s:.3f}")


def carve_crevices(obj, lm: dict, data):
    """Carve C1–C5 as real geometric recesses (not material colour)."""
    world_w = float(data["world_w"])
    world_h = float(data["world_h"])
    bm = bmesh.new()
    bm.from_mesh(obj.data)
    bm.normal_update()

    # Crevice attractors: push nearby verts inward along local normal / toward line
    specs = []
    for c in lm["crevices"]:
        pts = []
        for u, v in c["bbox_uv_polyline"]:
            x, z = bb_to_world(u, v, world_w, world_h)
            # Depth: C2 deepest (behind F2), C1/C5 mid-front, C3 upper, C4 outer face
            y = {
                "C1_left_to_center": -0.15,
                "C2_fore_to_peak": -0.35,
                "C3_mid_ridge_notch": -0.55,
                "C4_peak_outer_break": -0.80,
                "C5_fore_lower_break": 0.05,
            }.get(c["id"], -0.3)
            pts.append(Vector((x, y, z)))
        depth = {
            "C1_left_to_center": 0.055,
            "C2_fore_to_peak": 0.075,
            "C3_mid_ridge_notch": 0.045,
            "C4_peak_outer_break": 0.050,
            "C5_fore_lower_break": 0.040,
        }.get(c["id"], 0.04)
        radius = {
            "C1_left_to_center": 0.12,
            "C2_fore_to_peak": 0.14,
            "C3_mid_ridge_notch": 0.10,
            "C4_peak_outer_break": 0.11,
            "C5_fore_lower_break": 0.12,
        }.get(c["id"], 0.1)
        specs.append((pts, depth, radius, c["id"]))

    for v in bm.verts:
        p = v.co
        for pts, depth, radius, cid in specs:
            # distance to polyline segments
            best = 1e9
            for a, b in zip(pts, pts[1:]):
                ab = b - a
                t = max(0.0, min(1.0, (p - a).dot(ab) / max(ab.length_squared, 1e-9)))
                q = a + ab * t
                best = min(best, (p - q).length)
            if best < radius:
                w = (1.0 - best / radius) ** 1.4
                n = v.normal.normalized()
                # Prefer carving into the mass (opposite outward normal)
                v.co -= n * (depth * w)
                # Slight pull toward segment for pocket shape
                mid = pts[len(pts) // 2]
                v.co += (mid - p) * (0.08 * w)

    # Peak apex reinforcement toward landmark apex
    apex = lm["key_points"]["main_apex"]["bbox_uv"]
    ax, az = bb_to_world(apex[0], apex[1], world_w, world_h)
    target = Vector((ax, -1.0, az))
    for v in bm.verts:
        if v.co.z < world_h * 0.70:
            continue
        side = max(0.0, (v.co.x / world_w + 0.05) / 0.55)
        hz = (v.co.z / world_h - 0.70) / 0.30
        w = (hz**1.15) * (0.3 + 0.7 * side)
        if w > 0.05:
            v.co += (target - v.co) * (0.38 * w)

    # Large plane restores for F1 outer / F2 face
    planes = [
        (Vector((ax + 0.08, -0.9, world_h * 0.7)), Vector((0.85, -0.2, 0.15)).normalized(), 0.05),
        (Vector((0.0, 0.05, world_h * 0.45)), Vector((-0.15, -0.95, 0.25)).normalized(), 0.045),
        (Vector((-0.45 * world_w, -0.2, world_h * 0.4)), Vector((-0.7, -0.3, 0.5)).normalized(), 0.04),
    ]
    for origin, pn, strength in planes:
        for v in bm.verts:
            d = (v.co - origin).dot(pn)
            band = math.exp(-(d * d) / (2 * 0.12 * 0.12))
            if v.normal.dot(pn) < -0.15:
                continue
            v.co -= pn * (d * strength * 6.5 * band)

    zmin = min(v.co.z for v in bm.verts)
    if zmin < 0:
        for v in bm.verts:
            v.co.z -= zmin
    bm.to_mesh(obj.data)
    bm.free()
    log("crevices carved C1–C5")


def silhouette_constrain(obj, data, iterations=5, pull=0.86):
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
    bm = bmesh.new()
    bm.from_mesh(obj.data)
    for _ in range(iterations):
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
    zmin = min(v.co.z for v in bm.verts)
    if zmin < 0:
        for v in bm.verts:
            v.co.z -= zmin
    bm.to_mesh(obj.data)
    bm.free()
    log("silhouette constrain done")


def validate(obj):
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
        thresh = max(50, int(0.02 * len(parts[0].data.vertices)))
        keep = [p for p in parts if len(p.data.vertices) >= thresh]
        for p in parts:
            if p not in keep:
                bpy.data.objects.remove(p, do_unlink=True)
        if len(keep) > 1:
            bpy.ops.object.select_all(action="DESELECT")
            for p in keep:
                p.select_set(True)
            bpy.context.view_layer.objects.active = keep[0]
            bpy.ops.object.join()
            obj = bpy.context.active_object
            log(f"joined {len(keep)}/{n_parts} parts")
            mod = obj.modifiers.new("V25_ValidateSeal", "REMESH")
            mod.mode = "VOXEL"
            mod.voxel_size = 0.012
            mod.use_smooth_shade = False
            bpy.ops.object.modifier_apply(modifier=mod.name)
            for p in obj.data.polygons:
                p.use_smooth = False
        else:
            obj = keep[0]
            log(f"kept 1/{n_parts} parts")
        obj.name = "ROCK_V2_5"
        bpy.ops.object.select_all(action="DESELECT")
        obj.select_set(True)
        bpy.context.view_layer.objects.active = obj

    bpy.context.view_layer.objects.active = obj
    obj.select_set(True)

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
    zmax = max(v.co.z for v in bm.verts)
    peak_xs = [v.co.x for v in bm.verts if abs(v.co.z - zmax) < 1e-3]
    xs = [v.co.x for v in bm.verts]
    xmin, xmax = min(xs), max(xs)
    peak_norm = (float(np.mean(peak_xs)) - xmin) / max(xmax - xmin, 1e-9) if peak_xs else 0.5
    bm.free()

    if nonman > 0:
        bpy.context.view_layer.objects.active = obj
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
            bpy.context.view_layer.objects.active = obj
            mod = obj.modifiers.new("V25_Heal", "REMESH")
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
    obj.rotation_euler = (0, 0, 0)
    obj.scale = (1, 1, 1)
    log(f"validate {info}")
    return info, obj


def clay_mat():
    mat = bpy.data.materials.get("MAT_V25_Clay")
    if mat is None:
        mat = bpy.data.materials.new("MAT_V25_Clay")
        mat.use_nodes = True
        bsdf = mat.node_tree.nodes.get("Principled BSDF")
        if bsdf:
            bsdf.inputs["Base Color"].default_value = (0.40, 0.40, 0.42, 1)
            bsdf.inputs["Roughness"].default_value = 0.93
    return mat


def sil_mat():
    mat = bpy.data.materials.get("MAT_V25_Sil")
    if mat is None:
        mat = bpy.data.materials.new("MAT_V25_Sil")
        mat.use_nodes = True
        nt = mat.node_tree
        nt.nodes.clear()
        out = nt.nodes.new("ShaderNodeOutputMaterial")
        em = nt.nodes.new("ShaderNodeEmission")
        em.inputs[0].default_value = (1, 1, 1, 1)
        nt.links.new(em.outputs[0], out.inputs[0])
    mat.use_backface_culling = False
    return mat


def ensure_front_camera(obj):
    deps = bpy.context.evaluated_depsgraph_get()
    eo = obj.evaluated_get(deps)
    bb = [eo.matrix_world @ Vector(c) for c in eo.bound_box]
    xs, ys, zs = [v.x for v in bb], [v.y for v in bb], [v.z for v in bb]
    cx = 0.5 * (min(xs) + max(xs))
    cz = 0.5 * (min(zs) + max(zs))
    span_x = max(xs) - min(xs)
    span_z = max(zs) - min(zs)
    cam_data = bpy.data.cameras.get("CAM_Front_Ortho") or bpy.data.cameras.new("CAM_Front_Ortho")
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
    cam.location = (cx, max(ys) + 4.5, cz)
    cam.rotation_euler = (math.radians(90.0), 0.0, math.radians(180.0))
    bpy.context.view_layer.update()
    look = cam.matrix_world.to_quaternion() @ Vector((0, 0, -1))
    log(f"CAM_Front_Ortho look={look} ortho={cam_data.ortho_scale:.3f}")
    return cam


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
    out_json = REVIEW / "silhouette_metrics.json"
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
    lr_path = REVIEW / "_met_lr.json"
    lr = json.loads(lr_path.read_text(encoding="utf-8")) if lr_path.is_file() else None
    if lr is not None:
        reported_iou = lr.get("iou")
        reported_peak = lr.get("model_moments", {}).get("peak_x")
        orient_used = "lr"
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
            "lr_base_width": None if lr is None else lr.get("model_moments", {}).get("base_width_frac"),
            "lr_fill": None if lr is None else lr.get("model_moments", {}).get("fill"),
            "ref_moments": oriented.get("ref_moments"),
            "model_moments_lr": None if lr is None else lr.get("model_moments"),
        },
        "reported_iou": reported_iou,
        "reported_peak": reported_peak,
        "orientation_used_for_report": orient_used,
        "note": (
            "CAM_Front_Ortho on identity mesh. Reported score uses lr because CAM Rz=180 "
            "mirrors X; reference image not flipped; no object Rx90."
        ),
    }
    (REVIEW / "silhouette_metrics.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    return result


def main():
    REVIEW.mkdir(parents=True, exist_ok=True)
    EXPORT.mkdir(parents=True, exist_ok=True)
    stamps = {str(p): p.stat().st_mtime for p in PRESERVE if p.is_file()}

    data = np.load(NPZ)
    lm = json.loads(LANDMARKS.read_text(encoding="utf-8"))
    world_w = float(data["world_w"])
    world_h = float(data["world_h"])

    setup_scene()
    forms = build_formations(lm, data)
    obj = boolean_union_all(forms)
    obj = fine_remesh_manifold(obj, voxel=0.012)
    fit_xz_to_world(obj, world_w, world_h)
    carve_crevices(obj, lm, data)
    silhouette_constrain(obj, data, iterations=6, pull=0.90)
    carve_crevices(obj, lm, data)
    silhouette_constrain(obj, data, iterations=4, pull=0.84)
    fit_xz_to_world(obj, world_w, world_h)
    info, obj = validate(obj)

    assert abs(obj.rotation_euler[0]) < 1e-6
    assert abs(obj.rotation_euler[1]) < 1e-6
    assert abs(obj.rotation_euler[2]) < 1e-6

    obj.data.materials.clear()
    obj.data.materials.append(clay_mat())
    cam = ensure_front_camera(obj)

    obj.data.materials.clear()
    obj.data.materials.append(sil_mat())
    render(cam, REVIEW / "front_sil.png", (1024, 607))
    obj.data.materials.clear()
    obj.data.materials.append(clay_mat())
    render(cam, REVIEW / "front_clay.png", (1024, 607))

    metrics = measure_front_iou()
    log(f"IoU={metrics.get('reported_iou')} peak={metrics.get('reported_peak')} orient={metrics.get('orientation_used_for_report')}")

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
        "stage": "A_neutral_clay",
        "method": (
            "Founder-approved F1–F5 + corrected F6 continuous underlying mass from "
            "reference_landmarks.json; custom fractured meshes; EXACT boolean union; "
            "fine seal remesh; C1–C5 geometric crevice carve; XZ silhouette constrain. "
            "Front via CAM_Front_Ortho identity mesh only."
        ),
        "f6_correction": "Continuous irregular underlying geological mass — not a rectangular platform",
        "c4": "Explicit outer fractured break of F1 (labelled on formation map)",
        "formations": ["F1", "F2", "F3a/F3b", "F4", "F5", "F6"],
        "front_camera": "CAM_Front_Ortho on identity mesh (no Rx90)",
        "silhouette": metrics,
        "baselines": {"v21_iou": 0.82, "v23_iou": 0.63, "v24_iou": 0.73},
        "mesh": info,
        "blend": str(OUT_BLEND),
        "glb": str(GLB),
        "glb_bytes": GLB.stat().st_size if GLB.is_file() else 0,
        "preserved": ["V1", "V2", "V2.1", "V2.2", "V2.3", "V2.4"],
        "materials": "neutral clay only",
        "physics": "untouched",
    }
    (REVIEW / "v2_5_report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    (REVIEW / "v2_5_report.txt").write_text(json.dumps(report, indent=2), encoding="utf-8")
    log(f"DONE iou={metrics.get('reported_iou')} nonman={info.get('nonmanifold_edges')} peak={info.get('peak_x_norm_bbox')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
