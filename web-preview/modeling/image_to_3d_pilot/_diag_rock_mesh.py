"""Print mesh scale and boundary stats for the source rock."""
import bpy
import bmesh

SRC = r"C:\Users\DELL\Documents\dent\dent-preview-physical-rock-web\web-preview\modeling\image_to_3d_pilot\candidates\tripo\Dent_TripoStudio_V3_TEXTURED_SCALED.blend"
bpy.ops.wm.open_mainfile(filepath=SRC)
obj = bpy.data.objects["ROCK_TRIPO_V3"]
mesh = obj.data
print("scale", tuple(obj.scale))
print("dims", tuple(obj.dimensions))
print("loc", tuple(obj.location))
print("verts", len(mesh.vertices), "faces", len(mesh.polygons), "edges", len(mesh.edges))
bm = bmesh.new()
bm.from_mesh(mesh)
boundary = sum(1 for e in bm.edges if e.is_boundary)
nonman = sum(1 for e in bm.edges if not e.is_manifold)
loose = sum(1 for v in bm.verts if not v.link_edges)
print("boundary", boundary, "nonmanifold", nonman, "loose", loose)
zs = [v.co.z for v in bm.verts]
print("z", min(zs), max(zs))
bm.free()
