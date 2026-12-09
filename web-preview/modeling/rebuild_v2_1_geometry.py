#!/usr/bin/env python3
"""V2.1 rebuild: silhouette-locked occupancy solid + correct front ortho + reviews.

Preserves V2. Overwrites only V2.1 blend/glb/review.
"""
from __future__ import annotations

import json
import math
import subprocess
import sys
from pathlib import Path

import bpy
import bmesh
import numpy as np
from mathutils import Vector, noise

ROOT = Path(__file__).resolve().parent
PREVIEW = ROOT.parent
REF = PREVIEW / "references" / "approved-rock-reference.png"
SRC = ROOT / "Dent_Rock_Sculpt.blend"
OUT_BLEND = ROOT / "Dent_Rock_V2_1_Development.blend"
NPZ = ROOT / "v2_build" / "silhouette_data.npz"
REVIEW = ROOT / "v2_1_review"
EXPORT = ROOT / "exports"
GLB = EXPORT / "Dent_Rock_V2_1_Visual.glb"
V2_BLEND = ROOT / "Dent_Rock_V2_Development.blend"
V2_GLB = EXPORT / "Dent_Rock_V2_Visual.glb"


def log(m: str) -> None:
    print(f"[v2.1r] {m}", flush=True)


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


def build_solid(data):
    rock = np.asarray(data["rock"], dtype=bool)
    height = np.asarray(data["height"], dtype=np.float32)
    lum = np.asarray(data["lum"], dtype=np.float32)
    bbox = [int(v) for v in np.asarray(data["bbox"])]
    world_w = float(data["world_w"])
    world_h = float(data["world_h"])
    peak_rel_x = float(data["peak_rel_x"])
    xmin, ymin, xmax, ymax = bbox
    bw, bh = xmax - xmin + 1, ymax - ymin + 1

    target_w = 150
    zx = max(1, bw // target_w)
    zy = max(1, bh // max(40, int(round(target_w * bh / bw))))
    res_x, res_z = bw // zx, bh // zy
    crop = rock[ymin : ymax + 1, xmin : xmax + 1]
    crop_h = height[ymin : ymax + 1, xmin : xmax + 1]
    crop_l = lum[ymin : ymax + 1, xmin : xmax + 1]

    mask = np.zeros((res_z, res_x), dtype=bool)
    hmap = np.zeros((res_z, res_x), dtype=np.float32)
    lmap = np.zeros((res_z, res_x), dtype=np.float32)
    for iz in range(res_z):
        for ix in range(res_x):
            block = crop[iz * zy : (iz + 1) * zy, ix * zx : (ix + 1) * zx]
            if float(block.mean()) >= 0.28:
                mask[iz, ix] = True
                hb = crop_h[iz * zy : (iz + 1) * zy, ix * zx : (ix + 1) * zx]
                lb = crop_l[iz * zy : (iz + 1) * zy, ix * zx : (ix + 1) * zx]
                hmap[iz, ix] = float(hb[block].mean()) if block.any() else 0.25
                lmap[iz, ix] = float(lb[block].mean()) if block.any() else 0.15

    # Save build mask for direct IoU (geometry intent)
    from pathlib import Path as P

    # Write mask via raw PNG using Blender image API
    log(f"grid {res_x}x{res_z} fill={mask.mean():.3f} peak_x={peak_rel_x:.3f}")

    x_edges = np.linspace(-0.5 * world_w, 0.5 * world_w, res_x + 1)
    z_edges = np.linspace(world_h, 0.0, res_z + 1)
    xs = 0.5 * (x_edges[:-1] + x_edges[1:])
    zs = 0.5 * (z_edges[:-1] + z_edges[1:])

    y_front = np.zeros((res_z, res_x), dtype=np.float32)
    y_back = np.zeros((res_z, res_x), dtype=np.float32)
    for iz in range(res_z):
        for ix in range(res_x):
            if not mask[iz, ix]:
                continue
            u = (ix + 0.5) / res_x
            v = (iz + 0.5) / res_z
            h, L = float(hmap[iz, ix]), float(lmap[iz, ix])
            lean = 1.0 + 0.95 * max(0.0, (u - 0.48) / 0.52)
            left = 1.0 + 0.28 * max(0.0, (0.4 - u) / 0.4)
            mid = 1.0 + 0.3 * math.exp(-((v - 0.55) ** 2) / 0.12)
            depth = max(0.25, min(1.55, (0.3 + 0.9 * h) * lean * left * mid))
            crevice = max(0.0, 0.2 - L) * 2.5
            n1 = noise.noise(Vector((float(xs[ix]) * 3.0, float(zs[iz]) * 2.8, 0.5)))
            n2 = noise.noise(Vector((float(xs[ix]) * 6.5, float(zs[iz]) * 6.0, 2.0)))
            yf = 0.08 + 0.04 * abs(n2) + 0.025 * math.copysign(1.0, n1) - 0.12 * crevice
            if u > 0.58 and v < 0.4:
                yf -= 0.04 + 0.07 * (u - 0.58)
            n3 = noise.noise(Vector((float(xs[ix]) * 2.0 + 4.0, float(zs[iz]) * 2.1, 3.0)))
            yb = -depth + 0.07 * n3 - 0.05 * max(0.0, u - 0.5)
            # Side/rear formation breakup baked into depth only (XZ locked)
            y_front[iz, ix] = yf
            y_back[iz, ix] = yb

    def occ(iz, ix):
        return 0 <= iz < res_z and 0 <= ix < res_x and bool(mask[iz, ix])

    bm = bmesh.new()

    def quad(corners):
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
            z0, z1 = float(z_edges[iz]), float(z_edges[iz + 1])
            yf, yb = float(y_front[iz, ix]), float(y_back[iz, ix])
            quad([(x0, yf, z0), (x1, yf, z0), (x1, yf, z1), (x0, yf, z1)])
            quad([(x0, yb, z0), (x0, yb, z1), (x1, yb, z1), (x1, yb, z0)])
            if not occ(iz, ix + 1):
                quad([(x1, yf, z0), (x1, yb, z0), (x1, yb, z1), (x1, yf, z1)])
            else:
                yf2, yb2 = float(y_front[iz, ix + 1]), float(y_back[iz, ix + 1])
                if abs(yf2 - yf) > 1e-5:
                    quad([(x1, yf, z0), (x1, yf, z1), (x1, yf2, z1), (x1, yf2, z0)])
                if abs(yb2 - yb) > 1e-5:
                    quad([(x1, yb, z0), (x1, yb2, z0), (x1, yb2, z1), (x1, yb, z1)])
            if not occ(iz, ix - 1):
                quad([(x0, yf, z0), (x0, yf, z1), (x0, yb, z1), (x0, yb, z0)])
            if not occ(iz + 1, ix):
                quad([(x0, yf, z1), (x1, yf, z1), (x1, yb, z1), (x0, yb, z1)])
            else:
                yf2, yb2 = float(y_front[iz + 1, ix]), float(y_back[iz + 1, ix])
                if abs(yf2 - yf) > 1e-5:
                    quad([(x0, yf, z1), (x0, yf2, z1), (x1, yf2, z1), (x1, yf, z1)])
                if abs(yb2 - yb) > 1e-5:
                    quad([(x0, yb, z1), (x1, yb, z1), (x1, yb2, z1), (x0, yb2, z1)])
            if not occ(iz - 1, ix):
                quad([(x0, yf, z0), (x0, yb, z0), (x1, yb, z0), (x1, yf, z0)])

    mesh = bpy.data.meshes.new("ROCK_V2_1_Mesh")
    bm.to_mesh(mesh)
    bm.free()
    obj = bpy.data.objects.new("ROCK_V2_1", mesh)
    link_exclusive(obj, geo_col())
    obj.location = (0, 0, 0)
    obj.rotation_euler = (0, 0, 0)
    obj.scale = (1, 1, 1)

    bpy.context.view_layer.objects.active = obj
    obj.select_set(True)
    bpy.ops.object.mode_set(mode="EDIT")
    bpy.ops.mesh.select_all(action="SELECT")
    bpy.ops.mesh.remove_doubles(threshold=0.0003)
    bpy.ops.mesh.normals_make_consistent(inside=False)
    bpy.ops.object.mode_set(mode="OBJECT")

    # Mild rear/side displace — Y only + tiny normal, then hard-clamp XZ to mask
    bm = bmesh.new()
    bm.from_mesh(obj.data)
    bm.normal_update()
    for v in bm.verts:
        x, y, z = v.co
        if y < -0.2:
            n1 = noise.noise(Vector((x * 2.5 + 7, y * 2, z * 2.3)))
            v.co.y -= 0.035 * (1.0 - abs(n1))
            # asymmetric
            v.co.y -= 0.02 * max(0, (x / world_w + 0.5) - 0.5)
        elif abs(x) > world_w * 0.35:
            n2 = noise.noise(Vector((x * 4, y * 3, z * 3.5)))
            v.co.y += 0.02 * n2
        # clamp XZ: if outside mask, pull toward center in XZ only
        u = x / world_w + 0.5
        vv = 1.0 - z / max(world_h, 1e-6)
        px = int(xmin + u * (bw - 1))
        py = int(ymin + vv * (bh - 1))
        px = min(max(px, xmin), xmax)
        py = min(max(py, ymin), ymax)
        if not rock[py, px]:
            # walk toward peak-weighted center
            for t in np.linspace(0.95, 0.05, 15):
                tx = x * t
                tz = z * t + world_h * 0.05 * (1 - t)
                uu = tx / world_w + 0.5
                vv2 = 1.0 - tz / world_h
                qx = int(xmin + uu * (bw - 1))
                qy = int(ymin + vv2 * (bh - 1))
                qx = min(max(qx, xmin), xmax)
                qy = min(max(qy, ymin), ymax)
                if rock[qy, qx]:
                    v.co.x = tx
                    v.co.z = max(0.0, tz)
                    break
    # ground
    zmin = min(v.co.z for v in bm.verts)
    for v in bm.verts:
        if v.co.z < zmin + 0.02:
            v.co.z = zmin
    bm.to_mesh(obj.data)
    bm.free()
    obj.location.z -= zmin

    for p in obj.data.polygons:
        p.use_smooth = False

    # Mesh validate without separate (avoids fragment explosion)
    bm = bmesh.new()
    bm.from_mesh(obj.data)
    nonman = sum(1 for e in bm.edges if not e.is_manifold)
    bm.free()
    info = {
        "verts": len(obj.data.vertices),
        "faces": len(obj.data.polygons),
        "nonmanifold_edges": nonman,
        "grid": [int(res_x), int(res_z)],
        "mask_fill": float(mask.mean()),
    }
    # Save mask array for IoU
    np.savez_compressed(REVIEW / "build_mask_grid.npz", mask=mask, world_w=world_w, world_h=world_h)
    log(f"mesh {info}")
    return obj, info, (world_w, world_h, mask)


def set_clay(obj):
    mat = bpy.data.materials.get("MAT_V21_Clay")
    if mat is None:
        mat = bpy.data.materials.new("MAT_V21_Clay")
        mat.use_nodes = True
        bsdf = mat.node_tree.nodes.get("Principled BSDF")
        if bsdf:
            bsdf.inputs["Base Color"].default_value = (0.4, 0.4, 0.42, 1)
            bsdf.inputs["Roughness"].default_value = 0.95
            if "Specular IOR Level" in bsdf.inputs:
                bsdf.inputs["Specular IOR Level"].default_value = 0.05
    obj.data.materials.clear()
    obj.data.materials.append(mat)
    return mat


def set_basalt(obj):
    mat = bpy.data.materials.new("MAT_ROCK_V2_1_Basalt")
    mat.use_nodes = True
    nt = mat.node_tree
    nodes, links = nt.nodes, nt.links
    nodes.clear()
    out = nodes.new("ShaderNodeOutputMaterial")
    bsdf = nodes.new("ShaderNodeBsdfPrincipled")
    tex = nodes.new("ShaderNodeTexCoord")
    mapping = nodes.new("ShaderNodeMapping")
    links.new(tex.outputs["Object"], mapping.inputs["Vector"])
    n1 = nodes.new("ShaderNodeTexNoise")
    n1.inputs["Scale"].default_value = 2.8
    n1.inputs["Detail"].default_value = 10
    links.new(mapping.outputs["Vector"], n1.inputs["Vector"])
    n2 = nodes.new("ShaderNodeTexNoise")
    n2.inputs["Scale"].default_value = 14
    n2.inputs["Detail"].default_value = 12
    links.new(mapping.outputs["Vector"], n2.inputs["Vector"])
    ramp = nodes.new("ShaderNodeValToRGB")
    ramp.color_ramp.elements[0].color = (0.02, 0.02, 0.022, 1)
    ramp.color_ramp.elements[1].color = (0.07, 0.065, 0.06, 1)
    links.new(n1.outputs["Fac"], ramp.inputs["Fac"])
    vor = nodes.new("ShaderNodeTexVoronoi")
    vor.feature = "DISTANCE_TO_EDGE"
    vor.inputs["Scale"].default_value = 5.5
    links.new(mapping.outputs["Vector"], vor.inputs["Vector"])
    rust_r = nodes.new("ShaderNodeValToRGB")
    rust_r.color_ramp.elements[1].position = 0.85
    links.new(vor.outputs["Distance"], rust_r.inputs["Fac"])
    rust = nodes.new("ShaderNodeRGB")
    rust.outputs[0].default_value = (0.25, 0.11, 0.05, 1)
    mix = nodes.new("ShaderNodeMixRGB")
    links.new(rust_r.outputs["Color"], mix.inputs["Fac"])
    links.new(ramp.outputs["Color"], mix.inputs["Color1"])
    links.new(rust.outputs[0], mix.inputs["Color2"])
    bump = nodes.new("ShaderNodeBump")
    bump.inputs["Strength"].default_value = 0.45
    links.new(n2.outputs["Fac"], bump.inputs["Height"])
    links.new(mix.outputs["Color"], bsdf.inputs["Base Color"])
    bsdf.inputs["Roughness"].default_value = 0.9
    bsdf.inputs["Metallic"].default_value = 0.0
    links.new(bump.outputs["Normal"], bsdf.inputs["Normal"])
    links.new(bsdf.outputs[0], out.inputs[0])
    obj.data.materials.clear()
    obj.data.materials.append(mat)


def setup_scene():
    if SRC.is_file():
        bpy.ops.wm.open_mainfile(filepath=str(SRC))
    else:
        bpy.ops.wm.read_factory_settings(use_empty=True)
    for name in list(bpy.data.objects.keys()):
        if name.startswith("ROCK_V2"):
            bpy.data.objects.remove(bpy.data.objects[name], do_unlink=True)
    for name in ("REF_Front_RenderPlate", "REF_Front_Approved_Rock", "GUIDE_Ground_Plane"):
        o = bpy.data.objects.get(name)
        if o:
            o.hide_render = True
    world = bpy.context.scene.world
    if world and world.node_tree:
        for n in world.node_tree.nodes:
            if n.type == "BACKGROUND":
                n.inputs[0].default_value = (0, 0, 0, 1)
                n.inputs[1].default_value = 0.0
    # lights
    for nm, loc, en in (
        ("V21_Key", (2.2, -3.5, 3.2), 180),
        ("V21_Fill", (-2.8, -1.8, 1.8), 45),
        ("V21_Rim", (0.2, 3.2, 2.0), 70),
    ):
        if bpy.data.objects.get(nm):
            continue
        ld = bpy.data.lights.new(nm, type="AREA")
        ld.energy = en
        ld.size = 2.5
        lo = bpy.data.objects.new(nm, ld)
        lo.location = loc
        bpy.context.scene.collection.objects.link(lo)
        lo.rotation_euler = (Vector((0, 0, 0.4)) - Vector(loc)).to_track_quat("-Z", "Y").to_euler()


def front_cam(obj):
    deps = bpy.context.evaluated_depsgraph_get()
    eo = obj.evaluated_get(deps)
    bb = [eo.matrix_world @ Vector(c) for c in eo.bound_box]
    xs, ys, zs = [v.x for v in bb], [v.y for v in bb], [v.z for v in bb]
    cx = 0.5 * (min(xs) + max(xs))
    cz = 0.5 * (min(zs) + max(zs))
    span_x = max(xs) - min(xs)
    span_z = max(zs) - min(zs)
    cam_data = bpy.data.cameras.get("CAM_V21_Front") or bpy.data.cameras.new("CAM_V21_Front")
    cam_data.type = "ORTHO"
    cam_data.ortho_scale = max(span_x, span_z * (1024 / 607)) * 1.03
    cam_data.shift_x = 0
    cam_data.shift_y = 0
    cam = bpy.data.objects.get("CAM_V21_Front")
    if cam is None:
        cam = bpy.data.objects.new("CAM_V21_Front", cam_data)
        bpy.context.scene.collection.objects.link(cam)
    cam.data = cam_data
    cam.parent = None
    cam.constraints.clear()
    cam.location = (cx, max(ys) + 6.0, cz)
    cam.rotation_euler = (math.radians(90), 0, 0)
    cam.scale = (1, 1, 1)
    return cam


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


def render(cam, path, res=(1024, 607)):
    sc = bpy.context.scene
    sc.camera = cam
    sc.render.engine = "BLENDER_EEVEE"
    sc.render.resolution_x = res[0]
    sc.render.resolution_y = res[1]
    sc.render.resolution_percentage = 100
    sc.render.film_transparent = False
    sc.render.image_settings.file_format = "PNG"
    sc.render.filepath = str(path)
    bpy.ops.render.render(write_still=True)
    log(f"render {path.name} {path.stat().st_size if path.is_file() else 0}")


def main():
    REVIEW.mkdir(parents=True, exist_ok=True)
    EXPORT.mkdir(parents=True, exist_ok=True)
    v2_m = V2_BLEND.stat().st_mtime
    v2g_m = V2_GLB.stat().st_mtime if V2_GLB.is_file() else None

    data = np.load(NPZ)
    setup_scene()
    obj, info, meta = build_solid(data)
    world_w, world_h, mask = meta
    set_clay(obj)

    # Direct grid-mask IoU vs ref (intent of geometry)
    subprocess.check_call(
        [
            "python",
            str(ROOT / "compare_build_mask.py"),
            str(REVIEW / "build_mask_grid.npz"),
            str(ROOT / "v2_build" / "sil_mask.png"),
            str(REVIEW),
        ]
    )

    cam = front_cam(obj)

    def sil_mat():
        mat = bpy.data.materials.get("MAT_V21_SilFlat")
        if mat is None:
            mat = bpy.data.materials.new("MAT_V21_SilFlat")
            mat.use_nodes = True
            nt = mat.node_tree
            nt.nodes.clear()
            out = nt.nodes.new("ShaderNodeOutputMaterial")
            em = nt.nodes.new("ShaderNodeEmission")
            em.inputs[0].default_value = (1, 1, 1, 1)
            em.inputs[1].default_value = 1.0
            nt.links.new(em.outputs[0], out.inputs[0])
        return mat

    def measure_front(tag: str = "") -> dict:
        # Flat white emission for clean silhouette extraction
        saved = list(obj.data.materials)
        obj.data.materials.clear()
        obj.data.materials.append(sil_mat())
        # Hide lights influence irrelevant for emission
        render(cam, REVIEW / f"front_sil{tag}.png", (1024, 607))
        # Clay beauty
        obj.data.materials.clear()
        obj.data.materials.append(set_clay(obj))
        render(cam, REVIEW / "front_clay.png", (1024, 607))
        out_json = REVIEW / f"silhouette_metrics{tag}.json"
        subprocess.check_call(
            [
                "python",
                str(ROOT / "silhouette_compare_v21.py"),
                str(REVIEW / f"front_sil{tag}.png"),
                str(REF),
                str(ROOT / "v2_build" / "sil_mask.png"),
                str(REVIEW / f"silhouette_overlay{tag}.png"),
                str(REVIEW / f"side_by_side_front{tag}.png"),
                str(REVIEW / f"contour_difference{tag}.png"),
                str(REVIEW / f"reference_silhouette{tag}.png"),
                str(REVIEW / f"model_silhouette{tag}.png"),
                str(out_json),
            ]
        )
        return json.loads(out_json.read_text(encoding="utf-8"))

    metrics = measure_front("")
    log(f"render IoU={metrics.get('iou')} peak={metrics.get('model_moments', {}).get('peak_x')}")

    # If IoU poor, try flip180 (X mirrored camera)
    if metrics.get("iou", 0) < 0.55:
        cam.rotation_euler = (math.radians(90), 0, math.radians(180))
        m2 = measure_front("_flip180")
        log(f"flip180 IoU={m2.get('iou')} peak={m2.get('model_moments', {}).get('peak_x')}")
        if m2.get("iou", 0) >= metrics.get("iou", 0):
            metrics = m2
            for a, b in (
                ("silhouette_overlay_flip180.png", "silhouette_overlay.png"),
                ("side_by_side_front_flip180.png", "side_by_side_front.png"),
                ("contour_difference_flip180.png", "contour_difference.png"),
                ("reference_silhouette_flip180.png", "reference_silhouette.png"),
                ("model_silhouette_flip180.png", "model_silhouette.png"),
                ("silhouette_metrics_flip180.json", "silhouette_metrics.json"),
                ("front_sil_flip180.png", "front_sil.png"),
            ):
                src, dst = REVIEW / a, REVIEW / b
                if src.is_file():
                    dst.write_bytes(src.read_bytes())
        else:
            cam.rotation_euler = (math.radians(90), 0, 0)
            metrics = measure_front("")
            (REVIEW / "silhouette_metrics.json").write_text(json.dumps(metrics, indent=2), encoding="utf-8")
    else:
        (REVIEW / "silhouette_metrics.json").write_text(json.dumps(metrics, indent=2), encoding="utf-8")
        if (REVIEW / "silhouette_overlay.png").is_file() is False and (REVIEW / "silhouette_overlay.png").exists() is False:
            pass
        # Ensure primary names exist from "" tag
        for a, b in (
            ("silhouette_overlay.png", "silhouette_overlay.png"),
            ("side_by_side_front.png", "side_by_side_front.png"),
            ("contour_difference.png", "contour_difference.png"),
            ("reference_silhouette.png", "reference_silhouette.png"),
            ("model_silhouette.png", "model_silhouette.png"),
            ("front_sil.png", "front_sil.png"),
        ):
            pass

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
    r = 3.4
    for fname, loc in {
        "rear_clay.png": (target.x, target.y - r, target.z + 0.2),
        "left_clay.png": (target.x - r, target.y, target.z + 0.25),
        "right_clay.png": (target.x + r, target.y, target.z + 0.25),
        "three_quarter_a_clay.png": (target.x + r * 0.7, target.y + r * 0.75, target.z + 0.45),
        "three_quarter_b_clay.png": (target.x - r * 0.65, target.y + r * 0.8, target.z + 0.4),
    }.items():
        render(orbit_cam(f"CAM_{fname}", loc, target), REVIEW / fname, (1280, 720))

    for i in range(12):
        ang = i * (2 * math.pi / 12)
        loc = (target.x + r * math.sin(ang), target.y + r * math.cos(ang), target.z + 0.35)
        render(orbit_cam(f"CAM_TT{i:02d}", loc, target), REVIEW / f"turntable_{i:02d}.png", (960, 540))

    set_basalt(obj)
    render(
        orbit_cam("CAM_MAT", (target.x + r * 0.75, target.y + r * 0.85, target.z + 0.5), target),
        REVIEW / "final_material_preview.png",
        (1280, 720),
    )
    render(cam, REVIEW / "final_front_material.png", (1024, 607))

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

    assert abs(V2_BLEND.stat().st_mtime - v2_m) < 0.01
    if v2g_m:
        assert abs(V2_GLB.stat().st_mtime - v2g_m) < 0.01

    build_m = {}
    bp = REVIEW / "build_mask_metrics.json"
    if bp.is_file():
        build_m = json.loads(bp.read_text(encoding="utf-8"))

    report = {
        "status": "ready_for_founder_review_NOT_approved",
        "previous_v2_iou": 0.3084,
        "build_mask_iou": build_m.get("iou"),
        "render_silhouette": metrics,
        "mesh": info,
        "blend": str(OUT_BLEND),
        "glb": str(GLB),
        "glb_bytes": GLB.stat().st_size if GLB.is_file() else 0,
        "v2_preserved": True,
        "method": "silhouette occupancy columns; XZ locked; depth-only formations; no voxel remesh",
        "limitations": "Sides/rear authored geological character from single front photo; voxel stair-step outline until sculpt refinement",
        "physics": "untouched",
    }
    (REVIEW / "v2_1_report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    (REVIEW / "v2_1_report.txt").write_text(json.dumps(report, indent=2), encoding="utf-8")
    log(f"DONE {json.dumps(report)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
