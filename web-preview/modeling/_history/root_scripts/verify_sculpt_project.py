#!/usr/bin/env python3
"""Reopen Dent_Rock_Sculpt.blend and verify cameras + Eevee clay preview renders."""
from __future__ import annotations

from pathlib import Path

import bpy

ROOT = Path(__file__).resolve().parent
BLEND = ROOT / "Dent_Rock_Sculpt.blend"
OUT = ROOT / "review_renders"
REPORT = ROOT / "verify_report.txt"


def main() -> None:
    assert BLEND.is_file(), f"missing {BLEND}"
    bpy.ops.wm.open_mainfile(filepath=str(BLEND))

    lines: list[str] = []
    lines.append(f"reopened={BLEND}")
    lines.append(f"blender={bpy.app.version_string}")
    lines.append(f"engine_default={bpy.context.scene.render.engine}")

    img = bpy.data.images.get("approved-rock-reference")
    lines.append(f"reference_present={img is not None}")
    if img is not None:
        lines.append(f"reference_size={tuple(img.size)}")
        lines.append(f"reference_packed={img.packed_file is not None}")
        # If unpacked, filepath should still resolve
        if img.filepath:
            lines.append(f"reference_filepath={img.filepath}")

    ref_obj = bpy.data.objects.get("REF_Front_Approved_Rock")
    plate = bpy.data.objects.get("REF_Front_RenderPlate")
    lines.append(f"reference_object={ref_obj is not None}")
    lines.append(f"reference_render_plate={plate is not None}")
    if ref_obj is not None:
        lines.append(f"reference_hide_select={ref_obj.hide_select}")
        lines.append(f"reference_locks={tuple(ref_obj.lock_location)}")

    required_cams = [
        "CAM_Front_Ortho",
        "CAM_Rear_Ortho",
        "CAM_Left_Ortho",
        "CAM_Right_Ortho",
        "CAM_ThreeQuarter_A",
        "CAM_ThreeQuarter_B",
    ]
    for name in required_cams:
        lines.append(f"camera_{name}={bpy.data.objects.get(name) is not None}")

    # Geometry collection should contain no sculpt mesh yet (only guide plane is in Reference)
    geo = bpy.data.collections.get("02_Geometry")
    geo_objs = list(geo.objects) if geo else []
    lines.append(f"geometry_collection_empty={len(geo_objs) == 0}")
    lines.append(f"geometry_objects={[o.name for o in geo_objs]}")

    # Forbidden competing design authorities: only the approved reference image datablock
    rock_imgs = [i.name for i in bpy.data.images if "rock" in i.name.lower() or "approved" in i.name.lower()]
    lines.append(f"rock_related_images={rock_imgs}")

    OUT.mkdir(parents=True, exist_ok=True)
    scene = bpy.context.scene
    scene.render.engine = "BLENDER_EEVEE"
    scene.render.resolution_x = 1280
    scene.render.resolution_y = 720
    scene.render.resolution_percentage = 50
    scene.render.image_settings.file_format = "PNG"
    if hasattr(scene.eevee, "taa_render_samples"):
        scene.eevee.taa_render_samples = 8

    rendered: list[str] = []
    for name in required_cams:
        cam = bpy.data.objects.get(name)
        if cam is None:
            lines.append(f"render_{name}=MISSING")
            continue
        scene.camera = cam
        out_path = OUT / f"{name}.png"
        scene.render.filepath = str(out_path)
        bpy.ops.render.render(write_still=True)
        ok = out_path.is_file() and out_path.stat().st_size > 0
        lines.append(f"render_{name}={ok} size={out_path.stat().st_size if ok else 0}")
        if ok:
            rendered.append(name)

    lines.append(f"renders_ok={len(rendered) == len(required_cams)}")
    REPORT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
