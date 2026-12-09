import bpy, bmesh, json
from pathlib import Path
from mathutils import Vector
BLEND = Path(r"c:\Users\DELL\Documents\dent\dent-preview-physical-rock-web\web-preview\modeling\Dent_Rock_V2_1_Development.blend")
OUT = Path(r"c:\Users\DELL\Documents\dent\dent-preview-physical-rock-web\web-preview\modeling\v2_2_review")
OUT.mkdir(parents=True, exist_ok=True)
bpy.ops.wm.open_mainfile(filepath=str(BLEND))
obj = bpy.data.objects.get("ROCK_V2_1")
assert obj
mesh = obj.data
bm = bmesh.new(); bm.from_mesh(mesh); bm.normal_update()
# topology
nonman = [e for e in bm.edges if not e.is_manifold]
wire = [e for e in bm.edges if e.is_wire]
zero_area = [f for f in bm.faces if f.calc_area() < 1e-10]
deg_edges = [e for e in bm.edges if e.calc_length() < 1e-8]
# face normal alignment: many faces nearly parallel to Y? (extrusion walls)
ny = [abs(f.normal.y) for f in bm.faces]
nx = [abs(f.normal.x) for f in bm.faces]
nz = [abs(f.normal.z) for f in bm.faces]
# count faces that are nearly vertical walls along extrusion (normal ~ perpendicular to Y, i.e. |ny| small and face spans large dy)
wall_like = 0
sheet_like = 0
for f in bm.faces:
    n = f.normal
    c = f.calc_center_median()
    verts = [v.co for v in f.verts]
    dx = max(v.x for v in verts)-min(v.x for v in verts)
    dy = max(v.y for v in verts)-min(v.y for v in verts)
    dz = max(v.z for v in verts)-min(v.z for v in verts)
    area = f.calc_area()
    # long extrusion wall: large dy, small dx or dz, significant area
    if dy > 0.15 and area > 0.002 and (dx < 0.05 or dz < 0.05):
        wall_like += 1
    # flat sheet parallel to XZ (front/back plates) with large area
    if abs(n.y) > 0.9 and area > 0.01:
        sheet_like += 1
# bbox aspect
bb = [obj.matrix_world @ Vector(c) for c in obj.bound_box]
xs=[v.x for v in bb]; ys=[v.y for v in bb]; zs=[v.z for v in bb]
# connected components via islands
bpy.context.view_layer.objects.active = obj; obj.select_set(True)
# sample unique Y depths per XZ cell-ish
ys_all = [v.co.y for v in bm.verts]
report = {
  "verts": len(bm.verts),
  "edges": len(bm.edges),
  "faces": len(bm.faces),
  "nonmanifold_edges": len(nonman),
  "wire_edges": len(wire),
  "zero_area_faces": len(zero_area),
  "degenerate_edges": len(deg_edges),
  "wall_like_faces_large_dy": wall_like,
  "sheet_like_faces_xz": sheet_like,
  "mean_abs_normal": {"x": sum(nx)/len(nx), "y": sum(ny)/len(ny), "z": sum(nz)/len(nz)},
  "bounds": {"x": [min(xs),max(xs)], "y": [min(ys),max(ys)], "z": [min(zs),max(zs)]},
  "depth_span_y": max(ys_all)-min(ys_all),
  "y_min": min(ys_all), "y_max": max(ys_all),
  "face_area_stats": {
    "min": min(f.calc_area() for f in bm.faces),
    "max": max(f.calc_area() for f in bm.faces),
    "mean": sum(f.calc_area() for f in bm.faces)/len(bm.faces),
  },
}
# check shared verts: after construction each cell made unique verts - measure valence
from collections import Counter
# edge face count histogram
fc = Counter(len(e.link_faces) for e in bm.edges)
report["edge_face_count_hist"] = {str(k): int(v) for k,v in sorted(fc.items())}
bm.free()
(OUT/"v21_mesh_diagnosis.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
print(json.dumps(report, indent=2))
