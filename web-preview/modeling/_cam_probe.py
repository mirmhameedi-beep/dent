import bpy, math
from mathutils import Vector
bpy.ops.wm.read_factory_settings(use_empty=True)
for rz in (0, 180):
    cam_d = bpy.data.cameras.new(f"T{rz}")
    cam = bpy.data.objects.new(f"T{rz}", cam_d)
    bpy.context.scene.collection.objects.link(cam)
    cam.location = (0, 4, 0.7)
    cam.rotation_euler = (math.radians(90), 0, math.radians(rz))
    bpy.context.view_layer.update()
    look = cam.matrix_world.to_quaternion() @ Vector((0, 0, -1))
    up = cam.matrix_world.to_quaternion() @ Vector((0, 1, 0))
    right = cam.matrix_world.to_quaternion() @ Vector((1, 0, 0))
    print(f"Rz={rz} look={tuple(round(x,4) for x in look)} up={tuple(round(x,4) for x in up)} right={tuple(round(x,4) for x in right)}")
