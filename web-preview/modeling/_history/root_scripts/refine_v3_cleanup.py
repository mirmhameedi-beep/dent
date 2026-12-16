#!/usr/bin/env python3
"""V3 cleanup pass: keep largest component, drop spike shells, re-render key views."""
from __future__ import annotations

import json
import math
from pathlib import Path

import bpy
import bmesh
import numpy as np
from mathutils import Vector

ROOT = Path(__file__).resolve().parent
BLEND = ROOT / "Dent_Rock_V3_Development.blend"
REVIEW = ROOT / "v3_review"
EXPORT = ROOT / "exports"
GLB = EXPORT / "Dent_Rock_V3_Visual.glb"


def log(m: str) -> None:
    print(f"[v3-clean] {m}", flush=True)


def largest_component_only(obj):
    bm = bmesh.new()
    bm.from_mesh(obj.data)
    bm.verts.ensure_lookup_table()
    visited = set()
    comps = []
    for v in bm.verts:
        if v.index in visited:
            continue
        stack = [v]
        visited.add(v.index)
        ids = [v.index]
        while stack:
            cur = stack.pop()
            for e in cur.link_edges:
                ov = e.other_vert(cur)
                if ov.index not in visited:
                    visited.add(ov.index)
                    stack.append(ov)
                    ids.append(ov.index)
        comps.append(ids)
    comps.sort(key=len, reverse=True)
    log(f"components={len(comps)} largest={len(comps[0])} second={len(comps[1]) if len(comps)>1 else 0}")
    keep = set(comps[0])
    # Also keep any component with ≥5% of largest (meaningful chunks)
    thresh = max(80, int(0.05 * len(comps[0])))
    for c in comps[1:]:
        if len(c) >= thresh:
            keep.update(c)
            log(f"keeping secondary component size={len(c)}")
    del_verts = [bm.verts[i] for i in range(len(bm.verts)) if i not in keep]
    bmesh.ops.delete(bm, geom=del_verts, context="VERTS")
    bm.to_mesh(obj.data)
    bm.free()
    obj.data.update()


def cull_spikes(obj, max_edge=0.22):
    bm = bmesh.new()
    bm.from_mesh(obj.data)
    bm.edges.ensure_lookup_table()
    bad = []
    for v in bm.verts:
        if not v.link_edges:
            bad.append(v)
            continue
        maxlen = max(e.calc_length() for e in v.link_edges)
        # Spike: very long edges with few neighbors
        if maxlen > max_edge and len(v.link_edges) <= 4:
            bad.append(v)
    if bad:
        bmesh.ops.delete(bm, geom=bad, context="VERTS")
        log(f"culled_spike_verts={len(bad)}")
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    bm.to_mesh(obj.data)
    bm.free()


def cleanup_mesh(obj):
    bpy.ops.object.select_all(action="DESELECT")
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj
    bpy.ops.object.mode_set(mode="EDIT")
    bpy.ops.mesh.select_all(action="SELECT")
    bpy.ops.mesh.remove_doubles(threshold=0.001)
    bpy.ops.mesh.dissolve_degenerate(threshold=0.0001)
    bpy.ops.mesh.normals_make_consistent(inside=False)
    try:
        bpy.ops.mesh.fill_holes(sides=8)
    except Exception:
        pass
    bpy.ops.object.mode_set(mode="OBJECT")


def topology(obj):
    bm = bmesh.new()
    bm.from_mesh(obj.data)
    non_man = sum(1 for e in bm.edges if not e.is_manifold)
    visited = set()
    comps = 0
    for v in bm.verts:
        if v.index in visited:
            continue
        comps += 1
        stack = [v]
        visited.add(v.index)
        while stack:
            cur = stack.pop()
            for e in cur.link_edges:
                ov = e.other_vert(cur)
                if ov.index not in visited:
                    visited.add(ov.index)
                    stack.append(ov)
    sharp = soft = 0
    for e in bm.edges:
        if len(e.link_faces) != 2:
            continue
        a = e.link_faces[0].normal.angle(e.link_faces[1].normal)
        if a > math.radians(35):
            sharp += 1
        if a < math.radians(15):
            soft += 1
    coords = np.array([v.co[:] for v in bm.verts])
    dims = coords.max(0) - coords.min(0)
    tot = max(sharp + soft, 1)
    rep = {
        "vertices": len(bm.verts),
        "polygons": len(bm.faces),
        "edges": len(bm.edges),
        "non_manifold_edges": non_man,
        "disconnected_components": comps,
        "zero_area_faces": sum(1 for f in bm.faces if f.calc_area() < 1e-12),
        "dimensions_xyz": [float(x) for x in dims],
        "sharp_edge_ratio": sharp / tot,
        "soft_edge_ratio": soft / tot,
    }
    bm.free()
    return rep


def render(cam_name, path, res=(1024, 607)):
    cam = bpy.data.objects.get(cam_name)
    if not cam:
        log(f"missing cam {cam_name}")
        return
    sc = bpy.context.scene
    sc.camera = cam
    sc.render.resolution_x, sc.render.resolution_y = res
    sc.render.filepath = str(path)
    bpy.ops.render.render(write_still=True)
    log(f"render {path.name}")


def main():
    bpy.ops.wm.open_mainfile(filepath=str(BLEND))
    rock = bpy.data.objects.get("ROCK_V3")
    if rock is None:
        raise SystemExit("ROCK_V3 missing")
    # Remove applied-looking EdgeSplit if present as applied geometry issues already handled
    largest_component_only(rock)
    cull_spikes(rock)
    cleanup_mesh(rock)
    # Recentre base
    coords = np.array([v.co[:] for v in rock.data.vertices])
    c = coords.mean(axis=0)
    zmin = coords[:, 2].min()
    for v in rock.data.vertices:
        v.co.x -= c[0]
        v.co.y -= c[1]
        v.co.z -= zmin
    rock.data.update()

    rep = topology(rock)
    (REVIEW / "geometry_topology_report.json").write_text(json.dumps(rep, indent=2), encoding="utf-8")
    log(json.dumps(rep))

    # Refresh front camera ortho
    span_x = float(coords[:, 0].ptp()) if hasattr(coords[:, 0], "ptp") else float(np.ptp(coords[:, 0]))
    span_z = float(np.ptp(np.array([v.co[2] for v in rock.data.vertices])))
    cam = bpy.data.objects.get("CAM_Front_Ortho")
    if cam:
        cam.data.ortho_scale = max(span_x, span_z * (1024 / 607)) * 1.08
        coords2 = np.array([v.co[:] for v in rock.data.vertices])
        cam.location = (
            float(coords2[:, 0].mean()),
            float(coords2[:, 1].mean()) + 3.0,
            float(coords2[:, 2].mean()),
        )

    render("CAM_Front_Ortho", REVIEW / "front.png")
    render("CAM_Hero", REVIEW / "hero.png", (1280, 800))
    render("CAM_ThreeQuarter_A", REVIEW / "three_quarter_a.png", (1024, 768))
    render("CAM_Closeup", REVIEW / "closeup_surface.png", (1024, 768))
    render("CAM_Rear_Ortho", REVIEW / "rear.png")
    render("CAM_Left_Ortho", REVIEW / "left.png")
    render("CAM_Right_Ortho", REVIEW / "right.png")

    # Re-export GLB from cleaned mesh
    bpy.ops.object.select_all(action="DESELECT")
    rock.select_set(True)
    bpy.context.view_layer.objects.active = rock
    bpy.ops.object.duplicate()
    opt = bpy.context.active_object
    opt.name = "ROCK_V3_Browser"
    for m in list(opt.modifiers):
        try:
            bpy.ops.object.modifier_apply(modifier=m.name)
        except Exception:
            if m.name in opt.modifiers:
                opt.modifiers.remove(m)
    dec = opt.modifiers.new("Decimate", "DECIMATE")
    dec.ratio = 0.4
    bpy.ops.object.modifier_apply(modifier=dec.name)
    bpy.ops.export_scene.gltf(
        filepath=str(GLB),
        use_selection=True,
        export_format="GLB",
        export_apply=True,
        export_image_format="AUTO",
        export_texcoords=True,
        export_normals=True,
        export_materials="EXPORT",
    )
    bpy.data.objects.remove(opt, do_unlink=True)
    log(f"glb={GLB.stat().st_size}")

    bpy.ops.wm.save_as_mainfile(filepath=str(BLEND))
    log("saved blend — cleanup done")


if __name__ == "__main__":
    main()
