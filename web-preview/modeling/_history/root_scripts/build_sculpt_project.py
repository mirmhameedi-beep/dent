#!/usr/bin/env python3
"""Build Dent_Rock_Sculpt.blend — modelling workspace only (no rock geometry).

Run with:
  blender --background --python build_sculpt_project.py
"""
from __future__ import annotations

import math
import sys
from pathlib import Path

import bpy

ROOT = Path(__file__).resolve().parent
PREVIEW = ROOT.parent
REF_PATH = PREVIEW / "references" / "approved-rock-reference.png"
BLEND_PATH = ROOT / "Dent_Rock_Sculpt.blend"
REPORT_PATH = ROOT / "setup_report.txt"


def clear_scene() -> None:
    bpy.ops.wm.read_factory_settings(use_empty=True)


def ensure_collection(name: str, parent: bpy.types.Collection | None = None) -> bpy.types.Collection:
    col = bpy.data.collections.get(name)
    if col is None:
        col = bpy.data.collections.new(name)
    root = parent or bpy.context.scene.collection
    if col.name not in root.children:
        # Avoid linking if already in another parent under scene
        linked = False
        for c in bpy.data.collections:
            if col.name in [ch.name for ch in c.children]:
                linked = True
                break
        if col.name in [ch.name for ch in bpy.context.scene.collection.children]:
            linked = True
        if not linked:
            root.children.link(col)
    return col


def link_object(obj: bpy.types.Object, col: bpy.types.Collection) -> None:
    for c in list(obj.users_collection):
        c.objects.unlink(obj)
    col.objects.link(obj)


def lock_object(obj: bpy.types.Object, *, hide_select: bool = True) -> None:
    obj.hide_select = hide_select
    obj.lock_location = (True, True, True)
    obj.lock_rotation = (True, True, True)
    obj.lock_scale = (True, True, True)


def setup_units() -> None:
    scene = bpy.context.scene
    scene.unit_settings.system = "METRIC"
    scene.unit_settings.scale_length = 1.0
    scene.unit_settings.length_unit = "METERS"
    # Modelling volume ~2 m across matches photo proportions for a substantial monolith.
    scene.render.resolution_x = 1920
    scene.render.resolution_y = 1080
    scene.render.resolution_percentage = 50  # Iris Xe-friendly preview
    scene.render.engine = "BLENDER_EEVEE"
    # Eevee (Blender 5) — keep defaults light; avoid Cycles default
    if hasattr(scene.eevee, "taa_render_samples"):
        scene.eevee.taa_render_samples = 16
    if hasattr(scene.eevee, "taa_samples"):
        scene.eevee.taa_samples = 16


def setup_world() -> None:
    world = bpy.data.worlds.new("Dent_Studio_World")
    bpy.context.scene.world = world
    world.use_nodes = True
    nt = world.node_tree
    nt.nodes.clear()
    bg = nt.nodes.new("ShaderNodeBackground")
    bg.inputs[0].default_value = (0.02, 0.02, 0.022, 1.0)
    bg.inputs[1].default_value = 1.0
    out = nt.nodes.new("ShaderNodeOutputWorld")
    nt.links.new(bg.outputs[0], out.inputs[0])


def create_clay_material() -> bpy.types.Material:
    mat = bpy.data.materials.new("MAT_Neutral_Clay_Preview")
    mat.use_nodes = True
    nt = mat.node_tree
    nt.nodes.clear()
    out = nt.nodes.new("ShaderNodeOutputMaterial")
    bsdf = nt.nodes.new("ShaderNodeBsdfPrincipled")
    bsdf.inputs["Base Color"].default_value = (0.38, 0.38, 0.40, 1.0)
    bsdf.inputs["Roughness"].default_value = 0.85
    if "Specular IOR Level" in bsdf.inputs:
        bsdf.inputs["Specular IOR Level"].default_value = 0.15
    elif "Specular" in bsdf.inputs:
        bsdf.inputs["Specular"].default_value = 0.15
    bsdf.inputs["Metallic"].default_value = 0.0
    nt.links.new(bsdf.outputs[0], out.inputs[0])
    return mat


def load_reference(col_ref: bpy.types.Collection) -> tuple[bpy.types.Object, bpy.types.Image]:
    if not REF_PATH.is_file():
        raise FileNotFoundError(f"Missing authoritative reference: {REF_PATH}")

    img = bpy.data.images.load(str(REF_PATH), check_existing=True)
    img.name = "approved-rock-reference"
    img.pack()  # embed so reopen never breaks on path moves within project

    w, h = img.size[0], img.size[1]
    aspect = float(w) / float(h)
    display_height = 1.35  # metres — substantial formation height in modelling space
    display_width = display_height * aspect
    # Blender Front (numpad 1) looks from +Y toward -Y. Place reference behind the
    # sculpting volume (further -Y) so it sits behind the future rock from the front camera.
    ref_y = -0.05
    ref_z = display_height * 0.5

    # Viewport image empty (standard sculpt reference — visible in viewport / OpenGL)
    bpy.ops.object.empty_add(type="IMAGE", location=(0.0, ref_y, ref_z))
    empty = bpy.context.active_object
    empty.name = "REF_Front_Approved_Rock"
    empty.data = img
    # Upright in XZ; face the front camera (+Y).
    empty.rotation_euler = (math.radians(90.0), 0.0, 0.0)
    empty.empty_display_size = display_height
    empty.empty_image_side = "FRONT"
    if hasattr(empty, "empty_image_depth"):
        empty.empty_image_depth = "DEFAULT"
    empty.show_in_front = False
    empty.color = (1.0, 1.0, 1.0, 1.0)
    lock_object(empty, hide_select=True)
    link_object(empty, col_ref)

    # Locked Eevee-renderable plate (empties do not appear in Eevee stills)
    bpy.ops.mesh.primitive_plane_add(size=1.0, location=(0.0, ref_y - 0.001, ref_z))
    plate = bpy.context.active_object
    plate.name = "REF_Front_RenderPlate"
    plate.rotation_euler = (math.radians(90.0), 0.0, 0.0)
    plate.scale = (display_width, display_height, 1.0)
    bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)

    mat = bpy.data.materials.new("MAT_Reference_Emission_Plate")
    mat.use_nodes = True
    nt = mat.node_tree
    nt.nodes.clear()
    out = nt.nodes.new("ShaderNodeOutputMaterial")
    emit = nt.nodes.new("ShaderNodeEmission")
    tex = nt.nodes.new("ShaderNodeTexImage")
    tex.image = img
    # Match empty orientation / avoid mirrored reference
    emit.inputs[1].default_value = 1.0
    nt.links.new(tex.outputs[0], emit.inputs[0])
    nt.links.new(emit.outputs[0], out.inputs[0])
    plate.data.materials.append(mat)
    plate.visible_shadow = False
    lock_object(plate, hide_select=True)
    link_object(plate, col_ref)

    bpy.ops.object.empty_add(type="PLAIN_AXES", location=(0.0, ref_y, display_height + 0.12))
    marker = bpy.context.active_object
    marker.name = "NOTE_Authoritative_Reference_Only"
    lock_object(marker, hide_select=True)
    link_object(marker, col_ref)

    return empty, img


def create_ground_and_origin(col_ref: bpy.types.Collection) -> None:
    # Origin marker
    bpy.ops.object.empty_add(type="ARROWS", location=(0.0, 0.0, 0.0))
    origin = bpy.context.active_object
    origin.name = "ORIGIN_Modelling"
    origin.empty_display_size = 0.35
    lock_object(origin, hide_select=True)
    link_object(origin, col_ref)

    # Ground plane (guide only — not rock geometry)
    bpy.ops.mesh.primitive_plane_add(size=4.0, location=(0.0, 0.0, 0.0))
    ground = bpy.context.active_object
    ground.name = "GUIDE_Ground_Plane"
    mat = bpy.data.materials.new("MAT_Ground_Guide")
    mat.use_nodes = True
    bsdf = mat.node_tree.nodes.get("Principled BSDF")
    if bsdf:
        bsdf.inputs["Base Color"].default_value = (0.05, 0.05, 0.055, 1.0)
        bsdf.inputs["Roughness"].default_value = 0.95
    ground.data.materials.append(mat)
    lock_object(ground, hide_select=True)
    # Keep visible but non-selectable; display as wire-ish via viewport
    ground.display_type = "WIRE"
    link_object(ground, col_ref)


def add_camera(
    name: str,
    *,
    location: tuple[float, float, float],
    rotation_euler: tuple[float, float, float],
    ortho: bool,
    ortho_scale: float,
    lens: float,
    col: bpy.types.Collection,
) -> bpy.types.Object:
    cam_data = bpy.data.cameras.new(name)
    cam_data.type = "ORTHO" if ortho else "PERSP"
    if ortho:
        cam_data.ortho_scale = ortho_scale
    else:
        cam_data.lens = lens
    cam_data.clip_start = 0.05
    cam_data.clip_end = 50.0
    obj = bpy.data.objects.new(name, cam_data)
    obj.location = location
    obj.rotation_euler = rotation_euler
    col.objects.link(obj)
    return obj


def setup_cameras(col_cam: bpy.types.Collection) -> dict[str, bpy.types.Object]:
    # Blender Front (numpad 1) is from +Y looking toward -Y.
    target_z = 0.67
    dist = 3.4
    ortho_scale = 2.6  # fit full reference plate + margin

    cams = {}
    cams["front"] = add_camera(
        "CAM_Front_Ortho",
        location=(0.0, dist, target_z),
        rotation_euler=(math.radians(90.0), 0.0, math.radians(180.0)),
        ortho=True,
        ortho_scale=ortho_scale,
        lens=50.0,
        col=col_cam,
    )
    cams["rear"] = add_camera(
        "CAM_Rear_Ortho",
        location=(0.0, -dist, target_z),
        rotation_euler=(math.radians(90.0), 0.0, 0.0),
        ortho=True,
        ortho_scale=ortho_scale,
        lens=50.0,
        col=col_cam,
    )
    cams["left"] = add_camera(
        "CAM_Left_Ortho",
        location=(-dist, 0.0, target_z),
        rotation_euler=(math.radians(90.0), 0.0, math.radians(-90.0)),
        ortho=True,
        ortho_scale=ortho_scale,
        lens=50.0,
        col=col_cam,
    )
    cams["right"] = add_camera(
        "CAM_Right_Ortho",
        location=(dist, 0.0, target_z),
        rotation_euler=(math.radians(90.0), 0.0, math.radians(90.0)),
        ortho=True,
        ortho_scale=ortho_scale,
        lens=50.0,
        col=col_cam,
    )
    cams["tq_a"] = add_camera(
        "CAM_ThreeQuarter_A",
        location=(-2.2, 2.5, 1.45),
        rotation_euler=(math.radians(68.0), 0.0, math.radians(-145.0)),
        ortho=False,
        ortho_scale=ortho_scale,
        lens=50.0,
        col=col_cam,
    )
    cams["tq_b"] = add_camera(
        "CAM_ThreeQuarter_B",
        location=(2.3, 2.4, 1.35),
        rotation_euler=(math.radians(70.0), 0.0, math.radians(145.0)),
        ortho=False,
        ortho_scale=ortho_scale,
        lens=50.0,
        col=col_cam,
    )

    bpy.context.scene.camera = cams["front"]
    return cams


def setup_lighting(col_light: bpy.types.Collection) -> None:
    # Key sun — soft geological studio, Eevee-friendly
    sun_data = bpy.data.lights.new("LIGHT_Key_Sun", type="SUN")
    sun_data.energy = 2.2
    sun_data.angle = math.radians(8.0)
    sun_data.color = (1.0, 0.97, 0.92)
    sun = bpy.data.objects.new("LIGHT_Key_Sun", sun_data)
    sun.location = (2.5, -1.5, 4.0)
    sun.rotation_euler = (math.radians(35.0), math.radians(15.0), math.radians(40.0))
    col_light.objects.link(sun)

    fill_data = bpy.data.lights.new("LIGHT_Fill_Area", type="AREA")
    fill_data.energy = 40.0
    fill_data.size = 3.0
    fill_data.color = (0.75, 0.82, 0.95)
    fill = bpy.data.objects.new("LIGHT_Fill_Area", fill_data)
    fill.location = (-2.8, -2.0, 1.8)
    fill.rotation_euler = (math.radians(70.0), 0.0, math.radians(-35.0))
    col_light.objects.link(fill)

    rim_data = bpy.data.lights.new("LIGHT_Rim_Area", type="AREA")
    rim_data.energy = 25.0
    rim_data.size = 2.0
    rim_data.color = (0.9, 0.92, 1.0)
    rim = bpy.data.objects.new("LIGHT_Rim_Area", rim_data)
    rim.location = (1.5, 3.0, 2.2)
    rim.rotation_euler = (math.radians(65.0), 0.0, math.radians(160.0))
    col_light.objects.link(rim)


def setup_view_layer_notes(scene: bpy.types.Scene) -> None:
    scene.name = "Dent_Rock_Sculpt"
    # Custom properties documenting authority
    scene["dent_reference_authority"] = "web-preview/references/approved-rock-reference.png"
    scene["dent_project_role"] = "sculpting_workspace_not_final_rock"
    scene["dent_no_competing_references"] = True


def main() -> int:
    ROOT.mkdir(parents=True, exist_ok=True)
    clear_scene()
    setup_units()
    setup_world()

    col_ref = ensure_collection("01_Reference")
    col_geo = ensure_collection("02_Geometry")
    col_mat = ensure_collection("03_Materials")
    col_light = ensure_collection("04_Lighting")
    col_cam = ensure_collection("05_Cameras")

    # Empty geometry collection stays empty on purpose (artist sculpts here).
    _ = col_geo

    clay = create_clay_material()
    # Store clay on a holder empty inside Materials collection (no mesh sphere/boulder).
    bpy.ops.object.empty_add(type="PLAIN_AXES", location=(0.0, 0.0, -10.0))
    mat_holder = bpy.context.active_object
    mat_holder.name = "HOLDER_Clay_Material_Datablock"
    mat_holder["dent_preview_material"] = clay.name
    lock_object(mat_holder, hide_select=True)
    mat_holder.hide_viewport = True
    mat_holder.hide_render = True
    link_object(mat_holder, col_mat)

    empty, img = load_reference(col_ref)
    create_ground_and_origin(col_ref)
    cams = setup_cameras(col_cam)
    setup_lighting(col_light)
    setup_view_layer_notes(bpy.context.scene)

    bpy.ops.wm.save_as_mainfile(filepath=str(BLEND_PATH), compress=True)
    # Relative paths only work after the blend has a filepath
    bpy.ops.file.make_paths_relative()
    bpy.ops.wm.save_mainfile(filepath=str(BLEND_PATH), compress=True)

    lines = [
        f"blend={BLEND_PATH}",
        f"exists={BLEND_PATH.is_file()}",
        f"size={BLEND_PATH.stat().st_size if BLEND_PATH.is_file() else 0}",
        f"reference_src={REF_PATH}",
        f"reference_image={img.name}",
        f"reference_size={tuple(img.size)}",
        f"reference_packed={img.packed_file is not None}",
        f"reference_object={empty.name}",
        f"reference_location={tuple(round(c, 4) for c in empty.location)}",
        f"clay_material={clay.name}",
        f"cameras={','.join(sorted(o.name for o in cams.values()))}",
        f"collections={','.join(c.name for c in bpy.data.collections)}",
        f"render_engine={bpy.context.scene.render.engine}",
        f"objects={[o.name for o in bpy.data.objects]}",
        "geometry_meshes="
        + ",".join(m.name for m in bpy.data.meshes),  # only GUIDE_Ground_Plane expected
    ]
    REPORT_PATH.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:  # noqa: BLE001
        print(f"FATAL: {exc}", file=sys.stderr)
        raise
