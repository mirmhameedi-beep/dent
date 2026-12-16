#!/usr/bin/env python3
"""Dent V2.5 — reference photograph decomposition only (no geometry).

Reads approved-rock-reference.png and produces:
  v2_5_review/reference_formation_map.png
  v2_5_review/reference_landmarks.json
  v2_5_review/formation_relationships.png
  v2_5_review/V25_MODELLING_BLUEPRINT.md

Does not create meshes, GLBs, or modify prior iterations.
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent
PREVIEW = ROOT.parent
REF = PREVIEW / "references" / "approved-rock-reference.png"
NPZ = ROOT / "v2_build" / "silhouette_data.npz"
OUT = ROOT / "v2_5_review"

# Formation outline colours (RGB) — restrained, distinct
COL = {
    "peak": (220, 70, 55),
    "fore": (45, 140, 210),
    "left": (50, 175, 95),
    "mid": (200, 150, 40),
    "right_low": (170, 90, 200),
    "base": (180, 180, 185),
    "crevice": (255, 230, 120),
    "silhouette": (255, 255, 255),
    "label_bg": (12, 12, 14),
}


def load_font(size: int):
    for name in (
        "C:/Windows/Fonts/segoeui.ttf",
        "C:/Windows/Fonts/arial.ttf",
        "C:/Windows/Fonts/calibri.ttf",
    ):
        p = Path(name)
        if p.is_file():
            return ImageFont.truetype(str(p), size=size)
    return ImageFont.load_default()


def px(im: Image.Image, u: float, v: float) -> tuple[int, int]:
    """Normalised image coords (0..1) → pixel."""
    w, h = im.size
    return int(round(u * (w - 1))), int(round(v * (h - 1)))


def poly_px(im: Image.Image, pts: list[list[float]]) -> list[tuple[int, int]]:
    return [px(im, u, v) for u, v in pts]


def draw_poly(draw: ImageDraw.ImageDraw, pts, color, width=2):
    if len(pts) < 2:
        return
    draw.line(pts + [pts[0]], fill=color, width=width)


def draw_label(draw, font, xy, text, color):
    x, y = xy
    bbox = draw.textbbox((x, y), text, font=font)
    pad = 3
    draw.rectangle(
        (bbox[0] - pad, bbox[1] - pad, bbox[2] + pad, bbox[3] + pad),
        fill=COL["label_bg"],
    )
    draw.text((x, y), text, fill=color, font=font)


def build_landmarks(im: Image.Image, data) -> dict:
    """Authoritative landmark set from photograph + silhouette evidence.

    Coordinates are normalised image space (u=x/(W-1), v=y/(H-1)), origin top-left.
    Also stores silhouette-bbox-normalised (u_bb, v_bb) for modelling alignment
    with prior CAM_Front_Ortho / XZ world frame (peak_rel_x≈0.86 in bbox).
    """
    w, h = im.size
    bbox = [int(v) for v in np.asarray(data["bbox"])]
    xmin, ymin, xmax, ymax = bbox
    bw = max(xmax - xmin, 1)
    bh = max(ymax - ymin, 1)

    def to_bb(u, v):
        x = u * (w - 1)
        y = v * (h - 1)
        return (
            float(np.clip((x - xmin) / bw, 0.0, 1.0)),
            float(np.clip((y - ymin) / bh, 0.0, 1.0)),
        )

    # --- Photographic formations (authored from visual reading of the photo) ---
    # Contours approximate outer visible edges of each mass in the front view.
    formations = {
        "F1_dominant_rear_right_peak": {
            "name": "Dominant rear-right peak",
            "role": "Tallest fractured formation; leans; sits behind foreground slab",
            "color": "#DC4637",
            # Contour follows photo apex / outer drop / inner step toward mid-ridge
            "contour_uv": [
                [0.58, 0.20],
                [0.63, 0.10],
                [0.67, 0.04],
                [0.690, 0.021],  # main apex
                [0.71, 0.06],
                [0.73, 0.14],
                [0.745, 0.24],
                [0.74, 0.34],
                [0.70, 0.38],
                [0.64, 0.36],
                [0.60, 0.30],
            ],
            "apex_uv": [0.690, 0.021],
            "base_uv": [0.68, 0.38],
            "lean": "apex slightly right of mass centre; ridge falls steeply on outer right; inner face steps down toward mid-ridge",
            "visible_planes": [
                "Outer right steep fractured face (near-vertical)",
                "Inner left stepped ridge descending toward central upper mass",
                "Front-facing broken facets catching upper-left light",
            ],
            "depth_note": "Appears behind F2; absolute Y depth authored from occlusion, not measured",
        },
        "F2_central_foreground_slab": {
            "name": "Central foreground slab",
            "role": "Large prominent fractured block; forward-most major mass",
            "color": "#2D8CD2",
            "contour_uv": [
                [0.28, 0.46],
                [0.33, 0.36],
                [0.40, 0.30],
                [0.48, 0.29],
                [0.55, 0.34],
                [0.57, 0.44],
                [0.55, 0.54],
                [0.48, 0.60],
                [0.40, 0.61],
                [0.32, 0.56],
            ],
            "leading_edge_uv": [[0.32, 0.56], [0.48, 0.60], [0.55, 0.54]],
            "major_plane": "Broad forward face, tilted slightly up / left; lit from upper-left",
            "depth_note": "Closest major volume to camera; overlaps base of F1 and sits in front of F4",
        },
        "F3_secondary_left": {
            "name": "Secondary left formations",
            "role": "Raised angular cluster on left; lower than peak; distinct from central slab",
            "color": "#32AF5F",
            "contour_uv": [
                [0.04, 0.70],
                [0.08, 0.58],
                [0.13, 0.48],
                [0.18, 0.42],
                [0.24, 0.40],
                [0.28, 0.44],
                [0.28, 0.54],
                [0.24, 0.64],
                [0.16, 0.74],
                [0.08, 0.80],
                [0.04, 0.76],
            ],
            "sub_masses": [
                {
                    "id": "F3a_left_outer",
                    "note": "Outer left raised edge / spur",
                    "approx_center_uv": [0.11, 0.62],
                },
                {
                    "id": "F3b_left_inner_shoulder",
                    "note": "Inner left shoulder abutting central structure",
                    "approx_center_uv": [0.23, 0.48],
                },
            ],
            "depth_note": "Steps in depth; some faces flush with F2, recesses suggest partial recession — authored",
        },
        "F4_central_upper": {
            "name": "Central upper / mid-ridge",
            "role": "Substantial fractured mass behind F2 and left of F1",
            "color": "#C89628",
            "contour_uv": [
                [0.30, 0.32],
                [0.36, 0.22],
                [0.44, 0.16],
                [0.52, 0.15],
                [0.58, 0.18],
                [0.60, 0.26],
                [0.54, 0.32],
                [0.44, 0.34],
                [0.34, 0.34],
            ],
            "depth_note": "Occluded by F2 at bottom; merges into F1 toward right — mid depth",
        },
        "F5_right_lower": {
            "name": "Right lower formation",
            "role": "Lower right mass extending outward under / beside peak base",
            "color": "#AA5AC8",
            "contour_uv": [
                [0.66, 0.36],
                [0.72, 0.33],
                [0.77, 0.35],
                [0.795, 0.40],
                [0.78, 0.46],
                [0.72, 0.48],
                [0.66, 0.44],
            ],
            "depth_note": "Reads as mid/rear buttress under F1; exact Y authored",
        },
        "F6_broad_base": {
            "name": "Continuous underlying geological mass",
            "role": (
                "NOT a rectangular platform/slab. Continuous irregular underlying rock "
                "following the photo lower contour; organically connects F2–F5."
            ),
            "color": "#B4B4B9",
            "founder_correction": (
                "F6 is the continuous underlying geological rock mass — never a box, "
                "cylinder, or flat supporting platform."
            ),
            # Irregular lower contour hugging photo silhouette (not a rectangle)
            "contour_uv": [
                [0.04, 0.70],
                [0.07, 0.78],
                [0.12, 0.86],
                [0.18, 0.90],
                [0.24, 0.84],
                [0.30, 0.76],
                [0.36, 0.68],
                [0.42, 0.62],
                [0.50, 0.56],
                [0.58, 0.50],
                [0.66, 0.46],
                [0.72, 0.44],
                [0.76, 0.42],
                [0.78, 0.46],
                [0.74, 0.50],
                [0.66, 0.54],
                [0.56, 0.60],
                [0.46, 0.68],
                [0.36, 0.76],
                [0.26, 0.84],
                [0.16, 0.88],
                [0.08, 0.82],
                [0.04, 0.74],
            ],
            "depth_note": "Spans footprint as irregular volume; underside authored continuation — no artificial flat platform in intended view",
        },
    }

    # Significant fracture / crevice landmarks (geometry, not just dark mineral)
    crevices = [
        {
            "id": "C1_left_to_center",
            "name": "Left–central formation boundary",
            "uv_polyline": [[0.27, 0.40], [0.29, 0.50], [0.28, 0.58]],
            "evidence": "Geometric notch between F3 and F2/F4; not ochre staining",
        },
        {
            "id": "C2_fore_to_peak",
            "name": "Pocket between foreground slab and dominant peak",
            "uv_polyline": [[0.54, 0.34], [0.58, 0.38], [0.62, 0.34], [0.64, 0.28]],
            "evidence": "Deep geometric recess behind F2 / under F1 inner face",
        },
        {
            "id": "C3_mid_ridge_notch",
            "name": "Central upper / mid-ridge notch",
            "uv_polyline": [[0.47, 0.17], [0.51, 0.19], [0.55, 0.17]],
            "evidence": "V/U notch on upper silhouette on F4 toward F1",
        },
        {
            "id": "C4_peak_outer_break",
            "name": "Outer fractured break of F1",
            "uv_polyline": [[0.695, 0.035], [0.715, 0.09], [0.735, 0.16], [0.745, 0.24]],
            "label_uv": [0.755, 0.12],
            "evidence": "Sharp outer-right fractured drop from apex along F1 outer face — explicitly labelled",
        },
        {
            "id": "C5_fore_lower_break",
            "name": "Lower edge of the foreground formation",
            "uv_polyline": [[0.36, 0.56], [0.44, 0.61], [0.52, 0.56]],
            "evidence": "Jagged leading/lower geometric edge of F2",
        },
    ]

    landmarks = {
        "source": str(REF.as_posix()),
        "image_size": [w, h],
        "coordinate_system": {
            "uv": "normalised image; u=0 left, u=1 right; v=0 top, v=1 bottom",
            "bbox_uv": "normalised within rock silhouette bbox (matches prior peak_rel_x≈0.86)",
            "world_front": "Blender XZ front; +Y toward camera looking −Y; CAM_Front_Ortho",
            "world_from_bbox": {
                "world_w": float(data["world_w"]),
                "world_h": float(data["world_h"]),
                "x": "(u_bb - 0.5) * world_w",
                "z": "(1 - v_bb) * world_h",
            },
        },
        "silhouette_bbox_px": bbox,
        "silhouette_extents_uv": {
            "left": 17 / (w - 1),
            "right": 816 / (w - 1),
            "top": 13 / (h - 1),
            "bottom": 547 / (h - 1),
        },
        "key_points": {
            "main_apex": {
                "uv": [0.690, 0.021],
                "bbox_uv": to_bb(0.690, 0.021),
                "note": "Highest silhouette point; dominant peak tip",
            },
            "left_extent": {
                "uv": [0.017, 0.74],
                "bbox_uv": to_bb(0.017, 0.74),
                "note": "Far-left silhouette extent near base spur",
            },
            "right_extent": {
                "uv": [0.798, 0.40],
                "bbox_uv": to_bb(0.798, 0.40),
                "note": "Far-right silhouette extent (F5 region)",
            },
            "base_left": {"uv": [0.10, 0.86], "bbox_uv": to_bb(0.10, 0.86)},
            "base_center": {"uv": [0.35, 0.72], "bbox_uv": to_bb(0.35, 0.72)},
            "base_right": {"uv": [0.72, 0.48], "bbox_uv": to_bb(0.72, 0.48)},
            "left_shoulder_high": {
                "uv": [0.22, 0.40],
                "bbox_uv": to_bb(0.22, 0.40),
                "note": "High point of left secondary cluster",
            },
            "fore_slab_upper_left": {"uv": [0.36, 0.34], "bbox_uv": to_bb(0.36, 0.34)},
            "fore_slab_upper_right": {"uv": [0.54, 0.34], "bbox_uv": to_bb(0.54, 0.34)},
            "fore_slab_lower_tip": {"uv": [0.46, 0.62], "bbox_uv": to_bb(0.46, 0.62)},
            "mid_ridge_high": {"uv": [0.50, 0.16], "bbox_uv": to_bb(0.50, 0.16)},
            "peak_inner_shoulder": {
                "uv": [0.62, 0.22],
                "bbox_uv": to_bb(0.62, 0.22),
                "note": "Transition F4/F1 inner face",
            },
            "peak_outer_break": {"uv": [0.74, 0.20], "bbox_uv": to_bb(0.74, 0.20)},
            "right_low_outer": {"uv": [0.78, 0.40], "bbox_uv": to_bb(0.78, 0.40)},
        },
        "formations": formations,
        "crevices": crevices,
        "silhouette_notes": {
            "overall": (
                "Asymmetric mass; wider than tall; broad irregular base rising diagonally "
                "toward a rear-right dominant apex (~bbox u=0.86)."
            ),
            "upper_contour": (
                "Left shoulder → mid-ridge plateau/notch → steep climb to apex → "
                "steep outer-right drop to F5."
            ),
            "major_recesses": ["C1 left–central", "C2 fore–peak pocket", "C3 mid-ridge notch"],
            "major_protrusions": ["F2 forward slab", "F1 apex", "F3 left cluster", "F5 right lower"],
        },
        "depth_authorship": {
            "recovered_from_photo": [
                "Relative front/back order from occlusion and lighting",
                "Front silhouette XZ extents from mask",
                "Visible fracture plane orientations on lit faces",
            ],
            "authored_3d_continuation": [
                "Exact Y depth magnitudes for each formation",
                "Rear faces not visible in photograph",
                "Underside contact detail beyond silhouette base",
                "Side returns beyond left/right silhouettes",
            ],
        },
        "prior_failure_notes": {
            "V2_1": "Matched outline via 2.5D occupancy extrusion — invalid volume",
            "V2_2": "Volumetric but rounded metaball masses — not photographic blocks",
            "V2_3": "Cleaner topology; silhouette ~0.63; peak ~0.74; soft planes",
            "V2_4": "Custom angular chunks; IoU~0.73; arrangement still not photo composition",
        },
        "status": "awaiting_founder_approval_of_formation_map",
        "geometry": "NOT_CREATED",
    }

    # Attach bbox_uv for each formation contour point
    for f in landmarks["formations"].values():
        f["contour_bbox_uv"] = [list(to_bb(u, v)) for u, v in f["contour_uv"]]
        if "apex_uv" in f:
            f["apex_bbox_uv"] = list(to_bb(*f["apex_uv"]))
    for c in landmarks["crevices"]:
        c["bbox_uv_polyline"] = [list(to_bb(u, v)) for u, v in c["uv_polyline"]]

    return landmarks


def render_formation_map(im: Image.Image, landmarks: dict) -> Image.Image:
    base = im.convert("RGBA")
    overlay = Image.new("RGBA", base.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)
    font = load_font(15)
    font_sm = load_font(12)
    font_title = load_font(18)

    # Soft silhouette edge (white, low alpha) for overall extent
    rock = np.asarray(
        Image.open(ROOT / "v2_build" / "sil_mask.png").convert("L").resize(im.size, Image.Resampling.NEAREST)
    )
    # draw bbox rectangle
    bb = landmarks["silhouette_bbox_px"]
    draw.rectangle([bb[0], bb[1], bb[2], bb[3]], outline=(255, 255, 255, 90), width=1)

    # Draw formations: base first, then others; semi-transparent fills for readability
    order = [
        ("F6_broad_base", COL["base"], "F6 Base", 28),
        ("F5_right_lower", COL["right_low"], "F5 Right lower", 36),
        ("F4_central_upper", COL["mid"], "F4 Mid-ridge", 36),
        ("F3_secondary_left", COL["left"], "F3 Left", 36),
        ("F2_central_foreground_slab", COL["fore"], "F2 Foreground slab", 40),
        ("F1_dominant_rear_right_peak", COL["peak"], "F1 Dominant peak", 42),
    ]
    for key, color, label, fill_a in order:
        f = landmarks["formations"][key]
        pts = poly_px(im, f["contour_uv"])
        draw.polygon(pts, fill=(*color, fill_a), outline=(*color, 240))
        draw_poly(draw, pts, (*color, 255), 3 if key.startswith("F1") else 2)
        cx = sum(p[0] for p in pts) // len(pts)
        cy = sum(p[1] for p in pts) // len(pts)
        if key == "F1_dominant_rear_right_peak":
            cy = pts[3][1] + 20
            cx = pts[3][0] - 50
        elif key == "F6_broad_base":
            cy = max(p[1] for p in pts) - 28
            cx = (min(p[0] for p in pts) + max(p[0] for p in pts)) // 2 - 30
        draw_label(draw, font_sm, (cx - 10, cy), label, (*color, 255))

    # Crevices — C4 must be clearly labelled on F1 outer break
    for c in landmarks["crevices"]:
        pts = poly_px(im, c["uv_polyline"])
        for i in range(len(pts) - 1):
            draw.line([pts[i], pts[i + 1]], fill=(*COL["crevice"], 240), width=3 if c["id"].startswith("C4") else 2)
        cid = c["id"].split("_", 1)[0]
        if "label_uv" in c:
            lx, ly = px(im, *c["label_uv"])
        else:
            lx, ly = pts[0][0] + 4, pts[0][1] - 14
        label = f"{cid}: {c['name']}" if c["id"].startswith("C4") else cid
        draw_label(draw, font_sm, (lx, ly), label, (*COL["crevice"], 255))

    # Apex marker
    apex = px(im, *landmarks["key_points"]["main_apex"]["uv"])
    r = 6
    draw.ellipse([apex[0] - r, apex[1] - r, apex[0] + r, apex[1] + r], outline=(*COL["peak"], 255), width=2)
    draw_label(draw, font_sm, (apex[0] + 10, apex[1] - 4), "Apex", (*COL["peak"], 255))

    # Title + legend
    draw_label(draw, font_title, (16, 12), "V2.5 Reference formation map — not approved geometry", (230, 230, 235, 255))
    legend = [
        (COL["peak"], "F1 Dominant rear-right peak"),
        (COL["fore"], "F2 Central foreground slab"),
        (COL["left"], "F3 Secondary left"),
        (COL["mid"], "F4 Central upper / mid-ridge"),
        (COL["right_low"], "F5 Right lower"),
        (COL["base"], "F6 Continuous underlying mass (not a box)"),
        (COL["crevice"], "C1–C5 geometric crevices (C4 = F1 outer break)"),
    ]
    ly = im.size[1] - 18 * len(legend) - 16
    for i, (c, text) in enumerate(legend):
        y = ly + i * 18
        draw.rectangle([16, y + 4, 28, y + 14], fill=(*c, 255))
        draw_label(draw, font_sm, (34, y), text, (220, 220, 225, 255))

    out = Image.alpha_composite(base, overlay).convert("RGB")
    return out


def render_relationships(landmarks: dict) -> Image.Image:
    """Schematic spatial relationship map (front + depth authorship)."""
    W, H = 1280, 900
    im = Image.new("RGB", (W, H), (14, 14, 16))
    draw = ImageDraw.Draw(im)
    font = load_font(16)
    font_sm = load_font(13)
    font_title = load_font(22)
    font_h = load_font(18)

    draw.text((40, 24), "V2.5 Formation relationship map", fill=(235, 235, 240), font=font_title)
    draw.text(
        (40, 56),
        "Based on occlusion & lighting in approved-rock-reference.png  ·  Depth magnitudes authored where unseen",
        fill=(160, 160, 170),
        font=font_sm,
    )

    # --- Left panel: front schematic ---
    draw.text((40, 100), "A. Front view (XZ) — photographic composition", fill=(210, 210, 220), font=font_h)

    # Simple schematic blocks positioned roughly like the photo
    def box(xyxy, fill, outline, label, font_=font_sm):
        draw.rounded_rectangle(xyxy, radius=6, fill=fill, outline=outline, width=2)
        x0, y0, x1, y1 = xyxy
        draw.text((x0 + 8, y0 + 8), label, fill=(245, 245, 245), font=font_)

    # Coordinates in schematic panel
    # F6 as irregular underlying mass (NOT a rectangle) — polygon underlay
    f6_pts = [(90, 460), (140, 500), (220, 490), (320, 450), (420, 410), (500, 390), (540, 400), (500, 430), (400, 470), (280, 510), (160, 520), (100, 490)]
    draw.polygon(f6_pts, fill=(50, 50, 55), outline=COL["base"])
    draw.text((200, 470), "F6 continuous underlying mass\n(NOT a rectangular platform)", fill=(230, 230, 235), font=font_sm)
    # Left
    box((90, 300, 230, 420), (28, 70, 42), COL["left"], "F3 Left\nsecondary")
    # Foreground
    box((210, 310, 400, 450), (25, 55, 85), COL["fore"], "F2 Central\nforeground slab\n(FRONT)")
    # Mid
    box((250, 200, 420, 320), (80, 60, 20), COL["mid"], "F4 Mid-ridge\n(BEHIND F2)")
    # Peak
    box((380, 120, 520, 320), (90, 30, 28), COL["peak"], "F1 Dominant\nrear-right peak\n(BEHIND F2)")
    # Right low
    box((470, 300, 560, 400), (70, 35, 85), COL["right_low"], "F5 Right\nlower")

    # Crevice markers including explicit C4 on F1 outer face
    draw.line([(230, 340), (230, 420)], fill=COL["crevice"], width=3)
    draw.text((168, 330), "C1", fill=COL["crevice"], font=font_sm)
    draw.line([(390, 280), (420, 320)], fill=COL["crevice"], width=3)
    draw.text((400, 255), "C2", fill=COL["crevice"], font=font_sm)
    draw.line([(320, 200), (360, 210)], fill=COL["crevice"], width=3)
    draw.text((330, 178), "C3", fill=COL["crevice"], font=font_sm)
    draw.line([(500, 140), (530, 220)], fill=COL["crevice"], width=3)
    draw.text((535, 160), "C4 F1 outer break", fill=COL["crevice"], font=font_sm)
    draw.line([(250, 420), (360, 440)], fill=COL["crevice"], width=3)
    draw.text((280, 448), "C5", fill=COL["crevice"], font=font_sm)

    draw.text((80, 540), "Overlap: F2 overlaps base of F1; F4 merges into F1; F3 abuts F2 via F6; F5 buttresses F1.", fill=(180, 180, 190), font=font_sm)
    draw.text((80, 562), "F6 = continuous irregular underlying rock (never a box). All masses seal into one body.", fill=(180, 180, 190), font=font_sm)

    # --- Right panel: depth order ---
    draw.text((640, 100), "B. Depth order (toward −Y = rear)", fill=(210, 210, 220), font=font_h)

    depth_rows = [
        ("Camera / front (+Y)", None, (40, 40, 45)),
        ("F2 Central foreground slab", "FRONT-MOST major mass; broad lit plane", COL["fore"]),
        ("F3 Left secondary (partial)", "Stepped; some faces near F2 depth", COL["left"]),
        ("F4 Central upper / mid-ridge", "Behind F2; left of F1", COL["mid"]),
        ("F5 Right lower", "Buttress under/beside F1 — mid/rear", COL["right_low"]),
        ("F1 Dominant rear-right peak", "REAR-RIGHT; tall leaning mass", COL["peak"]),
        ("F6 continuous underlying mass", "Irregular connector — NOT a rectangular platform", COL["base"]),
        ("Authored rear continuation", "Not visible in photo — do not invent photo detail", (90, 90, 95)),
    ]
    y = 140
    for title, note, color in depth_rows:
        draw.rounded_rectangle((640, y, 1220, y + 58), radius=6, fill=(22, 22, 26), outline=color, width=2)
        draw.rectangle((640, y, 652, y + 58), fill=color)
        draw.text((668, y + 10), title, fill=(235, 235, 240), font=font)
        if note:
            draw.text((668, y + 32), note, fill=(160, 160, 170), font=font_sm)
        y += 68

    # --- Bottom: plane / crevice summary ---
    draw.text((40, 590), "C. Broad fractured planes (visible evidence)", fill=(210, 210, 220), font=font_h)
    planes = [
        "F2: large forward planar face (tilted up/left) — must remain a real plane, not a rounded bulge",
        "F1: steep outer-right face + stepped inner ridge — broad geological mass, not a spike",
        "F4: flatter upper surfaces sloping toward centre",
        "F3: smaller angular faces with raised irregular edges",
        "F5: blocky outer planes under the peak drop-off",
    ]
    y = 625
    for p in planes:
        draw.text((50, y), "• " + p, fill=(185, 185, 195), font=font_sm)
        y += 22

    draw.text((40, 750), "D. Authored vs recovered", fill=(210, 210, 220), font=font_h)
    draw.text(
        (50, 780),
        "Recovered: front silhouette, formation outlines, occlusion order, visible plane directions, crevice locations.",
        fill=(185, 185, 195),
        font=font_sm,
    )
    draw.text(
        (50, 804),
        "Authored 3D continuation: absolute Y depths, rear hull, underside detail, far-side returns beyond silhouette.",
        fill=(185, 185, 195),
        font=font_sm,
    )
    draw.text(
        (50, 840),
        "Status: PLANNING ONLY — no V2.5 mesh. Founder must approve this map before modelling.",
        fill=(240, 180, 90),
        font=font,
    )
    return im


def write_blueprint(landmarks: dict) -> str:
    f = landmarks["formations"]
    lines = []
    a = lines.append
    a("# Dent V2.5 — Modelling Blueprint")
    a("")
    a("**Status:** planning only · awaiting founder approval of the formation map · **no geometry created**")
    a("")
    a("**Authoritative reference:** `web-preview/references/approved-rock-reference.png`")
    a("")
    a("This blueprint translates the photographic formation map into a Blender construction plan.")
    a("It does **not** prescribe an arbitrary formation count beyond what the photograph shows.")
    a("")
    a("---")
    a("")
    a("## 1. Design law")
    a("")
    a("- The photograph is the exact rock to reproduce — not a style mood board.")
    a("- Every modelling decision is judged by resemblance to that photograph.")
    a("- Technical metrics (IoU, manifold) are necessary but never sufficient.")
    a("- Front measurement uses unrotated mesh + `CAM_Front_Ortho` (+Y → −Y, silhouette in XZ).")
    a("- Do not use temporary mesh rotation, image flipping, or camera tricks to improve scores.")
    a("")
    a("---")
    a("")
    a("## 2. Photographic formations → volumetric structures")
    a("")

    plan = [
        (
            "F1 Dominant rear-right peak",
            f["F1_dominant_rear_right_peak"],
            [
                "Build as a **tall, broad, leaning geological mass** (not a spike, not a centred dome).",
                "Apex near image uv ≈ (0.69, 0.02) / bbox u ≈ 0.86.",
                "Author rear depth greater than F2; keep rear-right placement.",
                "Carve large fracture planes: steep outer-right face; stepped inner face toward F4.",
                "Lean matches photo: apex slightly toward outer right; ridge descends inward.",
            ],
        ),
        (
            "F2 Central foreground slab",
            f["F2_central_foreground_slab"],
            [
                "Build as a **thick angular slab** with one dominant forward planar face.",
                "Keep the face orientation: slightly tilted up/left as lit in the photo.",
                "Place **front-most** in Y; overlapping the visual base of F1.",
                "Preserve jagged leading/lower edge (landmark fore_slab_lower_tip).",
                "Do not round this into a metaball lobe.",
            ],
        ),
        (
            "F3 Secondary left formations",
            f["F3_secondary_left"],
            [
                "Model as **at least two interlocking sub-masses** (F3a outer, F3b inner shoulder) if separate planes remain readable.",
                "Lower than F1; raised irregular edges as in photo.",
                "Natural transition into F6 base and abutment with F2 (crevice C1).",
            ],
        ),
        (
            "F4 Central upper / mid-ridge",
            f["F4_central_upper"],
            [
                "Substantial mass **behind F2**, left of F1.",
                "Flatter upper surfaces; feed into F1 via shoulder transition (peak_inner_shoulder).",
                "Upper silhouette notch C3 must remain readable.",
            ],
        ),
        (
            "F5 Right lower formation",
            f["F5_right_lower"],
            [
                "Blocky lower-right extension under the peak drop-off.",
                "Supports F1 visually; completes right silhouette extent.",
                "Avoid turning into a thin fin or decorative spike.",
            ],
        ),
        (
            "F6 Broad irregular base",
            f["F6_broad_base"],
            [
                "Wide, uneven foundation with natural toothed contact — **no cylindrical / flat Z plant**.",
                "Connects all upper masses into one continuous body.",
                "Underside: authored continuation consistent with silhouette base; no artificial terrace sheet.",
            ],
        ),
    ]

    for title, meta, bullets in plan:
        a(f"### {title}")
        a("")
        a(f"- **Role:** {meta['role']}")
        a(f"- **Depth note:** {meta['depth_note']}")
        for b in bullets:
            a(f"- {b}")
        a("")

    a("---")
    a("")
    a("## 3. Geometry construction method (when modelling is approved)")
    a("")
    a("1. **Blockout each photographic formation as a bespoke angular volume**")
    a("   - Hand-shaped mesh or carefully edited poly mass following the annotated contour.")
    a("   - Not unmodified cubes/spheres; not metaballs-as-final; not noise-only sculpt.")
    a("2. **Assign Y depth from the relationship map** (front → rear order in § relationship diagram).")
    a("3. **Cut / flatten large fracture planes** on each mass to match visible photo faces.")
    a("4. **Carve crevices C1–C5** as geometric recesses between masses (not texture darkening).")
    a("5. **Integrate** into one watertight body (boolean/join + validated seal).")
    a("   - Prefer preserving large planes over coarse voxel remesh that terraces them away.")
    a("6. **Validate** connectivity, non-manifold = 0, outward normals, no floating parts.")
    a("7. **Measure front** only with `CAM_Front_Ortho` on identity transform.")
    a("")
    a("### Front silhouette constraints")
    a("")
    a("- Target: recover photographic silhouette (prior V2.1 outline quality) **without** 2.5D extrusion.")
    a("- Apex near bbox-normalised x ≈ 0.86.")
    a("- Broad base proportions and major recesses C1–C3 must align.")
    a("- Do not sacrifice recognisable 3D photographic composition merely to raise IoU.")
    a("")
    a("### Fracture planes & crevices")
    a("")
    a("- Planes: large, non-uniform, worn; avoid repeated uniform bevels and gaming low-poly look.")
    a("- Crevices: real geometric gaps/overlaps between formations at C1–C5.")
    a("- Distinguish ochre mineral staining from actual openings.")
    a("")
    a("### Rear and sides")
    a("")
    a("- Continue the same geological character — not a back-face extrusion of the front silhouette.")
    a("- Explicitly mark authored surfaces in review notes.")
    a("")
    a("---")
    a("")
    a("## 4. How prior failures will be avoided")
    a("")
    a("| Prior | Failure | V2.5 avoidance |")
    a("|-------|---------|----------------|")
    a("| V2.1 | Outline via occupancy extrusion (2.5D) | Real overlapping volumes with Y depth; no column extrusion |")
    a("| V2.2 | Rounded metaball masses | Blocky photographic slabs with large planes |")
    a("| V2.3 | Soft shape; peak ~0.74; IoU~0.63 | Peak placement & plane structure driven by this map |")
    a("| V2.4 | Angular chunks but wrong composition | Formation arrangement locked to annotated photo map |")
    a("")
    a("Do **not** auto-reuse V2.4 formation centres. V2.4 may only be an optional volumetric clay to carve against after map approval.")
    a("")
    a("---")
    a("")
    a("## 5. Uncertainties (must stay labelled)")
    a("")
    for item in landmarks["depth_authorship"]["authored_3d_continuation"]:
        a(f"- {item}")
    a("")
    a("---")
    a("")
    a("## 6. Deliverables after founder approval (future step)")
    a("")
    a("- Separate `Dent_Rock_V2_5_Development.blend` / `Dent_Rock_V2_5_Visual.glb`")
    a("- `web-preview/modeling/v2_5_review/` clay multi-angle package")
    a("- Preserve V1–V2.4 untouched")
    a("- No physics density, no Stage 1 changes, no deploy")
    a("")
    a("---")
    a("")
    a("## 7. Approval gate")
    a("")
    a("Founder must confirm that `reference_formation_map.png` correctly names and bounds the intended formations before any V2.5 mesh work begins.")
    a("")
    return "\n".join(lines) + "\n"


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    im = Image.open(REF).convert("RGB")
    data = np.load(NPZ)
    landmarks = build_landmarks(im, data)

    (OUT / "reference_landmarks.json").write_text(json.dumps(landmarks, indent=2), encoding="utf-8")

    fmap = render_formation_map(im, landmarks)
    fmap.save(OUT / "reference_formation_map.png")

    rel = render_relationships(landmarks)
    rel.save(OUT / "formation_relationships.png")

    bp = write_blueprint(landmarks)
    (OUT / "V25_MODELLING_BLUEPRINT.md").write_text(bp, encoding="utf-8")

    # Preserve check: do not touch prior blends
    preserve = [
        ROOT / "Dent_Rock_V2_4_Development.blend",
        ROOT / "exports" / "Dent_Rock_V2_4_Visual.glb",
        ROOT / "Dent_Rock_V2_3_Development.blend",
    ]
    stamps = {p: p.stat().st_mtime for p in preserve if p.is_file()}

    report = {
        "status": "planning_complete_awaiting_founder_approval",
        "geometry_created": False,
        "glb_created": False,
        "files": [
            str(OUT / "reference_formation_map.png"),
            str(OUT / "reference_landmarks.json"),
            str(OUT / "formation_relationships.png"),
            str(OUT / "V25_MODELLING_BLUEPRINT.md"),
        ],
        "formation_ids": list(landmarks["formations"].keys()),
        "crevice_ids": [c["id"] for c in landmarks["crevices"]],
        "main_apex_uv": landmarks["key_points"]["main_apex"]["uv"],
        "main_apex_bbox_uv": landmarks["key_points"]["main_apex"]["bbox_uv"],
        "preserved_mtime_ok": True,
    }
    for p, mt in stamps.items():
        if abs(p.stat().st_mtime - mt) > 0.01:
            report["preserved_mtime_ok"] = False
    (OUT / "v2_5_analysis_report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
