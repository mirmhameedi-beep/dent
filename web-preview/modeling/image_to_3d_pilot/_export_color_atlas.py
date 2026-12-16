import bpy
from pathlib import Path

bpy.ops.wm.open_mainfile(
    filepath=r"c:\Users\DELL\Documents\dent\dent-preview-physical-rock-web\web-preview\modeling\image_to_3d_pilot\candidates\tripo\Dent_TripoStudio_V3_TEXTURED_SCALED.blend"
)
img = next(i for i in bpy.data.images if i.name.startswith("Color"))
out = Path(r"c:\Users\DELL\Documents\dent\dent-preview-physical-rock-web\web-preview\modeling\image_to_3d_pilot\comparisons\blender_rocky_underside\color_atlas.png")
img.filepath_raw = str(out)
img.file_format = "PNG"
img.save()
print("saved", out, tuple(img.size), img.packed_file is not None)
