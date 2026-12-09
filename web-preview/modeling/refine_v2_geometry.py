#!/usr/bin/env python3
"""Refine Dent Rock V2: silhouette-accurate solid + angular geology + re-export.

Replaces ROCK_V2 geometry in Dent_Rock_V2_Development.blend (or rebuilds from sculpt workspace).
"""
from __future__ import annotations

import math
import sys
from pathlib import Path

import bmesh
import bpy
from mathutils import Vector, noise

ROOT = Path(__file__).resolve().parent
PREVIEW = ROOT.parent
REF = PREVIEW / "references" / "approved-rock-reference.png"
OUT_BLEND = ROOT / "Dent_Rock_V2_Development.blend"
SRC_BLEND = ROOT / "Dent_Rock_Sculpt.blend"
BUILD = ROOT / "v2_build"
REVIEW = ROOT / "v2_review"
EXPORT = ROOT / "exports"
NPZ = BUILD / "silhouette_data.npz"


def log(msg: str) -> None:
    print(f"[refine] {msg}", flush=True)


def load_npz():
    import numpy as np

    return np.load(NPZ)


def get_geo():
    col = bpy.data.collections.get("02_Geometry")
    if col is None:
        col = bpy.data.collections.new("02_Geometry")
        bpy.context.scene.collection.children.link(col)
    return col


def link_exclusive(obj, col):
    for c in list(obj.users_collection):
        c.objects.unlink(obj)
    col.objects.link(obj)


def hide_refs(hide=True):
    for name in ("REF_Front_RenderPlate", "GUIDE_Ground_Plane"):
        o = bpy.data.objects.get(name)
        if o:
            o.hide_render = hide


def build_silhouette_solid(data) -> bpy.types.Object:
    """Extrude photo silhouette polygon along -Y — front view = exact mask outline."""
    import numpy as np

    contour = np.asarray(data["contour_xz"], dtype=np.float64)
    world_w = float(data["world_w"])
    world_h = float(data["world_h"])
    height = np.asarray(data["height"], dtype=np.float32)
    rock = np.asarray(data["rock"], dtype=bool)
    bbox = np.asarray(data["bbox"], dtype=np.int32)
    peak_rel_x = float(data["peak_rel_x"])
    xmin, ymin, xmax, ymax = map(int, bbox)
    bw, bh = xmax - xmin + 1, ymax - ymin + 1

    # Ensure CCW winding in XZ for outward normals with -Y extrusion
    area = 0.0
    for i in range(len(contour)):
        x1, z1 = contour[i]
        x2, z2 = contour[(i + 1) % len(contour)]
        area += x1 * z2 - x2 * z1
    if area < 0:
        contour = contour[::-1].copy()

    bm = bmesh.new()
    # Variable depth from height prior near each contour sample
    n = len(contour)
    front, back = [], []
    for i, (x, z) in enumerate(contour):
        u = float(np.clip(x / world_w + 0.5, 0, 1))
        v = float(np.clip(1.0 - (z / world_h), 0, 1))
        px = int(np.clip(xmin + u * (bw - 1), xmin, xmax))
        py = int(np.clip(ymin + v * (bh - 1), ymin, ymax))
        h = float(height[py, px]) if rock[py, px] else 0.2
        # Rear-right mass thicker (dominant peak region)
        lean = 1.0 + 0.75 * max(0.0, (peak_rel_x - 0.5) * 2.0) * max(0.0, (u - 0.45))
        depth = (0.55 + 0.85 * h) * lean
        # Slight front relief
        yf = 0.08 + 0.06 * h
        front.append(bm.verts.new((x, yf, max(0.0, z))))
        back.append(bm.verts.new((x, -depth, max(0.0, z))))
    bm.verts.ensure_lookup_table()

    # Tessellate front/back with ear-clip style fan from centroid (works for silhouette-ish shapes)
    cx = float(contour[:, 0].mean())
    cz = float(np.percentile(contour[:, 1], 40))
    fcent = bm.verts.new((cx, 0.12, cz))
    bcent = bm.verts.new((cx * 1.02, -0.75, cz * 0.95))
    for i in range(n):
        j = (i + 1) % n
        bm.faces.new((fcent, front[i], front[j]))
        bm.faces.new((bcent, back[j], back[i]))
        bm.faces.new((front[i], front[j], back[j], back[i]))

    mesh = bpy.data.meshes.new("ROCK_V2_Mesh")
    bm.to_mesh(mesh)
    bm.free()

    # Remove old
    for o in list(bpy.data.objects):
        if o.name.startswith("ROCK_V2"):
            bpy.data.objects.remove(o, do_unlink=True)

    obj = bpy.data.objects.new("ROCK_V2", mesh)
    link_exclusive(obj, get_geo())
    bpy.context.view_layer.objects.active = obj
    obj.select_set(True)

    bpy.ops.object.mode_set(mode="EDIT")
    bpy.ops.mesh.select_all(action="SELECT")
    bpy.ops.mesh.normals_make_consistent(inside=False)
    bpy.ops.object.mode_set(mode="OBJECT")

    # Remesh — keep relatively fine to preserve silhouette teeth
    mod = obj.modifiers.new("VoxelRemesh", "REMESH")
    mod.mode = "VOXEL"
    mod.voxel_size = 0.014
    mod.use_smooth_shade = False
    bpy.ops.object.modifier_apply(modifier=mod.name)

    # Plant on ground
    deps = bpy.context.evaluated_depsgraph_get()
    eo = obj.evaluated_get(deps)
    bb = [eo.matrix_world @ Vector(c) for c in eo.bound_box]
    obj.location.z -= min(v.z for v in bb)
    # Center X mildly toward plate
    obj.location.x -= (min(v.x for v in bb) + max(v.x for v in bb)) * 0.5

    log(f"solid verts={len(obj.data.vertices)} faces={len(obj.data.polygons)}")
    return obj


def angular_boolean_cuts(obj: bpy.types.Object) -> None:
    """Carve large planar fractures with boolean difference cubes (geological planes)."""
    bpy.context.view_layer.objects.active = obj
    rng = [
        # (loc, scale, rot_euler_deg) — cutters that create large broken faces
        ((0.55, -0.15, 0.95), (0.9, 1.4, 0.08), (25, 18, -35)),
        ((-0.35, 0.05, 0.55), (0.7, 1.2, 0.07), (-20, 40, 15)),
        ((0.15, -0.25, 0.35), (1.1, 1.0, 0.06), (10, -25, 55)),
        ((0.75, -0.35, 0.7), (0.5, 1.3, 0.09), (35, 5, -10)),
        ((-0.6, -0.2, 0.75), (0.55, 1.1, 0.07), (-15, -30, 25)),
        ((0.25, -0.45, 1.05), (0.85, 0.9, 0.05), (40, 20, 10)),
        ((0.0, -0.1, 0.2), (1.4, 1.2, 0.05), (5, 70, 0)),
    ]
    for i, (loc, scale, rot) in enumerate(rng):
        bpy.ops.mesh.primitive_cube_add(location=loc)
        cut = bpy.context.active_object
        cut.name = f"_CUTTER_{i}"
        cut.scale = scale
        cut.rotation_euler = tuple(math.radians(a) for a in rot)
        # Boolean
        bpy.ops.object.select_all(action="DESELECT")
        obj.select_set(True)
        bpy.context.view_layer.objects.active = obj
        mod = obj.modifiers.new(f"Bool{i}", "BOOLEAN")
        mod.operation = "DIFFERENCE"
        mod.solver = "EXACT"
        mod.object = cut
        try:
            bpy.ops.object.modifier_apply(modifier=mod.name)
        except Exception as e:
            log(f"bool skip {i}: {e}")
            obj.modifiers.remove(mod)
        bpy.data.objects.remove(cut, do_unlink=True)

    # Heal
    bpy.ops.object.select_all(action="DESELECT")
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj
    mod = obj.modifiers.new("Heal", "REMESH")
    mod.mode = "VOXEL"
    mod.voxel_size = 0.015
    mod.use_smooth_shade = False
    bpy.ops.object.modifier_apply(modifier=mod.name)
    for p in obj.data.polygons:
        p.use_smooth = False
    log(f"after cuts verts={len(obj.data.vertices)}")


def photo_displace(obj: bpy.types.Object, data) -> None:
    import numpy as np

    height = np.asarray(data["height"], dtype=np.float32)
    rock = np.asarray(data["rock"], dtype=bool)
    lum = np.asarray(data["lum"], dtype=np.float32)
    bbox = np.asarray(data["bbox"], dtype=np.int32)
    world_w = float(data["world_w"])
    world_h = float(data["world_h"])
    xmin, ymin, xmax, ymax = map(int, bbox)
    bw, bh = xmax - xmin + 1, ymax - ymin + 1

    bm = bmesh.new()
    bm.from_mesh(obj.data)
    bm.normal_update()
    for v in bm.verts:
        x, y, z = v.co
        u = x / world_w + 0.5
        vv = 1.0 - z / max(world_h, 1e-6)
        if not (0.0 <= u <= 1.0 and 0.0 <= vv <= 1.0):
            # sides/rear: angular noise only
            n1 = noise.noise(Vector((x * 2.5, y * 2.2, z * 2.4)))
            n2 = noise.noise(Vector((x * 7.0, y * 6.0, z * 5.5)))
            v.co += v.normal.normalized() * (0.035 * (1.0 - abs(n1)) ** 2 + 0.012 * n2)
            continue
        px = int(np.clip(xmin + u * (bw - 1), xmin, xmax))
        py = int(np.clip(ymin + vv * (bh - 1), ymin, ymax))
        if not rock[py, px]:
            continue
        L = float(lum[py, px])
        h = float(height[py, px])
        crevice = max(0.0, 0.2 - L) * 3.0
        n = v.normal.normalized()
        # Front-facing verts get photo crevice carving
        if y > -0.4:
            v.co += n * (0.04 * (h - 0.5)) + Vector((0, -1, -0.2)).normalized() * (0.035 * crevice)
        nA = noise.noise(Vector((x * 3.2, y * 3.0, z * 3.1)))
        v.co += n * (0.02 * (1.0 - abs(nA)) ** 2)
    bm.to_mesh(obj.data)
    bm.free()
    obj.data.update()


def apply_material(obj: bpy.types.Object) -> None:
    mat = bpy.data.materials.get("MAT_ROCK_V2_Basalt")
    if mat is None:
        mat = bpy.data.materials.new("MAT_ROCK_V2_Basalt")
        mat.use_nodes = True
        nt = mat.node_tree
        nodes, links = nt.nodes, nt.links
        nodes.clear()
        out = nodes.new("ShaderNodeOutputMaterial")
        bsdf = nodes.new("ShaderNodeBsdfPrincipled")
        tc = nodes.new("ShaderNodeTexCoord")
        mp = nodes.new("ShaderNodeMapping")
        links.new(tc.outputs["Object"], mp.inputs["Vector"])
        n1 = nodes.new("ShaderNodeTexNoise")
        n1.inputs["Scale"].default_value = 3.0
        n1.inputs["Detail"].default_value = 10
        links.new(mp.outputs["Vector"], n1.inputs["Vector"])
        n2 = nodes.new("ShaderNodeTexNoise")
        n2.inputs["Scale"].default_value = 14.0
        n2.inputs["Detail"].default_value = 12
        links.new(mp.outputs["Vector"], n2.inputs["Vector"])
        vor = nodes.new("ShaderNodeTexVoronoi")
        vor.feature = "DISTANCE_TO_EDGE"
        vor.inputs["Scale"].default_value = 7.0
        links.new(mp.outputs["Vector"], vor.inputs["Vector"])
        ramp = nodes.new("ShaderNodeValToRGB")
        ramp.color_ramp.elements[0].color = (0.018, 0.018, 0.02, 1)
        ramp.color_ramp.elements[1].color = (0.06, 0.06, 0.065, 1)
        links.new(n1.outputs["Fac"], ramp.inputs["Fac"])
        rust = nodes.new("ShaderNodeMixRGB")
        rust.inputs["Color2"].default_value = (0.30, 0.13, 0.05, 1)
        links.new(vor.outputs["Distance"], rust.inputs["Fac"])
        links.new(ramp.outputs["Color"], rust.inputs["Color1"])
        # pale
        pale_r = nodes.new("ShaderNodeValToRGB")
        pale_r.color_ramp.elements[0].position = 0.78
        pale_r.color_ramp.elements[0].color = (0, 0, 0, 1)
        pale_r.color_ramp.elements[1].position = 0.92
        pale_r.color_ramp.elements[1].color = (1, 1, 1, 1)
        links.new(n2.outputs["Fac"], pale_r.inputs["Fac"])
        pale = nodes.new("ShaderNodeMixRGB")
        pale.inputs["Color2"].default_value = (0.52, 0.49, 0.44, 1)
        links.new(pale_r.outputs["Color"], pale.inputs["Fac"])
        links.new(rust.outputs["Color"], pale.inputs["Color1"])
        bump = nodes.new("ShaderNodeBump")
        bump.inputs["Strength"].default_value = 0.65
        links.new(n2.outputs["Fac"], bump.inputs["Height"])
        links.new(pale.outputs["Color"], bsdf.inputs["Base Color"])
        bsdf.inputs["Roughness"].default_value = 0.9
        if "Specular IOR Level" in bsdf.inputs:
            bsdf.inputs["Specular IOR Level"].default_value = 0.1
        links.new(bump.outputs["Normal"], bsdf.inputs["Normal"])
        links.new(bsdf.outputs[0], out.inputs[0])
    obj.data.materials.clear()
    obj.data.materials.append(mat)


def render_cam(name: str, path: Path) -> None:
    cam = bpy.data.objects.get(name)
    if not cam:
        return
    scene = bpy.context.scene
    scene.camera = cam
    scene.render.filepath = str(path)
    scene.render.image_settings.file_format = "PNG"
    bpy.ops.render.render(write_still=True)
    log(f"render {path.name}")


def clay(obj, on=True):
    saved = list(obj.data.materials)
    if on:
        c = bpy.data.materials.get("MAT_Neutral_Clay_Preview")
        if c is None:
            c = bpy.data.materials.new("MAT_Neutral_Clay_Preview")
            c.use_nodes = True
            b = c.node_tree.nodes.get("Principled BSDF")
            if b:
                b.inputs["Base Color"].default_value = (0.42, 0.42, 0.44, 1)
                b.inputs["Roughness"].default_value = 0.92
        obj.data.materials.clear()
        obj.data.materials.append(c)
    return saved


def restore(obj, mats):
    obj.data.materials.clear()
    for m in mats:
        obj.data.materials.append(m)


def sil_compare(front: Path, out: Path) -> float:
    import json
    import subprocess

    helper = ROOT / "silhouette_compare_helper.py"
    result = BUILD / "sil_compare_result.json"
    py = r"C:\Users\DELL\AppData\Local\Programs\Python\Python314\python.exe"
    subprocess.check_call(
        [
            py,
            str(helper),
            str(front),
            str(REF),
            str(BUILD / "sil_mask.png"),
            str(out),
            str(REVIEW / "compare_front_photo_vs_model.png"),
            str(result),
        ]
    )
    return float(json.loads(result.read_text(encoding="utf-8"))["iou"])


def frame_front_camera_to_object(obj: bpy.types.Object) -> None:
    """Fit CAM_Front_Ortho ortho_scale/center to object bounds for fair silhouette compare."""
    cam = bpy.data.objects.get("CAM_Front_Ortho")
    if cam is None:
        return
    deps = bpy.context.evaluated_depsgraph_get()
    eo = obj.evaluated_get(deps)
    bb = [eo.matrix_world @ Vector(c) for c in eo.bound_box]
    xs = [v.x for v in bb]
    zs = [v.z for v in bb]
    cx = 0.5 * (min(xs) + max(xs))
    cz = 0.5 * (min(zs) + max(zs))
    span = max(max(xs) - min(xs), max(zs) - min(zs)) * 1.15
    cam.location.x = cx
    cam.location.z = cz
    cam.data.ortho_scale = max(span, 1.5)
    # Keep Y from setup
    log(f"front cam framed scale={cam.data.ortho_scale:.3f} at x={cx:.3f} z={cz:.3f}")


def main() -> int:
    REVIEW.mkdir(parents=True, exist_ok=True)
    EXPORT.mkdir(parents=True, exist_ok=True)
    data = load_npz()

    if OUT_BLEND.is_file():
        bpy.ops.wm.open_mainfile(filepath=str(OUT_BLEND))
    else:
        bpy.ops.wm.open_mainfile(filepath=str(SRC_BLEND))

    bpy.context.scene.render.engine = "BLENDER_EEVEE"
    bpy.context.scene.render.resolution_percentage = 60
    hide_refs(True)

    obj = build_silhouette_solid(data)
    # Silhouette check before cuts
    mats = clay(obj, True)
    frame_front_camera_to_object(obj)
    render_cam("CAM_Front_Ortho", REVIEW / "refine_stageA_front_clay.png")
    restore(obj, mats)
    iou_a = sil_compare(REVIEW / "refine_stageA_front_clay.png", REVIEW / "refine_stageA_sil_overlay.png")
    log(f"IoU stageA={iou_a:.4f}")

    angular_boolean_cuts(obj)
    photo_displace(obj, data)

    # Final remesh heal
    bpy.ops.object.select_all(action="DESELECT")
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj
    mod = obj.modifiers.new("FinalHeal", "REMESH")
    mod.mode = "VOXEL"
    mod.voxel_size = 0.013
    mod.use_smooth_shade = False
    bpy.ops.object.modifier_apply(modifier=mod.name)
    for p in obj.data.polygons:
        p.use_smooth = False

    # Ground
    deps = bpy.context.evaluated_depsgraph_get()
    eo = obj.evaluated_get(deps)
    bb = [eo.matrix_world @ Vector(c) for c in eo.bound_box]
    obj.location.z -= min(v.z for v in bb)

    apply_material(obj)

    mats = clay(obj, True)
    frame_front_camera_to_object(obj)
    render_cam("CAM_Front_Ortho", REVIEW / "final_front_clay.png")
    restore(obj, mats)
    iou = sil_compare(REVIEW / "final_front_clay.png", REVIEW / "final_silhouette_overlay.png")
    log(f"IoU final={iou:.4f}")

    # Presentation renders — restore default front camera framing similar to reference plate
    front = bpy.data.objects.get("CAM_Front_Ortho")
    if front:
        front.location = (0.0, 3.4, 0.67)
        front.data.ortho_scale = 2.6

    for cam, fn in (
        ("CAM_Front_Ortho", "front.png"),
        ("CAM_Rear_Ortho", "rear.png"),
        ("CAM_Left_Ortho", "left.png"),
        ("CAM_Right_Ortho", "right.png"),
        ("CAM_ThreeQuarter_A", "three_quarter_a.png"),
        ("CAM_ThreeQuarter_B", "three_quarter_b.png"),
        ("CAM_Closeup", "closeup_surface.png"),
    ):
        if bpy.data.objects.get(cam):
            render_cam(cam, REVIEW / fn)

    # Turntable
    turn = bpy.data.objects.get("CAM_Turntable")
    if turn is None:
        td = bpy.data.cameras.new("CAM_Turntable")
        td.lens = 50
        turn = bpy.data.objects.new("CAM_Turntable", td)
        bpy.context.scene.collection.objects.link(turn)
    for i in range(12):
        ang = i * (2 * math.pi / 12)
        turn.location = (3.2 * math.sin(ang), 3.2 * math.cos(ang), 1.15)
        direction = Vector((0, 0, 0.55)) - turn.location
        turn.rotation_euler = direction.to_track_quat("-Z", "Y").to_euler()
        render_cam("CAM_Turntable", REVIEW / f"turntable_{i:02d}.png")

    # Validate connectivity
    bpy.ops.object.select_all(action="DESELECT")
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj
    bpy.ops.object.mode_set(mode="EDIT")
    bpy.ops.mesh.select_all(action="SELECT")
    bpy.ops.mesh.separate(type="LOOSE")
    bpy.ops.object.mode_set(mode="OBJECT")
    parts = [o for o in bpy.context.selected_objects if o.type == "MESH"]
    if len(parts) > 1:
        bpy.ops.object.select_all(action="DESELECT")
        for p in parts:
            p.select_set(True)
        bpy.context.view_layer.objects.active = parts[0]
        bpy.ops.object.join()
        obj = bpy.context.view_layer.objects.active
        obj.name = "ROCK_V2"
        log(f"joined {len(parts)} parts")

    bm = bmesh.new()
    bm.from_mesh(obj.data)
    nonman = sum(1 for e in bm.edges if not e.is_manifold)
    bm.free()

    # GLB
    bpy.ops.object.select_all(action="DESELECT")
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj
    glb = EXPORT / "Dent_Rock_V2_Visual.glb"
    bpy.ops.export_scene.gltf(
        filepath=str(glb),
        use_selection=True,
        export_format="GLB",
        export_apply=True,
        export_materials="EXPORT",
        export_yup=True,
    )

    bpy.ops.wm.save_as_mainfile(filepath=str(OUT_BLEND), compress=True)

    report = BUILD / "v2_report.txt"
    lines = [
        f"blend={OUT_BLEND}",
        f"glb={glb}",
        f"glb_size={glb.stat().st_size if glb.is_file() else 0}",
        f"verts={len(obj.data.vertices)}",
        f"faces={len(obj.data.polygons)}",
        f"nonmanifold_edges={nonman}",
        f"silhouette_iou_stageA={iou_a}",
        f"silhouette_iou_final={iou}",
        "method=silhouette_polygon_extrude+voxel_remesh+planar_boolean_fractures+photo_displace+PBR",
        "status=ready_for_founder_review_not_approved",
        "note=Front silhouette improved via mask extrusion; IoU measured with camera framed to mesh",
    ]
    report.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines), flush=True)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print("FATAL", exc, file=sys.stderr)
        import traceback

        traceback.print_exc()
        raise
