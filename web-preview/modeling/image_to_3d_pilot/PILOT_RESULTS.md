# Dent — Image-to-3D Pilot Results (Tripo Studio)

**Status:** STOP for founder visual review — 2026-12-09  
**Path used:** Tripo **Studio** free credits (Developers API wallet was empty / code 2010)  
**Spend:** **70** Studio credits (200 → 130). No API USD charged.

---

## Deliverables

| Artifact | Path |
|----------|------|
| Raw GLB (meshopt PBR, preserved) | `candidates/tripo/raw/tripo_studio_h35_pbr_meshopt.glb` (~38.2 MB) |
| Generation metadata | `candidates/tripo/raw/generation_metadata.json` |
| Inspection copy | `candidates/tripo/inspection/tripo_studio_h35_pbr_meshopt_INSPECTION.glb` |
| Eval blend | `candidates/tripo/Dent_TripoStudio_Pilot_Eval.blend` |
| TRUE CAM fronts | `comparisons/tripo_studio/front_*_TRUE_CAM.png` |
| LR compare-only | `comparisons/tripo_studio/front_*_LR_COMPARE_ONLY.png` |
| Contact sheet | `comparisons/tripo_studio/contact_sheet_TRUE_CAM.png` |
| Review report | `comparisons/tripo_studio/review_report.json` |

Studio project: `https://studio.tripo3d.ai/workspace/generate/fbb41891-4451-45dd-a64a-35acc0398c20`  
Operation: `01642853-63ea-4bfd-9e1d-d3cb26b6e9d2` · AI model **H3.5 Preview** · reported ~5.0M faces / ~2.5M verts

---

## Silhouette metrics (same-canvas vs approved reference)

| Metric | Score |
|--------|------:|
| Absolute IoU — TRUE CAM | **0.502** |
| Absolute IoU — LR compare-only | **0.513** |
| BBox-normalised IoU — TRUE CAM | **0.536** |
| BBox-normalised IoU — LR compare-only | **0.554** |

Prior procedural V2–V4 fronts were ~0.28–0.37 IoU. Tripo Studio is clearly stronger on silhouette, but **not** an automatic accept.

TRUE CAM fronts were **not** LR-overwritten. LR files are explicit compare-only copies.

---

## Notes / caveats

1. **Studio ≠ API billing.** Free Studio credits cannot fund `openapi.tripo3d.ai`. API key “Dent lean rock pilot” remains unused for generation.
2. **Free plan blocks Export UI** (“Upgrade to export…”). Raw GLB was recovered from the viewer CDN signed URL (`*_meshopt.glb`).
3. Meshopt compression imported successfully in Blender 5.3.
4. Axis: review script applied identity after glTF import (Blender importer handled Y-up→Z-up).
5. Meshy / fal Rodin still deferred.

---

## Founder gate

**No candidate is the Dent rock until you say so.**

Please review:

1. `comparisons/tripo_studio/contact_sheet_TRUE_CAM.png`
2. `comparisons/tripo_studio/front_textured_TRUE_CAM.png`
3. `comparisons/tripo_studio/front_clay_TRUE_CAM.png`
4. Optional: open `Dent_TripoStudio_Pilot_Eval.blend`

Reply with accept / reject / specific fix direction (e.g. retry H3.1, multi-view, API top-up for non-meshopt export, sculpt refine).
