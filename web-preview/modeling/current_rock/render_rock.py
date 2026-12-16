import bpy, math
from pathlib import Path
from mathutils import Vector

BASE = Path(r"c:\Users\DELL\Documents\dent\dent-preview-physical-rock-web\web-preview\modeling\image_to_3d_pilot")
RAW = BASE / "candidates/tripo/raw_v3_rock2/tripo_studio_h35_pbr_meshopt_rock2.glb"
OUT = BASE / "comparisons/tripo_rock2"
OUT.mkdir(parents=True, exist_ok=True)

bpy.ops.wm.read_factory_settings(use_empty=True)
sc = bpy.context.scene
for eng in ("BLENDER_EEVEE_NEXT", "BLENDER_EEVEE"):
    try:
        sc.render.engine = eng
        break
    except TypeError:
        pass
before = set(bpy.data.objects)
bpy.ops.import_scene.gltf(filepath=str(RAW))
meshes = [o for o in bpy.data.objects if o not in before and o.type == "MESH"]
bpy.ops.object.select_all(action="DESELECT")
for o in meshes:
    o.select_set(True)
bpy.context.view_layer.objects.active = meshes[0]
if len(meshes) > 1:
    bpy.ops.object.join()
obj = bpy.context.view_layer.objects.active
bpy.ops.object.parent_clear(type="CLEAR_KEEP_TRANSFORM")
bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)

me = obj.data
print("VERTS", len(me.vertices), "FACES", len(me.polygons))
cs = [obj.matrix_world @ Vector(c) for c in obj.bound_box]
mn = Vector((min(c.x for c in cs), min(c.y for c in cs), min(c.z for c in cs)))
mx = Vector((max(c.x for c in cs), max(c.y for c in cs), max(c.z for c in cs)))
print("BBOX", tuple(mn), tuple(mx), "SIZE", tuple(mx - mn))
ctr = (mn + mx) / 2
size = max((mx - mn))

# lighting
w = bpy.data.worlds.new("w"); sc.world = w; w.use_nodes = True
w.node_tree.nodes["Background"].inputs[0].default_value = (0.55, 0.55, 0.55, 1)
w.node_tree.nodes["Background"].inputs[1].default_value = 1.0
for loc, e in (((3, -3, 4), 3.0), ((-3, 3, 2), 1.5)):
    l = bpy.data.lights.new("s", "SUN"); l.energy = e
    lo = bpy.data.objects.new("s", l); sc.collection.objects.link(lo)
    lo.location = loc
    lo.rotation_euler = (Vector((0, 0, 0)) - Vector(loc)).to_track_quat("-Z", "Y").to_euler()

cam = bpy.data.cameras.new("c"); cam.lens = 60
co = bpy.data.objects.new("c", cam); sc.collection.objects.link(co); sc.camera = co
sc.render.resolution_x = 900; sc.render.resolution_y = 700

def shot(name, az, el, dist=3.0):
    a, e = math.radians(az), math.radians(el)
    d = size * dist
    co.location = ctr + Vector((d * math.cos(e) * math.sin(a), -d * math.cos(e) * math.cos(a), d * math.sin(e)))
    co.rotation_euler = (ctr - co.location).to_track_quat("-Z", "Y").to_euler()
    sc.render.filepath = str(OUT / f"ROCK2_{name}.png")
    bpy.ops.render.render(write_still=True)

shot("front", 0, 20)
shot("right", 90, 20)
shot("back", 180, 20)
shot("left", 270, 20)
shot("top", 30, 70)
shot("underside", 30, -60)
# also save blend
bpy.ops.wm.save_as_mainfile(filepath=str(BASE / "candidates/tripo/Dent_Tripo_Rock2.blend"))
print("DONE")
