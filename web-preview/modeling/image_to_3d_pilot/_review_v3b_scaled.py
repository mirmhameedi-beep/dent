"""Import the new Tripo rock, apply requested scale, and render review views."""
from __future__ import annotations

import json
import math
from pathlib import Path

import bpy
from mathutils import Vector

ROOT = Path(__file__).resolve().parent
RAW = ROOT / "candidates" / "tripo" / "raw_v3b" / "tripo_studio_h35_pbr_meshopt_v3b.glb"
OUT_DIR = ROOT / "comparisons" / "tripo_studio_v3b"
BLEND = ROOT / "candidates" / "tripo" / "Dent_TripoStudio_V3B_TEXTURED_SCALED.blend"
OUT_DIR.mkdir(parents=True, exist_ok=True)

# +25% uniform, then +25% extra on the horizontal axes.
SCALE_UNIFORM = 1.25
SCALE_HORIZONTAL_EXTRA = 1.25
SCALE_XY = SCALE_UNIFORM * SCALE_HORIZONTAL_EXTRA
SCALE_Z = SCALE_UNIFORM


def log(msg: str) -> None:
    print(f"[v3b-review] {msg}", flush=True)


def bounds(obj):
    coords = [obj.matrix_world @ Vector(c) for c in obj.bound_box]
    xs = [v.x for v in coords]
    ys = [v.y for v in coords]
    zs = [v.z for v in coords]
    return min(xs), max(xs), min(ys), max(ys), min(zs), max(zs)


def setup_world(color, strength):
    world = bpy.context.scene.world or bpy.data.worlds.new("World")
    bpy.context.scene.world = world
    world.use_nodes = True
    bg = world.node_tree.nodes.get("Background")
    if bg:
        bg.inputs[0].default_value = color
        bg.inputs[1].default_value = strength


def clear_lights():
    for obj in list(bpy.data.objects):
        if obj.type == "LIGHT":
            bpy.data.objects.remove(obj, do_unlink=True)


def add_lights(items):
    for name, energy, loc in items:
        light = bpy.data.lights.new(name, type="AREA")
        light.energy = energy
        light.size = 4
        obj = bpy.data.objects.new(name, light)
        bpy.context.scene.collection.objects.link(obj)
        obj.location = loc


def place_camera(loc, target):
    cam = bpy.data.objects.get("CAM_VIEW")
    if cam is None:
        data = bpy.data.cameras.new("CAM_VIEW")
        cam = bpy.data.objects.new("CAM_VIEW", data)
        bpy.context.scene.collection.objects.link(cam)
    cam.data.lens = 50
    cam.location = loc
    cam.rotation_euler = (Vector(target) - cam.location).to_track_quat("-Z", "Y").to_euler()
    bpy.context.scene.camera = cam


def render(path: Path):
    scene = bpy.context.scene
    try:
        scene.render.engine = "BLENDER_EEVEE_NEXT"
    except Exception:
        try:
            scene.render.engine = "BLENDER_EEVEE"
        except Exception:
            scene.render.engine = "CYCLES"
            scene.cycles.samples = 32
    scene.render.resolution_x = 1400
    scene.render.resolution_y = 900
    scene.render.filepath = str(path)
    bpy.ops.render.render(write_still=True)
    log(f"wrote {path.name} {path.stat().st_size}")


def underside_stats(obj):
    verts = [obj.matrix_world @ v.co for v in obj.data.vertices]
    zs = [v.z for v in verts]
    zmin, zmax = min(zs), max(zs)
    height = max(zmax - zmin, 1e-6)
    band = [v for v in verts if v.z <= zmin + 0.08 * height]
    band_z = [v.z for v in band]
    mean = sum(band_z) / max(len(band_z), 1)
    var = sum((z - mean) ** 2 for z in band_z) / max(len(band_z), 1)
    near_floor = sum(1 for z in band_z if z <= zmin + 0.015 * height) / max(len(band_z), 1)
    # Side roughness: vertices near the outer X faces, mid height.
    xs = [v.x for v in verts]
    xmin, xmax = min(xs), max(xs)
    width = max(xmax - xmin, 1e-6)
    side = [
        v
        for v in verts
        if (v.x <= xmin + 0.08 * width or v.x >= xmax - 0.08 * width)
        and (zmin + 0.25 * height) <= v.z <= (zmin + 0.75 * height)
    ]
    side_x = [v.x for v in side]
    # Use radial-ish spread of the side band as a roughness proxy.
    if side:
        # local height variation of side vertices is not the right measure;
        # use spread of the outer coordinate relative to its median.
        outer = [v.x if abs(v.x - xmin) < abs(v.x - xmax) else v.x for v in side]
        sm = sorted(outer)[len(outer) // 2]
        side_dev = (sum((x - sm) ** 2 for x in outer) / len(outer)) ** 0.5
    else:
        side_dev = 0.0
    return {
        "vertex_count": len(verts),
        "height": height,
        "bottom_band_count": len(band),
        "bottom_z_std": var ** 0.5,
        "bottom_z_std_over_height": (var ** 0.5) / height,
        "bottom_near_floor_fraction": near_floor,
        "side_sample_count": len(side),
        "side_x_std": side_dev,
        "side_x_std_over_width": side_dev / width,
    }


def main():
    bpy.ops.wm.read_factory_settings(use_empty=True)
    before = set(bpy.data.objects)
    bpy.ops.import_scene.gltf(filepath=str(RAW))
    meshes = [o for o in bpy.data.objects if o not in before and o.type == "MESH"]
    bpy.ops.object.select_all(action="DESELECT")
    for obj in meshes:
        obj.select_set(True)
    bpy.context.view_layer.objects.active = meshes[0]
    if len(meshes) > 1:
        bpy.ops.object.join()
    obj = bpy.context.view_layer.objects.active
    obj.name = "ROCK_TRIPO_V3B"
    bpy.ops.object.parent_clear(type="CLEAR_KEEP_TRANSFORM")
    bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)

    xmin, xmax, ymin, ymax, zmin, zmax = bounds(obj)
    sx, sy, sz = xmax - xmin, ymax - ymin, zmax - zmin
    if sy > sz * 1.35 and sy > sx * 0.55:
        obj.rotation_euler = (math.radians(-90), 0, 0)
        bpy.ops.object.transform_apply(location=False, rotation=True, scale=False)
        xmin, xmax, ymin, ymax, zmin, zmax = bounds(obj)
        sx, sy, sz = xmax - xmin, ymax - ymin, zmax - zmin

    obj.location -= Vector((0.5 * (xmin + xmax), 0.5 * (ymin + ymax), zmin))
    bpy.ops.object.transform_apply(location=True, rotation=False, scale=False)

    native = {"x": sx, "y": sy, "z": sz}
    obj.scale = (SCALE_XY, SCALE_XY, SCALE_Z)
    bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)
    zmin = min(v.co.z for v in obj.data.vertices)
    for vert in obj.data.vertices:
        vert.co.z -= zmin
    obj.data.update()
    xmin, xmax, ymin, ymax, zmin, zmax = bounds(obj)
    scaled = {"x": xmax - xmin, "y": ymax - ymin, "z": zmax - zmin}
    stats = underside_stats(obj)
    report = {
        "source": str(RAW),
        "scale": {
            "uniform": SCALE_UNIFORM,
            "horizontal_extra": SCALE_HORIZONTAL_EXTRA,
            "applied_xyz": [SCALE_XY, SCALE_XY, SCALE_Z],
            "note": "Blender Z-up: X and Y are horizontal, Z is vertical.",
        },
        "native_size_xyz": native,
        "scaled_size_xyz": scaled,
        "underside": stats,
        "materials": [m.name for m in obj.data.materials if m],
    }
    (OUT_DIR / "review_metrics.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    log(json.dumps(report))

    cx = 0.5 * (xmin + xmax)
    cy = 0.5 * (ymin + ymax)
    cz = 0.5 * (zmin + zmax)
    span = max(scaled["x"], scaled["y"], scaled["z"])

    setup_world((0.12, 0.12, 0.13, 1), 0.9)
    clear_lights()
    add_lights(
        (
            ("KEY", 220, (cx + span, cy - span * 1.2, cz + span)),
            ("FILL", 80, (cx - span, cy - span * 0.6, cz + span * 0.5)),
            ("RIM", 90, (cx, cy + span, cz + span * 0.4)),
        )
    )
    place_camera((cx + span * 0.95, cy - span * 1.45, cz + span * 0.42), (cx, cy, cz))
    render(OUT_DIR / "VIEW_textured_3d.png")

    place_camera((cx, cy - span * 1.7, cz + span * 0.15), (cx, cy, cz))
    render(OUT_DIR / "VIEW_front.png")

    place_camera((cx + span * 1.7, cy, cz + span * 0.12), (cx, cy, cz))
    render(OUT_DIR / "VIEW_side.png")

    # Underside: look from below without flipping, so orientation stays honest.
    setup_world((0.45, 0.45, 0.48, 1), 1.8)
    clear_lights()
    add_lights(
        (
            ("KEY", 280, (cx + span * 0.6, cy - span * 0.8, zmin - span * 0.9)),
            ("FILL", 140, (cx - span * 0.7, cy + span * 0.4, zmin - span * 0.5)),
            ("UNDER", 160, (cx, cy, zmin - span * 1.1)),
        )
    )
    place_camera((cx + span * 0.25, cy - span * 0.85, zmin - span * 1.15), (cx, cy, zmin + scaled["z"] * 0.15))
    render(OUT_DIR / "VIEW_bottom.png")

    bpy.ops.wm.save_as_mainfile(filepath=str(BLEND))
    log(f"saved {BLEND}")


if __name__ == "__main__":
    main()
