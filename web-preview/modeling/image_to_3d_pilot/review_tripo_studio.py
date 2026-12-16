#!/usr/bin/env python3
"""Import Tripo Studio raw GLB → TRUE CAM_Front_Ortho review (no LR overwrite of fronts).

Run:
  blender --background --python review_tripo_studio.py
"""
from __future__ import annotations

import json
import math
import shutil
import sys
from pathlib import Path

import bpy
from mathutils import Matrix, Vector

ROOT = Path(__file__).resolve().parent
RAW_GLB = ROOT / "candidates" / "tripo" / "raw" / "tripo_studio_h35_pbr_meshopt.glb"
INSPECT_DIR = ROOT / "candidates" / "tripo" / "inspection"
OUT = ROOT / "comparisons" / "tripo_studio"
REF = ROOT / "input" / "approved-rock-reference.png"
BLEND_OUT = ROOT / "candidates" / "tripo" / "Dent_TripoStudio_Pilot_Eval.blend"


def log(msg: str) -> None:
    print(f"[tripo-review] {msg}", flush=True)


def reset_scene() -> None:
    bpy.ops.wm.read_factory_settings(use_empty=True)
    sc = bpy.context.scene
    sc.render.engine = "CYCLES"
    sc.cycles.samples = 32
    sc.cycles.use_denoising = True
    try:
        sc.cycles.device = "GPU"
    except Exception:
        pass
    world = bpy.data.worlds.new("World")
    sc.world = world
    world.use_nodes = True
    bg = world.node_tree.nodes.get("Background")
    if bg:
        bg.inputs[0].default_value = (0.08, 0.08, 0.09, 1)
        bg.inputs[1].default_value = 0.6


def import_glb(path: Path):
    before = set(bpy.data.objects)
    bpy.ops.import_scene.gltf(filepath=str(path))
    imported = [o for o in bpy.data.objects if o not in before]
    meshes = [o for o in imported if o.type == "MESH"]
    if not meshes:
        raise RuntimeError("No mesh imported from GLB")
    # Join multiple mesh parts into one review object
    bpy.ops.object.select_all(action="DESELECT")
    for o in meshes:
        o.select_set(True)
    bpy.context.view_layer.objects.active = meshes[0]
    if len(meshes) > 1:
        bpy.ops.object.join()
    obj = bpy.context.view_layer.objects.active
    obj.name = "ROCK_TRIPO_STUDIO"
    # Apply any import parents
    bpy.ops.object.parent_clear(type="CLEAR_KEEP_TRANSFORM")
    bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)
    return obj


def dent_axis_fix(obj) -> dict:
    """Map imported glTF orientation into Dent front contract (silhouette in XZ, look −Y).

    Try identity first; if the mesh is flatter in XZ than XY/YZ, rotate so the
    dominant frontal plane is XZ.
    """
    # Compute AABB spans in current orientation
    coords = [obj.matrix_world @ Vector(c) for c in obj.bound_box]
    xs = [v.x for v in coords]
    ys = [v.y for v in coords]
    zs = [v.z for v in coords]
    sx, sy, sz = max(xs) - min(xs), max(ys) - min(ys), max(zs) - min(zs)
    note = "identity_after_gltf_import"
    # Tripo/glTF often leaves +Y as up. Dent wants +Z up. Blender glTF importer
    # usually already converts Y-up→Z-up; if Z is tiny vs Y, rotate Rx -90.
    if sy > sz * 1.35 and sy > sx * 0.55:
        obj.rotation_euler = (math.radians(-90.0), 0.0, 0.0)
        bpy.ops.object.transform_apply(location=False, rotation=True, scale=False)
        note = "applied_Rx-90_y_up_to_z_up"
        coords = [obj.matrix_world @ Vector(c) for c in obj.bound_box]
        xs = [v.x for v in coords]
        ys = [v.y for v in coords]
        zs = [v.z for v in coords]
        sx, sy, sz = max(xs) - min(xs), max(ys) - min(ys), max(zs) - min(zs)
    # Center at origin; keep on ground-ish (min Z = 0)
    cx = 0.5 * (min(xs) + max(xs))
    cy = 0.5 * (min(ys) + max(ys))
    cz_min = min(zs)
    obj.location -= Vector((cx, cy, cz_min))
    bpy.ops.object.transform_apply(location=True, rotation=False, scale=False)
    # Fit width ~1.6 (reference rock visual scale in prior pilots)
    coords = [v.co.copy() for v in obj.data.vertices]
    sx = max(v.x for v in coords) - min(v.x for v in coords)
    if sx > 1e-6:
        scale = 1.6 / sx
        obj.scale = (scale, scale, scale)
        bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)
    obj.location = (0, 0, 0)
    obj.rotation_euler = (0, 0, 0)
    obj.scale = (1, 1, 1)
    return {"axis_note": note, "pre_fit_spans": [sx, sy, sz]}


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
    up = cam.matrix_world.to_quaternion() @ Vector((0, 1, 0))
    right = cam.matrix_world.to_quaternion() @ Vector((1, 0, 0))
    return cam, {
        "location": list(cam.location),
        "rotation_euler_deg": [math.degrees(a) for a in cam.rotation_euler],
        "ortho_scale": float(cam_data.ortho_scale),
        "look": [round(look.x, 4), round(look.y, 4), round(look.z, 4)],
        "up": [round(up.x, 4), round(up.y, 4), round(up.z, 4)],
        "right": [round(right.x, 4), round(right.y, 4), round(right.z, 4)],
    }


def clay_mat():
    mat = bpy.data.materials.get("MAT_Tripo_Clay") or bpy.data.materials.new("MAT_Tripo_Clay")
    mat.use_nodes = True
    bsdf = mat.node_tree.nodes.get("Principled BSDF")
    if bsdf:
        bsdf.inputs["Base Color"].default_value = (0.40, 0.40, 0.42, 1)
        bsdf.inputs["Roughness"].default_value = 0.93
        if "Metallic" in bsdf.inputs:
            bsdf.inputs["Metallic"].default_value = 0.0
    return mat


def sil_mat():
    mat = bpy.data.materials.get("MAT_Tripo_Sil")
    if mat is None:
        mat = bpy.data.materials.new("MAT_Tripo_Sil")
        mat.use_nodes = True
        nt = mat.node_tree
        nt.nodes.clear()
        out = nt.nodes.new("ShaderNodeOutputMaterial")
        em = nt.nodes.new("ShaderNodeEmission")
        em.inputs[0].default_value = (1, 1, 1, 1)
        nt.links.new(em.outputs[0], out.inputs[0])
    return mat


def add_light():
    light_data = bpy.data.lights.new("KEY", type="AREA")
    light_data.energy = 120
    light_data.size = 3.0
    light = bpy.data.objects.new("KEY", light_data)
    bpy.context.scene.collection.objects.link(light)
    light.location = (1.5, 2.5, 3.0)
    fill = bpy.data.lights.new("FILL", type="AREA")
    fill.energy = 40
    fill.size = 4.0
    fo = bpy.data.objects.new("FILL", fill)
    bpy.context.scene.collection.objects.link(fo)
    fo.location = (-2.0, 1.0, 2.0)


def render(cam, path: Path, res=(1024, 607), transparent=False):
    sc = bpy.context.scene
    sc.camera = cam
    sc.render.resolution_x, sc.render.resolution_y = res
    sc.render.resolution_percentage = 100
    sc.render.film_transparent = transparent
    sc.render.image_settings.file_format = "PNG"
    sc.render.filepath = str(path)
    bpy.ops.render.render(write_still=True)
    log(f"render {path.name}")


def silhouette_iou(model_png: Path, ref_png: Path) -> dict:
    # Lazy import — Blender's bundled Python may lack PIL; fall back to raw PNG via bpy
    try:
        from PIL import Image, ImageOps
        import numpy as np
    except Exception as e:
        return {"error": f"PIL/numpy unavailable: {e}"}

    def mask_from_render(path: Path):
        im = Image.open(path).convert("RGBA")
        arr = np.asarray(im)
        # white emission silhouette or alpha
        rgb = arr[..., :3].astype(np.float32)
        a = arr[..., 3].astype(np.float32) / 255.0
        lum = rgb.mean(axis=2) / 255.0
        m = ((lum > 0.2) | (a > 0.1)).astype(np.uint8)
        return m

    def mask_from_ref(path: Path):
        im = Image.open(path).convert("RGBA")
        arr = np.asarray(im)
        a = arr[..., 3].astype(np.float32) / 255.0
        rgb = arr[..., :3].astype(np.float32)
        # rock is opaque foreground on photo; use alpha if present else luminance threshold
        if a.mean() < 0.99:
            m = (a > 0.15).astype(np.uint8)
        else:
            # dark-ish rock on lighter bg — use Otsu-ish via percentile
            lum = rgb.mean(axis=2)
            # invert if background is brighter
            if lum.mean() > 120:
                m = (lum < np.percentile(lum, 62)).astype(np.uint8)
            else:
                m = (lum > np.percentile(lum, 35)).astype(np.uint8)
        return m

    mod = mask_from_render(model_png)
    ref = mask_from_ref(ref_png)
    # resize ref to model canvas
    ref_im = Image.fromarray(ref * 255).resize((mod.shape[1], mod.shape[0]), Image.NEAREST)
    ref = (np.asarray(ref_im) > 127).astype(np.uint8)

    def iou(a, b):
        inter = int((a & b).sum())
        union = int((a | b).sum())
        return inter / union if union else 0.0

    # absolute same-canvas
    abs_iou = iou(mod, ref)
    # LR compare-only (CAM Rz180 mirrors X)
    mod_lr = np.fliplr(mod)
    lr_iou = iou(mod_lr, ref)

    # bbox-normalized: crop to bbox then resize to common
    def bbox_norm(a):
        ys, xs = np.where(a > 0)
        if len(xs) == 0:
            return a
        crop = a[ys.min() : ys.max() + 1, xs.min() : xs.max() + 1]
        return np.asarray(
            Image.fromarray(crop * 255).resize((256, 256), Image.NEAREST)
        ) > 127

    bn_mod = bbox_norm(mod).astype(np.uint8)
    bn_ref = bbox_norm(ref).astype(np.uint8)
    bn_mod_lr = bbox_norm(mod_lr).astype(np.uint8)
    return {
        "absolute_iou_true_cam": abs_iou,
        "absolute_iou_lr_compare_only": lr_iou,
        "bbox_norm_iou_true_cam": float(iou(bn_mod, bn_ref)),
        "bbox_norm_iou_lr_compare_only": float(iou(bn_mod_lr, bn_ref)),
        "note": "LR metrics are compare-only; front_sil_TRUE_CAM.png / front_clay_TRUE_CAM.png are never LR-overwritten",
    }


def main() -> int:
    if not RAW_GLB.is_file():
        log(f"missing {RAW_GLB}")
        return 1
    OUT.mkdir(parents=True, exist_ok=True)
    INSPECT_DIR.mkdir(parents=True, exist_ok=True)
    inspect_glb = INSPECT_DIR / "tripo_studio_h35_pbr_meshopt_INSPECTION.glb"
    if not inspect_glb.is_file() or inspect_glb.stat().st_size != RAW_GLB.stat().st_size:
        shutil.copy2(RAW_GLB, inspect_glb)
        log(f"inspection copy → {inspect_glb.name}")

    reset_scene()
    add_light()
    obj = import_glb(inspect_glb)
    axis = dent_axis_fix(obj)
    cam, cam_info = ensure_front_cam(obj)

    # Preserve original materials for textured render
    original_mats = list(obj.data.materials)

    # Silhouette TRUE CAM
    obj.data.materials.clear()
    obj.data.materials.append(sil_mat())
    render(cam, OUT / "front_sil_TRUE_CAM.png", transparent=True)

    # Clay TRUE CAM
    obj.data.materials.clear()
    obj.data.materials.append(clay_mat())
    render(cam, OUT / "front_clay_TRUE_CAM.png", transparent=False)

    # Textured TRUE CAM (restore)
    obj.data.materials.clear()
    for m in original_mats:
        obj.data.materials.append(m)
    if not original_mats:
        obj.data.materials.append(clay_mat())
    render(cam, OUT / "front_textured_TRUE_CAM.png", transparent=False)

    # LR compare-only copies (explicit names)
    try:
        from PIL import Image, ImageOps

        ImageOps.mirror(Image.open(OUT / "front_clay_TRUE_CAM.png")).save(OUT / "front_clay_LR_COMPARE_ONLY.png")
        ImageOps.mirror(Image.open(OUT / "front_sil_TRUE_CAM.png")).save(OUT / "front_sil_LR_COMPARE_ONLY.png")
    except Exception as e:
        log(f"LR compare copies skipped: {e}")

    metrics = {}
    if REF.is_file():
        metrics = silhouette_iou(OUT / "front_sil_TRUE_CAM.png", REF)
        log(f"metrics {metrics}")

    # Side / 3Q quick views (clay)
    obj.data.materials.clear()
    obj.data.materials.append(clay_mat())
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
    span = max(max(v.x for v in bb) - min(v.x for v in bb), max(v.z for v in bb) - min(v.z for v in bb))
    for name, loc in {
        "three_quarter": (target.x + span * 1.2, target.y + span * 1.4, target.z + span * 0.55),
        "rear_ortho": (target.x, target.y - span * 2.2, target.z),
    }.items():
        cd = bpy.data.cameras.new(f"CAM_{name}")
        if name.endswith("ortho"):
            cd.type = "ORTHO"
            cd.ortho_scale = span * 1.3
        co = bpy.data.objects.new(f"CAM_{name}", cd)
        bpy.context.scene.collection.objects.link(co)
        co.location = loc
        co.rotation_euler = (target - Vector(loc)).to_track_quat("-Z", "Y").to_euler()
        render(co, OUT / f"{name}.png", res=(1024, 607) if "ortho" in name else (1280, 720))

    mesh_info = {
        "name": obj.name,
        "verts": len(obj.data.vertices),
        "faces": len(obj.data.polygons),
        "matrix_world_is_identity": all(
            abs(obj.matrix_world[i][j] - (1.0 if i == j else 0.0)) < 1e-5 for i in range(4) for j in range(4)
        ),
        **axis,
    }
    report = {
        "provider": "Tripo Studio",
        "raw_glb": str(RAW_GLB),
        "inspection_glb": str(inspect_glb),
        "mesh": mesh_info,
        "camera": cam_info,
        "silhouette_metrics": metrics,
        "outputs": {
            "front_sil_TRUE_CAM": str(OUT / "front_sil_TRUE_CAM.png"),
            "front_clay_TRUE_CAM": str(OUT / "front_clay_TRUE_CAM.png"),
            "front_textured_TRUE_CAM": str(OUT / "front_textured_TRUE_CAM.png"),
            "front_clay_LR_COMPARE_ONLY": str(OUT / "front_clay_LR_COMPARE_ONLY.png"),
            "front_sil_LR_COMPARE_ONLY": str(OUT / "front_sil_LR_COMPARE_ONLY.png"),
        },
    }
    (OUT / "review_report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    bpy.ops.wm.save_as_mainfile(filepath=str(BLEND_OUT))
    log(f"saved {BLEND_OUT.name}")
    log("DONE")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as e:
        log(f"FATAL {e}")
        raise
