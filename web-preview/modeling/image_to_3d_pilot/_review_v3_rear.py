"""Render the hidden rear of the scaled v3 rock for comparison with the underside."""
from __future__ import annotations

from pathlib import Path

import bpy
from mathutils import Vector

ROOT = Path(__file__).resolve().parent
BLEND = ROOT / "candidates" / "tripo" / "Dent_TripoStudio_V3_TEXTURED_SCALED.blend"
OUT = ROOT / "comparisons" / "tripo_studio_v3"


def bounds(obj):
    coords = [obj.matrix_world @ Vector(c) for c in obj.bound_box]
    xs = [v.x for v in coords]
    ys = [v.y for v in coords]
    zs = [v.z for v in coords]
    return min(xs), max(xs), min(ys), max(ys), min(zs), max(zs)


def main():
    bpy.ops.wm.open_mainfile(filepath=str(BLEND))
    obj = bpy.data.objects.get("ROCK_TRIPO_V3")
    xmin, xmax, ymin, ymax, zmin, zmax = bounds(obj)
    cx = 0.5 * (xmin + xmax)
    cy = 0.5 * (ymin + ymax)
    cz = 0.5 * (zmin + zmax)
    span = max(xmax - xmin, ymax - ymin, zmax - zmin)

    world = bpy.context.scene.world or bpy.data.worlds.new("World")
    bpy.context.scene.world = world
    world.use_nodes = True
    bg = world.node_tree.nodes.get("Background")
    if bg:
        bg.inputs[0].default_value = (0.12, 0.12, 0.13, 1)
        bg.inputs[1].default_value = 0.9

    for item in list(bpy.data.objects):
        if item.type == "LIGHT":
            bpy.data.objects.remove(item, do_unlink=True)
    for name, energy, loc in (
        ("KEY", 240, (cx - span, cy + span * 1.2, cz + span)),
        ("FILL", 90, (cx + span, cy + span * 0.5, cz + span * 0.4)),
        ("RIM", 80, (cx, cy - span, cz + span * 0.3)),
    ):
        light = bpy.data.lights.new(name, type="AREA")
        light.energy = energy
        light.size = 4
        lamp = bpy.data.objects.new(name, light)
        bpy.context.scene.collection.objects.link(lamp)
        lamp.location = loc

    cam = bpy.data.objects.get("CAM_VIEW")
    cam.data.lens = 50
    cam.location = (cx, cy + span * 1.7, cz + span * 0.15)
    target = Vector((cx, cy, cz))
    cam.rotation_euler = (target - cam.location).to_track_quat("-Z", "Y").to_euler()
    scene = bpy.context.scene
    scene.camera = cam
    try:
        scene.render.engine = "BLENDER_EEVEE_NEXT"
    except Exception:
        scene.render.engine = "BLENDER_EEVEE"
    scene.render.resolution_x = 1400
    scene.render.resolution_y = 900
    path = OUT / "VIEW_rear.png"
    scene.render.filepath = str(path)
    bpy.ops.render.render(write_still=True)
    print(f"[v3-rear] wrote {path.name} {path.stat().st_size}", flush=True)


if __name__ == "__main__":
    main()
