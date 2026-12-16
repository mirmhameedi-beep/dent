import bpy
try:
    import gpu
    print("vendor", gpu.platform.vendor_get())
    print("renderer", gpu.platform.renderer_get())
    print("version", gpu.platform.version_get())
    print("device", getattr(gpu.platform, "device_type_get", lambda: "?")())
except Exception as e:
    print("gpu_err", e)
prefs = bpy.context.preferences.addons["cycles"].preferences
prefs.get_devices()
print("compute_device_type", prefs.compute_device_type)
for d in prefs.devices:
    print("device", d.type, d.name, "use", d.use)
