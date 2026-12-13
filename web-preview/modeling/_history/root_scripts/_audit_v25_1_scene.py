import bpy, json, math
from mathutils import Vector
from pathlib import Path

BLEND = r"c:\Users\DELL\Documents\dent\dent-preview-physical-rock-web\web-preview\modeling\Dent_Rock_V2_5_Development.blend"
OUT = Path(r"c:\Users\DELL\Documents\dent\dent-preview-physical-rock-web\web-preview\modeling\v2_5_review\v2_5_1_audit")
OUT.mkdir(parents=True, exist_ok=True)

bpy.ops.wm.open_mainfile(filepath=BLEND)

# Find rock
rocks = [o for o in bpy.data.objects if o.type=="MESH" and ("ROCK" in o.name.upper() or o.name.startswith("Cube"))]
# Prefer ROCK_V2_5
obj = bpy.data.objects.get("ROCK_V2_5")
if obj is None:
    # largest mesh
    meshes = [o for o in bpy.data.objects if o.type=="MESH"]
    obj = max(meshes, key=lambda o: len(o.data.vertices)) if meshes else None

info = {"object_name": obj.name if obj else None}
if obj:
    info["location"] = list(obj.location)
    info["rotation_euler_deg"] = [math.degrees(a) for a in obj.rotation_euler]
    info["scale"] = list(obj.scale)
    info["delta_location"] = list(obj.delta_location)
    info["delta_rotation_euler_deg"] = [math.degrees(a) for a in obj.delta_rotation_euler]
    info["delta_scale"] = list(obj.delta_scale)
    info["parent"] = obj.parent.name if obj.parent else None
    info["matrix_world"] = [list(row) for row in obj.matrix_world]
    # identity check
    mw = obj.matrix_world
    identity = all(abs(mw[i][j] - (1.0 if i==j else 0.0)) < 1e-5 for i in range(4) for j in range(4))
    info["matrix_world_is_identity"] = identity
    deps = bpy.context.evaluated_depsgraph_get()
    eo = obj.evaluated_get(deps)
    bb = [eo.matrix_world @ Vector(c) for c in eo.bound_box]
    xs=[v.x for v in bb]; ys=[v.y for v in bb]; zs=[v.z for v in bb]
    info["bounds"] = {"x":[min(xs),max(xs)],"y":[min(ys),max(ys)],"z":[min(zs),max(zs)]}
    info["size"] = {"x":max(xs)-min(xs),"y":max(ys)-min(ys),"z":max(zs)-min(zs)}
    info["verts"] = len(obj.data.vertices)
    info["faces"] = len(obj.data.polygons)
    # PCA-ish via covariance of verts
    import numpy as np
    coords = np.array([list(v.co) for v in obj.data.vertices], dtype=np.float64)
    c = coords.mean(axis=0)
    X = coords - c
    cov = X.T @ X / max(len(X)-1,1)
    eigvals, eigvecs = np.linalg.eigh(cov)
    order = eigvals.argsort()[::-1]
    info["pca_eigenvalues"] = eigvals[order].tolist()
    info["pca_axes"] = eigvecs[:,order].T.tolist()
    # principal axis in XZ
    a0 = eigvecs[:,order[0]]
    info["principal_axis"] = a0.tolist()
    info["principal_xz_angle_deg"] = float(math.degrees(math.atan2(a0[2], a0[0])))

cam = bpy.data.objects.get("CAM_Front_Ortho")
cinfo = {"present": cam is not None}
if cam:
    bpy.context.view_layer.update()
    look = cam.matrix_world.to_quaternion() @ Vector((0,0,-1))
    up = cam.matrix_world.to_quaternion() @ Vector((0,1,0))
    right = cam.matrix_world.to_quaternion() @ Vector((1,0,0))
    cinfo.update({
        "location": list(cam.location),
        "rotation_euler_deg": [math.degrees(a) for a in cam.rotation_euler],
        "type": cam.data.type,
        "ortho_scale": float(cam.data.ortho_scale) if cam.data.type=="ORTHO" else None,
        "shift_x": float(cam.data.shift_x),
        "shift_y": float(cam.data.shift_y),
        "look": list(look),
        "up": list(up),
        "right": list(right),
        "parent": cam.parent.name if cam.parent else None,
        "constraints": [c.type for c in cam.constraints],
    })

sc = bpy.context.scene
rinfo = {
    "resolution_x": sc.render.resolution_x,
    "resolution_y": sc.render.resolution_y,
    "resolution_percentage": sc.render.resolution_percentage,
    "aspect": sc.render.resolution_x / max(sc.render.resolution_y,1),
    "camera": sc.camera.name if sc.camera else None,
    "engine": sc.render.engine,
}

# Geometry heuristics
import bmesh
bm = bmesh.new(); bm.from_mesh(obj.data); bm.normal_update()
areas=[]; flat=[]; near_horiz=[]; near_vert_xz=[]; wallish=0
for f in bm.faces:
    a=f.calc_area(); areas.append(a)
    n=f.normal.normalized()
    if abs(n.z) > 0.92 and a > 0.002: near_horiz.append(a)
    if abs(n.y) > 0.85 and a > 0.002: flat.append(("frontish", a, list(n)))
    # wall-like: large dy thin dx or dz
    vs=[v.co for v in f.verts]
    dx=max(v.x for v in vs)-min(v.x for v in vs)
    dy=max(v.y for v in vs)-min(v.y for v in vs)
    dz=max(v.z for v in vs)-min(v.z for v in vs)
    if dy>0.15 and a>0.002 and (dx<0.05 or dz<0.05): wallish += 1
# large faces
areas_sorted=sorted(areas, reverse=True)
geo = {
    "face_count": len(bm.faces),
    "nonmanifold_edges": sum(1 for e in bm.edges if not e.is_manifold),
    "wall_like_faces": wallish,
    "near_horizontal_large_faces": len(near_horiz),
    "near_horizontal_area_sum": float(sum(near_horiz)),
    "top10_face_areas": areas_sorted[:10],
    "mean_face_area": float(sum(areas)/max(len(areas),1)),
}
# sharpness proxy: edge angle
sharp=0; soft=0; angles=[]
for e in bm.edges:
    if len(e.link_faces)!=2: continue
    ang = e.calc_face_angle()
    angles.append(ang)
    if ang > math.radians(35): sharp += 1
    if ang < math.radians(15): soft += 1
geo["edge_angle_mean_deg"] = float(math.degrees(sum(angles)/max(len(angles),1))) if angles else None
geo["sharp_edges_gt35"] = sharp
geo["soft_edges_lt15"] = soft
geo["sharp_ratio"] = sharp/max(len(angles),1)
bm.free()

report = {"mesh": info, "camera": cinfo, "render": rinfo, "geometry_heuristics": geo}
(OUT/"scene_probe.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
print(json.dumps(report, indent=2))
