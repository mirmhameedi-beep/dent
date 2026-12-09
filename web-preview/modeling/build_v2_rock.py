#!/usr/bin/env python3
"""Dent Rock V2 — actual Blender mesh from approved reference silhouette.

Stages:
  A principal silhouette solid
  B geological fracture displacement + angular detail
  C 360° side/rear character (non-mirrored)
  D photoreal PBR material
  E Eevee review renders + GLB export

Run:
  blender.exe --background --python build_v2_rock.py
"""
from __future__ import annotations

import math
import sys
from pathlib import Path

import bpy
import bmesh
from mathutils import Vector, Matrix, noise

ROOT = Path(__file__).resolve().parent
PREVIEW = ROOT.parent
REF = PREVIEW / "references" / "approved-rock-reference.png"
SRC_BLEND = ROOT / "Dent_Rock_Sculpt.blend"
OUT_BLEND = ROOT / "Dent_Rock_V2_Development.blend"
BUILD = ROOT / "v2_build"
REVIEW = ROOT / "v2_review"
EXPORT = ROOT / "exports"
NPZ = BUILD / "silhouette_data.npz"


def log(msg: str) -> None:
    print(f"[v2] {msg}", flush=True)


def load_npz():
    import numpy as np

    data = np.load(NPZ, allow_pickle=False)
    return data


def clear_to_workspace() -> None:
    if SRC_BLEND.is_file():
        bpy.ops.wm.open_mainfile(filepath=str(SRC_BLEND))
    else:
        bpy.ops.wm.read_factory_settings(use_empty=True)

    # Remove any prior V2 rock
    for name in list(bpy.data.objects.keys()):
        if name.startswith("ROCK_V2"):
            obj = bpy.data.objects[name]
            bpy.data.objects.remove(obj, do_unlink=True)

    scene = bpy.context.scene
    scene.render.engine = "BLENDER_EEVEE"
    scene.render.resolution_x = 1600
    scene.render.resolution_y = 900
    scene.render.resolution_percentage = 60
    if hasattr(scene.eevee, "taa_render_samples"):
        scene.eevee.taa_render_samples = 24


def get_geo_collection() -> bpy.types.Collection:
    col = bpy.data.collections.get("02_Geometry")
    if col is None:
        col = bpy.data.collections.new("02_Geometry")
        bpy.context.scene.collection.children.link(col)
    return col


def link_exclusive(obj: bpy.types.Object, col: bpy.types.Collection) -> None:
    for c in list(obj.users_collection):
        c.objects.unlink(obj)
    col.objects.link(obj)


def stage_a_principal_mesh(data) -> bpy.types.Object:
    """Build a solid rock body from the photo silhouette contour + thickness prior."""
    import numpy as np

    contour = np.asarray(data["contour_xz"], dtype=np.float64)  # (N,2) x,z
    world_w = float(data["world_w"])
    world_h = float(data["world_h"])
    height = np.asarray(data["height"], dtype=np.float32)
    rock = np.asarray(data["rock"], dtype=bool)
    bbox = np.asarray(data["bbox"], dtype=np.int32)  # xmin,ymin,xmax,ymax
    peak_rel_x = float(data["peak_rel_x"])

    xmin, ymin, xmax, ymax = [int(v) for v in bbox]
    bh = ymax - ymin + 1
    bw = xmax - xmin + 1

    # --- Contour fill extruded solid with variable depth ---
    bm = bmesh.new()
    # Front ring at y = +depth*0.15, back ring at y = -depth
    # Base depth from silhouette width
    base_depth = 0.95

    n = len(contour)
    # Sample thickness along contour from distance-like height map near edge
    front_verts = []
    back_verts = []
    for i, (x, z) in enumerate(contour):
        # Map world x,z back to pixel for local thickness
        u = (x / world_w + 0.5)
        v = 1.0 - (z / world_h)  # image row fraction in bbox
        px = int(np.clip(xmin + u * (bw - 1), xmin, xmax))
        py = int(np.clip(ymin + v * (bh - 1), ymin, ymax))
        local_h = float(height[py, px]) if rock[py, px] else 0.15
        # Thicker near mid-body, thinner at tips; lean peak region deeper rearward
        lean = 1.0 + 0.55 * max(0.0, (u - 0.55) / 0.45)  # rear-right mass deeper
        depth = base_depth * (0.35 + 0.65 * local_h) * lean
        # Angular irregularity on contour extrusion (geological, not smooth)
        jitter = 0.02 * math.sin(i * 1.7) + 0.015 * math.cos(i * 2.3)
        fv = bm.verts.new((x + jitter * 0.3, 0.18 + 0.08 * local_h, max(0.0, z)))
        bv = bm.verts.new((x - jitter * 0.5, -depth, max(0.0, z) + jitter * 0.2))
        front_verts.append(fv)
        back_verts.append(bv)
    bm.verts.ensure_lookup_table()

    # Side faces
    for i in range(n):
        j = (i + 1) % n
        bm.faces.new((front_verts[i], front_verts[j], back_verts[j], back_verts[i]))

    # Cap front / back with triangulated fans from centroid
    fc = Vector((0.0, 0.2, world_h * 0.35))
    # Weight centroid toward peak side
    fc.x = (peak_rel_x - 0.5) * world_w * 0.25
    fcent = bm.verts.new((fc.x, fc.y, fc.z))
    bcent = bm.verts.new((fc.x * 1.05, -base_depth * 0.85, fc.z * 0.9))
    for i in range(n):
        j = (i + 1) % n
        bm.faces.new((fcent, front_verts[i], front_verts[j]))
        bm.faces.new((bcent, back_verts[j], back_verts[i]))

    mesh = bpy.data.meshes.new("ROCK_V2_Mesh")
    bm.to_mesh(mesh)
    bm.free()
    obj = bpy.data.objects.new("ROCK_V2", mesh)
    link_exclusive(obj, get_geo_collection())

    # Voxel remesh to unified solid body
    bpy.context.view_layer.objects.active = obj
    obj.select_set(True)
    mod = obj.modifiers.new("VoxelRemesh", "REMESH")
    mod.mode = "VOXEL"
    mod.voxel_size = 0.028
    mod.use_smooth_shade = False
    bpy.ops.object.modifier_apply(modifier=mod.name)

    # Corrective: ensure sits on ground (z>=0)
    deps = bpy.context.evaluated_depsgraph_get()
    eo = obj.evaluated_get(deps)
    bb = [eo.matrix_world @ Vector(c) for c in eo.bound_box]
    min_z = min(v.z for v in bb)
    obj.location.z -= min_z

    log(f"stageA verts={len(obj.data.vertices)} faces={len(obj.data.polygons)}")
    return obj


def _sample_height_grid(data, res: int = 96):
    """Build a world-space thickness grid over the rock bbox."""
    import numpy as np

    height = np.asarray(data["height"], dtype=np.float32)
    rock = np.asarray(data["rock"], dtype=bool)
    bbox = np.asarray(data["bbox"], dtype=np.int32)
    world_w = float(data["world_w"])
    world_h = float(data["world_h"])
    xmin, ymin, xmax, ymax = [int(v) for v in bbox]
    bw = xmax - xmin + 1
    bh = ymax - ymin + 1

    # Grid in XZ covering world_w x world_h
    xs = np.linspace(-0.5 * world_w, 0.5 * world_w, res)
    zs = np.linspace(0.0, world_h, res)
    depth = np.zeros((res, res), dtype=np.float32)
    mask = np.zeros((res, res), dtype=bool)
    for iz, z in enumerate(zs):
        for ix, x in enumerate(xs):
            u = x / world_w + 0.5
            v = 1.0 - (z / world_h)
            px = int(np.clip(xmin + u * (bw - 1), xmin, xmax))
            py = int(np.clip(ymin + v * (bh - 1), ymin, ymax))
            if rock[py, px]:
                mask[iz, ix] = True
                lean = 1.0 + 0.5 * max(0.0, (u - 0.55) / 0.45)
                depth[iz, ix] = (0.25 + 0.9 * float(height[py, px])) * lean
    return xs, zs, depth, mask, world_w, world_h


def stage_a_grid_solid(data) -> bpy.types.Object:
    """Alternative principal body: displaced grid solid matching silhouette mask.

    More controllable silhouette than contour-extrude alone.
    """
    import numpy as np

    xs, zs, depth, mask, world_w, world_h = _sample_height_grid(data, res=110)
    res = len(xs)

    # Build manifold by extruding silhouette cells as a heightfield front+back
    bm = bmesh.new()
    # Create vertices only on mask dilated slightly for continuity
    from numpy import pad

    # Dilate mask 1px in grid space
    m = mask.copy()
    m[1:, :] |= mask[:-1, :]
    m[:-1, :] |= mask[1:, :]
    m[:, 1:] |= mask[:, :-1]
    m[:, :-1] |= mask[:, 1:]

    # Front and back vert grids (None outside)
    front = [[None] * res for _ in range(res)]
    back = [[None] * res for _ in range(res)]
    for iz in range(res):
        for ix in range(res):
            if not m[iz, ix]:
                continue
            d = float(depth[iz, ix]) if mask[iz, ix] else 0.12
            x = float(xs[ix])
            z = float(zs[iz])
            # Angular fracturing: quantize normal offset
            n1 = noise.noise(Vector((x * 2.1, z * 2.1, 0.3)))
            n2 = noise.noise(Vector((x * 5.3, z * 4.7, 1.7)))
            facet = 0.04 * math.copysign(1.0, n1) * (0.5 + 0.5 * abs(n2))
            y_f = 0.12 + 0.10 * abs(n2) + facet
            y_b = -max(0.2, d) + 0.05 * n1
            front[iz][ix] = bm.verts.new((x + 0.01 * n1, y_f, z))
            back[iz][ix] = bm.verts.new((x - 0.02 * n2, y_b, z + 0.01 * n1))

    bm.verts.ensure_lookup_table()

    def quad(a, b, c, d):
        try:
            bm.faces.new((a, b, c, d))
        except ValueError:
            pass

    # Front surface quads
    for iz in range(res - 1):
        for ix in range(res - 1):
            v00, v10 = front[iz][ix], front[iz][ix + 1]
            v01, v11 = front[iz + 1][ix], front[iz + 1][ix + 1]
            if v00 and v10 and v01 and v11:
                quad(v00, v10, v11, v01)
            b00, b10 = back[iz][ix], back[iz][ix + 1]
            b01, b11 = back[iz + 1][ix], back[iz + 1][ix + 1]
            if b00 and b10 and b01 and b11:
                quad(b00, b01, b11, b10)

    # Side walls where mask boundary
    for iz in range(res - 1):
        for ix in range(res - 1):
            for (a, b) in (
                ((iz, ix), (iz, ix + 1)),
                ((iz, ix), (iz + 1, ix)),
            ):
                pass
    # Boundary stitching: for each front edge with missing neighbor, connect to back
    for iz in range(res):
        for ix in range(res):
            f = front[iz][ix]
            b = back[iz][ix]
            if not f or not b:
                continue
            for diz, dix in ((0, 1), (1, 0)):
                jz, jx = iz + diz, ix + dix
                if jz >= res or jx >= res:
                    continue
                f2 = front[jz][jx]
                b2 = back[jz][jx]
                if f2 and b2:
                    # Only create wall if outside diagonal emptiness — always ok for manifold stitch of adjacent
                    if (not m[iz][jx] if dix else False) or (not m[jz][ix] if diz else False):
                        try:
                            bm.faces.new((f, f2, b2, b))
                        except ValueError:
                            pass
                elif f2 is None and (jz < res and jx < res):
                    # outer boundary edge
                    pass

    # Explicit silhouette side walls: edges where one cell masked and neighbor not
    for iz in range(res):
        for ix in range(res):
            if not (front[iz][ix] and back[iz][ix]):
                continue
            for diz, dix in ((0, 1), (1, 0), (0, -1), (-1, 0)):
                jz, jx = iz + diz, ix + dix
                if not (0 <= jz < res and 0 <= jx < res):
                    # border of grid
                    continue
                if front[jz][jx] is None:
                    # need connection along edge to next existing? skip
                    continue
                # If moving to empty mask cell, wall already handled; if both exist create internal skipped
                if m[iz][ix] and not m[jz][jx]:
                    # wall between (iz,ix) and empty — find adjacent boundary partner
                    # use perpendicular neighbor for quad strip along boundary
                    pass

    mesh = bpy.data.meshes.new("ROCK_V2_Mesh")
    bm.to_mesh(mesh)
    bm.free()
    # Cleanup non-manifold by remesh from contour method instead if broken
    obj = bpy.data.objects.new("ROCK_V2", mesh)
    link_exclusive(obj, get_geo_collection())
    bpy.context.view_layer.objects.active = obj
    obj.select_set(True)

    # Remove loose / merge
    bpy.ops.object.mode_set(mode="EDIT")
    bpy.ops.mesh.select_all(action="SELECT")
    bpy.ops.mesh.remove_doubles(threshold=0.001)
    bpy.ops.mesh.normals_make_consistent(inside=False)
    bpy.ops.object.mode_set(mode="OBJECT")

    mod = obj.modifiers.new("VoxelRemesh", "REMESH")
    mod.mode = "VOXEL"
    mod.voxel_size = 0.024
    mod.use_smooth_shade = False
    bpy.ops.object.modifier_apply(modifier=mod.name)

    # Ground
    deps = bpy.context.evaluated_depsgraph_get()
    eo = obj.evaluated_get(deps)
    bb = [eo.matrix_world @ Vector(c) for c in eo.bound_box]
    obj.location.z -= min(v.z for v in bb)

    log(f"stageA_grid verts={len(obj.data.vertices)} faces={len(obj.data.polygons)}")
    return obj


def stage_a_combined(data) -> bpy.types.Object:
    """Contour extrusion (reliable manifold) as primary body."""
    return stage_a_principal_mesh(data)


def stage_b_geological_detail(obj: bpy.types.Object, data) -> None:
    """Displace + sculpt-like vertex offsets for fractures; avoid oversmoothing."""
    import numpy as np

    height = np.asarray(data["height"], dtype=np.float32)
    rock = np.asarray(data["rock"], dtype=bool)
    lum = np.asarray(data["lum"], dtype=np.float32)
    bbox = np.asarray(data["bbox"], dtype=np.int32)
    world_w = float(data["world_w"])
    world_h = float(data["world_h"])
    xmin, ymin, xmax, ymax = [int(v) for v in bbox]
    bw = xmax - xmin + 1
    bh = ymax - ymin + 1

    mesh = obj.data
    bm = bmesh.new()
    bm.from_mesh(mesh)
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)

    # Subdivide once for detail capacity if coarse
    if len(bm.verts) < 8000:
        bmesh.ops.subdivide_edges(bm, edges=bm.edges, cuts=1, use_grid_fill=True)

    bm.verts.ensure_lookup_table()
    bm.normal_update()

    for v in bm.verts:
        x, y, z = v.co.x, v.co.y, v.co.z
        u = x / world_w + 0.5
        vv = 1.0 - (z / max(world_h, 1e-6))
        px = int(min(max(xmin + u * (bw - 1), xmin), xmax))
        py = int(min(max(ymin + vv * (bh - 1), ymin), ymax))
        n = v.normal.normalized()
        # Front-projected photo structure
        if 0 <= py < rock.shape[0] and 0 <= px < rock.shape[1] and rock[py, px]:
            h = float(height[py, px])
            L = float(lum[py, px])
            # Crevices (dark) push inward; mineral highlights push out slightly
            crevice = max(0.0, 0.22 - L) * 2.5
            mineral = max(0.0, L - 0.18) * 0.8
            photo = (0.55 - h) * 0.06 + mineral * 0.03 - crevice * 0.05
        else:
            photo = 0.0

        # Angular geological noise (ridged)
        nA = noise.noise(Vector((x * 1.8, y * 1.8, z * 1.8)))
        nB = noise.noise(Vector((x * 4.5 + 3.1, y * 4.1, z * 3.7)))
        nC = noise.noise(Vector((x * 9.0, y * 8.5, z * 7.5)))
        ridged = 1.0 - abs(nA)
        ridged = ridged * ridged
        facet = 0.035 * (ridged - 0.4) + 0.02 * math.copysign(abs(nB) ** 0.5, nB)
        micro = 0.008 * nC

        # Stronger breakup on sides/rear (large |y| negative or sides)
        side = min(1.0, abs(y + 0.2) * 1.2 + abs(x) * 0.15)
        geo = facet * (0.55 + 0.65 * side) + micro

        # Prefer displacement along normal; add slight downward bias in crevices
        offset = n * (photo + geo)
        # Carve deeper vertical recesses near photo crevices on front hemisphere
        if y > -0.35 and photo < -0.01:
            offset += Vector((0.0, -0.02, -0.01)) * abs(photo) * 8.0

        v.co += offset

    # Keep base planted: flatten lowest band slightly irregularly
    zs = [v.co.z for v in bm.verts]
    zmin = min(zs)
    for v in bm.verts:
        if v.co.z < zmin + 0.04:
            v.co.z = zmin + 0.002 * noise.noise(Vector((v.co.x * 8, v.co.y * 8, 0.0)))

    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    bm.to_mesh(mesh)
    bm.free()
    mesh.update()

    # Light remesh to heal after displacement, preserve jaggedness with modest voxel size
    bpy.context.view_layer.objects.active = obj
    obj.select_set(True)
    mod = obj.modifiers.new("HealRemesh", "REMESH")
    mod.mode = "VOXEL"
    mod.voxel_size = 0.018
    mod.use_smooth_shade = False
    bpy.ops.object.modifier_apply(modifier=mod.name)

    # Second pass: sharper ridge push without smooth shade
    bm = bmesh.new()
    bm.from_mesh(obj.data)
    bm.normal_update()
    for v in bm.verts:
        x, y, z = v.co
        r = noise.noise(Vector((x * 3.3, y * 2.9, z * 3.1)))
        g = noise.noise(Vector((x * 7.1, y * 6.5, z * 5.9)))
        sharp = 0.018 * (1.0 - abs(r)) ** 2 * math.copysign(1.0, g)
        v.co += v.normal.normalized() * sharp
    bm.to_mesh(obj.data)
    bm.free()
    obj.data.update()
    log(f"stageB verts={len(obj.data.vertices)}")


def stage_c_complete_360(obj: bpy.types.Object) -> None:
    """Reinforce non-mirrored rear/side geological character."""
    mesh = obj.data
    bm = bmesh.new()
    bm.from_mesh(mesh)
    bm.normal_update()
    for v in bm.verts:
        x, y, z = v.co
        # Rear hemisphere
        if y < -0.25:
            n1 = noise.noise(Vector((x * 2.4 + 9.0, y * 2.0, z * 2.2)))
            n2 = noise.noise(Vector((x * 6.0, z * 5.5, y * 4.0)))
            chunk = 0.045 * (1.0 - abs(n1)) ** 1.5
            v.co += v.normal.normalized() * (chunk * (0.4 + 0.6 * abs(n2)))
            # Break symmetry: bias +X rear differently from -X
            v.co.x += 0.012 * n2 * (1.0 if x > 0 else -0.7)
        # Sides
        if abs(x) > 0.55:
            n3 = noise.noise(Vector((x * 4.0, y * 3.5, z * 3.0 + 2.0)))
            v.co += v.normal.normalized() * (0.03 * (1.0 - abs(n3)))
    bm.to_mesh(mesh)
    bm.free()
    mesh.update()

    bpy.context.view_layer.objects.active = obj
    obj.select_set(True)
    mod = obj.modifiers.new("FinalRemesh", "REMESH")
    mod.mode = "VOXEL"
    mod.voxel_size = 0.016
    mod.use_smooth_shade = False
    bpy.ops.object.modifier_apply(modifier=mod.name)

    # Flat shading for fractured look
    for p in obj.data.polygons:
        p.use_smooth = False
    log(f"stageC verts={len(obj.data.vertices)} faces={len(obj.data.polygons)}")


def stage_d_materials(obj: bpy.types.Object) -> bpy.types.Material:
    """Photoreal-ish geological PBR: charcoal + rust veins + pale inclusions."""
    mat = bpy.data.materials.new("MAT_ROCK_V2_Basalt")
    mat.use_nodes = True
    nt = mat.node_tree
    nodes = nt.nodes
    links = nt.links
    nodes.clear()

    out = nodes.new("ShaderNodeOutputMaterial")
    out.location = (900, 0)
    bsdf = nodes.new("ShaderNodeBsdfPrincipled")
    bsdf.location = (650, 0)

    # Coordinate / noise stack
    texcoord = nodes.new("ShaderNodeTexCoord")
    texcoord.location = (-900, 0)
    mapping = nodes.new("ShaderNodeMapping")
    mapping.location = (-700, 0)
    links.new(texcoord.outputs["Object"], mapping.inputs["Vector"])

    n_broad = nodes.new("ShaderNodeTexNoise")
    n_broad.location = (-480, 200)
    n_broad.inputs["Scale"].default_value = 2.5
    n_broad.inputs["Detail"].default_value = 8.0
    n_broad.inputs["Roughness"].default_value = 0.65
    links.new(mapping.outputs["Vector"], n_broad.inputs["Vector"])

    n_fine = nodes.new("ShaderNodeTexNoise")
    n_fine.location = (-480, 0)
    n_fine.inputs["Scale"].default_value = 12.0
    n_fine.inputs["Detail"].default_value = 12.0
    n_fine.inputs["Roughness"].default_value = 0.55
    links.new(mapping.outputs["Vector"], n_fine.inputs["Vector"])

    n_vein = nodes.new("ShaderNodeTexNoise")
    n_vein.location = (-480, -200)
    n_vein.inputs["Scale"].default_value = 4.5
    n_vein.inputs["Detail"].default_value = 10.0
    n_vein.inputs["Roughness"].default_value = 0.4
    links.new(mapping.outputs["Vector"], n_vein.inputs["Vector"])

    # Charcoal base
    ramp = nodes.new("ShaderNodeValToRGB")
    ramp.location = (-220, 200)
    ramp.color_ramp.elements[0].position = 0.25
    ramp.color_ramp.elements[0].color = (0.02, 0.02, 0.022, 1)
    ramp.color_ramp.elements[1].position = 0.75
    ramp.color_ramp.elements[1].color = (0.07, 0.07, 0.075, 1)
    links.new(n_broad.outputs["Fac"], ramp.inputs["Fac"])

    # Rust / copper mask from ridged vein noise
    vor = nodes.new("ShaderNodeTexVoronoi")
    vor.location = (-480, -400)
    vor.feature = "DISTANCE_TO_EDGE"
    vor.inputs["Scale"].default_value = 6.5
    links.new(mapping.outputs["Vector"], vor.inputs["Vector"])

    rust_ramp = nodes.new("ShaderNodeValToRGB")
    rust_ramp.location = (-220, -250)
    rust_ramp.color_ramp.elements[0].position = 0.0
    rust_ramp.color_ramp.elements[0].color = (0.0, 0.0, 0.0, 1)
    mid = rust_ramp.color_ramp.elements.new(0.55)
    mid.color = (0.0, 0.0, 0.0, 1)
    rust_ramp.color_ramp.elements[1].position = 0.85
    rust_ramp.color_ramp.elements[1].color = (1, 1, 1, 1)
    links.new(vor.outputs["Distance"], rust_ramp.inputs["Fac"])

    rust_col = nodes.new("ShaderNodeRGB")
    rust_col.location = (-220, -450)
    rust_col.outputs[0].default_value = (0.28, 0.12, 0.05, 1)  # muted oxidised copper/umber

    pale_col = nodes.new("ShaderNodeRGB")
    pale_col.location = (-220, -600)
    pale_col.outputs[0].default_value = (0.55, 0.52, 0.46, 1)

    mix_rust = nodes.new("ShaderNodeMixRGB")
    mix_rust.location = (100, 100)
    mix_rust.blend_type = "MIX"
    mix_rust.inputs["Fac"].default_value = 0.35
    links.new(rust_ramp.outputs["Color"], mix_rust.inputs["Fac"])
    links.new(ramp.outputs["Color"], mix_rust.inputs["Color1"])
    links.new(rust_col.outputs[0], mix_rust.inputs["Color2"])

    # Sparse pale inclusions
    pale_mask = nodes.new("ShaderNodeMath")
    pale_mask.location = (-50, -200)
    pale_mask.operation = "MULTIPLY"
    # Use fine noise threshold via colorramp
    pale_r = nodes.new("ShaderNodeValToRGB")
    pale_r.location = (-220, 0)
    pale_r.color_ramp.elements[0].position = 0.72
    pale_r.color_ramp.elements[0].color = (0, 0, 0, 1)
    pale_r.color_ramp.elements[1].position = 0.9
    pale_r.color_ramp.elements[1].color = (1, 1, 1, 1)
    links.new(n_fine.outputs["Fac"], pale_r.inputs["Fac"])

    mix_pale = nodes.new("ShaderNodeMixRGB")
    mix_pale.location = (300, 80)
    mix_pale.blend_type = "MIX"
    links.new(pale_r.outputs["Color"], mix_pale.inputs["Fac"])
    links.new(mix_rust.outputs["Color"], mix_pale.inputs["Color1"])
    links.new(pale_col.outputs[0], mix_pale.inputs["Color2"])

    # Roughness high / matte
    rough_ramp = nodes.new("ShaderNodeValToRGB")
    rough_ramp.location = (100, -200)
    rough_ramp.color_ramp.elements[0].color = (0.82, 0.82, 0.82, 1)
    rough_ramp.color_ramp.elements[1].color = (0.95, 0.95, 0.95, 1)
    links.new(n_fine.outputs["Fac"], rough_ramp.inputs["Fac"])

    # Bump
    bump = nodes.new("ShaderNodeBump")
    bump.location = (300, -350)
    bump.inputs["Strength"].default_value = 0.55
    bump.inputs["Distance"].default_value = 0.08
    links.new(n_fine.outputs["Fac"], bump.inputs["Height"])

    links.new(mix_pale.outputs["Color"], bsdf.inputs["Base Color"])
    links.new(rough_ramp.outputs["Color"], bsdf.inputs["Roughness"])
    links.new(bump.outputs["Normal"], bsdf.inputs["Normal"])
    if "Specular IOR Level" in bsdf.inputs:
        bsdf.inputs["Specular IOR Level"].default_value = 0.12
    elif "Specular" in bsdf.inputs:
        bsdf.inputs["Specular"].default_value = 0.12
    bsdf.inputs["Metallic"].default_value = 0.0
    links.new(bsdf.outputs[0], out.inputs[0])

    if obj.data.materials:
        obj.data.materials[0] = mat
    else:
        obj.data.materials.append(mat)
    log("stageD material applied")
    return mat


def setup_studio_lighting() -> None:
    # Dim world so charcoal stays dark
    world = bpy.context.scene.world
    if world and world.node_tree:
        for n in world.node_tree.nodes:
            if n.type == "BACKGROUND":
                n.inputs[0].default_value = (0.015, 0.015, 0.017, 1.0)
                n.inputs[1].default_value = 0.7


def render_camera(name: str, path: Path) -> None:
    cam = bpy.data.objects.get(name)
    if cam is None:
        log(f"missing camera {name}")
        return
    scene = bpy.context.scene
    scene.camera = cam
    scene.render.filepath = str(path)
    scene.render.image_settings.file_format = "PNG"
    bpy.ops.render.render(write_still=True)
    log(f"rendered {path.name} size={path.stat().st_size if path.is_file() else 0}")


def clay_override(obj: bpy.types.Object, enable: bool, clay: bpy.types.Material | None = None) -> list:
    """Temporarily replace materials for silhouette/clay renders."""
    saved = list(obj.data.materials)
    if enable:
        if clay is None:
            clay = bpy.data.materials.get("MAT_Neutral_Clay_Preview")
            if clay is None:
                clay = bpy.data.materials.new("MAT_Neutral_Clay_Preview")
                clay.use_nodes = True
                bsdf = clay.node_tree.nodes.get("Principled BSDF")
                if bsdf:
                    bsdf.inputs["Base Color"].default_value = (0.4, 0.4, 0.42, 1)
                    bsdf.inputs["Roughness"].default_value = 0.9
        obj.data.materials.clear()
        obj.data.materials.append(clay)
    return saved


def restore_materials(obj: bpy.types.Object, mats: list) -> None:
    obj.data.materials.clear()
    for m in mats:
        obj.data.materials.append(m)


def silhouette_compare(front_png: Path, out_path: Path) -> dict:
    """Overlay rendered front silhouette vs reference mask via system Python (Pillow)."""
    import json
    import subprocess

    helper = ROOT / "silhouette_compare_helper.py"
    result_json = BUILD / "sil_compare_result.json"
    cmd = [
        sys.executable if Path(sys.executable).name.lower().startswith("blender") is False else "python",
        str(helper),
        str(front_png),
        str(REF),
        str(BUILD / "sil_mask.png"),
        str(out_path),
        str(REVIEW / "compare_front_photo_vs_model.png"),
        str(result_json),
    ]
    # Blender embeds its own Python — prefer Windows py launcher / PATH python
    for py in (
        r"C:\Users\DELL\AppData\Local\Programs\Python\Python314\python.exe",
        r"C:\Users\DELL\AppData\Local\Programs\Python\Python312\python.exe",
        "python",
    ):
        try:
            cmd[0] = py
            subprocess.check_call(cmd)
            break
        except Exception:
            continue
    else:
        return {"iou": 0.0, "overlay": str(out_path), "error": "no_system_python"}

    if result_json.is_file():
        return json.loads(result_json.read_text(encoding="utf-8"))
    return {"iou": 0.0, "overlay": str(out_path)}


def validate_mesh(obj: bpy.types.Object) -> dict:
    mesh = obj.data
    bm = bmesh.new()
    bm.from_mesh(mesh)
    bm.verts.ensure_lookup_table()
    # Connected components via islands
    # Simple: count loose parts via bpy.ops in edit mode
    bpy.context.view_layer.objects.active = obj
    obj.select_set(True)
    bpy.ops.object.mode_set(mode="EDIT")
    bpy.ops.mesh.select_all(action="SELECT")
    bpy.ops.mesh.separate(type="LOOSE")
    bpy.ops.object.mode_set(mode="OBJECT")
    parts = [o for o in bpy.context.selected_objects if o.type == "MESH"]
    # Rejoin if multiple
    if len(parts) > 1:
        bpy.ops.object.select_all(action="DESELECT")
        for p in parts:
            p.select_set(True)
        bpy.context.view_layer.objects.active = parts[0]
        bpy.ops.object.join()
        obj = bpy.context.view_layer.objects.active
        obj.name = "ROCK_V2"
        log(f"joined {len(parts)} loose parts into one")
    bm.free()
    # Bounds
    deps = bpy.context.evaluated_depsgraph_get()
    eo = obj.evaluated_get(deps)
    bb = [eo.matrix_world @ Vector(c) for c in eo.bound_box]
    xs = [v.x for v in bb]
    ys = [v.y for v in bb]
    zs = [v.z for v in bb]
    info = {
        "verts": len(obj.data.vertices),
        "faces": len(obj.data.polygons),
        "bounds_x": (min(xs), max(xs)),
        "bounds_y": (min(ys), max(ys)),
        "bounds_z": (min(zs), max(zs)),
        "parts_before_join": len(parts),
    }
    # Non-manifold check
    bm = bmesh.new()
    bm.from_mesh(obj.data)
    nonman = sum(1 for e in bm.edges if not e.is_manifold)
    info["nonmanifold_edges"] = nonman
    bm.free()
    return info


def export_glb(obj: bpy.types.Object, path: Path) -> None:
    EXPORT.mkdir(parents=True, exist_ok=True)
    bpy.ops.object.select_all(action="DESELECT")
    obj.select_set(True)
    bpy.context.view_layer.objects.active = obj
    path.parent.mkdir(parents=True, exist_ok=True)
    bpy.ops.export_scene.gltf(
        filepath=str(path),
        use_selection=True,
        export_format="GLB",
        export_apply=True,
        export_materials="EXPORT",
        export_yup=True,
    )
    log(f"exported GLB {path} size={path.stat().st_size if path.is_file() else 0}")


def hide_reference_plates(hide: bool = True) -> None:
    for name in ("REF_Front_RenderPlate", "REF_Front_Approved_Rock", "GUIDE_Ground_Plane"):
        o = bpy.data.objects.get(name)
        if o:
            o.hide_render = hide
            if name != "GUIDE_Ground_Plane":
                o.hide_viewport = False


def main() -> int:
    REVIEW.mkdir(parents=True, exist_ok=True)
    EXPORT.mkdir(parents=True, exist_ok=True)
    BUILD.mkdir(parents=True, exist_ok=True)

    if not NPZ.is_file():
        raise FileNotFoundError(f"Missing silhouette data {NPZ}; run silhouette extraction first")

    data = load_npz()
    clear_to_workspace()
    setup_studio_lighting()

    # Hide reference plate during model renders (except comparison uses photo file)
    hide_reference_plates(True)

    log("Stage A — principal geometry")
    obj = stage_a_combined(data)

    # Clay front for early silhouette
    mats = clay_override(obj, True)
    render_camera("CAM_Front_Ortho", REVIEW / "stageA_front_clay.png")
    restore_materials(obj, mats)
    sil_a = silhouette_compare(REVIEW / "stageA_front_clay.png", REVIEW / "stageA_silhouette_overlay.png")
    log(f"stageA silhouette IoU≈{sil_a['iou']:.4f}")

    log("Stage B — geological detail")
    stage_b_geological_detail(obj, data)

    log("Stage C — 360 character")
    stage_c_complete_360(obj)

    mats = clay_override(obj, True)
    for cam, fn in (
        ("CAM_Front_Ortho", "stageC_front_clay.png"),
        ("CAM_Rear_Ortho", "stageC_rear_clay.png"),
        ("CAM_Left_Ortho", "stageC_left_clay.png"),
        ("CAM_Right_Ortho", "stageC_right_clay.png"),
        ("CAM_ThreeQuarter_A", "stageC_tq_a_clay.png"),
        ("CAM_ThreeQuarter_B", "stageC_tq_b_clay.png"),
    ):
        render_camera(cam, REVIEW / fn)
    restore_materials(obj, mats)
    sil_c = silhouette_compare(REVIEW / "stageC_front_clay.png", REVIEW / "front_silhouette_overlay.png")
    log(f"stageC silhouette IoU≈{sil_c['iou']:.4f}")

    # If IoU weak, push lateral scale to better match width (geometry revision)
    if sil_c["iou"] < 0.45:
        log("silhouette IoU low — applying corrective non-uniform scale toward reference aspect")
        obj.scale.x *= 1.08
        bpy.ops.object.transform_apply(location=False, rotation=False, scale=True)

    log("Stage D — materials")
    stage_d_materials(obj)

    log("Stage E — presentation renders")
    hide_reference_plates(True)
    # Slightly stronger key for readability without washing charcoal
    sun = bpy.data.objects.get("LIGHT_Key_Sun")
    if sun and sun.data:
        sun.data.energy = 2.6

    for cam, fn in (
        ("CAM_Front_Ortho", "front.png"),
        ("CAM_Rear_Ortho", "rear.png"),
        ("CAM_Left_Ortho", "left.png"),
        ("CAM_Right_Ortho", "right.png"),
        ("CAM_ThreeQuarter_A", "three_quarter_a.png"),
        ("CAM_ThreeQuarter_B", "three_quarter_b.png"),
    ):
        render_camera(cam, REVIEW / fn)

    # Close-up: temporary camera
    close = bpy.data.cameras.new("CAM_Closeup")
    close.lens = 80
    close_obj = bpy.data.objects.new("CAM_Closeup", close)
    bpy.context.scene.collection.objects.link(close_obj)
    close_obj.location = (-0.35, 1.1, 0.85)
    close_obj.rotation_euler = (math.radians(75), 0, math.radians(-160))
    col = bpy.data.collections.get("05_Cameras")
    if col:
        for c in list(close_obj.users_collection):
            c.objects.unlink(close_obj)
        col.objects.link(close_obj)
    render_camera("CAM_Closeup", REVIEW / "closeup_surface.png")

    # 360 turntable frames
    turn = bpy.data.cameras.new("CAM_Turntable")
    turn.lens = 50
    turn_obj = bpy.data.objects.new("CAM_Turntable", turn)
    bpy.context.scene.collection.objects.link(turn_obj)
    if col:
        for c in list(turn_obj.users_collection):
            c.objects.unlink(turn_obj)
        col.objects.link(turn_obj)
    radius = 3.2
    elev = 1.2
    for i in range(12):
        ang = i * (2 * math.pi / 12)
        turn_obj.location = (radius * math.sin(ang), radius * math.cos(ang), elev)
        # Look at origin height 0.6
        direction = Vector((0.0, 0.0, 0.6)) - turn_obj.location
        turn_obj.rotation_euler = direction.to_track_quat("-Z", "Y").to_euler()
        render_camera("CAM_Turntable", REVIEW / f"turntable_{i:02d}.png")

    info = validate_mesh(obj)
    log(f"validation {info}")

    glb_path = EXPORT / "Dent_Rock_V2_Visual.glb"
    export_glb(obj, glb_path)

    # Final silhouette overlay with clay
    mats = clay_override(obj, True)
    render_camera("CAM_Front_Ortho", REVIEW / "final_front_clay.png")
    restore_materials(obj, mats)
    sil_f = silhouette_compare(REVIEW / "final_front_clay.png", REVIEW / "final_silhouette_overlay.png")

    bpy.ops.wm.save_as_mainfile(filepath=str(OUT_BLEND), compress=True)

    report = ROOT / "v2_build" / "v2_report.txt"
    lines = [
        f"blend={OUT_BLEND}",
        f"glb={glb_path}",
        f"glb_size={glb_path.stat().st_size if glb_path.is_file() else 0}",
        f"verts={info.get('verts')}",
        f"faces={info.get('faces')}",
        f"nonmanifold_edges={info.get('nonmanifold_edges')}",
        f"bounds_x={info.get('bounds_x')}",
        f"bounds_y={info.get('bounds_y')}",
        f"bounds_z={info.get('bounds_z')}",
        f"silhouette_iou_stageA={sil_a['iou']}",
        f"silhouette_iou_stageC={sil_c['iou']}",
        f"silhouette_iou_final={sil_f['iou']}",
        f"method=silhouette_contour_extrude+voxel_remesh+photo_guided_displace+angular_noise+PBR_basalt",
        "status=ready_for_founder_review_not_approved",
    ]
    report.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines), flush=True)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:  # noqa: BLE001
        print(f"FATAL: {exc}", file=sys.stderr)
        import traceback

        traceback.print_exc()
        raise
