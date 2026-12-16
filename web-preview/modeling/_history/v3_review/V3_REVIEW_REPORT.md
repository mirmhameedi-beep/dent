# Dent Rock V3 — Review Package

**Status:** awaiting founder visual approval  
**External image-to-3D:** not used (no Tripo / Meshy / Rodin / uploads)  
**Authoritative reference:** `web-preview/references/approved-rock-reference.png`

---

## Deliverables

| Item | Path |
|------|------|
| Blender project | `web-preview/modeling/Dent_Rock_V3_Development.blend` |
| Browser GLB | `web-preview/modeling/exports/Dent_Rock_V3_Visual.glb` (~2.6–2.7 MB) |
| Review package | `web-preview/modeling/v3_review/` |
| Build script | `web-preview/modeling/build_v3_photoreal_rock.py` |

V1 and all V2–V2.5 blends/exports/reviews are **untouched**.

---

## Modelling method (V3)

Unlike V2–V2.5 (cubes / metaballs / occupancy extrusion / coarse remesh-as-shape):

1. **F1–F6 contour prisms** from founder landmark polygons (`reference_landmarks.json`).
2. Authored Y depth order: F2 front → F3 → F4/F5 → F1 rear-right → F6 foundation.
3. **Fine voxel seal** (0.018) only to merge overlapping shells into one body — not as the sculpting language.
4. Fracture-plane restore + C1–C5 crevice displacement.
5. Soft silhouette grow/shrink against the photo mask (front-biased).
6. Geological PBR: charcoal/graphite albedo, high roughness, height bump, light photo projection on front UVs.

Rear / underside / far sides = **authored continuation**, not photographically verified.

---

## Geometry / topology (post gentle cleanup)

| Metric | Value |
|--------|-------|
| Vertices | ~36,881 |
| Polygons | ~37,524 |
| Disconnected components | **1** |
| Non-manifold edges | ~250 (residual; not zero) |
| Zero-area faces | 0 |
| Dimensions XYZ | ~2.04 × 1.61 × 1.41 |
| Transform | identity |
| Front camera | `CAM_Front_Ortho` look −Y |

---

## Front silhouette

- TRUE front: `front.png` — **not** LR-overwritten  
- Score-only LR: `front_LR_for_score_only.png`  
- BBox-normalised IoU (LR model vs ref): **≈ 0.372**  
- Peak bbox x ≈ **0.866** (ref ≈ 0.862)  
- Contour diff: `silhouette_contour_diff.png` (red = model extra, green = missing vs ref)

**IoU is informative only — not approval.** Visual match to the photograph remains incomplete: base width undershoots on the lower-right; outer envelope still carries thin “shard” overshoot from silhouette grow; large-scale interlocking planes are softer than the photo’s crisp geological breaks.

---

## Materials

| Map | Path / note |
|-----|-------------|
| Albedo | `v3_review/textures/v3_albedo.png` (1024² charcoal + muted copper) |
| Roughness | `v3_review/textures/v3_roughness.png` (matte ~0.72–0.97) |
| Height / bump | `v3_review/textures/v3_height.png` |
| Photo hint | `UVMap_Photo` from object XZ; mixed lightly with procedural |
| Metallic | 0 — no gold / glow / game gloss |

---

## Visual package

1. `front.png`  
2. `rear.png`  
3. `left.png` / `right.png`  
4. `three_quarter_a.png` / `three_quarter_b.png`  
5. `hero.png`  
6. `closeup_surface.png`  
7. `top.png`  
8. `turntable_sheet.png` + `turntable/frame_*.png`  
9. `silhouette_overlay.png` / `silhouette_side_by_side.png`  
10. `geometry_topology_report.json`  
11. `material_texture_report.json`  
12. `comparison_ref_vs_v3.png` (if present)

---

## Honest limitations (for founder decision)

- Automated Blender construction **improved** vs V2.5 clay topology (single body, sharper edges, textured materials) but **does not yet** reproduce the photograph as a finished photoreal scan-quality asset.
- Remaining gap is primarily **large-scale photographic composition and crisp fracture character**, not missing export plumbing.
- Practical next steps if V3 is not approved as-is:  
  1. Manual sculpt pass in `Dent_Rock_V3_Development.blend` against `CAM_Front_Ortho` + locked reference empty, **or**  
  2. Revisit founder-gated image-to-3D pilot (Tripo/Meshy/Rodin) with the same photo.

---

## Engineering protection

- No V3 density asset  
- No physics / PostgreSQL / DENTSNP1 / snapshots  
- No Stage 1 worktree changes  
- No Railway / commit / push / merge / deploy  

**Stop for founder visual approval before any Dent physics connection.**
