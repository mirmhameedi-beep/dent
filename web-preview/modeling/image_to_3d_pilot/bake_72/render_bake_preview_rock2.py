"""Render simple Option-A-style previews from dens_legacy_u8.npy (Blender)."""
from __future__ import annotations

import json
import math
from pathlib import Path

import bpy
import numpy as np
from mathutils import Vector

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "out_rock2"
NPY = OUT / "dens_legacy_u8.npy"
DENS_ISO = 120
ORIGIN = -1.05
SPAN = 2.10
CS = SPAN / 72.0


def dens_to_mesh(dens: np.ndarray) -> bpy.types.Object:
    """Exposed-face mesh for ISO>=120 (fast preview, not production MC)."""
    L = dens.shape[0]
    verts: list[Vector] = []
    faces: list[tuple[int, int, int, int]] = []
    # For each occupied ISO cell, emit faces where neighbor is empty
    offsets = [
        (1, 0, 0, [(1, 0, 0), (1, 1, 0), (1, 1, 1), (1, 0, 1)]),
        (-1, 0, 0, [(0, 0, 1), (0, 1, 1), (0, 1, 0), (0, 0, 0)]),
        (0, 1, 0, [(0, 1, 0), (0, 1, 1), (1, 1, 1), (1, 1, 0)]),
        (0, -1, 0, [(0, 0, 1), (0, 0, 0), (1, 0, 0), (1, 0, 1)]),
        (0, 0, 1, [(0, 0, 1), (1, 0, 1), (1, 1, 1), (0, 1, 1)]),
        (0, 0, -1, [(0, 0, 0), (0, 1, 0), (1, 1, 0), (1, 0, 0)]),
    ]
    iso = dens >= DENS_ISO
    for i, j, k in np.argwhere(iso):
        i, j, k = int(i), int(j), int(k)
        for di, dj, dk, corners in offsets:
            ni, nj, nk = i + di, j + dj, k + dk
            outside = not (0 <= ni < L and 0 <= nj < L and 0 <= nk < L and iso[ni, nj, nk])
            if not outside:
                continue
            base = len(verts)
            for cx, cy, cz in corners:
                # physics (i,j,k) cell corner -> Blender Z-up via (x,z,y)
                px = ORIGIN + (i + cx) * CS
                py = ORIGIN + (j + cy) * CS
                pz = ORIGIN + (k + cz) * CS
                verts.append(Vector((px, pz, py)))
            faces.append((base, base + 1, base + 2, base + 3))

    mesh = bpy.data.meshes.new("BAKE_ISO")
    mesh.from_pydata([(v.x, v.y, v.z) for v in verts], [], faces)
    mesh.update()
    obj = bpy.data.objects.new("BAKE_ISO", mesh)
    bpy.context.scene.collection.objects.link(obj)
    return obj


def setup_camera_lights(obj: bpy.types.Object, view: str) -> None:
    deps = bpy.context.evaluated_depsgraph_get()
    eo = obj.evaluated_get(deps)
    bb = [eo.matrix_world @ Vector(c) for c in eo.bound_box]
    cx = 0.5 * (min(v.x for v in bb) + max(v.x for v in bb))
    cy = 0.5 * (min(v.y for v in bb) + max(v.y for v in bb))
    cz = 0.5 * (min(v.z for v in bb) + max(v.z for v in bb))
    span = max(
        max(v.x for v in bb) - min(v.x for v in bb),
        max(v.y for v in bb) - min(v.y for v in bb),
        max(v.z for v in bb) - min(v.z for v in bb),
    )
    if view == "front":
        loc = Vector((cx, cy + span * 1.8, cz + span * 0.15))
    elif view == "oblique":
        loc = Vector((cx + span * 0.9, cy + span * 1.4, cz + span * 0.45))
    else:  # bottom-ish after flip feel: look slightly under
        loc = Vector((cx, cy + span * 1.2, cz - span * 0.35))
    target = Vector((cx, cy, cz))
    cam_data = bpy.data.cameras.new(f"CAM_{view}")
    cam = bpy.data.objects.new(f"CAM_{view}", cam_data)
    bpy.context.scene.collection.objects.link(cam)
    cam.location = loc
    cam.rotation_euler = (target - loc).to_track_quat("-Z", "Y").to_euler()
    bpy.context.scene.camera = cam

    for name, energy, lpos in (
        ("KEY", 250, (cx + span, cy + span, cz + span)),
        ("FILL", 90, (cx - span, cy + span * 0.5, cz)),
        ("RIM", 70, (cx, cy - span, cz + span * 0.3)),
    ):
        light = bpy.data.lights.new(name, type="AREA")
        light.energy = energy
        light.size = 4
        lo = bpy.data.objects.new(name, light)
        bpy.context.scene.collection.objects.link(lo)
        lo.location = lpos


def main() -> int:
    bpy.ops.wm.read_factory_settings(use_empty=True)
    dens = np.load(NPY)
    obj = dens_to_mesh(dens)
    mat = bpy.data.materials.new("CLAY")
    mat.use_nodes = True
    bsdf = mat.node_tree.nodes.get("Principled BSDF")
    if bsdf:
        bsdf.inputs["Base Color"].default_value = (0.22, 0.22, 0.24, 1)
        bsdf.inputs["Roughness"].default_value = 0.65
    obj.data.materials.append(mat)

    world = bpy.data.worlds.new("W")
    bpy.context.scene.world = world
    world.use_nodes = True
    bg = world.node_tree.nodes.get("Background")
    if bg:
        bg.inputs[0].default_value = (0.45, 0.45, 0.48, 1)
        bg.inputs[1].default_value = 1.2

    sc = bpy.context.scene
    try:
        sc.render.engine = "BLENDER_EEVEE_NEXT"
    except Exception:
        sc.render.engine = "BLENDER_EEVEE"
    sc.render.resolution_x = 1400
    sc.render.resolution_y = 1000

    OUT.mkdir(parents=True, exist_ok=True)
    written = []
    for view in ("front", "oblique", "under"):
        # clear old cameras/lights
        for o in list(bpy.data.objects):
            if o.type in {"CAMERA", "LIGHT"}:
                bpy.data.objects.remove(o, do_unlink=True)
        setup_camera_lights(obj, view)
        path = OUT / f"VIEW_bake_{view}.png"
        sc.render.filepath = str(path)
        bpy.ops.render.render(write_still=True)
        written.append(str(path))

    meta = {"views": written, "iso_cells": int(np.count_nonzero(dens >= DENS_ISO))}
    (OUT / "preview_manifest.json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(meta, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
