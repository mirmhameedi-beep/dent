#!/usr/bin/env python3
"""Dent Rock V3 — complete photorealistic geological formation in Blender 5.3.

Approach (deliberately unlike V2–V2.5):
  - Contour prisms from founder F1–F6 landmark polygons (not cubes/metaballs).
  - Large fracture planes via bisect; crevices C1–C5 as geometric recesses.
  - No coarse voxel remesh that softens geology; no occupancy extrusion.
  - Photo-projected front albedo + procedural geological continuation.
  - CAM_Front_Ortho on identity mesh; TRUE front renders never LR-overwritten.

Run:
  blender.exe --background --python build_v3_photoreal_rock.py
"""
from __future__ import annotations

import json
import math
import random
import subprocess
import sys
import time
from pathlib import Path

import bpy
import bmesh
import numpy as np
from mathutils import Matrix, Vector, noise

ROOT = Path(__file__).resolve().parent
PREVIEW = ROOT.parent
REF = PREVIEW / "references" / "approved-rock-reference.png"
SRC = ROOT / "Dent_Rock_Sculpt.blend"
OUT_BLEND = ROOT / "Dent_Rock_V3_Development.blend"
EXPORT = ROOT / "exports"
GLB = EXPORT / "Dent_Rock_V3_Visual.glb"
REVIEW = ROOT / "v3_review"
TEX = REVIEW / "textures"
LANDMARKS = ROOT / "v2_5_review" / "reference_landmarks.json"
NPZ = ROOT / "v2_build" / "silhouette_data.npz"
MASK_PNG = ROOT / "v2_5_review" / "reference_silhouette.png"
COMPARE_HELPER = ROOT / "silhouette_compare_v21.py"

PRESERVE = [
    ROOT / "Dent_Rock_V2_Development.blend",
    ROOT / "Dent_Rock_V2_1_Development.blend",
    ROOT / "Dent_Rock_V2_2_Development.blend",
    ROOT / "Dent_Rock_V2_3_Development.blend",
    ROOT / "Dent_Rock_V2_4_Development.blend",
    ROOT / "Dent_Rock_V2_5_Development.blend",
    EXPORT / "Dent_Rock_V2_Visual.glb",
    EXPORT / "Dent_Rock_V2_1_Visual.glb",
    EXPORT / "Dent_Rock_V2_2_Visual.glb",
    EXPORT / "Dent_Rock_V2_3_Visual.glb",
    EXPORT / "Dent_Rock_V2_4_Visual.glb",
    EXPORT / "Dent_Rock_V2_5_Visual.glb",
]

WORLD_W = 2.018691588785047
WORLD_H = 1.35


def log(m: str) -> None:
    print(f"[v3] {m}", flush=True)


def assert_preserved() -> None:
    for p in PRESERVE:
        if not p.is_file():
            log(f"WARN missing preserved asset (ok if never built): {p.name}")


# ---------------------------------------------------------------------------
# Coordinate helpers
# ---------------------------------------------------------------------------

def bb_to_world(u_bb: float, v_bb: float, world_w: float = WORLD_W, world_h: float = WORLD_H):
    x = (u_bb - 0.5) * world_w
    z = (1.0 - v_bb) * world_h
    return x, z


def uv_to_bb(u: float, v: float, sil_ext: dict) -> tuple[float, float]:
    """Image UV → bbox-normalised using silhouette extents."""
    left, right = sil_ext["left"], sil_ext["right"]
    top, bottom = sil_ext["top"], sil_ext["bottom"]
    u_bb = (u - left) / max(right - left, 1e-9)
    v_bb = (v - top) / max(bottom - top, 1e-9)
    return u_bb, v_bb


def contour_xz(contour_uv, sil_ext, world_w=WORLD_W, world_h=WORLD_H, use_bbox=False):
    """Return list of Vector(x,0,z) from contour. use_bbox=True if already bbox_uv."""
    pts = []
    for u, v in contour_uv:
        if use_bbox:
            u_bb, v_bb = u, v
        else:
            u_bb, v_bb = uv_to_bb(u, v, sil_ext)
        x, z = bb_to_world(u_bb, v_bb, world_w, world_h)
        pts.append(Vector((x, 0.0, z)))
    return pts


def ensure_ccw_xz(pts: list[Vector]) -> list[Vector]:
    area = 0.0
    n = len(pts)
    for i in range(n):
        a, b = pts[i], pts[(i + 1) % n]
        area += a.x * b.z - b.x * a.z
    if area < 0:
        return list(reversed(pts))
    return pts


# ---------------------------------------------------------------------------
# Scene
# ---------------------------------------------------------------------------

def setup_scene():
    REVIEW.mkdir(parents=True, exist_ok=True)
    TEX.mkdir(parents=True, exist_ok=True)
    EXPORT.mkdir(parents=True, exist_ok=True)

    if SRC.is_file():
        bpy.ops.wm.open_mainfile(filepath=str(SRC))
    else:
        bpy.ops.wm.read_factory_settings(use_empty=True)

    for o in list(bpy.data.objects):
        if o.name.startswith(("ROCK_V", "FMT_", "F1_", "F2_", "F3_", "F4_", "F5_", "F6_", "V3_", "V25_")):
            bpy.data.objects.remove(o, do_unlink=True)

    for name in ("REF_Front_RenderPlate", "REF_Front_Approved_Rock", "GUIDE_Ground_Plane"):
        o = bpy.data.objects.get(name)
        if o:
            o.hide_render = True
            o.hide_viewport = True

    world = bpy.context.scene.world
    if world is None:
        world = bpy.data.worlds.new("World")
        bpy.context.scene.world = world
    world.use_nodes = True
    for n in world.node_tree.nodes:
        if n.type == "BACKGROUND":
            n.inputs[0].default_value = (0.012, 0.012, 0.014, 1.0)
            n.inputs[1].default_value = 0.35

    sc = bpy.context.scene
    sc.render.engine = "BLENDER_EEVEE"
    sc.render.resolution_x = 1024
    sc.render.resolution_y = 607
    sc.render.resolution_percentage = 100
    sc.render.film_transparent = False
    sc.render.image_settings.file_format = "PNG"
    if hasattr(sc.eevee, "taa_render_samples"):
        sc.eevee.taa_render_samples = 64

    # Studio lights — natural directional, not glossy showroom
    for nm in list(bpy.data.objects):
        if nm.name.startswith(("V3_Key", "V3_Fill", "V3_Rim", "V25_")):
            bpy.data.objects.remove(nm, do_unlink=True)
    for nm, loc, energy, size in (
        ("V3_Key", (2.8, -3.6, 3.8), 180, 3.2),
        ("V3_Fill", (-3.2, -2.0, 2.0), 45, 4.0),
        ("V3_Rim", (0.2, 3.8, 2.6), 70, 2.5),
    ):
        ld = bpy.data.lights.new(nm, type="AREA")
        ld.energy = energy
        ld.size = size
        ld.color = (1.0, 0.98, 0.94)
        lo = bpy.data.objects.new(nm, ld)
        lo.location = loc
        bpy.context.scene.collection.objects.link(lo)
        lo.rotation_euler = (Vector((0, 0, 0.4)) - Vector(loc)).to_track_quat("-Z", "Y").to_euler()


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


# ---------------------------------------------------------------------------
# Contour prism construction (angular geological mass)
# ---------------------------------------------------------------------------

def make_contour_prism(
    name: str,
    pts_xz: list[Vector],
    y_front: float,
    y_back: float,
    rear_scale: float = 0.88,
    face_irregularity: float = 0.035,
    seed: int = 0,
) -> bpy.types.Object:
    """Solid prism from photographic contour; front at y_front, rear at y_back (authored).

    Preserves concave silhouette notches — does NOT convex-hull the volume.
    """
    rng = random.Random(seed)
    pts = ensure_ccw_xz([Vector(p) for p in pts_xz])
    n = len(pts)
    if n < 3:
        raise RuntimeError(f"{name}: need ≥3 contour points")

    cx = sum(p.x for p in pts) / n
    cz = sum(p.z for p in pts) / n
    centre = Vector((cx, 0.0, cz))

    bm = bmesh.new()
    front_vs = []
    mid_vs = []
    back_vs = []
    y_mid = 0.5 * (y_front + y_back)
    mid_scale = 0.5 * (1.0 + rear_scale) + 0.03

    for p in pts:
        jitter = Vector(
            (
                rng.uniform(-1, 1) * face_irregularity * 0.35,
                0.0,
                rng.uniform(-1, 1) * face_irregularity * 0.35,
            )
        )
        front_vs.append(bm.verts.new(Vector((p.x, y_front, p.z)) + jitter))

        mx = centre.x + (p.x - centre.x) * mid_scale
        mz = centre.z + (p.z - centre.z) * mid_scale
        nvec = Vector((p.x - centre.x, 0.0, p.z - centre.z))
        if nvec.length > 1e-6:
            nvec.normalize()
        bump = face_irregularity * (0.4 + abs(noise.noise(Vector((mx * 3.1, seed * 0.1, mz * 3.1)))))
        mid_vs.append(bm.verts.new(Vector((mx + nvec.x * bump, y_mid, mz + nvec.z * bump))))

        rx = centre.x + (p.x - centre.x) * rear_scale
        rz = centre.z + (p.z - centre.z) * rear_scale
        rear_jit = Vector(
            (
                rng.uniform(-1, 1) * face_irregularity * 0.5,
                rng.uniform(-0.015, 0.015),
                rng.uniform(-1, 1) * face_irregularity * 0.5,
            )
        )
        back_vs.append(bm.verts.new(Vector((rx, y_back, rz)) + rear_jit))

    bm.verts.ensure_lookup_table()

    def add_ngon(vs, reverse=False):
        seq = list(reversed(vs)) if reverse else list(vs)
        try:
            bm.faces.new(seq)
        except ValueError:
            # Fan-triangulate fallback for non-planar / complex rings
            if len(seq) < 3:
                return
            o = seq[0]
            for i in range(1, len(seq) - 1):
                try:
                    bm.faces.new((o, seq[i], seq[i + 1]))
                except ValueError:
                    pass

    add_ngon(front_vs, reverse=False)
    add_ngon(back_vs, reverse=True)
    for i in range(n):
        j = (i + 1) % n
        try:
            bm.faces.new((front_vs[i], front_vs[j], mid_vs[j], mid_vs[i]))
        except ValueError:
            pass
        try:
            bm.faces.new((mid_vs[i], mid_vs[j], back_vs[j], back_vs[i]))
        except ValueError:
            pass

    bmesh.ops.recalc_face_normals(bm, faces=list(bm.faces))

    # Fracture plane flattening (large planar faces) — amplitude capped
    bm.normal_update()
    for i in range(5):
        if i == 0:
            pn = Vector((0.12, 1.0, 0.18)).normalized()
        elif i == 1:
            pn = Vector((0.95, 0.15, 0.08)).normalized()
        elif i == 2:
            pn = Vector((-0.75, 0.25, 0.15)).normalized()
        elif i == 3:
            pn = Vector((0.15, 0.08, 0.98)).normalized()
        else:
            pn = Vector((rng.uniform(-1, 1), rng.uniform(0.25, 1), rng.uniform(-0.4, 0.7))).normalized()
        origin = Vector(
            (
                cx + rng.uniform(-0.12, 0.12),
                0.55 * y_front + 0.45 * y_back + rng.uniform(-0.04, 0.04),
                cz + rng.uniform(-0.08, 0.1),
            )
        )
        strength = rng.uniform(0.45, 0.72)
        band = rng.uniform(0.07, 0.15)
        for v in bm.verts:
            d = (v.co - origin).dot(pn)
            w = math.exp(-(d * d) / (2 * band * band))
            irreg = 0.88 + 0.12 * abs(noise.noise(Vector((v.co.x * 5, v.co.y * 4, v.co.z * 5 + i))))
            v.co -= pn * (d * strength * w * irreg * 0.55)

    bm.normal_update()
    for v in bm.verts:
        n1 = noise.noise(Vector((v.co.x * 6.0 + seed, v.co.y * 5.5, v.co.z * 6.2)))
        n2 = noise.noise(Vector((v.co.x * 14.0, v.co.y * 13.0 + seed, v.co.z * 14.0)))
        ridged = (1.0 - abs(n1)) ** 2
        amp = 0.010 + 0.008 * ridged
        if v.normal.length > 0:
            v.co += v.normal.normalized() * (amp * (n2 - 0.12))

    me = bpy.data.meshes.new(name + "_Mesh")
    bm.to_mesh(me)
    bm.free()
    for p in me.polygons:
        p.use_smooth = False
    obj = bpy.data.objects.new(name, me)
    link_exclusive(obj, geo_col())
    return obj


def bisect_crevice(obj: bpy.types.Object, plane_co: Vector, plane_no: Vector, clear_inner=False):
    """Cut a geological break into the mass (keeps both sides by default via separate+gap)."""
    bm = bmesh.new()
    bm.from_mesh(obj.data)
    bmesh.ops.bisect_plane(
        bm,
        geom=list(bm.verts) + list(bm.edges) + list(bm.faces),
        dist=0.0005,
        plane_co=plane_co,
        plane_no=plane_no,
        clear_inner=clear_inner,
        clear_outer=False,
    )
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    bm.to_mesh(obj.data)
    bm.free()
    obj.data.update()


def make_wedge_cutter(name: str, centre: Vector, size: Vector, rotation_euler) -> bpy.types.Object:
    bpy.ops.mesh.primitive_cube_add(size=2.0, location=centre)
    obj = bpy.context.active_object
    obj.name = name
    obj.scale = size
    obj.rotation_euler = rotation_euler
    bpy.ops.object.transform_apply(location=False, rotation=True, scale=True)
    link_exclusive(obj, geo_col())
    return obj


# ---------------------------------------------------------------------------
# Build all formations
# ---------------------------------------------------------------------------

def build_formations(lm: dict) -> list[bpy.types.Object]:
    sil_ext = lm["silhouette_extents_uv"]
    forms = lm["formations"]
    world_w = float(lm["coordinate_system"]["world_from_bbox"]["world_w"])
    world_h = float(lm["coordinate_system"]["world_from_bbox"]["world_h"])
    global WORLD_W, WORLD_H
    WORLD_W, WORLD_H = world_w, world_h

    out: list[bpy.types.Object] = []

    def prism_from_form(key, name, y_front, y_back, rear_scale, seed, face_irr=0.04, use_bbox_key=True):
        f = forms[key]
        # Prefer contour_bbox_uv when present
        if use_bbox_key and "contour_bbox_uv" in f:
            pts = contour_xz(f["contour_bbox_uv"], sil_ext, world_w, world_h, use_bbox=True)
        else:
            pts = contour_xz(f["contour_uv"], sil_ext, world_w, world_h, use_bbox=False)
        # Resample contour denser for smoother perimeter without remesh softening
        pts = densify_ring(pts, target=max(16, len(pts) * 2))
        return make_contour_prism(name, pts, y_front, y_back, rear_scale=rear_scale, face_irregularity=face_irr, seed=seed)

    # Depth order (+Y = front / toward camera looking −Y)
    # F6 foundation first
    out.append(prism_from_form("F6_broad_base", "F6_Foundation", 0.08, -0.85, 0.92, 600, face_irr=0.05))

    # F3 left secondary — two interlocking prisms from subregions of contour
    f3_pts = densify_ring(
        contour_xz(forms["F3_secondary_left"]["contour_bbox_uv"], sil_ext, world_w, world_h, use_bbox=True),
        28,
    )
    xs = sorted(p.x for p in f3_pts)
    xmed = xs[len(xs) // 2]
    out.append(
        make_contour_prism("F3a_Left_Outer", f3_pts, 0.18, -0.42, 0.86, face_irregularity=0.045, seed=41)
    )
    shoulder_pts = [Vector((p.x * 0.55 + xmed * 0.45 + 0.06, 0, p.z * 0.9 + 0.05)) for p in f3_pts]
    out.append(
        make_contour_prism(
            "F3b_Left_Shoulder", densify_ring(shoulder_pts, 20), 0.05, -0.50, 0.84, face_irregularity=0.04, seed=42
        )
    )

    # F2 central foreground slab — front-most, thick angular slab
    out.append(prism_from_form("F2_central_foreground_slab", "F2_Foreground_Slab", 0.42, -0.18, 0.90, 31, face_irr=0.03))
    # F4 mid-ridge
    out.append(prism_from_form("F4_central_upper", "F4_Mid_Ridge", -0.05, -0.62, 0.88, 51, face_irr=0.035))

    # F5 right lower buttress
    out.append(prism_from_form("F5_right_lower", "F5_Right_Lower", -0.15, -0.72, 0.90, 61, face_irr=0.035))

    # F1 dominant rear-right peak — tall leaning mass
    f1 = forms["F1_dominant_rear_right_peak"]
    f1_pts = contour_xz(f1["contour_bbox_uv"], sil_ext, world_w, world_h, use_bbox=True)
    f1_pts = densify_ring(f1_pts, 28)
    # Raise apex vertices before prism by stretching z toward apex
    apex_bb = f1["apex_bbox_uv"]
    ax, az = bb_to_world(apex_bb[0], apex_bb[1], world_w, world_h)
    stretched = []
    for p in f1_pts:
        # Pull upper points toward apex
        t = max(0.0, (p.z - 0.4) / max(az - 0.4, 0.1))
        stretched.append(Vector((p.x * (1 - 0.15 * t) + ax * 0.15 * t, 0, p.z + 0.04 * t)))
    out.append(make_contour_prism("F1_Dominant_Peak", densify_ring(stretched, 32), -0.35, -1.15, 0.82, face_irregularity=0.04, seed=21))

    # Apex cap
    cap_pts = []
    for ang in range(0, 360, 40):
        rad = math.radians(ang)
        r = 0.09 + 0.03 * math.sin(3 * rad)
        cap_pts.append(Vector((ax + r * math.cos(rad), 0, az - 0.02 + 0.06 * math.sin(rad))))
    out.append(make_contour_prism("F1_Apex_Cap", densify_ring(cap_pts, 14), -0.55, -1.20, 0.75, face_irregularity=0.02, seed=22))

    # Outer-right face mass (C4 steep drop)
    ox, oz = bb_to_world(0.9261827284105131, 0.20262172284644195, world_w, world_h)
    outer_pts = []
    for du, dv in ((-0.04, -0.08), (0.02, -0.12), (0.05, -0.02), (0.03, 0.12), (-0.03, 0.14), (-0.06, 0.04)):
        x, z = bb_to_world(0.926 + du, 0.202 + dv, world_w, world_h)
        outer_pts.append(Vector((x, 0, z)))
    out.append(make_contour_prism("F1_Outer_Face", densify_ring(outer_pts, 14), -0.40, -1.00, 0.85, face_irregularity=0.03, seed=23))

    # Inner ridge toward F4
    ix, iz = bb_to_world(0.772540675844806, 0.2253183520599251, world_w, world_h)
    inner_pts = []
    for du, dv in ((-0.06, -0.05), (0.04, -0.08), (0.07, 0.02), (0.02, 0.10), (-0.05, 0.08)):
        x, z = bb_to_world(0.772 + du, 0.225 + dv, world_w, world_h)
        inner_pts.append(Vector((x, 0, z)))
    out.append(make_contour_prism("F1_Inner_Ridge", densify_ring(inner_pts, 14), -0.28, -0.90, 0.86, face_irregularity=0.03, seed=24))

    log(f"formation_objects={len(out)}")
    return out


def densify_ring(pts: list[Vector], target: int) -> list[Vector]:
    if len(pts) >= target:
        return pts
    # Cumulative length parameterisation
    n = len(pts)
    seg = []
    total = 0.0
    for i in range(n):
        d = (pts[(i + 1) % n] - pts[i]).length
        seg.append(d)
        total += d
    if total < 1e-9:
        return pts
    out = []
    step = total / target
    acc = 0.0
    i = 0
    for k in range(target):
        while acc > seg[i] and seg[i] > 0:
            acc -= seg[i]
            i = (i + 1) % n
        t = acc / max(seg[i], 1e-9)
        a, b = pts[i], pts[(i + 1) % n]
        out.append(a.lerp(b, t))
        acc += step
    return out


# ---------------------------------------------------------------------------
# Integrate into one body
# ---------------------------------------------------------------------------

def _manifoldize_object(obj: bpy.types.Object):
    bpy.ops.object.select_all(action="DESELECT")
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj
    bpy.ops.object.mode_set(mode="EDIT")
    bpy.ops.mesh.select_all(action="SELECT")
    bpy.ops.mesh.remove_doubles(threshold=0.0008)
    bpy.ops.mesh.normals_make_consistent(inside=False)
    bpy.ops.mesh.dissolve_degenerate(threshold=0.0001)
    bpy.ops.object.mode_set(mode="OBJECT")


def boolean_union_safe(forms: list[bpy.types.Object]) -> bpy.types.Object:
    """Join all contour masses, then fine voxel-seal into ONE manifold body.

    Coarse remesh that erases geology is banned; this uses a *fine* seal voxel
    only to convert overlapping shells into one continuous rock, then fracture
    planes are re-cut afterward in finalize_mesh.
    """
    if not forms:
        raise RuntimeError("no forms")
    for f in forms:
        _manifoldize_object(f)

    base = forms[0]
    bpy.ops.object.select_all(action="DESELECT")
    for f in forms:
        f.select_set(True)
    bpy.context.view_layer.objects.active = base
    bpy.ops.object.join()
    base = bpy.context.active_object
    base.name = "ROCK_V3"

    # Fine seal remesh — preserve overall volume, then restore planes later
    bpy.ops.object.select_all(action="DESELECT")
    base.select_set(True)
    bpy.context.view_layer.objects.active = base
    bpy.ops.object.modifier_add(type="REMESH")
    mod = base.modifiers[-1]
    mod.mode = "VOXEL"
    mod.voxel_size = 0.018
    if hasattr(mod, "adaptivity"):
        mod.adaptivity = 0.0
    bpy.ops.object.modifier_apply(modifier=mod.name)
    log(f"fine voxel seal applied; verts={len(base.data.vertices)}")
    return base


def carve_crevices(rock: bpy.types.Object, lm: dict):
    """Carve C1–C5 as geometric recesses via vertex displacement (safer than brittle booleans)."""
    world_w = WORLD_W
    world_h = WORLD_H
    crevices = [
        # (u0,v0,u1,v1, y_focus, radius, depth)
        (0.33, 0.45, 0.34, 0.62, -0.05, 0.09, 0.055),  # C1
        (0.67, 0.36, 0.79, 0.30, -0.25, 0.11, 0.07),   # C2
        (0.58, 0.17, 0.68, 0.17, -0.35, 0.08, 0.04),   # C3
        (0.88, 0.05, 0.93, 0.22, -0.55, 0.09, 0.05),   # C4
        (0.44, 0.61, 0.64, 0.61, 0.15, 0.08, 0.035),   # C5
    ]
    bm = bmesh.new()
    bm.from_mesh(rock.data)
    bm.normal_update()
    for u0, v0, u1, v1, yf, radius, depth in crevices:
        x0, z0 = bb_to_world(u0, v0, world_w, world_h)
        x1, z1 = bb_to_world(u1, v1, world_w, world_h)
        # Segment centre + direction in XZ
        c = Vector((0.5 * (x0 + x1), yf, 0.5 * (z0 + z1)))
        tangent = Vector((x1 - x0, 0.0, z1 - z0))
        if tangent.length < 1e-6:
            tangent = Vector((0, 0, 1))
        tangent.normalize()
        # Carve direction: mostly into the mass (toward -radial from rock centre)
        for v in bm.verts:
            # Distance to segment in XZ, and Y proximity
            w = v.co - c
            # Project onto tangent for segment param
            t = w.x * tangent.x + w.z * tangent.z
            closest = c + Vector((tangent.x * t, 0, tangent.z * t))
            closest.y = yf
            d = (v.co - closest).length
            if d > radius * 2.2:
                continue
            fall = math.exp(-(d * d) / (2 * (radius * 0.55) ** 2))
            # Push along -normal and slightly toward -Y (into pocket)
            n = v.normal.normalized() if v.normal.length else Vector((0, -1, 0))
            v.co -= (n * 0.65 + Vector((0, 0.35, 0))) * (depth * fall)
    bm.to_mesh(rock.data)
    bm.free()
    rock.data.update()
    log("crevices carved via displacement")


def soft_silhouette_constrain(
    rock: bpy.types.Object,
    mask: np.ndarray,
    world_w: float,
    world_h: float,
    sil_ext: dict,
    strength=0.35,
):
    """Gently pull front-visible verts toward photo mask boundary in XZ."""
    h, w = mask.shape
    left, right = sil_ext["left"], sil_ext["right"]
    top, bottom = sil_ext["top"], sil_ext["bottom"]

    def world_to_px(co: Vector):
        u_bb = co.x / world_w + 0.5
        v_bb = 1.0 - (co.z / world_h)
        u = left + u_bb * (right - left)
        v = top + v_bb * (bottom - top)
        px = int(np.clip(u * (w - 1), 0, w - 1))
        py = int(np.clip(v * (h - 1), 0, h - 1))
        return px, py

    bm = bmesh.new()
    bm.from_mesh(rock.data)
    bm.normal_update()
    moved = 0
    step = 0.018 * strength
    for v in bm.verts:
        # Front-biased but allow mid-depth verts to contribute to silhouette
        if v.co.y < -0.95:
            continue
        radial = Vector((v.co.x, 0.0, v.co.z - world_h * 0.32))
        if radial.length < 1e-6:
            continue
        radial.normalize()
        px, py = world_to_px(v.co)
        inside = bool(mask[py, px])
        if not inside:
            for _ in range(24):
                v.co -= Vector((radial.x, 0, radial.z)) * step
                px, py = world_to_px(v.co)
                if mask[py, px]:
                    moved += 1
                    break
        else:
            # Grow outward to fill photographic silhouette (front composition)
            for _ in range(28):
                test = v.co + Vector((radial.x, 0, radial.z)) * step
                px, py = world_to_px(test)
                if not mask[py, px]:
                    break
                v.co = test
                moved += 1
    bm.to_mesh(rock.data)
    bm.free()
    rock.data.update()
    log(f"silhouette_constrain_moved≈{moved}")


def restore_fracture_planes(rock: bpy.types.Object, seed: int = 3):
    """Re-imprint large geological planes after fine seal remesh."""
    rng = random.Random(seed)
    bm = bmesh.new()
    bm.from_mesh(rock.data)
    bm.normal_update()
    coords = [v.co.copy() for v in bm.verts]
    cx = sum(c.x for c in coords) / len(coords)
    cy = sum(c.y for c in coords) / len(coords)
    cz = sum(c.z for c in coords) / len(coords)
    planes = [
        (Vector((0.08, 1.0, 0.22)).normalized(), 0.72),   # F2-like front
        (Vector((0.95, 0.2, 0.05)).normalized(), 0.65),   # outer right
        (Vector((-0.85, 0.25, 0.15)).normalized(), 0.6),  # left faces
        (Vector((0.25, 0.15, 0.96)).normalized(), 0.55),  # top facets
        (Vector((-0.2, -0.95, 0.1)).normalized(), 0.5),   # rear
        (Vector((0.55, 0.4, 0.7)).normalized(), 0.58),
        (Vector((-0.4, 0.5, 0.75)).normalized(), 0.55),
        (Vector((0.7, -0.3, 0.4)).normalized(), 0.5),
    ]
    for i, (pn, strength) in enumerate(planes):
        origin = Vector(
            (
                cx + rng.uniform(-0.35, 0.35),
                cy + rng.uniform(-0.4, 0.35),
                cz + rng.uniform(-0.25, 0.35),
            )
        )
        band = rng.uniform(0.10, 0.22)
        for v in bm.verts:
            d = (v.co - origin).dot(pn)
            w = math.exp(-(d * d) / (2 * band * band))
            irreg = 0.9 + 0.1 * abs(noise.noise(Vector((v.co.x * 4, v.co.y * 4, v.co.z * 4 + i))))
            v.co -= pn * (d * strength * w * irreg * 0.7)
    # Mild ridged micro-detail only (keep large form)
    bm.normal_update()
    for v in bm.verts:
        n1 = noise.noise(Vector((v.co.x * 8, v.co.y * 7, v.co.z * 8)))
        n2 = noise.noise(Vector((v.co.x * 18, v.co.y * 17, v.co.z * 18)))
        ridged = (1.0 - abs(n1)) ** 2
        amp = 0.004 + 0.006 * ridged
        if v.normal.length:
            v.co += v.normal.normalized() * (amp * (0.5 * n2 + 0.5 * (ridged - 0.25)))
    bm.to_mesh(rock.data)
    bm.free()
    rock.data.update()


def finalize_mesh(rock: bpy.types.Object):
    """Cleanup, restore fracture planes, identity transform — no coarse remesh."""
    bpy.ops.object.select_all(action="DESELECT")
    rock.select_set(True)
    bpy.context.view_layer.objects.active = rock
    bpy.ops.object.mode_set(mode="EDIT")
    bpy.ops.mesh.select_all(action="SELECT")
    bpy.ops.mesh.remove_doubles(threshold=0.0012)
    bpy.ops.mesh.dissolve_degenerate(threshold=0.0001)
    bpy.ops.mesh.normals_make_consistent(inside=False)
    try:
        bpy.ops.mesh.fill_holes(sides=0)
    except Exception:
        pass
    bpy.ops.object.mode_set(mode="OBJECT")

    restore_fracture_planes(rock)

    for p in rock.data.polygons:
        p.use_smooth = True
    # Keep EdgeSplit as an unapplied viewport/render modifier — applying it
    # previously exploded component counts by duplicating verts.
    if "EdgeSplit" not in rock.modifiers:
        mod = rock.modifiers.new("EdgeSplit", "EDGE_SPLIT")
        mod.split_angle = math.radians(32)

    rock.location = (0, 0, 0)
    rock.rotation_euler = (0, 0, 0)
    rock.scale = (1, 1, 1)
    bpy.ops.object.origin_set(type="ORIGIN_GEOMETRY", center="BOUNDS")
    bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)
    coords = np.array([v.co[:] for v in rock.data.vertices], dtype=np.float64)
    centre = coords.mean(axis=0)
    zmin = coords[:, 2].min()
    for v in rock.data.vertices:
        v.co.x -= centre[0]
        v.co.y -= centre[1]
        v.co.z -= zmin
    rock.data.update()
    rock.name = "ROCK_V3"
    link_exclusive(rock, geo_col())


# ---------------------------------------------------------------------------
# Materials / textures
# ---------------------------------------------------------------------------

def _save_image_bpy(path: Path, arr: np.ndarray, is_color: bool):
    """Save HxW or HxWx3 float array via Blender (no PIL in Blender Python)."""
    if arr.ndim == 2:
        h, w = arr.shape
        rgba = np.zeros((h, w, 4), dtype=np.float32)
        rgba[:, :, 0] = arr
        rgba[:, :, 1] = arr
        rgba[:, :, 2] = arr
        rgba[:, :, 3] = 1.0
    else:
        h, w, _ = arr.shape
        rgba = np.zeros((h, w, 4), dtype=np.float32)
        rgba[:, :, :3] = arr
        rgba[:, :, 3] = 1.0
    # Blender pixels are bottom-up
    rgba = np.flipud(rgba)
    flat = rgba.reshape(-1)
    name = path.stem
    if name in bpy.data.images:
        bpy.data.images.remove(bpy.data.images[name])
    img = bpy.data.images.new(name, width=w, height=h, alpha=True)
    img.pixels.foreach_set(flat.astype(np.float32))
    img.filepath_raw = str(path)
    img.file_format = "PNG"
    if not is_color:
        img.colorspace_settings.name = "Non-Color"
    img.save()
    return path


def generate_texture_maps():
    """Write geological albedo / roughness / height maps with numpy + Blender image I/O."""
    rng = np.random.RandomState(7)
    size = 1024  # 1k keeps Iris Xe / memory comfortable

    fx = np.linspace(0, 1, size, endpoint=False, dtype=np.float64)
    fy = np.linspace(0, 1, size, endpoint=False, dtype=np.float64)
    xx, yy = np.meshgrid(fx, fy)

    def fbm(scales, amps):
        acc = np.zeros((size, size), dtype=np.float64)
        for s, a in zip(scales, amps):
            gw = max(4, int(size / s))
            gh = gw
            grid = rng.rand(gh + 1, gw + 1)
            x = xx * gw
            y = yy * gh
            x0 = np.floor(x).astype(int)
            y0 = np.floor(y).astype(int)
            x1 = np.clip(x0 + 1, 0, gw)
            y1 = np.clip(y0 + 1, 0, gh)
            xs = x - x0
            ys = y - y0
            v00 = grid[y0, x0]
            v10 = grid[y0, x1]
            v01 = grid[y1, x0]
            v11 = grid[y1, x1]
            acc += a * ((v00 * (1 - xs) + v10 * xs) * (1 - ys) + (v01 * (1 - xs) + v11 * xs) * ys)
        return acc

    base = fbm([64, 32, 16, 8, 4], [0.45, 0.25, 0.15, 0.10, 0.05])
    base = (base - base.min()) / (base.max() - base.min() + 1e-9)

    n_pts = 120
    pts = rng.rand(n_pts, 2)
    fracture = np.zeros((size, size), dtype=np.float64)
    step = 256
    for y0 in range(0, size, step):
        y1 = min(size, y0 + step)
        for x0 in range(0, size, step):
            x1 = min(size, x0 + step)
            block = np.stack(
                np.meshgrid(
                    np.linspace(x0 / size, (x1 - 1) / size, x1 - x0),
                    np.linspace(y0 / size, (y1 - 1) / size, y1 - y0),
                    indexing="xy",
                ),
                axis=-1,
            )
            d = np.min(((block[:, :, None, :] - pts[None, None, :, :]) ** 2).sum(-1), axis=-1)
            fracture[y0:y1, x0:x1] = np.sqrt(d)
    fracture = (fracture - fracture.min()) / (fracture.max() - fracture.min() + 1e-9)
    ridges = 1.0 - np.abs(fracture * 2 - 1.0)

    charcoal = np.array([0.045, 0.045, 0.048])
    graphite = np.array([0.09, 0.09, 0.095])
    rust = np.array([0.22, 0.10, 0.055])
    pale = np.array([0.28, 0.28, 0.27])
    t = base * 0.65 + ridges * 0.35
    albedo = charcoal[None, None, :] * (1 - t)[..., None] + graphite[None, None, :] * t[..., None]
    rust_mask = (fbm([48, 24, 12], [0.5, 0.3, 0.2]) > 0.62) & (ridges > 0.55)
    albedo[rust_mask] = albedo[rust_mask] * 0.45 + rust * 0.55
    pale_mask = (fbm([20, 10], [0.6, 0.4]) > 0.78) & (base > 0.55)
    albedo[pale_mask] = albedo[pale_mask] * 0.7 + pale * 0.3
    albedo = np.clip(albedo, 0, 1).astype(np.float32)

    roughness = np.clip(0.82 + 0.12 * base - 0.06 * ridges, 0.72, 0.97).astype(np.float32)
    height = 0.45 * base + 0.55 * ridges
    height = ((height - height.min()) / (height.max() - height.min() + 1e-9)).astype(np.float32)

    albedo_path = TEX / "v3_albedo.png"
    rough_path = TEX / "v3_roughness.png"
    height_path = TEX / "v3_height.png"
    _save_image_bpy(albedo_path, albedo, is_color=True)
    _save_image_bpy(rough_path, roughness, is_color=False)
    _save_image_bpy(height_path, height, is_color=False)
    log(f"textures written {albedo_path.name}, {rough_path.name}, {height_path.name}")
    return albedo_path, rough_path, height_path


def load_mask_array(path: Path) -> np.ndarray:
    """Load silhouette mask via Blender images (no PIL)."""
    img = bpy.data.images.load(str(path))
    w, h = img.size
    pix = np.zeros(w * h * 4, dtype=np.float32)
    img.pixels.foreach_get(pix)
    rgba = pix.reshape(h, w, 4)
    rgba = np.flipud(rgba)  # Blender bottom-up → top-left origin
    return rgba[:, :, 0] > 0.5


def assign_photoreal_material(rock: bpy.types.Object, albedo_path: Path, rough_path: Path, height_path: Path):
    mat = bpy.data.materials.new("MAT_V3_Geological")
    mat.use_nodes = True
    nt = mat.node_tree
    nodes = nt.nodes
    links = nt.links
    nodes.clear()

    out = nodes.new("ShaderNodeOutputMaterial")
    out.location = (800, 0)
    bsdf = nodes.new("ShaderNodeBsdfPrincipled")
    bsdf.location = (500, 0)
    bsdf.inputs["Metallic"].default_value = 0.0
    if "Specular IOR Level" in bsdf.inputs:
        bsdf.inputs["Specular IOR Level"].default_value = 0.18
    elif "Specular" in bsdf.inputs:
        bsdf.inputs["Specular"].default_value = 0.18
    if "Coat Weight" in bsdf.inputs:
        bsdf.inputs["Coat Weight"].default_value = 0.0

    tex_coord = nodes.new("ShaderNodeTexCoord")
    tex_coord.location = (-900, 0)
    mapping = nodes.new("ShaderNodeMapping")
    mapping.location = (-700, 0)
    mapping.inputs["Scale"].default_value = (0.85, 0.85, 0.85)

    def img_node(path, label, non_color=False):
        n = nodes.new("ShaderNodeTexImage")
        n.location = (-450, 200 if "albedo" in label.lower() else (-50 if "rough" in label.lower() else -300))
        img = bpy.data.images.load(str(path))
        img.colorspace_settings.name = "Non-Color" if non_color else "sRGB"
        n.image = img
        n.label = label
        return n

    alb = img_node(albedo_path, "albedo", non_color=False)
    alb.location = (-450, 250)
    rough = img_node(rough_path, "roughness", non_color=True)
    rough.location = (-450, 0)
    height = img_node(height_path, "height", non_color=True)
    height.location = (-450, -250)

    # Photo projection for front faces
    ref_img = bpy.data.images.load(str(REF))
    ref_img.colorspace_settings.name = "sRGB"
    photo = nodes.new("ShaderNodeTexImage")
    photo.image = ref_img
    photo.label = "photo_ref"
    photo.location = (-450, 500)

    bump = nodes.new("ShaderNodeBump")
    bump.location = (200, -200)
    bump.inputs["Strength"].default_value = 0.45
    bump.inputs["Distance"].default_value = 0.08

    # Mix photo (front) with procedural albedo
    try:
        mix = nodes.new("ShaderNodeMix")
        mix.data_type = "RGBA"
        mix_factor = mix.inputs["Factor"]
        mix_a = mix.inputs["A"]
        mix_b = mix.inputs["B"]
        mix_out = mix.outputs["Result"]
    except Exception:
        mix = nodes.new("ShaderNodeMixRGB")
        mix.blend_type = "MIX"
        mix_factor = mix.inputs["Fac"]
        mix_a = mix.inputs["Color1"]
        mix_b = mix.inputs["Color2"]
        mix_out = mix.outputs["Color"]
    mix.location = (200, 200)
    # Prefer procedural geology; photo is a front hint only (avoids projected stretch artefacts)
    mix_factor.default_value = 0.28

    lw = nodes.new("ShaderNodeLayerWeight")
    lw.location = (-100, 280)
    lw.inputs["Blend"].default_value = 0.55

    links.new(tex_coord.outputs["Object"], mapping.inputs["Vector"])
    links.new(mapping.outputs["Vector"], alb.inputs["Vector"])
    links.new(mapping.outputs["Vector"], rough.inputs["Vector"])
    links.new(mapping.outputs["Vector"], height.inputs["Vector"])

    uv = nodes.new("ShaderNodeUVMap")
    uv.uv_map = "UVMap"
    uv.location = (-700, 550)
    links.new(uv.outputs["UV"], photo.inputs["Vector"])

    links.new(alb.outputs["Color"], mix_b)
    links.new(photo.outputs["Color"], mix_a)
    links.new(lw.outputs["Facing"], mix_factor)
    links.new(mix_out, bsdf.inputs["Base Color"])
    links.new(rough.outputs["Color"], bsdf.inputs["Roughness"])
    links.new(height.outputs["Color"], bump.inputs["Height"])
    links.new(bump.outputs["Normal"], bsdf.inputs["Normal"])
    links.new(bsdf.outputs["BSDF"], out.inputs["Surface"])

    if rock.data.materials:
        rock.data.materials[0] = mat
    else:
        rock.data.materials.append(mat)

    # UV unwrap
    bpy.ops.object.select_all(action="DESELECT")
    rock.select_set(True)
    bpy.context.view_layer.objects.active = rock
    bpy.ops.object.mode_set(mode="EDIT")
    bpy.ops.mesh.select_all(action="SELECT")
    bpy.ops.uv.smart_project(angle_limit=math.radians(66), island_margin=0.02)
    bpy.ops.object.mode_set(mode="OBJECT")

    # Additional UV project from front camera for photo map — store as second UV
    # Create UVMap_Photo and project
    if "UVMap_Photo" not in rock.data.uv_layers:
        rock.data.uv_layers.new(name="UVMap_Photo")
    rock.data.uv_layers["UVMap_Photo"].active = True
    # Manual XZ → UV projection matching CAM (with X mirror of camera: u = 0.5 - x/W)
    for loop in rock.data.loops:
        vi = loop.vertex_index
        co = rock.data.vertices[vi].co
        # Camera right = −X, so image u increases with −X
        u = 0.5 - (co.x / WORLD_W)
        v = co.z / max(WORLD_H, 1e-6)
        rock.data.uv_layers["UVMap_Photo"].data[loop.index].uv = (u, v)
    rock.data.uv_layers["UVMap"].active = True

    # Point photo node to UVMap_Photo
    uv.uv_map = "UVMap_Photo"
    log("material MAT_V3_Geological assigned")


# ---------------------------------------------------------------------------
# Camera / render / validate
# ---------------------------------------------------------------------------

def ensure_front_camera(rock):
    coords = np.array([v.co[:] for v in rock.data.vertices])
    span_x = float(coords[:, 0].max() - coords[:, 0].min())
    span_z = float(coords[:, 2].max() - coords[:, 2].min())
    span_y = float(coords[:, 1].max() - coords[:, 1].min())
    cx = float(coords[:, 0].mean())
    cy = float(coords[:, 1].mean())
    cz = float(coords[:, 2].mean())

    cam_data = bpy.data.cameras.get("CAM_Front_Ortho") or bpy.data.cameras.new("CAM_Front_Ortho")
    cam_data.type = "ORTHO"
    cam_data.ortho_scale = max(span_x, span_z * (1024.0 / 607.0)) * 1.08
    cam = bpy.data.objects.get("CAM_Front_Ortho")
    if cam is None:
        cam = bpy.data.objects.new("CAM_Front_Ortho", cam_data)
        bpy.context.scene.collection.objects.link(cam)
    else:
        cam.data = cam_data
    cam.location = (cx, cy + max(2.5, span_y + 1.5), cz)
    cam.rotation_euler = (math.radians(90), 0, math.radians(180))
    look = cam.matrix_world.to_quaternion() @ Vector((0, 0, -1))
    log(f"CAM_Front_Ortho look={tuple(round(c,3) for c in look)} ortho={cam_data.ortho_scale:.3f}")
    return cam, (span_x, span_y, span_z), (cx, cy, cz)


def make_review_cameras(centre, spans):
    cx, cy, cz = centre
    sx, sy, sz = spans
    dist = max(sx, sy, sz) * 1.8 + 1.2
    cams = {}

    def place(name, loc, ortho=True, scale=None, track=True):
        if ortho:
            cd = bpy.data.cameras.get(name) or bpy.data.cameras.new(name)
            cd.type = "ORTHO"
            cd.ortho_scale = scale or max(sx, sz) * 1.2
        else:
            cd = bpy.data.cameras.get(name) or bpy.data.cameras.new(name)
            cd.type = "PERSP"
            cd.lens = 50
        obj = bpy.data.objects.get(name)
        if obj is None:
            obj = bpy.data.objects.new(name, cd)
            bpy.context.scene.collection.objects.link(obj)
        else:
            obj.data = cd
        obj.location = loc
        if track:
            direction = Vector(centre) - Vector(loc)
            obj.rotation_euler = direction.to_track_quat("-Z", "Y").to_euler()
        cams[name] = obj
        return obj

    place("CAM_Rear_Ortho", (cx, cy - dist, cz), True, max(sx, sz) * 1.15)
    place("CAM_Left_Ortho", (cx - dist, cy, cz), True, max(sy, sz) * 1.15)
    place("CAM_Right_Ortho", (cx + dist, cy, cz), True, max(sy, sz) * 1.15)
    place("CAM_Top_Ortho", (cx, cy, cz + dist), True, max(sx, sy) * 1.15)
    place("CAM_ThreeQuarter_A", (cx + dist * 0.75, cy + dist * 0.85, cz + dist * 0.45), False)
    place("CAM_ThreeQuarter_B", (cx - dist * 0.7, cy + dist * 0.8, cz + dist * 0.35), False)
    place("CAM_Hero", (cx + dist * 0.55, cy + dist * 0.95, cz + dist * 0.38), False)
    place("CAM_Closeup", (cx + 0.15, cy + 1.1, cz + 0.55), False)
    return cams


def render_cam(cam, path: Path, res=(1024, 607)):
    sc = bpy.context.scene
    sc.camera = cam
    sc.render.resolution_x, sc.render.resolution_y = res
    sc.render.filepath = str(path)
    bpy.ops.render.render(write_still=True)
    log(f"render {path.name}")


def render_turntable(rock, centre, spans, frames=36):
    cx, cy, cz = centre
    dist = max(spans) * 1.7 + 1.0
    cd = bpy.data.cameras.new("CAM_Turntable")
    cd.type = "PERSP"
    cd.lens = 55
    cam = bpy.data.objects.new("CAM_Turntable", cd)
    bpy.context.scene.collection.objects.link(cam)
    out_dir = REVIEW / "turntable"
    out_dir.mkdir(exist_ok=True)
    for i in range(frames):
        ang = 2 * math.pi * i / frames
        cam.location = (
            cx + dist * math.sin(ang),
            cy + dist * math.cos(ang),
            cz + dist * 0.28,
        )
        direction = Vector(centre) - cam.location
        cam.rotation_euler = direction.to_track_quat("-Z", "Y").to_euler()
        render_cam(cam, out_dir / f"frame_{i:03d}.png", res=(768, 456))
    # Stitch contact sheet via system Python (PIL not in Blender)
    sheet_py = (
        "from PIL import Image; from pathlib import Path\n"
        f"out_dir=Path(r'{out_dir}'); sheet_path=Path(r'{REVIEW / 'turntable_sheet.png'}')\n"
        "cols=rows=6; cw,ch=256,152\n"
        "sheet=Image.new('RGB',(cols*cw,rows*ch),(10,10,12))\n"
        "for i in range(36):\n"
        " im=Image.open(out_dir/f'frame_{i:03d}.png').convert('RGB').resize((cw,ch));\n"
        " sheet.paste(im,((i%cols)*cw,(i//cols)*ch))\n"
        "sheet.save(sheet_path)\n"
        "print('sheet_ok')\n"
    )
    try:
        r = subprocess.run(["python", "-c", sheet_py], capture_output=True, text=True, timeout=120)
        log(f"turntable sheet: {r.stdout.strip()} {r.stderr.strip()}")
    except Exception as e:
        log(f"turntable sheet failed: {e}")


def topology_report(rock) -> dict:
    bm = bmesh.new()
    bm.from_mesh(rock.data)
    bm.verts.ensure_lookup_table()
    bm.edges.ensure_lookup_table()
    bm.faces.ensure_lookup_table()
    non_manifold = sum(1 for e in bm.edges if not e.is_manifold)
    # Components via flood
    visited = set()
    comps = 0
    for v in bm.verts:
        if v.index in visited:
            continue
        comps += 1
        stack = [v]
        visited.add(v.index)
        while stack:
            cur = stack.pop()
            for e in cur.link_edges:
                ov = e.other_vert(cur)
                if ov.index not in visited:
                    visited.add(ov.index)
                    stack.append(ov)
    zero_area = sum(1 for f in bm.faces if f.calc_area() < 1e-12)
    coords = np.array([v.co[:] for v in bm.verts])
    dims = coords.max(0) - coords.min(0)
    # Sharp edge ratio
    sharp = 0
    soft = 0
    for e in bm.edges:
        if len(e.link_faces) != 2:
            continue
        a = e.link_faces[0].normal.angle(e.link_faces[1].normal)
        if a > math.radians(35):
            sharp += 1
        if a < math.radians(15):
            soft += 1
    total_e = max(sharp + soft, 1)
    bm.free()
    return {
        "vertices": len(rock.data.vertices),
        "polygons": len(rock.data.polygons),
        "edges": len(rock.data.edges),
        "non_manifold_edges": non_manifold,
        "disconnected_components": comps,
        "zero_area_faces": zero_area,
        "dimensions_xyz": [float(dims[0]), float(dims[1]), float(dims[2])],
        "sharp_edge_ratio": sharp / total_e,
        "soft_edge_ratio": soft / total_e,
        "location": list(rock.location),
        "rotation_euler": list(rock.rotation_euler),
        "scale": list(rock.scale),
    }


def export_glb(rock):
    bpy.ops.object.select_all(action="DESELECT")
    rock.select_set(True)
    bpy.context.view_layer.objects.active = rock
    # Duplicate for browser optimisation
    bpy.ops.object.duplicate()
    opt = bpy.context.active_object
    opt.name = "ROCK_V3_Browser"
    # Apply visual modifiers on the browser copy only, then decimate
    for m in list(opt.modifiers):
        try:
            bpy.ops.object.modifier_apply(modifier=m.name)
        except Exception:
            opt.modifiers.remove(m)
    mod = opt.modifiers.new("Decimate", "DECIMATE")
    mod.ratio = 0.40
    bpy.ops.object.modifier_apply(modifier=mod.name)
    bpy.ops.export_scene.gltf(
        filepath=str(GLB),
        use_selection=True,
        export_format="GLB",
        export_apply=True,
        export_image_format="AUTO",
        export_texcoords=True,
        export_normals=True,
        export_materials="EXPORT",
    )
    # Remove browser copy from scene (keep high-res ROCK_V3)
    bpy.data.objects.remove(opt, do_unlink=True)
    log(f"exported {GLB} size={GLB.stat().st_size if GLB.is_file() else 0}")


def silhouette_compare():
    front = REVIEW / "front.png"
    if not COMPARE_HELPER.is_file() or not MASK_PNG.is_file():
        log("silhouette compare skipped (helper or mask missing)")
        return {}
    # LR copy for scoring ONLY — do not overwrite front.png. Use system Python (PIL).
    lr_path = REVIEW / "front_LR_for_score_only.png"
    py = None
    for cand in ("python", "py"):
        try:
            r = subprocess.run([cand, "-c", "import PIL; print('ok')"], capture_output=True, text=True, timeout=20)
            if r.returncode == 0:
                py = cand
                break
        except Exception:
            pass
    if py is None:
        log("silhouette compare skipped (system Python+PIL unavailable)")
        return {}
    flip_script = (
        "from PIL import Image; "
        f"Image.open(r'{front}').convert('RGB').transpose(Image.Transpose.FLIP_LEFT_RIGHT)"
        f".save(r'{lr_path}')"
    )
    subprocess.run([py, "-c", flip_script], check=False)
    out_json = REVIEW / "silhouette_metrics.json"
    cmd = [
        py,
        str(COMPARE_HELPER),
        str(lr_path),
        str(REF),
        str(MASK_PNG),
        str(REVIEW / "silhouette_overlay.png"),
        str(REVIEW / "silhouette_side_by_side.png"),
        str(REVIEW / "silhouette_contour_diff.png"),
        str(REVIEW / "silhouette_ref.png"),
        str(REVIEW / "silhouette_model_LR.png"),
        str(out_json),
    ]
    try:
        subprocess.run(cmd, check=False)
    except Exception as e:
        log(f"compare helper failed: {e}")
    if out_json.is_file():
        return json.loads(out_json.read_text(encoding="utf-8"))
    return {}


def write_reports(topo: dict, sil: dict, t0: float):
    mat_report = {
        "material": "MAT_V3_Geological",
        "albedo": str(TEX / "v3_albedo.png"),
        "roughness": str(TEX / "v3_roughness.png"),
        "height": str(TEX / "v3_height.png"),
        "photo_projection": "UVMap_Photo from object XZ (CAM right=−X accounted)",
        "metallic": 0.0,
        "style": "matte charcoal basalt with muted copper inclusions; no gold/glow",
        "texture_resolution": "1024² procedural + 1024×607 photo",
    }
    (REVIEW / "geometry_topology_report.json").write_text(json.dumps(topo, indent=2), encoding="utf-8")
    (REVIEW / "material_texture_report.json").write_text(json.dumps(mat_report, indent=2), encoding="utf-8")

    glb_size = GLB.stat().st_size if GLB.is_file() else 0
    md = []
    md.append("# Dent Rock V3 — Review Package")
    md.append("")
    md.append("**Status:** awaiting founder visual approval")
    md.append("**External image-to-3D:** not used (no Tripo / Meshy / Rodin / uploads)")
    md.append(f"**Build time:** {time.time() - t0:.1f}s")
    md.append("")
    md.append("## Deliverables")
    md.append("")
    md.append(f"- Blender: `web-preview/modeling/Dent_Rock_V3_Development.blend`")
    md.append(f"- GLB: `web-preview/modeling/exports/Dent_Rock_V3_Visual.glb` ({glb_size} bytes)")
    md.append("- Review folder: `web-preview/modeling/v3_review/`")
    md.append("")
    md.append("## Geometry")
    md.append("")
    md.append(f"- Vertices: {topo.get('vertices')}")
    md.append(f"- Polygons: {topo.get('polygons')}")
    md.append(f"- Non-manifold edges: {topo.get('non_manifold_edges')}")
    md.append(f"- Components: {topo.get('disconnected_components')}")
    md.append(f"- Zero-area faces: {topo.get('zero_area_faces')}")
    md.append(f"- Dimensions XYZ: {topo.get('dimensions_xyz')}")
    md.append(f"- Sharp-edge ratio: {topo.get('sharp_edge_ratio')}")
    md.append(f"- Soft-edge ratio: {topo.get('soft_edge_ratio')}")
    md.append(f"- Transform: loc={topo.get('location')} rot={topo.get('rotation_euler')} scale={topo.get('scale')}")
    md.append("")
    md.append("## Front silhouette")
    md.append("")
    md.append("- TRUE front render: `front.png` (CAM_Front_Ortho — **not** LR-overwritten)")
    md.append("- Score-only LR: `front_LR_for_score_only.png`")
    if sil:
        md.append(f"- Metrics: `{json.dumps(sil)}`")
    else:
        md.append("- Metrics: see `silhouette_metrics.json` if present")
    md.append("- Numerical IoU is informative, not approval.")
    md.append("")
    md.append("## Authored continuation")
    md.append("")
    md.append("Rear, underside, and far-side returns are **authored geological continuation**, not photographically verified reconstruction.")
    md.append("")
    md.append("## Materials")
    md.append("")
    md.append(json.dumps(mat_report, indent=2))
    md.append("")
    md.append("## Renders")
    md.append("")
    for name in (
        "front.png",
        "rear.png",
        "left.png",
        "right.png",
        "top.png",
        "three_quarter_a.png",
        "three_quarter_b.png",
        "hero.png",
        "closeup_surface.png",
        "turntable_sheet.png",
        "silhouette_overlay.png",
    ):
        md.append(f"- `{name}`")
    md.append("")
    md.append("## Engineering protection")
    md.append("")
    md.append("V1–V2.5 untouched. No density asset. No physics / PostgreSQL / DENTSNP1 / Railway / commit.")
    md.append("")
    md.append("**Stop for founder visual approval before any Dent physics connection.**")
    (REVIEW / "V3_REVIEW_REPORT.md").write_text("\n".join(md), encoding="utf-8")
    log("V3_REVIEW_REPORT.md written")


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    t0 = time.time()
    assert_preserved()
    if not REF.is_file():
        raise SystemExit(f"missing reference: {REF}")
    if not LANDMARKS.is_file():
        raise SystemExit(f"missing landmarks: {LANDMARKS}")

    lm = json.loads(LANDMARKS.read_text(encoding="utf-8"))
    setup_scene()

    forms = build_formations(lm)
    rock = boolean_union_safe(forms)
    carve_crevices(rock, lm)

    # Silhouette soft constrain from NPZ rock mask or PNG
    mask = None
    if NPZ.is_file():
        data = np.load(NPZ)
        if "rock" in data:
            mask = np.asarray(data["rock"], dtype=bool)
        elif "mask" in data:
            mask = np.asarray(data["mask"], dtype=bool)
    if mask is None and MASK_PNG.is_file():
        mask = load_mask_array(MASK_PNG)
    if mask is not None:
        soft_silhouette_constrain(
            rock, mask, WORLD_W, WORLD_H, lm["silhouette_extents_uv"], strength=0.55
        )
        soft_silhouette_constrain(
            rock, mask, WORLD_W, WORLD_H, lm["silhouette_extents_uv"], strength=0.35
        )

    finalize_mesh(rock)

    albedo_path, rough_path, height_path = generate_texture_maps()
    assign_photoreal_material(rock, albedo_path, rough_path, height_path)

    cam_front, spans, centre = ensure_front_camera(rock)
    # Recompute centre after finalize
    coords = np.array([v.co[:] for v in rock.data.vertices])
    centre = (
        float(coords[:, 0].mean()),
        float(coords[:, 1].mean()),
        float(coords[:, 2].mean()),
    )
    spans = (
        float(np.ptp(coords[:, 0])),
        float(np.ptp(coords[:, 1])),
        float(np.ptp(coords[:, 2])),
    )
    cam_front, spans, _ = ensure_front_camera(rock)
    cams = make_review_cameras(centre, spans)

    # Renders
    render_cam(cam_front, REVIEW / "front.png")
    render_cam(cams["CAM_Rear_Ortho"], REVIEW / "rear.png")
    render_cam(cams["CAM_Left_Ortho"], REVIEW / "left.png")
    render_cam(cams["CAM_Right_Ortho"], REVIEW / "right.png")
    render_cam(cams["CAM_Top_Ortho"], REVIEW / "top.png")
    render_cam(cams["CAM_ThreeQuarter_A"], REVIEW / "three_quarter_a.png", res=(1024, 768))
    render_cam(cams["CAM_ThreeQuarter_B"], REVIEW / "three_quarter_b.png", res=(1024, 768))
    render_cam(cams["CAM_Hero"], REVIEW / "hero.png", res=(1280, 800))
    render_cam(cams["CAM_Closeup"], REVIEW / "closeup_surface.png", res=(1024, 768))
    render_turntable(rock, centre, spans, frames=36)

    topo = topology_report(rock)
    export_glb(rock)

    bpy.ops.wm.save_as_mainfile(filepath=str(OUT_BLEND))
    log(f"saved {OUT_BLEND}")

    sil = silhouette_compare()
    write_reports(topo, sil, t0)

    # Git status (report only — no commit)
    try:
        r = subprocess.run(
            ["git", "status", "--short"],
            cwd=str(ROOT.parents[1]),
            capture_output=True,
            text=True,
            timeout=30,
        )
        (REVIEW / "git_status_snapshot.txt").write_text(r.stdout + "\n" + r.stderr, encoding="utf-8")
    except Exception as e:
        log(f"git status skipped: {e}")

    log("DONE — stop for founder visual approval")


if __name__ == "__main__":
    main()
