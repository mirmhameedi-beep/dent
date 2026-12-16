#!/usr/bin/env python3
"""Dent Rock V2.1 — silhouette-locked geometry correction.

Preserves V2 artifacts. Writes:
  Dent_Rock_V2_1_Development.blend
  exports/Dent_Rock_V2_1_Visual.glb
  v2_1_review/*

Run:
  "C:\\Program Files\\Blender Foundation\\Blender 5.3\\blender.exe" --background --python build_v2_1_rock.py
"""
from __future__ import annotations

import json
import math
import subprocess
import sys
from pathlib import Path

import bpy
import bmesh
from mathutils import Vector, noise

ROOT = Path(__file__).resolve().parent
PREVIEW = ROOT.parent
REF = PREVIEW / "references" / "approved-rock-reference.png"
SRC_BLEND = ROOT / "Dent_Rock_Sculpt.blend"
OUT_BLEND = ROOT / "Dent_Rock_V2_1_Development.blend"
NPZ = ROOT / "v2_build" / "silhouette_data.npz"
REVIEW = ROOT / "v2_1_review"
EXPORT = ROOT / "exports"
GLB = EXPORT / "Dent_Rock_V2_1_Visual.glb"

# Must NOT touch V2 paths:
# Dent_Rock_V2_Development.blend / Dent_Rock_V2_Visual.glb / v2_review/


def log(msg: str) -> None:
    print(f"[v2.1] {msg}", flush=True)


def load_npz():
    import numpy as np

    return np.load(NPZ, allow_pickle=False)


def clear_workspace() -> None:
    if SRC_BLEND.is_file():
        bpy.ops.wm.open_mainfile(filepath=str(SRC_BLEND))
    else:
        bpy.ops.wm.read_factory_settings(use_empty=True)

    for name in list(bpy.data.objects.keys()):
        if name.startswith("ROCK_V2"):
            bpy.data.objects.remove(bpy.data.objects[name], do_unlink=True)

    scene = bpy.context.scene
    scene.render.engine = "BLENDER_EEVEE"
    scene.render.resolution_x = 1600
    scene.render.resolution_y = 900
    scene.render.resolution_percentage = 70
    if hasattr(scene.eevee, "taa_render_samples"):
        scene.eevee.taa_render_samples = 32


def geo_col() -> bpy.types.Collection:
    col = bpy.data.collections.get("02_Geometry")
    if col is None:
        col = bpy.data.collections.new("02_Geometry")
        bpy.context.scene.collection.children.link(col)
    return col


def link_exclusive(obj: bpy.types.Object, col: bpy.types.Collection) -> None:
    for c in list(obj.users_collection):
        c.objects.unlink(obj)
    col.objects.link(obj)


def hide_plates(hide: bool = True) -> None:
    for name in ("REF_Front_RenderPlate", "REF_Front_Approved_Rock", "GUIDE_Ground_Plane"):
        o = bpy.data.objects.get(name)
        if o:
            o.hide_render = hide


def setup_lighting() -> None:
    world = bpy.context.scene.world
    if world and world.node_tree:
        for n in world.node_tree.nodes:
            if n.type == "BACKGROUND":
                n.inputs[0].default_value = (0.012, 0.012, 0.014, 1.0)
                n.inputs[1].default_value = 0.55
    # Soft key for clay form reading
    for name, loc, energy, size in (
        ("V21_Key", (2.4, -3.2, 3.6), 250, 2.2),
        ("V21_Fill", (-3.0, -1.5, 2.0), 60, 3.5),
        ("V21_Rim", (0.5, 3.5, 2.2), 90, 2.0),
    ):
        if bpy.data.objects.get(name):
            continue
        light_data = bpy.data.lights.new(name=name, type="AREA")
        light_data.energy = energy
        light_data.size = size
        light_obj = bpy.data.objects.new(name, light_data)
        light_obj.location = loc
        bpy.context.scene.collection.objects.link(light_obj)
        # Aim roughly at origin
        direction = Vector((0, 0, 0.4)) - Vector(loc)
        light_obj.rotation_euler = direction.to_track_quat("-Z", "Y").to_euler()


def build_silhouette_locked_solid(data) -> bpy.types.Object:
    """Occupancy-column solid: front orthographic silhouette == photo mask.

    Classic greedy voxel faces — manifold by construction. No voxel remesh.
    Depth varies for interlocking formation character; XZ stays on the mask grid.
    """
    import numpy as np

    rock = np.asarray(data["rock"], dtype=bool)
    height = np.asarray(data["height"], dtype=np.float32)
    lum = np.asarray(data["lum"], dtype=np.float32)
    bbox = [int(v) for v in np.asarray(data["bbox"], dtype=np.int32)]
    world_w = float(data["world_w"])
    world_h = float(data["world_h"])
    peak_rel_x = float(data["peak_rel_x"])
    xmin, ymin, xmax, ymax = bbox
    bw = xmax - xmin + 1
    bh = ymax - ymin + 1

    # Grid resolution — high enough to keep jagged teeth
    target_w = 140
    zy = max(1, bh // max(40, int(round(target_w * bh / bw))))
    zx = max(1, bw // target_w)
    res_z = bh // zy
    res_x = bw // zx

    crop = rock[ymin : ymax + 1, xmin : xmax + 1]
    crop_h = height[ymin : ymax + 1, xmin : xmax + 1]
    crop_l = lum[ymin : ymax + 1, xmin : xmax + 1]

    mask = np.zeros((res_z, res_x), dtype=bool)
    hmap = np.zeros((res_z, res_x), dtype=np.float32)
    lmap = np.zeros((res_z, res_x), dtype=np.float32)
    for iz in range(res_z):
        for ix in range(res_x):
            block = crop[iz * zy : (iz + 1) * zy, ix * zx : (ix + 1) * zx]
            hb = crop_h[iz * zy : (iz + 1) * zy, ix * zx : (ix + 1) * zx]
            lb = crop_l[iz * zy : (iz + 1) * zy, ix * zx : (ix + 1) * zx]
            frac = float(block.mean()) if block.size else 0.0
            if frac >= 0.28:
                mask[iz, ix] = True
                if block.any():
                    hmap[iz, ix] = float(hb[block].mean())
                    lmap[iz, ix] = float(lb[block].mean())
                else:
                    hmap[iz, ix] = 0.2
                    lmap[iz, ix] = 0.15

    log(f"grid {res_x}x{res_z} mask_fill={mask.mean():.3f} peak_rel_x={peak_rel_x:.3f}")

    # Cell corner coordinates in XZ (iz=0 is image top → high world Z)
    x_edges = np.linspace(-0.5 * world_w, 0.5 * world_w, res_x + 1)
    z_edges = np.linspace(world_h, 0.0, res_z + 1)
    cell_wx = world_w / res_x
    cell_wz = world_h / res_z
    xs = 0.5 * (x_edges[:-1] + x_edges[1:])
    zs = 0.5 * (z_edges[:-1] + z_edges[1:])

    # Per-cell front/back Y
    y_front = np.zeros((res_z, res_x), dtype=np.float32)
    y_back = np.zeros((res_z, res_x), dtype=np.float32)
    for iz in range(res_z):
        for ix in range(res_x):
            if not mask[iz, ix]:
                continue
            u = (ix + 0.5) / res_x
            v = (iz + 0.5) / res_z
            h = float(hmap[iz, ix])
            L = float(lmap[iz, ix])
            lean = 1.0 + 0.9 * max(0.0, (u - 0.48) / 0.52)
            left_mass = 1.0 + 0.3 * max(0.0, (0.42 - u) / 0.42)
            mid = 1.0 + 0.35 * math.exp(-((v - 0.55) ** 2) / 0.12)
            depth = max(0.22, min(1.6, (0.28 + 0.95 * h) * lean * left_mass * mid))
            crevice = max(0.0, 0.20 - L) * 2.8
            n1 = noise.noise(Vector((float(xs[ix]) * 3.1, float(zs[iz]) * 2.7, 0.4)))
            n2 = noise.noise(Vector((float(xs[ix]) * 7.2, float(zs[iz]) * 6.5, 1.9)))
            facet = 0.03 * math.copysign(1.0, n1) * (0.4 + abs(n2))
            yf = 0.10 + 0.05 * abs(n2) + facet - 0.13 * crevice
            if u > 0.58 and v < 0.42:
                yf -= 0.05 + 0.08 * (u - 0.58)
            n3 = noise.noise(Vector((float(xs[ix]) * 2.2 + 5.0, float(zs[iz]) * 2.0, 3.3)))
            yb = -depth + 0.08 * n3 - 0.04 * max(0.0, u - 0.5)
            y_front[iz, ix] = yf
            y_back[iz, ix] = yb

    def occupied(iz, ix):
        return 0 <= iz < res_z and 0 <= ix < res_x and bool(mask[iz, ix])

    bm = bmesh.new()
    # Shared corner vertex cache: (ix_e, iz_e, y_key) — use front/back planes separately
    # For greedy faces we create unique verts per face corner (remove_doubles later).

    def add_quad(corners):
        """corners: list of 4 (x,y,z) CCW outward."""
        vs = [bm.verts.new(c) for c in corners]
        try:
            bm.faces.new(vs)
        except ValueError:
            try:
                bm.faces.new(vs[:3])
                bm.faces.new([vs[0], vs[2], vs[3]])
            except ValueError:
                pass

    for iz in range(res_z):
        for ix in range(res_x):
            if not mask[iz, ix]:
                continue
            x0, x1 = float(x_edges[ix]), float(x_edges[ix + 1])
            z0, z1 = float(z_edges[iz]), float(z_edges[iz + 1])  # z0 > z1 (top→bottom)
            yf = float(y_front[iz, ix])
            yb = float(y_back[iz, ix])

            # Front face (+Y)
            add_quad([(x0, yf, z0), (x1, yf, z0), (x1, yf, z1), (x0, yf, z1)])
            # Back face (-Y)
            add_quad([(x0, yb, z0), (x0, yb, z1), (x1, yb, z1), (x1, yb, z0)])

            # +X wall (exterior) or depth-step walls (interior, keep watertight)
            if not occupied(iz, ix + 1):
                add_quad([(x1, yf, z0), (x1, yb, z0), (x1, yb, z1), (x1, yf, z1)])
            else:
                yf2 = float(y_front[iz, ix + 1])
                yb2 = float(y_back[iz, ix + 1])
                if abs(yf2 - yf) > 1e-5:
                    add_quad([(x1, yf, z0), (x1, yf, z1), (x1, yf2, z1), (x1, yf2, z0)])
                if abs(yb2 - yb) > 1e-5:
                    add_quad([(x1, yb, z0), (x1, yb2, z0), (x1, yb2, z1), (x1, yb, z1)])
            # -X exterior only (interior handled from neighbor +X)
            if not occupied(iz, ix - 1):
                add_quad([(x0, yf, z0), (x0, yf, z1), (x0, yb, z1), (x0, yb, z0)])
            # +iz (lower Z) wall
            if not occupied(iz + 1, ix):
                add_quad([(x0, yf, z1), (x1, yf, z1), (x1, yb, z1), (x0, yb, z1)])
            else:
                yf2 = float(y_front[iz + 1, ix])
                yb2 = float(y_back[iz + 1, ix])
                if abs(yf2 - yf) > 1e-5:
                    add_quad([(x0, yf, z1), (x0, yf2, z1), (x1, yf2, z1), (x1, yf, z1)])
                if abs(yb2 - yb) > 1e-5:
                    add_quad([(x0, yb, z1), (x1, yb, z1), (x1, yb2, z1), (x0, yb2, z1)])
            # -iz exterior only
            if not occupied(iz - 1, ix):
                add_quad([(x0, yf, z0), (x0, yb, z0), (x1, yb, z0), (x1, yf, z0)])

    mesh = bpy.data.meshes.new("ROCK_V2_1_Mesh")
    bm.to_mesh(mesh)
    bm.free()
    obj = bpy.data.objects.new("ROCK_V2_1", mesh)
    link_exclusive(obj, geo_col())

    bpy.context.view_layer.objects.active = obj
    obj.select_set(True)
    bpy.ops.object.mode_set(mode="EDIT")
    bpy.ops.mesh.select_all(action="SELECT")
    bpy.ops.mesh.remove_doubles(threshold=0.00035)
    bpy.ops.mesh.normals_make_consistent(inside=False)
    bpy.ops.object.mode_set(mode="OBJECT")

    obj["v21_world_w"] = world_w
    obj["v21_world_h"] = world_h
    log(f"sil-locked verts={len(obj.data.vertices)} faces={len(obj.data.polygons)}")
    return obj, mask, (xs, zs, world_w, world_h, cell_wx, cell_wz)


def geological_detail_silhouette_safe(obj, data, grid_meta) -> None:
    """Deepen recesses / sharpen fractures without expanding front silhouette."""
    import numpy as np

    xs, zs, world_w, world_h, cell_wx, cell_wz = grid_meta
    rock = np.asarray(data["rock"], dtype=bool)
    height = np.asarray(data["height"], dtype=np.float32)
    lum = np.asarray(data["lum"], dtype=np.float32)
    bbox = [int(v) for v in np.asarray(data["bbox"], dtype=np.int32)]
    xmin, ymin, xmax, ymax = bbox
    bw = xmax - xmin + 1
    bh = ymax - ymin + 1

    # Build a fine lookup for inside-mask tests
    def inside_mask(x, z) -> bool:
        u = x / world_w + 0.5
        v = 1.0 - (z / max(world_h, 1e-6))
        if u < 0.0 or u > 1.0 or v < 0.0 or v > 1.0:
            return False
        px = int(xmin + u * (bw - 1))
        py = int(ymin + v * (bh - 1))
        px = min(max(px, xmin), xmax)
        py = min(max(py, ymin), ymax)
        return bool(rock[py, px])

    def sample_photo(x, z):
        u = x / world_w + 0.5
        vv = 1.0 - (z / max(world_h, 1e-6))
        px = int(min(max(xmin + u * (bw - 1), xmin), xmax))
        py = int(min(max(ymin + vv * (bh - 1), ymin), ymax))
        return float(height[py, px]), float(lum[py, px]), bool(rock[py, px])

    bm = bmesh.new()
    bm.from_mesh(obj.data)
    bm.normal_update()
    bm.verts.ensure_lookup_table()

    for v in bm.verts:
        x, y, z = v.co.x, v.co.y, v.co.z
        h, L, on = sample_photo(x, z)
        n = v.normal.normalized()

        # Front hemisphere: only carve inward (negative Y) or along normal if inward-ish
        if y > -0.15:
            crevice = max(0.0, 0.18 - L) * 0.09
            # Push into rock (mostly -Y), never expand silhouette
            v.co.y -= crevice
            # Micro angular facet on front without XZ drift beyond cell
            nA = noise.noise(Vector((x * 5.5, y * 4.0, z * 5.0)))
            v.co.y += 0.012 * math.copysign(1.0, nA) * (1.0 - abs(nA))
        else:
            # Sides / rear: stronger geological breakup (non-mirrored)
            n1 = noise.noise(Vector((x * 2.3 + 8.0, y * 2.1, z * 2.4)))
            n2 = noise.noise(Vector((x * 6.2, y * 5.5, z * 5.8 + 2.0)))
            chunk = 0.04 * (1.0 - abs(n1)) ** 1.6
            # Prefer displacement along normal but then clamp XZ
            v.co += n * chunk * (0.5 + 0.5 * abs(n2))
            if x > 0:
                v.co.x += 0.01 * n2
            else:
                v.co.x -= 0.007 * abs(n2)

        # Hard silhouette clamp: if left the mask, pull XZ back toward centroid
        if not inside_mask(v.co.x, v.co.z):
            # binary search toward origin-ish center of mass
            cx = (float(data["peak_rel_x"]) - 0.5) * world_w * 0.15
            cz = world_h * 0.4
            px, pz = v.co.x, v.co.z
            for _ in range(8):
                mx = 0.5 * (px + cx)
                mz = 0.5 * (pz + cz)
                if inside_mask(mx, mz):
                    px, pz = mx, mz
                    break
                cx, cz = mx, mz
            # If still outside, snap to photo edge by walking
            if not inside_mask(px, pz):
                for t in np.linspace(0.9, 0.0, 12):
                    tx = v.co.x * t + ((float(data["peak_rel_x"]) - 0.5) * world_w * 0.1) * (1 - t)
                    tz = v.co.z * t + world_h * 0.35 * (1 - t)
                    if inside_mask(tx, tz):
                        px, pz = tx, tz
                        break
            v.co.x = px
            v.co.z = max(0.0, pz)

    # Plant base
    zmin = min(v.co.z for v in bm.verts)
    for v in bm.verts:
        if v.co.z < zmin + 0.035:
            v.co.z = zmin + 0.001 * abs(noise.noise(Vector((v.co.x * 10, v.co.y * 10, 0))))

    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    bm.to_mesh(obj.data)
    bm.free()
    obj.data.update()

    for p in obj.data.polygons:
        p.use_smooth = False
    log(f"detail verts={len(obj.data.vertices)}")


def ensure_manifold_connected(obj: bpy.types.Object) -> dict:
    bpy.context.view_layer.objects.active = obj
    obj.select_set(True)
    bpy.ops.object.mode_set(mode="EDIT")
    bpy.ops.mesh.select_all(action="SELECT")
    bpy.ops.mesh.dissolve_degenerate(threshold=0.0001)
    bpy.ops.mesh.remove_doubles(threshold=0.0008)
    bpy.ops.mesh.normals_make_consistent(inside=False)
    bpy.ops.mesh.fill_holes(sides=6)
    bpy.ops.object.mode_set(mode="OBJECT")

    # Separate loose / rejoin
    bpy.ops.object.mode_set(mode="EDIT")
    bpy.ops.mesh.select_all(action="SELECT")
    bpy.ops.mesh.separate(type="LOOSE")
    bpy.ops.object.mode_set(mode="OBJECT")
    parts = [o for o in bpy.context.selected_objects if o.type == "MESH"]
    n_parts = len(parts)
    if n_parts > 1:
        # Keep largest, delete tiny fragments
        parts_sorted = sorted(parts, key=lambda o: len(o.data.vertices), reverse=True)
        main = parts_sorted[0]
        for p in parts_sorted[1:]:
            if len(p.data.vertices) < 0.02 * len(main.data.vertices):
                bpy.data.objects.remove(p, do_unlink=True)
            else:
                # join substantial parts
                pass
        # Re-select remaining and join
        remaining = [o for o in bpy.data.objects if o.name.startswith("ROCK_V2_1")]
        bpy.ops.object.select_all(action="DESELECT")
        for p in remaining:
            p.select_set(True)
        bpy.context.view_layer.objects.active = remaining[0]
        if len(remaining) > 1:
            bpy.ops.object.join()
        obj = bpy.context.view_layer.objects.active
        obj.name = "ROCK_V2_1"

    bm = bmesh.new()
    bm.from_mesh(obj.data)
    nonman = sum(1 for e in bm.edges if not e.is_manifold)
    bm.free()

    deps = bpy.context.evaluated_depsgraph_get()
    eo = obj.evaluated_get(deps)
    bb = [eo.matrix_world @ Vector(c) for c in eo.bound_box]
    xs = [v.x for v in bb]
    ys = [v.y for v in bb]
    zs = [v.z for v in bb]
    # Ground
    obj.location.z -= min(zs)
    info = {
        "verts": len(obj.data.vertices),
        "faces": len(obj.data.polygons),
        "nonmanifold_edges": nonman,
        "parts_detected": n_parts,
        "bounds_x": (min(xs), max(xs)),
        "bounds_y": (min(ys), max(ys)),
        "bounds_z": (0.0, max(zs) - min(zs)),
    }
    log(f"validate {info}")
    return info, obj


def make_clay() -> bpy.types.Material:
    mat = bpy.data.materials.get("MAT_V21_Clay")
    if mat:
        return mat
    mat = bpy.data.materials.new("MAT_V21_Clay")
    mat.use_nodes = True
    bsdf = mat.node_tree.nodes.get("Principled BSDF")
    if bsdf:
        bsdf.inputs["Base Color"].default_value = (0.38, 0.38, 0.40, 1)
        bsdf.inputs["Roughness"].default_value = 0.92
        if "Specular IOR Level" in bsdf.inputs:
            bsdf.inputs["Specular IOR Level"].default_value = 0.08
    return mat


def apply_basalt(obj: bpy.types.Object) -> bpy.types.Material:
    mat = bpy.data.materials.new("MAT_ROCK_V2_1_Basalt")
    mat.use_nodes = True
    nt = mat.node_tree
    nodes, links = nt.nodes, nt.links
    nodes.clear()
    out = nodes.new("ShaderNodeOutputMaterial")
    out.location = (800, 0)
    bsdf = nodes.new("ShaderNodeBsdfPrincipled")
    bsdf.location = (550, 0)
    tex = nodes.new("ShaderNodeTexCoord")
    tex.location = (-800, 0)
    mapping = nodes.new("ShaderNodeMapping")
    mapping.location = (-600, 0)
    links.new(tex.outputs["Object"], mapping.inputs["Vector"])
    n1 = nodes.new("ShaderNodeTexNoise")
    n1.location = (-400, 100)
    n1.inputs["Scale"].default_value = 2.8
    n1.inputs["Detail"].default_value = 10
    links.new(mapping.outputs["Vector"], n1.inputs["Vector"])
    n2 = nodes.new("ShaderNodeTexNoise")
    n2.location = (-400, -100)
    n2.inputs["Scale"].default_value = 14
    n2.inputs["Detail"].default_value = 12
    links.new(mapping.outputs["Vector"], n2.inputs["Vector"])
    ramp = nodes.new("ShaderNodeValToRGB")
    ramp.location = (-150, 100)
    ramp.color_ramp.elements[0].position = 0.3
    ramp.color_ramp.elements[0].color = (0.018, 0.018, 0.02, 1)
    ramp.color_ramp.elements[1].position = 0.75
    ramp.color_ramp.elements[1].color = (0.065, 0.06, 0.055, 1)
    links.new(n1.outputs["Fac"], ramp.inputs["Fac"])
    vor = nodes.new("ShaderNodeTexVoronoi")
    vor.location = (-400, -300)
    vor.feature = "DISTANCE_TO_EDGE"
    vor.inputs["Scale"].default_value = 5.5
    links.new(mapping.outputs["Vector"], vor.inputs["Vector"])
    rust_r = nodes.new("ShaderNodeValToRGB")
    rust_r.location = (-150, -250)
    rust_r.color_ramp.elements[0].color = (0, 0, 0, 1)
    rust_r.color_ramp.elements[1].position = 0.82
    rust_r.color_ramp.elements[1].color = (1, 1, 1, 1)
    links.new(vor.outputs["Distance"], rust_r.inputs["Fac"])
    rust = nodes.new("ShaderNodeRGB")
    rust.outputs[0].default_value = (0.26, 0.11, 0.05, 1)
    rust.location = (-150, -450)
    mix = nodes.new("ShaderNodeMixRGB")
    mix.location = (150, 80)
    links.new(rust_r.outputs["Color"], mix.inputs["Fac"])
    links.new(ramp.outputs["Color"], mix.inputs["Color1"])
    links.new(rust.outputs[0], mix.inputs["Color2"])
    pale_r = nodes.new("ShaderNodeValToRGB")
    pale_r.location = (-150, 0)
    pale_r.color_ramp.elements[0].position = 0.78
    pale_r.color_ramp.elements[0].color = (0, 0, 0, 1)
    pale_r.color_ramp.elements[1].position = 0.92
    pale_r.color_ramp.elements[1].color = (1, 1, 1, 1)
    links.new(n2.outputs["Fac"], pale_r.inputs["Fac"])
    pale = nodes.new("ShaderNodeRGB")
    pale.outputs[0].default_value = (0.5, 0.47, 0.42, 1)
    pale.location = (150, -200)
    mix2 = nodes.new("ShaderNodeMixRGB")
    mix2.location = (350, 60)
    links.new(pale_r.outputs["Color"], mix2.inputs["Fac"])
    links.new(mix.outputs["Color"], mix2.inputs["Color1"])
    links.new(pale.outputs[0], mix2.inputs["Color2"])
    bump = nodes.new("ShaderNodeBump")
    bump.location = (350, -250)
    bump.inputs["Strength"].default_value = 0.5
    links.new(n2.outputs["Fac"], bump.inputs["Height"])
    links.new(mix2.outputs["Color"], bsdf.inputs["Base Color"])
    bsdf.inputs["Roughness"].default_value = 0.9
    bsdf.inputs["Metallic"].default_value = 0.0
    if "Specular IOR Level" in bsdf.inputs:
        bsdf.inputs["Specular IOR Level"].default_value = 0.1
    links.new(bump.outputs["Normal"], bsdf.inputs["Normal"])
    links.new(bsdf.outputs[0], out.inputs[0])
    obj.data.materials.clear()
    obj.data.materials.append(mat)
    return mat


def frame_front_camera(obj: bpy.types.Object) -> bpy.types.Object:
    """Orthographic front (+Y looking toward -Y) framing the rock bbox like the photo."""
    deps = bpy.context.evaluated_depsgraph_get()
    eo = obj.evaluated_get(deps)
    bb = [eo.matrix_world @ Vector(c) for c in eo.bound_box]
    xs = [v.x for v in bb]
    ys = [v.y for v in bb]
    zs = [v.z for v in bb]
    cx = 0.5 * (min(xs) + max(xs))
    cz = 0.5 * (min(zs) + max(zs))
    span_x = max(xs) - min(xs)
    span_z = max(zs) - min(zs)

    cam_data = bpy.data.cameras.get("CAM_V21_Front")
    if cam_data is None:
        cam_data = bpy.data.cameras.new("CAM_V21_Front")
    cam_data.type = "ORTHO"
    # ortho_scale = width of view in Blender units when sensor fit is AUTO
    # Render is 1024x607 — fit both axes with small margin matching photo crop
    margin = 1.04
    fit_w = span_x * margin
    fit_h = span_z * margin * (1024.0 / 607.0)
    cam_data.ortho_scale = max(fit_w, fit_h)

    cam = bpy.data.objects.get("CAM_V21_Front")
    if cam is None:
        cam = bpy.data.objects.new("CAM_V21_Front", cam_data)
        bpy.context.scene.collection.objects.link(cam)
    cam.data = cam_data
    target = Vector((cx, 0.5 * (min(ys) + max(ys)), cz))
    cam.location = (cx, max(ys) + 3.0, cz)
    cam.rotation_euler = (target - Vector(cam.location)).to_track_quat("-Z", "Y").to_euler()
    return cam


def make_orbit_cam(name: str, loc: tuple[float, float, float], target: Vector) -> bpy.types.Object:
    cam_data = bpy.data.cameras.get(name)
    if cam_data is None:
        cam_data = bpy.data.cameras.new(name)
    cam_data.type = "PERSP"
    cam_data.lens = 50
    cam = bpy.data.objects.get(name)
    if cam is None:
        cam = bpy.data.objects.new(name, cam_data)
        bpy.context.scene.collection.objects.link(cam)
    cam.location = loc
    direction = target - Vector(loc)
    cam.rotation_euler = direction.to_track_quat("-Z", "Y").to_euler()
    return cam


def render_to(cam: bpy.types.Object, path: Path, res=(1600, 900)) -> None:
    scene = bpy.context.scene
    scene.camera = cam
    scene.render.resolution_x = res[0]
    scene.render.resolution_y = res[1]
    scene.render.filepath = str(path)
    scene.render.image_settings.file_format = "PNG"
    # Black background for clean silhouette
    scene.render.film_transparent = False
    bpy.ops.render.render(write_still=True)
    log(f"render {path.name}")


def run_silhouette_compare(front_png: Path) -> dict:
    helper = ROOT / "silhouette_compare_v21.py"
    out_json = REVIEW / "silhouette_metrics.json"
    overlay = REVIEW / "silhouette_overlay.png"
    side = REVIEW / "side_by_side_front.png"
    contour = REVIEW / "contour_difference.png"
    ref_sil = REVIEW / "reference_silhouette.png"
    model_sil = REVIEW / "model_silhouette.png"
    py_candidates = [
        r"C:\Users\DELL\AppData\Local\Programs\Python\Python314\python.exe",
        r"C:\Users\DELL\AppData\Local\Programs\Python\Python312\python.exe",
        "python",
    ]
    for py in py_candidates:
        try:
            subprocess.check_call(
                [
                    py,
                    str(helper),
                    str(front_png),
                    str(REF),
                    str(ROOT / "v2_build" / "sil_mask.png"),
                    str(overlay),
                    str(side),
                    str(contour),
                    str(ref_sil),
                    str(model_sil),
                    str(out_json),
                ]
            )
            break
        except Exception as e:
            log(f"compare fail {py}: {e}")
            continue
    if out_json.is_file():
        return json.loads(out_json.read_text(encoding="utf-8"))
    return {"iou": 0.0}


def export_glb(obj: bpy.types.Object) -> None:
    EXPORT.mkdir(parents=True, exist_ok=True)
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
    log(f"glb {GLB} bytes={GLB.stat().st_size if GLB.is_file() else 0}")


def main() -> int:
    REVIEW.mkdir(parents=True, exist_ok=True)
    EXPORT.mkdir(parents=True, exist_ok=True)

    # Safety: refuse to overwrite V2
    v2_blend = ROOT / "Dent_Rock_V2_Development.blend"
    v2_glb = EXPORT / "Dent_Rock_V2_Visual.glb"
    assert v2_blend.is_file(), "V2 blend missing — abort"
    v2_mtime = v2_blend.stat().st_mtime
    v2_glb_mtime = v2_glb.stat().st_mtime if v2_glb.is_file() else None

    data = load_npz()
    clear_workspace()
    hide_plates(True)
    setup_lighting()

    log("Building silhouette-locked solid")
    obj, mask, grid_meta = build_silhouette_locked_solid(data)
    geological_detail_silhouette_safe(obj, data, grid_meta)
    info, obj = ensure_manifold_connected(obj)

    clay = make_clay()
    obj.data.materials.clear()
    obj.data.materials.append(clay)

    # Front sil render at photo aspect
    front_cam = frame_front_camera(obj)
    scene = bpy.context.scene
    # Match photo aspect for silhouette measure
    front_png = REVIEW / "front_clay.png"
    render_to(front_cam, front_png, res=(1024, 607))

    metrics = run_silhouette_compare(front_png)
    log(f"silhouette metrics {metrics}")

    # Multi-angle clay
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
    radius = 3.2
    views = {
        "rear_clay.png": (target.x, target.y - radius, target.z + 0.2),
        "left_clay.png": (target.x - radius, target.y, target.z + 0.25),
        "right_clay.png": (target.x + radius, target.y, target.z + 0.25),
        "three_quarter_a_clay.png": (target.x + radius * 0.7, target.y + radius * 0.7, target.z + 0.45),
        "three_quarter_b_clay.png": (target.x - radius * 0.65, target.y + radius * 0.75, target.z + 0.4),
    }
    for fname, loc in views.items():
        cam = make_orbit_cam(f"CAM_V21_{fname}", loc, target)
        render_to(cam, REVIEW / fname, res=(1280, 720))

    # Turntable
    for i in range(12):
        ang = i * (2 * math.pi / 12)
        loc = (
            target.x + radius * math.sin(ang),
            target.y + radius * math.cos(ang),
            target.z + 0.35,
        )
        cam = make_orbit_cam(f"CAM_V21_TT_{i:02d}", loc, target)
        render_to(cam, REVIEW / f"turntable_{i:02d}.png", res=(960, 540))

    # Material preview after geometry
    apply_basalt(obj)
    mat_cam = make_orbit_cam(
        "CAM_V21_MAT",
        (target.x + radius * 0.75, target.y + radius * 0.8, target.z + 0.5),
        target,
    )
    render_to(mat_cam, REVIEW / "final_material_preview.png", res=(1280, 720))
    # Also material front
    render_to(front_cam, REVIEW / "final_front_material.png", res=(1024, 607))

    export_glb(obj)
    bpy.ops.wm.save_as_mainfile(filepath=str(OUT_BLEND))

    # Verify V2 untouched
    assert abs(v2_blend.stat().st_mtime - v2_mtime) < 0.01, "V2 blend was modified!"
    if v2_glb_mtime is not None:
        assert abs(v2_glb.stat().st_mtime - v2_glb_mtime) < 0.01, "V2 GLB was modified!"

    report = {
        "status": "ready_for_founder_review_NOT_approved",
        "previous_iou": 0.3084,
        "new_metrics": metrics,
        "mesh": info,
        "blend": str(OUT_BLEND),
        "glb": str(GLB),
        "glb_bytes": GLB.stat().st_size if GLB.is_file() else 0,
        "v2_preserved": True,
        "method": (
            "silhouette-occupancy column solid (no voxel remesh) + "
            "photo-guided inward recesses + silhouette XZ clamp + "
            "non-mirrored rear/side fracture displace + clay-first then basalt PBR"
        ),
        "limitations": (
            "Sides/rear are authored geological continuation, not recovered from photo; "
            "single front image only"
        ),
        "physics": "untouched",
    }
    (REVIEW / "v2_1_report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    (REVIEW / "v2_1_report.txt").write_text(json.dumps(report, indent=2), encoding="utf-8")
    log(f"DONE report={report}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
