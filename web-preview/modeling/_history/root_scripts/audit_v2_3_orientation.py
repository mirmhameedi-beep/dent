#!/usr/bin/env python3
"""V2.3 forensic orientation + geometry audit. READ-ONLY on mesh (no save of modified mesh).

Writes diagnostics under v2_3_audit/ only. Does not overwrite V2.3 blend/GLB.
"""
from __future__ import annotations

import json
import math
from pathlib import Path

import bpy
import bmesh
import numpy as np
from mathutils import Vector, Matrix

ROOT = Path(__file__).resolve().parent
BLEND = ROOT / "Dent_Rock_V2_3_Development.blend"
NPZ = ROOT / "v2_build" / "silhouette_data.npz"
REF = ROOT.parent / "references" / "approved-rock-reference.png"
OUT = ROOT / "v2_3_audit"
OUT.mkdir(parents=True, exist_ok=True)


def log(m: str) -> None:
    print(f"[audit] {m}", flush=True)


def principal_axes(obj):
    """Covariance PCA of vertex positions (world)."""
    deps = bpy.context.evaluated_depsgraph_get()
    eo = obj.evaluated_get(deps)
    mesh = eo.to_mesh()
    pts = np.array([(eo.matrix_world @ v.co)[:] for v in mesh.vertices], dtype=np.float64)
    eo.to_mesh_clear()
    c = pts.mean(axis=0)
    X = pts - c
    cov = X.T @ X / max(len(pts) - 1, 1)
    eigvals, eigvecs = np.linalg.eigh(cov)
    order = np.argsort(eigvals)[::-1]
    return {
        "centroid": c.tolist(),
        "eigenvalues": eigvals[order].tolist(),
        "eigenvectors_cols": eigvecs[:, order].T.tolist(),  # rows = principal axes
        "extents_along_pca": [
            float(((X @ eigvecs[:, order[i]]).max() - (X @ eigvecs[:, order[i]]).min()))
            for i in range(3)
        ],
    }


def bbox_info(obj):
    deps = bpy.context.evaluated_depsgraph_get()
    eo = obj.evaluated_get(deps)
    bb = [eo.matrix_world @ Vector(c) for c in eo.bound_box]
    xs, ys, zs = [v.x for v in bb], [v.y for v in bb], [v.z for v in bb]
    return {
        "min": [min(xs), min(ys), min(zs)],
        "max": [max(xs), max(ys), max(zs)],
        "size": [max(xs) - min(xs), max(ys) - min(ys), max(zs) - min(zs)],
        "center": [0.5 * (min(xs) + max(xs)), 0.5 * (min(ys) + max(ys)), 0.5 * (min(zs) + max(zs))],
        "aspect_xz": (max(xs) - min(xs)) / max(max(zs) - min(zs), 1e-9),
        "aspect_xy": (max(xs) - min(xs)) / max(max(ys) - min(ys), 1e-9),
        "aspect_photo_ref": 1024 / 607,
    }


def geometry_defect_stats(obj):
    bm = bmesh.new()
    bm.from_mesh(obj.data)
    bm.normal_update()
    # Underside: faces with normal pointing down (-Z) and large area, low slope variation
    down_planar = 0
    horizontal_layers = 0  # |nz| high, large face
    wall_y = 0
    total_area = 0.0
    down_area = 0.0
    for f in bm.faces:
        a = f.calc_area()
        total_area += a
        n = f.normal
        verts = [v.co for v in f.verts]
        dx = max(v.x for v in verts) - min(v.x for v in verts)
        dy = max(v.y for v in verts) - min(v.y for v in verts)
        dz = max(v.z for v in verts) - min(v.z for v in verts)
        if n.z < -0.85 and a > 0.002:
            down_planar += 1
            down_area += a
        if abs(n.z) > 0.9 and a > 0.003 and dx > 0.05 and dy > 0.05:
            horizontal_layers += 1
        if dy > 0.15 and a > 0.002 and (dx < 0.05 or dz < 0.05):
            wall_y += 1
    # Curvature proxy: mean |n - nbr|
    sharp = []
    for v in bm.verts:
        if not v.link_edges:
            continue
        nbr = Vector((0, 0, 0))
        c = 0
        for e in v.link_edges:
            nbr += e.other_vert(v).normal
            c += 1
        if c:
            nbr /= c
            sharp.append((v.normal - nbr).length)
    # Peak vertex: max Z, report its X normalized by bbox
    zs = [v.co.z for v in bm.verts]
    zmax = max(zs)
    peak_verts = [v for v in bm.verts if abs(v.co.z - zmax) < 1e-4]
    peak_x = float(np.mean([v.co.x for v in peak_verts]))
    xs = [v.co.x for v in bm.verts]
    xmin, xmax = min(xs), max(xs)
    peak_x_norm = (peak_x - xmin) / max(xmax - xmin, 1e-9)
    nonman = sum(1 for e in bm.edges if not e.is_manifold)
    info = {
        "verts": len(bm.verts),
        "faces": len(bm.faces),
        "nonmanifold": nonman,
        "down_facing_planar_faces": down_planar,
        "down_facing_area_frac": down_area / max(total_area, 1e-9),
        "near_horizontal_large_faces": horizontal_layers,
        "y_extrusion_wall_faces": wall_y,
        "mean_sharpness": float(np.mean(sharp)) if sharp else 0.0,
        "median_sharpness": float(np.median(sharp)) if sharp else 0.0,
        "peak_world_x": peak_x,
        "peak_x_norm_in_bbox": peak_x_norm,
        "z_max": zmax,
    }
    bm.free()
    return info


def make_cam(name, loc, track_target, ortho_scale=None, up="Z"):
    cd = bpy.data.cameras.get(name) or bpy.data.cameras.new(name)
    if ortho_scale is not None:
        cd.type = "ORTHO"
        cd.ortho_scale = ortho_scale
    else:
        cd.type = "PERSP"
        cd.lens = 50
    cam = bpy.data.objects.get(name)
    if cam is None:
        cam = bpy.data.objects.new(name, cd)
        bpy.context.scene.collection.objects.link(cam)
    cam.data = cd
    cam.location = loc
    cam.rotation_euler = (Vector(track_target) - Vector(loc)).to_track_quat("-Z", up).to_euler()
    return cam


def render(cam, path, res=(1024, 607)):
    sc = bpy.context.scene
    sc.camera = cam
    sc.render.engine = "BLENDER_EEVEE"
    sc.render.resolution_x, sc.render.resolution_y = res
    sc.render.resolution_percentage = 100
    sc.render.film_transparent = False
    sc.render.image_settings.file_format = "PNG"
    sc.render.filepath = str(path)
    bpy.ops.render.render(write_still=True)
    log(f"render {path.name}")


def main():
    bpy.ops.wm.open_mainfile(filepath=str(BLEND))
    # DO NOT save this file at end with mesh changes — we only add temp cams/renders
    obj = bpy.data.objects.get("ROCK_V2_3")
    if obj is None:
        meshes = [o for o in bpy.data.objects if o.type == "MESH"]
        obj = max(meshes, key=lambda o: len(o.data.vertices))

    for name in ("REF_Front_RenderPlate", "REF_Front_Approved_Rock", "GUIDE_Ground_Plane"):
        o = bpy.data.objects.get(name)
        if o:
            o.hide_render = True

    # Clay for visibility
    mat = bpy.data.materials.get("MAT_V23_Clay")
    if mat is None:
        mat = bpy.data.materials.new("MAT_AUDIT_Clay")
        mat.use_nodes = True
        bsdf = mat.node_tree.nodes.get("Principled BSDF")
        if bsdf:
            bsdf.inputs["Base Color"].default_value = (0.45, 0.45, 0.47, 1)
            bsdf.inputs["Roughness"].default_value = 0.92
    obj.data.materials.clear()
    obj.data.materials.append(mat)

    # Emission for silhouette
    mat_e = bpy.data.materials.get("MAT_AUDIT_Sil")
    if mat_e is None:
        mat_e = bpy.data.materials.new("MAT_AUDIT_Sil")
        mat_e.use_nodes = True
        nt = mat_e.node_tree
        nt.nodes.clear()
        out = nt.nodes.new("ShaderNodeOutputMaterial")
        em = nt.nodes.new("ShaderNodeEmission")
        em.inputs[0].default_value = (1, 1, 1, 1)
        nt.links.new(em.outputs[0], out.inputs[0])
    mat_e.use_backface_culling = False

    data = np.load(NPZ)
    world_w = float(data["world_w"])
    world_h = float(data["world_h"])
    peak_rel_x = float(data["peak_rel_x"])

    # --- Transform report ---
    loc, rot, scale = obj.matrix_world.decompose()
    rot_e = rot.to_euler()
    transform = {
        "object_name": obj.name,
        "location": list(loc),
        "rotation_euler_deg": [math.degrees(a) for a in rot_e],
        "rotation_quaternion": list(rot),
        "scale": list(scale),
        "delta_location": list(obj.delta_location),
        "delta_rotation_euler_deg": [math.degrees(a) for a in obj.delta_rotation_euler],
        "delta_scale": list(obj.delta_scale),
        "parent": obj.parent.name if obj.parent else None,
        "constraints": [c.type for c in obj.constraints],
        "matrix_world": [list(row) for row in obj.matrix_world],
    }

    # Existing cameras
    cams = {}
    for o in bpy.data.objects:
        if o.type == "CAMERA":
            look = o.matrix_world.to_quaternion() @ Vector((0, 0, -1))
            cams[o.name] = {
                "location": list(o.location),
                "rotation_euler_deg": [math.degrees(a) for a in o.rotation_euler],
                "type": o.data.type,
                "ortho_scale": getattr(o.data, "ortho_scale", None) if o.data.type == "ORTHO" else None,
                "look_dir_world": list(look),
            }

    bb = bbox_info(obj)
    pca = principal_axes(obj)
    geo = geometry_defect_stats(obj)

    # Intended front: camera at +Y looking -Y, Z up, framing XZ silhouette
    # This matches construction: silhouette in XZ, depth in Y
    cx, cy, cz = bb["center"]
    sx, sy, sz = bb["size"]
    margin = 1.04
    ortho = max(sx, sz * (1024 / 607)) * margin

    # A) Geometric front (+Y → -Y), Z-up — NO object rotation
    cam_front = make_cam(
        "AUDIT_Front_PlusY",
        (cx, bb["max"][1] + 5.0, cz),
        (cx, cy, cz),
        ortho_scale=ortho,
        up="Z",
    )
    # Force exact euler if track fails: Rx(90) from +Y
    # Verify look
    look_a = cam_front.matrix_world.to_quaternion() @ Vector((0, 0, -1))
    log(f"AUDIT_Front_PlusY look={look_a}")

    # B) Same as prior V2.3 pipeline: temporary object Rx(90) + top ortho — for comparison ONLY
    # We will rotate object, render, then restore — mesh data unchanged, transform restored
    orig_rot = tuple(obj.rotation_euler)
    orig_loc = tuple(obj.location)

    # Render A sil + clay without touching object rotation
    obj.data.materials.clear()
    obj.data.materials.append(mat_e)
    render(cam_front, OUT / "front_geo_plusY_sil.png", (1024, 607))
    obj.data.materials.clear()
    obj.data.materials.append(mat)
    render(cam_front, OUT / "front_geo_plusY_clay.png", (1024, 607))

    # C) Blender "Front" convention: from -Y looking +Y
    cam_minus = make_cam(
        "AUDIT_Front_MinusY",
        (cx, bb["min"][1] - 5.0, cz),
        (cx, cy, cz),
        ortho_scale=ortho,
        up="Z",
    )
    obj.data.materials.clear()
    obj.data.materials.append(mat_e)
    render(cam_minus, OUT / "front_geo_minusY_sil.png", (1024, 607))
    obj.data.materials.clear()
    obj.data.materials.append(mat)
    render(cam_minus, OUT / "front_geo_minusY_clay.png", (1024, 607))

    # D) Reproduce V2.3 "true front" trick (Rx90 + look -Z) then restore object
    obj.rotation_euler = (math.radians(90), 0, 0)
    bpy.context.view_layer.update()
    bb2 = bbox_info(obj)
    cx2, cy2, cz2 = bb2["center"]
    sx2, sy2, sz2 = bb2["size"]
    # After Rx90: former XZ is in X(-Y); former Y is Z. Top view looks at former front/back.
    ortho2 = max(sx2, sy2 * (1024 / 607)) * margin
    cam_rx = make_cam(
        "AUDIT_Rx90_Top",
        (cx2, cy2, bb2["max"][2] + 5.0),
        (cx2, cy2, cz2),
        ortho_scale=ortho2,
        up="Y",
    )
    # Default look -Z with cam above
    cam_rx.location = (cx2, cy2, bb2["max"][2] + 5.0)
    cam_rx.rotation_euler = (0, 0, 0)
    obj.data.materials.clear()
    obj.data.materials.append(mat_e)
    render(cam_rx, OUT / "front_pipeline_Rx90_sil.png", (1024, 607))
    obj.data.materials.clear()
    obj.data.materials.append(mat)
    render(cam_rx, OUT / "front_pipeline_Rx90_clay.png", (1024, 607))
    # Restore object transform IMMEDIATELY
    obj.rotation_euler = orig_rot
    obj.location = orig_loc
    bpy.context.view_layer.update()

    # Three-quarter for geometry defects (no mesh change)
    r = max(sx, sy, sz) * 1.8
    target = Vector(bb["center"])
    cam_tq = make_cam(
        "AUDIT_TQ",
        (target.x + r * 0.75, target.y + r * 0.75, target.z + r * 0.35),
        target,
        ortho_scale=None,
        up="Y",
    )
    render(cam_tq, OUT / "three_quarter_audit_clay.png", (1280, 720))

    # Underside view
    cam_under = make_cam(
        "AUDIT_Under",
        (target.x, target.y - 0.2, target.z - r * 0.9),
        target,
        ortho_scale=None,
        up="Y",
    )
    render(cam_under, OUT / "underside_audit_clay.png", (1280, 720))

    # Side view (+X)
    cam_side = make_cam(
        "AUDIT_Right",
        (bb["max"][0] + 5.0, cy, cz),
        (cx, cy, cz),
        ortho_scale=max(sy, sz) * 1.1,
        up="Z",
    )
    render(cam_side, OUT / "side_plusX_ortho_clay.png", (1024, 607))

    report = {
        "status": "forensic_audit_NOT_approved",
        "mesh_modified": False,
        "blend_saved": False,
        "transform": transform,
        "existing_cameras": cams,
        "bbox": bb,
        "pca": pca,
        "geometry_defects": geo,
        "construction_intent": {
            "silhouette_plane": "XZ",
            "depth_axis": "Y (negative = rear)",
            "peak_rel_x_photo": peak_rel_x,
            "world_w": world_w,
            "world_h": world_h,
            "intended_front_camera": "+Y looking toward -Y, world +Z up",
        },
        "renders": {
            "front_geo_plusY": "front_geo_plusY_clay.png / _sil.png",
            "front_geo_minusY": "front_geo_minusY_clay.png / _sil.png",
            "front_pipeline_Rx90": "front_pipeline_Rx90_clay.png / _sil.png (object temporarily Rx90 then restored)",
            "three_quarter": "three_quarter_audit_clay.png",
            "underside": "underside_audit_clay.png",
            "side": "side_plusX_ortho_clay.png",
        },
        "prior_v23_review_note": (
            "v2_3_review/front_clay.png was produced with object Rx(90)+top ortho, "
            "then image flip_ud for IoU — not a pure +Y front camera on unrotated mesh"
        ),
    }
    (OUT / "orientation_raw.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    log("wrote orientation_raw.json — mesh NOT saved")
    # Explicitly do not save blend
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
