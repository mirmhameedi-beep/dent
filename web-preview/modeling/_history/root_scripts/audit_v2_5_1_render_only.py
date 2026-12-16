#!/usr/bin/env python3
"""V2.5.1 — Blender-only diagnostic renders (no save of blend, no geometry edit)."""
from __future__ import annotations

import json
import math
from pathlib import Path

import bpy
import bmesh
import numpy as np
from mathutils import Vector

ROOT = Path(__file__).resolve().parent
BLEND = ROOT / "Dent_Rock_V2_5_Development.blend"
OUT = ROOT / "v2_5_review" / "v2_5_1_audit"


def log(m: str) -> None:
    print(f"[v2.5.1-render] {m}", flush=True)


def ensure_front_cam(obj):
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
    return cam


def render(cam, path, res=(1024, 607)):
    sc = bpy.context.scene
    sc.camera = cam
    sc.render.resolution_x, sc.render.resolution_y = res
    sc.render.resolution_percentage = 100
    sc.render.film_transparent = False
    sc.render.image_settings.file_format = "PNG"
    sc.render.filepath = str(path)
    bpy.ops.render.render(write_still=True)
    log(f"render {path.name}")


def clay_mat():
    mat = bpy.data.materials.get("MAT_V25_Clay") or bpy.data.materials.new("MAT_V25_Clay")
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
    return mat


def analyze_mesh(obj) -> dict:
    bm = bmesh.new()
    bm.from_mesh(obj.data)
    bm.normal_update()
    coords = np.array([list(v.co) for v in bm.verts], dtype=np.float64)
    c = coords.mean(axis=0)
    X = coords - c
    cov = X.T @ X / max(len(X) - 1, 1)
    eigvals, eigvecs = np.linalg.eigh(cov)
    order = eigvals.argsort()[::-1]
    a0 = eigvecs[:, order[0]]
    zmin = float(coords[:, 2].min())
    zmax = float(coords[:, 2].max())
    underside = 0
    underside_area = 0.0
    large_planar = 0
    for f in bm.faces:
        n = f.normal.normalized()
        a = f.calc_area()
        zc = sum(v.co.z for v in f.verts) / len(f.verts)
        if n.z < -0.85 and zc < zmin + 0.18 * (zmax - zmin) and a > 0.0005:
            underside += 1
            underside_area += a
        if a > 0.0015 and abs(n.y) > 0.75:
            large_planar += 1
    angles = []
    sharp = soft = 0
    for e in bm.edges:
        if len(e.link_faces) != 2:
            continue
        ang = e.calc_face_angle()
        angles.append(ang)
        if ang > math.radians(35):
            sharp += 1
        if ang < math.radians(15):
            soft += 1
    bm.free()
    deps = bpy.context.evaluated_depsgraph_get()
    eo = obj.evaluated_get(deps)
    bb = [eo.matrix_world @ Vector(c) for c in eo.bound_box]
    xs, ys, zs = [v.x for v in bb], [v.y for v in bb], [v.z for v in bb]
    return {
        "name": obj.name,
        "location": list(obj.location),
        "rotation_euler_deg": [math.degrees(a) for a in obj.rotation_euler],
        "scale": list(obj.scale),
        "matrix_world_is_identity": all(
            abs(obj.matrix_world[i][j] - (1.0 if i == j else 0.0)) < 1e-5 for i in range(4) for j in range(4)
        ),
        "size_xyz": [max(xs) - min(xs), max(ys) - min(ys), max(zs) - min(zs)],
        "bounds": {"x": [min(xs), max(xs)], "y": [min(ys), max(ys)], "z": [min(zs), max(zs)]},
        "pca_eigenvalues": eigvals[order].tolist(),
        "principal_axis": a0.tolist(),
        "principal_xz_angle_deg": float(math.degrees(math.atan2(a0[2], a0[0]))),
        "underside_downward_faces": underside,
        "underside_area": underside_area,
        "large_frontish_planar_faces": large_planar,
        "edge_angle_mean_deg": float(math.degrees(sum(angles) / max(len(angles), 1))),
        "sharp_ratio": sharp / max(len(angles), 1),
        "soft_edges_lt15": soft,
        "verts": len(obj.data.vertices),
        "faces": len(obj.data.polygons),
    }


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    blend_mtime = BLEND.stat().st_mtime
    bpy.ops.wm.open_mainfile(filepath=str(BLEND))
    obj = bpy.data.objects.get("ROCK_V2_5")
    if obj is None:
        meshes = [o for o in bpy.data.objects if o.type == "MESH"]
        obj = max(meshes, key=lambda o: len(o.data.vertices))

    mesh_info = analyze_mesh(obj)
    cam = ensure_front_cam(obj)
    look = cam.matrix_world.to_quaternion() @ Vector((0, 0, -1))
    up = cam.matrix_world.to_quaternion() @ Vector((0, 1, 0))
    right = cam.matrix_world.to_quaternion() @ Vector((1, 0, 0))
    cam_info = {
        "location": list(cam.location),
        "rotation_euler_deg": [math.degrees(a) for a in cam.rotation_euler],
        "ortho_scale": float(cam.data.ortho_scale),
        "look": list(look),
        "up": list(up),
        "right": list(right),
    }
    (OUT / "mesh_camera_probe.json").write_text(
        json.dumps({"mesh": mesh_info, "camera": cam_info}, indent=2), encoding="utf-8"
    )

    for o in bpy.data.objects:
        if o.type == "MESH" and o != obj:
            o.hide_render = True
        if o.name.startswith("REF_") or o.name.startswith("GUIDE_"):
            o.hide_render = True

    obj.data.materials.clear()
    obj.data.materials.append(sil_mat())
    render(cam, OUT / "front_sil_TRUE_CAM.png", (1024, 607))
    obj.data.materials.clear()
    obj.data.materials.append(clay_mat())
    render(cam, OUT / "front_clay_TRUE_CAM.png", (1024, 607))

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
    cd = bpy.data.cameras.new("CAM_V251_3Q")
    c3 = bpy.data.objects.new("CAM_V251_3Q", cd)
    bpy.context.scene.collection.objects.link(c3)
    loc = (target.x + 2.7, target.y + 2.7, target.z + 1.2)
    c3.location = loc
    c3.rotation_euler = (target - Vector(loc)).to_track_quat("-Z", "Y").to_euler()
    render(c3, OUT / "three_quarter_diagnostic.png", (1280, 720))

    # underside / bottom diagnostic
    cbot = bpy.data.objects.new("CAM_V251_BOT", bpy.data.cameras.new("CAM_V251_BOT_D"))
    bpy.context.scene.collection.objects.link(cbot)
    bloc = (target.x, target.y - 0.2, target.z - 2.8)
    cbot.location = bloc
    cbot.rotation_euler = (target - Vector(bloc)).to_track_quat("-Z", "Y").to_euler()
    render(cbot, OUT / "bottom_diagnostic.png", (1280, 720))

    assert abs(BLEND.stat().st_mtime - blend_mtime) < 0.05, "Blend was modified!"
    log("DONE renders; blend untouched")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
