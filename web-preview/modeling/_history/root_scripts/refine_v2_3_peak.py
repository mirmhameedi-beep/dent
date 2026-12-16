#!/usr/bin/env python3
"""V2.3 peak/silhouette refine — push dominant mass to upper-right (~0.86)."""
from __future__ import annotations

import json
import math
import subprocess
from pathlib import Path

import bpy
import bmesh
import numpy as np
from mathutils import Vector, noise

ROOT = Path(__file__).resolve().parent
REVIEW = ROOT / "v2_3_review"
BLEND = ROOT / "Dent_Rock_V2_3_Development.blend"
NPZ = ROOT / "v2_build" / "silhouette_data.npz"
REF = ROOT.parent / "references" / "approved-rock-reference.png"
GLB = ROOT / "exports" / "Dent_Rock_V2_3_Visual.glb"
PRESERVE = [
    ROOT / "Dent_Rock_V2_Development.blend",
    ROOT / "exports" / "Dent_Rock_V2_Visual.glb",
    ROOT / "Dent_Rock_V2_1_Development.blend",
    ROOT / "exports" / "Dent_Rock_V2_1_Visual.glb",
    ROOT / "Dent_Rock_V2_2_Development.blend",
    ROOT / "exports" / "Dent_Rock_V2_2_Visual.glb",
]


def log(m: str) -> None:
    print(f"[v2.3p] {m}", flush=True)


def main() -> int:
    stamps = {str(p): p.stat().st_mtime for p in PRESERVE if p.is_file()}
    data = np.load(NPZ)
    world_w = float(data["world_w"])
    world_h = float(data["world_h"])
    peak_rel_x = float(data["peak_rel_x"])
    peak_x = (peak_rel_x - 0.5) * world_w
    rock = np.asarray(data["rock"], dtype=bool)
    lum = np.asarray(data["lum"], dtype=np.float32)
    bbox = [int(v) for v in np.asarray(data["bbox"])]
    xmin, ymin, xmax, ymax = bbox
    bw, bh = xmax - xmin + 1, ymax - ymin + 1

    bpy.ops.wm.open_mainfile(filepath=str(BLEND))
    obj = bpy.data.objects.get("ROCK_V2_3")
    if obj is None:
        obj = max([o for o in bpy.data.objects if o.type == "MESH"], key=lambda o: len(o.data.vertices))
        obj.name = "ROCK_V2_3"

    bm = bmesh.new()
    bm.from_mesh(obj.data)
    bm.normal_update()

    # Strong peak mass transfer: verts in upper half get pulled toward peak locus
    peak = Vector((peak_x, -0.90, 0.95 * world_h))
    for v in bm.verts:
        p = v.co
        # Height weight
        hz = max(0.0, (p.z / world_h - 0.35) / 0.65)
        # Prefer verts already on right side OR central that should become peak
        side = max(0.0, (p.x / world_w + 0.15) / 0.65)
        w = (hz ** 1.2) * (0.35 + 0.65 * side)
        if w < 0.05:
            continue
        toward = peak - p
        v.co += toward * (0.38 * w)
        # Angular break on peak faces
        n1 = noise.noise(Vector((p.x * 4.2, p.y * 3.8, p.z * 4.0)))
        v.co += v.normal.normalized() * (0.025 * w * math.copysign(1.0, n1))

    # Lower left stay secondary (don't let peak pull wipe them)
    left = Vector((-0.34 * world_w, -0.22, 0.40 * world_h))
    for v in bm.verts:
        p = v.co
        if p.x > -0.05 * world_w:
            continue
        d = (Vector((p.x, p.z)) - Vector((left.x, left.z))).length
        if d < 0.55:
            w = math.exp(-(d * d) / (2 * 0.28 * 0.28))
            v.co += (left - p) * (0.12 * w)
            v.co.z = min(v.co.z, 0.62 * world_h)

    # Photo crevice reinforce
    for v in bm.verts:
        x, y, z = v.co.x, v.co.y, v.co.z
        u = x / world_w + 0.5
        vv = 1.0 - z / max(world_h, 1e-6)
        px = int(min(max(xmin + u * (bw - 1), xmin), xmax))
        py = int(min(max(ymin + vv * (bh - 1), ymin), ymax))
        if rock[py, px]:
            L = float(lum[py, px])
            crevice = max(0.0, 0.18 - L)
            if crevice > 0:
                v.co -= v.normal.normalized() * (0.04 * crevice)

    zmin = min(v.co.z for v in bm.verts)
    for v in bm.verts:
        v.co.z -= zmin
    bm.to_mesh(obj.data)
    bm.free()

    # Silhouette constrain (fast grid)
    crop = rock[ymin : ymax + 1, xmin : xmax + 1]
    step = max(1, min(bw, bh) // 180)
    mh, mw = bh // step, bw // step
    mask_s = np.zeros((mh, mw), dtype=bool)
    for iy in range(mh):
        for ix in range(mw):
            block = crop[iy * step : (iy + 1) * step, ix * step : (ix + 1) * step]
            mask_s[iy, ix] = block.size > 0 and float(block.mean()) >= 0.28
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
    for _ in range(3):
        for v in bm.verts:
            u = v.co.x / world_w + 0.5
            vv = 1.0 - v.co.z / max(world_h, 1e-6)
            ix = int(np.clip(u * (mw - 1), 0, mw - 1))
            iy = int(np.clip(vv * (mh - 1), 0, mh - 1))
            if mask_s[iy, ix]:
                continue
            nix, niy = int(nearest[iy, ix, 0]), int(nearest[iy, ix, 1])
            if nix < 0:
                continue
            nx = ((nix + 0.5) / mw - 0.5) * world_w
            nz = (1.0 - (niy + 0.5) / mh) * world_h
            v.co.x = 0.82 * nx + 0.18 * v.co.x
            v.co.z = max(0.0, 0.82 * nz + 0.18 * v.co.z)
    zmin = min(v.co.z for v in bm.verts)
    for v in bm.verts:
        v.co.z -= zmin
    bm.to_mesh(obj.data)
    bm.free()

    # Manifold remesh
    bpy.context.view_layer.objects.active = obj
    obj.select_set(True)
    mod = obj.modifiers.new("V23P_Heal", "REMESH")
    mod.mode = "VOXEL"
    mod.voxel_size = 0.014
    mod.use_smooth_shade = False
    bpy.ops.object.modifier_apply(modifier=mod.name)
    bpy.ops.object.mode_set(mode="EDIT")
    bpy.ops.mesh.select_all(action="SELECT")
    bpy.ops.mesh.remove_doubles(threshold=0.0003)
    bpy.ops.mesh.normals_make_consistent(inside=False)
    bpy.ops.object.mode_set(mode="OBJECT")
    # drop loose
    bpy.ops.object.mode_set(mode="EDIT")
    bpy.ops.mesh.select_all(action="SELECT")
    bpy.ops.mesh.separate(type="LOOSE")
    bpy.ops.object.mode_set(mode="OBJECT")
    parts = [o for o in bpy.context.selected_objects if o.type == "MESH"]
    if len(parts) > 1:
        parts = sorted(parts, key=lambda o: len(o.data.vertices), reverse=True)
        obj = parts[0]
        obj.name = "ROCK_V2_3"
        for p in parts[1:]:
            bpy.data.objects.remove(p, do_unlink=True)

    bm = bmesh.new()
    bm.from_mesh(obj.data)
    nonman = sum(1 for e in bm.edges if not e.is_manifold)
    bm.free()
    log(f"nonman={nonman} verts={len(obj.data.vertices)}")

    # Clay + front render
    mat = bpy.data.materials.get("MAT_V23_Clay")
    if mat is None:
        mat = bpy.data.materials.new("MAT_V23_Clay")
        mat.use_nodes = True
        bsdf = mat.node_tree.nodes.get("Principled BSDF")
        if bsdf:
            bsdf.inputs["Base Color"].default_value = (0.4, 0.4, 0.42, 1)
            bsdf.inputs["Roughness"].default_value = 0.93
    obj.data.materials.clear()
    obj.data.materials.append(mat)

    for name in ("REF_Front_RenderPlate", "REF_Front_Approved_Rock", "GUIDE_Ground_Plane"):
        o = bpy.data.objects.get(name)
        if o:
            o.hide_render = True

    orig = tuple(obj.rotation_euler)
    obj.rotation_euler = (math.radians(90), 0, 0)
    bpy.context.view_layer.update()
    deps = bpy.context.evaluated_depsgraph_get()
    eo = obj.evaluated_get(deps)
    bb = [eo.matrix_world @ Vector(c) for c in eo.bound_box]
    xs, ys, zs = [v.x for v in bb], [v.y for v in bb], [v.z for v in bb]
    cd = bpy.data.cameras.get("CAM_V23_TrueFront") or bpy.data.cameras.new("CAM_V23_TrueFront")
    cd.type = "ORTHO"
    cd.ortho_scale = max(max(xs) - min(xs), (max(ys) - min(ys)) * (1024 / 607)) * 1.03
    cam = bpy.data.objects.get("CAM_V23_TrueFront")
    if cam is None:
        cam = bpy.data.objects.new("CAM_V23_TrueFront", cd)
        bpy.context.scene.collection.objects.link(cam)
    cam.data = cd
    cam.location = (0.5 * (min(xs) + max(xs)), 0.5 * (min(ys) + max(ys)), max(zs) + 5)
    cam.rotation_euler = (0, 0, 0)
    sc = bpy.context.scene
    sc.camera = cam
    sc.render.resolution_x, sc.render.resolution_y = 1024, 607
    sc.render.resolution_percentage = 100
    # sil
    mat_e = bpy.data.materials.get("MAT_V23_Sil")
    if mat_e is None:
        mat_e = bpy.data.materials.new("MAT_V23_Sil")
        mat_e.use_nodes = True
        nt = mat_e.node_tree
        nt.nodes.clear()
        out = nt.nodes.new("ShaderNodeOutputMaterial")
        em = nt.nodes.new("ShaderNodeEmission")
        em.inputs[0].default_value = (1, 1, 1, 1)
        nt.links.new(em.outputs[0], out.inputs[0])
    obj.data.materials.clear()
    obj.data.materials.append(mat_e)
    sc.render.filepath = str(REVIEW / "front_sil.png")
    bpy.ops.render.render(write_still=True)
    obj.data.materials.clear()
    obj.data.materials.append(mat)
    sc.render.filepath = str(REVIEW / "front_clay.png")
    bpy.ops.render.render(write_still=True)
    obj.rotation_euler = orig

    # Refresh key clay angles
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
    r = 3.5

    def orbit(name, loc):
        cdata = bpy.data.cameras.get(name) or bpy.data.cameras.new(name)
        cdata.type = "PERSP"
        c = bpy.data.objects.get(name)
        if c is None:
            c = bpy.data.objects.new(name, cdata)
            bpy.context.scene.collection.objects.link(c)
        c.data = cdata
        c.location = loc
        c.rotation_euler = (Vector(target) - Vector(loc)).to_track_quat("-Z", "Y").to_euler()
        return c

    for fname, loc in {
        "three_quarter_a_clay.png": (target.x + r * 0.75, target.y + r * 0.75, target.z + 0.5),
        "three_quarter_b_clay.png": (target.x - r * 0.7, target.y + r * 0.8, target.z + 0.45),
        "right_clay.png": (target.x + r, target.y, target.z + 0.3),
        "left_clay.png": (target.x - r, target.y, target.z + 0.3),
        "rear_clay.png": (target.x, target.y - r, target.z + 0.25),
    }.items():
        sc.camera = orbit(f"CAM_{fname}", loc)
        sc.render.resolution_x, sc.render.resolution_y = 1280, 720
        sc.render.filepath = str(REVIEW / fname)
        bpy.ops.render.render(write_still=True)

    subprocess.check_call(
        [
            "python",
            str(ROOT / "orient_front_helper.py"),
            str(REVIEW / "front_sil.png"),
            str(REVIEW / "front_clay.png"),
            str(REF),
            str(ROOT / "v2_build" / "sil_mask.png"),
            str(REVIEW),
            str(REVIEW / "silhouette_metrics.json"),
        ]
    )
    metrics = json.loads((REVIEW / "silhouette_metrics.json").read_text(encoding="utf-8"))
    log(f"IoU={metrics.get('iou')} peak={metrics.get('model_moments', {}).get('peak_x')}")

    bpy.ops.object.select_all(action="DESELECT")
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj
    bpy.ops.export_scene.gltf(
        filepath=str(GLB), use_selection=True, export_format="GLB", export_apply=True, export_materials="EXPORT", export_yup=True
    )
    bpy.ops.wm.save_mainfile()

    for p, mt in stamps.items():
        assert abs(Path(p).stat().st_mtime - mt) < 0.01

    report = json.loads((REVIEW / "v2_3_report.json").read_text(encoding="utf-8")) if (REVIEW / "v2_3_report.json").is_file() else {}
    report.update(
        {
            "status": "ready_for_founder_review_NOT_approved",
            "peak_refine": True,
            "silhouette_metrics": metrics,
            "nonmanifold_edges": nonman,
            "verts": len(obj.data.vertices),
            "faces": len(obj.data.polygons),
        }
    )
    (REVIEW / "v2_3_report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    (REVIEW / "v2_3_report.txt").write_text(json.dumps(report, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
