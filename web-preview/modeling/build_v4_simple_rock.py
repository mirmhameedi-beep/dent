#!/usr/bin/env python3
"""Dent Rock V4 — simple rock.

One silhouette solid, thickened in depth, a few big formation pushes,
matte charcoal material. No score-chasing, no photo projection, no V3 reuse.

  blender.exe --background --python build_v4_simple_rock.py
"""
from __future__ import annotations

import json
import math
from pathlib import Path

import bpy
import bmesh
import numpy as np
from mathutils import Vector, noise

ROOT = Path(__file__).resolve().parent
PREVIEW = ROOT.parent
REF = PREVIEW / "references" / "approved-rock-reference.png"
SRC = ROOT / "Dent_Rock_Sculpt.blend"
OUT_BLEND = ROOT / "Dent_Rock_V4_Development.blend"
EXPORT = ROOT / "exports"
GLB = EXPORT / "Dent_Rock_V4_Visual.glb"
REVIEW = ROOT / "v4_review"
NPZ = ROOT / "v2_build" / "silhouette_data.npz"
LANDMARKS = ROOT / "v2_5_review" / "reference_landmarks.json"


def log(m: str) -> None:
    print(f"[v4] {m}", flush=True)


def setup():
    REVIEW.mkdir(parents=True, exist_ok=True)
    EXPORT.mkdir(parents=True, exist_ok=True)
    bpy.ops.wm.open_mainfile(filepath=str(SRC))
    for o in list(bpy.data.objects):
        if o.name.startswith(("ROCK_", "F1_", "F2_", "F3_", "F4_", "F5_", "F6_", "V3_", "V4_", "V25_")):
            bpy.data.objects.remove(o, do_unlink=True)
    for name in ("REF_Front_RenderPlate", "GUIDE_Ground_Plane"):
        o = bpy.data.objects.get(name)
        if o:
            o.hide_render = True
    # Keep REF_Front_Approved_Rock visible in viewport as guide; hide from renders
    ref_empty = bpy.data.objects.get("REF_Front_Approved_Rock")
    if ref_empty:
        ref_empty.hide_render = True

    world = bpy.context.scene.world
    if world and world.use_nodes:
        for n in world.node_tree.nodes:
            if n.type == "BACKGROUND":
                n.inputs[0].default_value = (0.02, 0.02, 0.022, 1)
                n.inputs[1].default_value = 0.4

    sc = bpy.context.scene
    sc.render.engine = "BLENDER_EEVEE"
    sc.render.resolution_x = 1024
    sc.render.resolution_y = 607
    sc.render.image_settings.file_format = "PNG"
    if hasattr(sc.eevee, "taa_render_samples"):
        sc.eevee.taa_render_samples = 32

    # Simple three-point light
    for nm in list(bpy.data.objects):
        if nm.name.startswith(("V3_", "V4_", "V25_")) and nm.type == "LIGHT":
            bpy.data.objects.remove(nm, do_unlink=True)
    for nm, loc, energy in (
        ("V4_Key", (2.5, -3.2, 3.5), 160),
        ("V4_Fill", (-2.8, -1.5, 1.8), 50),
        ("V4_Rim", (0.3, 3.2, 2.0), 60),
    ):
        if bpy.data.objects.get(nm):
            continue
        ld = bpy.data.lights.new(nm, type="AREA")
        ld.energy = energy
        ld.size = 3.0
        lo = bpy.data.objects.new(nm, ld)
        lo.location = loc
        bpy.context.scene.collection.objects.link(lo)
        lo.rotation_euler = (Vector((0, 0, 0.5)) - Vector(loc)).to_track_quat("-Z", "Y").to_euler()


def geo_col():
    col = bpy.data.collections.get("02_Geometry")
    if col is None:
        col = bpy.data.collections.new("02_Geometry")
        bpy.context.scene.collection.children.link(col)
    return col


def build_solid_from_silhouette(data) -> bpy.types.Object:
    """One rock: silhouette ring extruded in Y, tapered rear — not per-cell columns."""
    contour = np.asarray(data["contour_xz"], dtype=np.float64)
    world_h = float(data["world_h"])
    # contour is (x, z); z may start near 0
    pts = [Vector((float(x), 0.0, float(z))) for x, z in contour]
    # Ensure CCW in XZ
    area = 0.0
    n = len(pts)
    for i in range(n):
        a, b = pts[i], pts[(i + 1) % n]
        area += a.x * b.z - b.x * a.z
    if area < 0:
        pts = list(reversed(pts))

    cx = sum(p.x for p in pts) / n
    cz = sum(p.z for p in pts) / n

    y_front = 0.35
    y_back = -0.85
    rear_scale = 0.78

    bm = bmesh.new()
    front = []
    back = []
    for p in pts:
        front.append(bm.verts.new((p.x, y_front, p.z)))
        bx = cx + (p.x - cx) * rear_scale
        bz = cz + (p.z - cz) * rear_scale * 0.92
        back.append(bm.verts.new((bx, y_back, bz)))
    bm.verts.ensure_lookup_table()

    def fan(vs, reverse=False):
        seq = list(reversed(vs)) if reverse else list(vs)
        o = seq[0]
        for i in range(1, len(seq) - 1):
            try:
                bm.faces.new((o, seq[i], seq[i + 1]))
            except ValueError:
                pass

    fan(front, False)
    fan(back, True)
    for i in range(n):
        j = (i + 1) % n
        try:
            bm.faces.new((front[i], front[j], back[j], back[i]))
        except ValueError:
            pass

    # Mid belt for bulk
    y_mid = 0.5 * (y_front + y_back)
    mid = []
    for p in pts:
        mx = cx + (p.x - cx) * 0.95
        mz = cz + (p.z - cz) * 0.95
        mid.append(bm.verts.new((mx, y_mid, mz)))
    # Don't rebuild topology with mid — instead displace mid verts into volume via convex? Skip.
    # Extra depth: push mid-ring verts outward along normal after we have a mesh

    bmesh.ops.recalc_face_normals(bm, faces=list(bm.faces))

    # Subdivide once for sculptable density
    bmesh.ops.subdivide_edges(bm, edges=list(bm.edges), cuts=2, use_grid_fill=True)
    bm.normal_update()

    # Mild rock roughness only
    for v in bm.verts:
        n1 = noise.noise(Vector((v.co.x * 5, v.co.y * 4, v.co.z * 5)))
        if v.normal.length:
            v.co += v.normal.normalized() * (0.012 * (n1 - 0.1))

    me = bpy.data.meshes.new("ROCK_V4_Mesh")
    bm.to_mesh(me)
    bm.free()
    obj = bpy.data.objects.new("ROCK_V4", me)
    for c in list(obj.users_collection):
        c.objects.unlink(obj)
    geo_col().objects.link(obj)
    log(f"solid verts={len(me.vertices)} faces={len(me.polygons)}")
    return obj


def push_formations(obj: bpy.types.Object, lm: dict, world_w: float, world_h: float):
    """Big soft pulls for F1–F5 — keep it one rock, not separate cubes."""
    forms = lm["formations"]

    def bb_to_world(u, v):
        return (u - 0.5) * world_w, (1.0 - v) * world_h

    pulls = [
        # name, bbox_uv centre-ish, y_bias, radius, strength, z_boost
        ("F1", forms["F1_dominant_rear_right_peak"]["apex_bbox_uv"], -0.7, 0.35, 0.18, 0.12),
        ("F2", (0.55, 0.48), 0.25, 0.40, 0.14, 0.02),
        ("F3", (0.18, 0.58), 0.05, 0.32, 0.10, 0.04),
        ("F4", (0.58, 0.22), -0.35, 0.28, 0.08, 0.05),
        ("F5", (0.90, 0.45), -0.45, 0.22, 0.09, 0.0),
    ]

    bm = bmesh.new()
    bm.from_mesh(obj.data)
    bm.normal_update()
    for name, uv, y_bias, radius, strength, z_boost in pulls:
        if isinstance(uv, (list, tuple)) and len(uv) == 2:
            u, v = float(uv[0]), float(uv[1])
        else:
            continue
        x, z = bb_to_world(u, v)
        centre = Vector((x, y_bias, z + z_boost * 0.5))
        for vert in bm.verts:
            d = (vert.co - centre).length
            if d > radius * 2:
                continue
            w = math.exp(-(d * d) / (2 * (radius * 0.55) ** 2))
            # Pull toward formation centre in XZ and along Y bias
            delta = (centre - vert.co)
            delta.z += z_boost * w
            vert.co += delta * (strength * w * 0.55)
            # F1 lean: nudge apex right/up
            if name == "F1":
                vert.co.x += 0.04 * w
                vert.co.z += 0.06 * w
            if name == "F2":
                vert.co.y += 0.08 * w  # forward slab
    # Carve a couple of soft crevice grooves
    grooves = [
        ((0.34, 0.52), 0.0, 0.10, 0.05),
        ((0.72, 0.34), -0.2, 0.12, 0.06),
        ((0.55, 0.18), -0.3, 0.08, 0.04),
    ]
    for (u, v), y, radius, depth in grooves:
        x, z = bb_to_world(u, v)
        c = Vector((x, y, z))
        for vert in bm.verts:
            d = (vert.co - c).length
            if d > radius * 2:
                continue
            w = math.exp(-(d * d) / (2 * (radius * 0.5) ** 2))
            if vert.normal.length:
                vert.co -= vert.normal.normalized() * (depth * w)
    bm.to_mesh(obj.data)
    bm.free()
    obj.data.update()
    log("formation pulls applied")


def matte_material(obj: bpy.types.Object):
    mat = bpy.data.materials.new("MAT_V4_MatteRock")
    mat.use_nodes = True
    nt = mat.node_tree
    nodes, links = nt.nodes, nt.links
    nodes.clear()
    out = nodes.new("ShaderNodeOutputMaterial")
    bsdf = nodes.new("ShaderNodeBsdfPrincipled")
    bsdf.inputs["Base Color"].default_value = (0.055, 0.052, 0.050, 1)
    bsdf.inputs["Metallic"].default_value = 0.0
    bsdf.inputs["Roughness"].default_value = 0.92
    if "Specular IOR Level" in bsdf.inputs:
        bsdf.inputs["Specular IOR Level"].default_value = 0.15
    # slight colour variation
    noise_n = nodes.new("ShaderNodeTexNoise")
    noise_n.inputs["Scale"].default_value = 4.5
    ramp = nodes.new("ShaderNodeValToRGB")
    ramp.color_ramp.elements[0].position = 0.35
    ramp.color_ramp.elements[0].color = (0.035, 0.033, 0.032, 1)
    ramp.color_ramp.elements[1].position = 0.7
    ramp.color_ramp.elements[1].color = (0.09, 0.07, 0.055, 1)
    bump = nodes.new("ShaderNodeBump")
    bump.inputs["Strength"].default_value = 0.25
    bump.inputs["Distance"].default_value = 0.05
    noise2 = nodes.new("ShaderNodeTexNoise")
    noise2.inputs["Scale"].default_value = 18.0
    texcoord = nodes.new("ShaderNodeTexCoord")
    links.new(texcoord.outputs["Object"], noise_n.inputs["Vector"])
    links.new(noise_n.outputs["Fac"], ramp.inputs["Fac"])
    links.new(ramp.outputs["Color"], bsdf.inputs["Base Color"])
    links.new(texcoord.outputs["Object"], noise2.inputs["Vector"])
    links.new(noise2.outputs["Fac"], bump.inputs["Height"])
    links.new(bump.outputs["Normal"], bsdf.inputs["Normal"])
    links.new(bsdf.outputs["BSDF"], out.inputs["Surface"])
    if obj.data.materials:
        obj.data.materials[0] = mat
    else:
        obj.data.materials.append(mat)
    for p in obj.data.polygons:
        p.use_smooth = True
    log("matte material assigned")


def finalize(obj: bpy.types.Object):
    bpy.ops.object.select_all(action="DESELECT")
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj
    bpy.ops.object.origin_set(type="ORIGIN_GEOMETRY", center="BOUNDS")
    bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)
    coords = np.array([v.co[:] for v in obj.data.vertices], dtype=np.float64)
    c = coords.mean(axis=0)
    zmin = coords[:, 2].min()
    for v in obj.data.vertices:
        v.co.x -= c[0]
        v.co.y -= c[1]
        v.co.z -= zmin
    obj.data.update()
    obj.location = (0, 0, 0)
    obj.rotation_euler = (0, 0, 0)
    obj.scale = (1, 1, 1)


def ensure_front_cam(obj):
    coords = np.array([v.co[:] for v in obj.data.vertices])
    span_x = float(np.ptp(coords[:, 0]))
    span_z = float(np.ptp(coords[:, 2]))
    cx, cy, cz = coords.mean(axis=0)
    cd = bpy.data.cameras.get("CAM_Front_Ortho") or bpy.data.cameras.new("CAM_Front_Ortho")
    cd.type = "ORTHO"
    cd.ortho_scale = max(span_x, span_z * (1024 / 607)) * 1.08
    cam = bpy.data.objects.get("CAM_Front_Ortho")
    if cam is None:
        cam = bpy.data.objects.new("CAM_Front_Ortho", cd)
        bpy.context.scene.collection.objects.link(cam)
    else:
        cam.data = cd
    cam.location = (float(cx), float(cy) + 3.0, float(cz))
    cam.rotation_euler = (math.radians(90), 0, math.radians(180))
    return cam, (span_x, float(np.ptp(coords[:, 1])), span_z), (float(cx), float(cy), float(cz))


def place_review_cams(centre, spans):
    cx, cy, cz = centre
    sx, sy, sz = spans
    dist = max(sx, sy, sz) * 1.7 + 1.0

    def place(name, loc, ortho=False, scale=None):
        if ortho:
            cd = bpy.data.cameras.get(name) or bpy.data.cameras.new(name)
            cd.type = "ORTHO"
            cd.ortho_scale = scale or max(sx, sz) * 1.15
        else:
            cd = bpy.data.cameras.get(name) or bpy.data.cameras.new(name)
            cd.type = "PERSP"
            cd.lens = 50
        obj = bpy.data.objects.get(name)
        if obj is None:
            obj = bpy.data.objects.new(name, cd)
            bpy.context.scene.collection.objects.link(obj)
        else:
            obj.data = cd
        obj.location = loc
        obj.rotation_euler = (Vector(centre) - Vector(loc)).to_track_quat("-Z", "Y").to_euler()
        return obj

    return {
        "rear": place("CAM_Rear_Ortho", (cx, cy - dist, cz), True),
        "left": place("CAM_Left_Ortho", (cx - dist, cy, cz), True, max(sy, sz) * 1.15),
        "right": place("CAM_Right_Ortho", (cx + dist, cy, cz), True, max(sy, sz) * 1.15),
        "tq_a": place("CAM_ThreeQuarter_A", (cx + dist * 0.75, cy + dist * 0.85, cz + dist * 0.4)),
        "tq_b": place("CAM_ThreeQuarter_B", (cx - dist * 0.7, cy + dist * 0.8, cz + dist * 0.35)),
        "hero": place("CAM_Hero", (cx + dist * 0.55, cy + dist * 0.95, cz + dist * 0.38)),
    }


def render(cam, path: Path, res=(1024, 607)):
    sc = bpy.context.scene
    sc.camera = cam
    sc.render.resolution_x, sc.render.resolution_y = res
    sc.render.filepath = str(path)
    bpy.ops.render.render(write_still=True)
    log(f"render {path.name}")


def export_glb(obj):
    bpy.ops.object.select_all(action="DESELECT")
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj
    bpy.ops.object.duplicate()
    opt = bpy.context.active_object
    opt.name = "ROCK_V4_Browser"
    dec = opt.modifiers.new("Decimate", "DECIMATE")
    dec.ratio = 0.5
    bpy.ops.object.modifier_apply(modifier=dec.name)
    bpy.ops.export_scene.gltf(
        filepath=str(GLB),
        use_selection=True,
        export_format="GLB",
        export_apply=True,
        export_materials="EXPORT",
    )
    bpy.data.objects.remove(opt, do_unlink=True)
    log(f"glb bytes={GLB.stat().st_size}")


def main():
    assert REF.is_file()
    assert NPZ.is_file()
    data = np.load(NPZ)
    lm = json.loads(LANDMARKS.read_text(encoding="utf-8")) if LANDMARKS.is_file() else {"formations": {}}
    world_w = float(data["world_w"])
    world_h = float(data["world_h"])

    setup()
    rock = build_solid_from_silhouette(data)
    if lm.get("formations"):
        push_formations(rock, lm, world_w, world_h)
    finalize(rock)
    matte_material(rock)

    cam, spans, centre = ensure_front_cam(rock)
    coords = np.array([v.co[:] for v in rock.data.vertices])
    centre = tuple(float(x) for x in coords.mean(axis=0))
    spans = (float(np.ptp(coords[:, 0])), float(np.ptp(coords[:, 1])), float(np.ptp(coords[:, 2])))
    cam, spans, _ = ensure_front_cam(rock)
    cams = place_review_cams(centre, spans)

    render(cam, REVIEW / "front.png")
    render(cams["hero"], REVIEW / "hero.png", (1280, 800))
    render(cams["tq_a"], REVIEW / "three_quarter_a.png", (1024, 768))
    render(cams["tq_b"], REVIEW / "three_quarter_b.png", (1024, 768))
    render(cams["rear"], REVIEW / "rear.png")
    render(cams["left"], REVIEW / "left.png")
    render(cams["right"], REVIEW / "right.png")

    export_glb(rock)
    bpy.ops.wm.save_as_mainfile(filepath=str(OUT_BLEND))
    log(f"saved {OUT_BLEND}")

    note = {
        "approach": "simple silhouette solid + formation pulls + matte material",
        "not_used": ["photo projection", "IoU optimisation", "V3 mesh", "external APIs"],
        "verts": len(rock.data.vertices),
        "faces": len(rock.data.polygons),
        "dims": list(spans),
        "material": "MAT_V4_MatteRock roughness 0.92 metallic 0",
    }
    (REVIEW / "V4_NOTES.json").write_text(json.dumps(note, indent=2), encoding="utf-8")
    (REVIEW / "V4_NOTES.md").write_text(
        "# Dent Rock V4 — simple build\n\n"
        "One silhouette-derived solid, thickened, a few big formation pulls, matte charcoal.\n\n"
        "V3 untouched. No external services. Stop for founder visual check.\n\n"
        f"- Blend: `Dent_Rock_V4_Development.blend`\n"
        f"- GLB: `exports/Dent_Rock_V4_Visual.glb`\n"
        f"- Renders: `v4_review/`\n",
        encoding="utf-8",
    )
    log("DONE — stop for visual review")


if __name__ == "__main__":
    main()
