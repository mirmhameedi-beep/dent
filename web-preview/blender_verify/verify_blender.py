import bpy
import sys
from pathlib import Path

out = Path(r"c:\Users\DELL\Documents\dent\dent-preview-physical-rock-web\web-preview\blender_verify\verify_report.txt")
lines = []
lines.append(f"blender_version={bpy.app.version_string}")
lines.append(f"bpy_ok={hasattr(bpy, 'data')}")
lines.append(f"build_platform={bpy.app.build_platform.decode() if isinstance(bpy.app.build_platform, (bytes, bytearray)) else bpy.app.build_platform}")

# Engines
engines = sorted({e.bl_idname for e in bpy.types.RenderEngine.__subclasses__()}) if False else []
# Prefer prefs / registered render engines
try:
    engine_ids = [e.identifier for e in bpy.types.RENDER_PT_context.COMPAT_ENGINES]  # may fail
except Exception:
    engine_ids = []
# Reliable: attempt setting eevee/cycles
avail = []
for eng in ("BLENDER_EEVEE", "BLENDER_EEVEE_NEXT", "CYCLES", "BLENDER_WORKBENCH"):
    try:
        bpy.context.scene.render.engine = eng
        avail.append(f"{eng}=ok(current={bpy.context.scene.render.engine})")
    except Exception as e:
        avail.append(f"{eng}=fail({e})")
lines.append("engines=" + ";".join(avail))

# GPU compute devices for Cycles
try:
    prefs = bpy.context.preferences.addons['cycles'].preferences
    prefs.get_devices()
    devs = []
    for d in prefs.devices:
        devs.append(f"{d.type}:{d.name}:ok={d.use}")
    lines.append("cycles_devices=" + (" | ".join(devs) if devs else "none"))
    lines.append(f"cycles_compute_device_type={prefs.compute_device_type}")
except Exception as e:
    lines.append(f"cycles_devices_error={e}")

# Create trivial object and save/load
bpy.ops.wm.read_factory_settings(use_empty=True)
mesh = bpy.data.meshes.new("VerifyCube")
obj = bpy.data.objects.new("VerifyCube", mesh)
bpy.context.scene.collection.objects.link(obj)
blend_path = Path(r"c:\Users\DELL\Documents\dent\dent-preview-physical-rock-web\web-preview\blender_verify\verify_open_save.blend")
bpy.ops.wm.save_as_mainfile(filepath=str(blend_path))
lines.append(f"saved={blend_path.exists()} size={blend_path.stat().st_size if blend_path.exists() else 0}")
bpy.ops.wm.open_mainfile(filepath=str(blend_path))
lines.append(f"reopened_objects={[o.name for o in bpy.data.objects]}")
lines.append(f"gpu_backend={bpy.context.preferences.system.gpu_backend if hasattr(bpy.context.preferences.system, 'gpu_backend') else 'n/a'}")

# system info snippet
try:
    import gpu
    lines.append(f"gpu_platform={gpu.platform.platform_vendor_get()} | {gpu.platform.renderer_get()} | {gpu.platform.version_get()}")
except Exception as e:
    lines.append(f"gpu_platform_error={e}")

out.write_text("\n".join(lines) + "\n", encoding="utf-8")
print("\n".join(lines))
