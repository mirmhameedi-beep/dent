"""Render the scaled v3 underside with a neutral material so relief is readable."""
from __future__ import annotations

import math
from pathlib import Path

import bpy
from mathutils import Vector

ROOT = Path(__file__).resolve().parent
BLEND = ROOT / "candidates" / "tripo" / "Dent_TripoStudio_V3B_TEXTURED_SCALED.blend"
OUT = ROOT / "comparisons" / "tripo_studio_v3b"


def log(msg: str) -> None:
    print(f"[v3b-bottom] {msg}", flush=True)


def bounds(obj):
    coords = [obj.matrix_world @ Vector(c) for c in obj.bound_box]
    xs = [v.x for v in coords]
    ys = [v.y for v in coords]
    zs = [v.z for v in coords]
    return min(xs), max(xs), min(ys), max(ys), min(zs), max(zs)


def main():
    bpy.ops.wm.open_mainfile(filepath=str(BLEND))
    obj = bpy.data.objects.get("ROCK_TRIPO_V3B")
    if obj is None:
        meshes = [o for o in bpy.data.objects if o.type == "MESH"]
        obj = meshes[0]
    mat = bpy.data.materials.new("CLAY_BOTTOM")
    mat.use_nodes = True
    bsdf = mat.node_tree.nodes.get("Principled BSDF")
    if bsdf:
        bsdf.inputs["Base Color"].default_value = (0.62, 0.60, 0.56, 1)
        bsdf.inputs["Roughness"].default_value = 0.72
    obj.data.materials.clear()
    obj.data.materials.append(mat)

    xmin, xmax, ymin, ymax, zmin, zmax = bounds(obj)
    cx = 0.5 * (xmin + xmax)
    cy = 0.5 * (ymin + ymax)
    span = max(xmax - xmin, ymax - ymin, zmax - zmin)
    height = zmax - zmin

    world = bpy.context.scene.world or bpy.data.worlds.new("World")
    bpy.context.scene.world = world
    world.use_nodes = True
    bg = world.node_tree.nodes.get("Background")
    if bg:
        bg.inputs[0].default_value = (0.55, 0.55, 0.58, 1)
        bg.inputs[1].default_value = 1.4

    for item in list(bpy.data.objects):
        if item.type == "LIGHT":
            bpy.data.objects.remove(item, do_unlink=True)
    for name, energy, loc in (
        ("UNDER", 420, (cx, cy, zmin - span * 0.85)),
        ("GRAZE", 260, (cx + span * 0.9, cy - span * 0.4, zmin - span * 0.25)),
        ("FILL", 140, (cx - span * 0.8, cy + span * 0.5, zmin - span * 0.45)),
    ):
        light = bpy.data.lights.new(name, type="AREA")
        light.energy = energy
        light.size = 3.2
        lamp = bpy.data.objects.new(name, light)
        bpy.context.scene.collection.objects.link(lamp)
        lamp.location = loc

    cam = bpy.data.objects.get("CAM_VIEW")
    if cam is None:
        data = bpy.data.cameras.new("CAM_VIEW")
        cam = bpy.data.objects.new("CAM_VIEW", data)
        bpy.context.scene.collection.objects.link(cam)
    cam.data.lens = 50
    target = (cx, cy, zmin + height * 0.08)
    views = {
        "VIEW_bottom_clay.png": (cx + span * 0.15, cy - span * 0.55, zmin - span * 1.25),
        "VIEW_bottom_clay_low.png": (cx, cy - span * 1.15, zmin - span * 0.35),
    }
    scene = bpy.context.scene
    scene.camera = cam
    try:
        scene.render.engine = "BLENDER_EEVEE_NEXT"
    except Exception:
        scene.render.engine = "BLENDER_EEVEE"
    scene.render.resolution_x = 1400
    scene.render.resolution_y = 900
    for name, loc in views.items():
        cam.location = loc
        direction = Vector(target) - cam.location
        cam.rotation_euler = direction.to_track_quat("-Z", "Y").to_euler()
        path = OUT / name
        scene.render.filepath = str(path)
        bpy.ops.render.render(write_still=True)
        log(f"wrote {name} {path.stat().st_size}")

    # Height map of the lowest surface, sampled on a grid, to quantify relief.
    verts = [obj.matrix_world @ v.co for v in obj.data.vertices]
    cols = 48
    rows = 48
    width = max(xmax - xmin, 1e-6)
    depth = max(ymax - ymin, 1e-6)
    lowest = [[None] * cols for _ in range(rows)]
    for v in verts:
        if v.z > zmin + 0.18 * height:
            continue
        ix = min(cols - 1, max(0, int((v.x - xmin) / width * cols)))
        iy = min(rows - 1, max(0, int((v.y - ymin) / depth * rows)))
        cur = lowest[iy][ix]
        if cur is None or v.z < cur:
            lowest[iy][ix] = v.z
    samples = [z for row in lowest for z in row if z is not None]
    if samples:
        mean = sum(samples) / len(samples)
        std = (sum((z - mean) ** 2 for z in samples) / len(samples)) ** 0.5
        log(
            "heightmap occupied=%d min=%.5f max=%.5f std=%.5f range=%.5f"
            % (len(samples), min(samples), max(samples), std, max(samples) - min(samples))
        )
    log("done")


if __name__ == "__main__":
    main()
