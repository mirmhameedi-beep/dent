# Dent — Image-to-3D Workflow Assessment (V2.5.2)

**Status:** assessment only · **no geometry created** · **no accounts opened** · **no image uploaded** · **no purchase** · not approved  

**Date:** 2026-12-08  

**Authoritative visual target:** `web-preview/references/approved-rock-reference.png`

---

## 0. Preserved forensic context (V2.5 / V2.5.1)

Do not reopen procedural iteration. Carry these facts forward:

| Finding | Implication |
|---------|-------------|
| Stage A `front_*.png` contaminated by **LR overwrite** (`orient_front_helper.py`) | Future pipelines must keep **TRUE `CAM_Front_Ortho`** renders immutable |
| Mesh identity + `CAM_Front_Ortho` (look −Y, up +Z, right −X) | Alignment contract stays; LR is **compare-only**, never flip the reference |
| Absolute same-canvas IoU ≈ **0.339**; bbox-normalised ≈ **0.65** | Do not confuse the two metrics |
| Cube formations + voxel remesh + Boolean collapse | Ban that construction family |
| Soft edges (sharp ratio ≈ 5%), diagonal PCA | Procedural remesh cannot deliver photographic fracture character |

**V2.5 is not approved. Do not create V2.6 as another procedural variant.**

---

## 1. Recommendation (clear route)

### Recommended route

**Hosted single-image → textured mesh (GLB) → Blender 5.3 refine / align / validate**

1. **External model (required):** generate one or more candidate meshes from the approved photograph via a hosted image-to-3D service (see §3).  
2. **Cursor / Blender (automatable):** import GLB/OBJ, set identity transform after axis fix, align front to `CAM_Front_Ortho`, measure absolute + bbox silhouettes **without** overwriting review PNGs, refine front silhouette and major fractures, author rear/sides as labelled continuations, manifold cleanup, high-res GLB + 360° clay/textured turntable for founder review.

### Why this beats Blender-only procedural work on this machine

| Constraint | Effect |
|------------|--------|
| Intel **Iris Xe** + **CPU Cycles** | Local open-weight image-to-3D (e.g. TRELLIS.2 needs ~**24 GB NVIDIA** per published README summaries) is **not practical** here |
| Single front photograph | Any method must **hallucinate** rear/underside; procedural scripts invent cubes instead of photo-consistent fronts |
| Repeated V2–V2.5 failures | Occupancy extrusion, metaballs, soft remesh, cube-chunk remesh all failed resemblance |

**Do not** recommend another occupancy / metaball / cube-chunk / coarse voxel remesh loop.

### Honest expectation

Image-to-3D will likely produce a **much more photo-like front appearance and surface character** than V2.5. It will **not** magically prove unseen faces. Rear, underside, and absolute depth remain **authored or inferred**. Treat the first GLB as a **blockout with photographic front bias**, then refine under Dent’s camera/metrics contract.

---

## 2. What single-image-to-3D can and cannot do

### Can (typically, for object-centred photos)

- Infer a closed volume from one object photo with simple background (Dent’s studio rock is a favourable subject class).  
- Export **GLB** (and often OBJ/FBX) with colour / PBR maps on commercial tools.  
- Reproduce front-facing colour and some fractured surface detail better than remeshed cubes.

### Cannot (inherent / verified industry limitation)

- Recover **measured** rear, underside, or true depth from one view — those regions are **inferred** ([single-image reconstruction literature](https://ar5iv.labs.arxiv.org/html/2303.14184v2); nature/rock workflow guidance: treat unseen sides as hypotheses).  
- Guarantee absolute silhouette IoU ≥ 0.80 without Blender correction.  
- Guarantee manifold “production” topology without cleanup.  
- Guarantee angular geological interlocking matching F1–F6 map without human sculpt/refine.

**If multi-view photos of the physical rock become available later, photogrammetry would outrank single-image AI for geometric fidelity.** With only the approved still, hosted image-to-3D is the best available bootstrap.

---

## 3. Options evaluated (verified where cited)

Claims below are limited to vendor docs / independent write-ups checked for this assessment. Cells say **not verified here** when pages were incomplete or blocked.

### 3.1 Hosted commercial (upload required)

| Tool | Image→3D | Export | API | Approx. cost (sources) | Commercial rights | Privacy notes |
|------|----------|--------|-----|------------------------|-------------------|---------------|
| **[Meshy](https://www.meshy.ai/)** | Yes (web + API) | GLB, OBJ, FBX, USDZ, STL, etc. ([API](https://www.meshy.ai/api)) | Yes on **Pro+** | Free: 100 credits/mo; Pro **$20**/mo, Premium **$40**, Ultra **$100** ([help](https://help.meshy.ai/en/articles/12062933-which-meshy-plan-is-right-for-you-free-vs-pro-vs-premium-vs-ultra)). Image→3D API: **20** credits mesh-only / **30** textured 2K–4K on Meshy 7.x ([docs](https://docs.meshy.ai/en/api/pricing)). Web Ultra default often **25** credits ([web pricing](https://docs.meshy.ai/en/webapp/pricing)) | Free: **CC BY 4.0** + attribution; Paid: private, full commercial, you own output ([web pricing](https://docs.meshy.ai/en/webapp/pricing)) | Upload to vendor; review ToS/privacy before sending product reference. Not re-verified line-by-line here |
| **[Tripo](https://www.tripo3d.ai/)** / Developers | Yes | Convert to GLB/OBJ/FBX/… ([convert docs](https://developers.tripo3d.ai/en/docs/models-convert)) | Pay-as-you-go API | Image→3D H3.1 **$0.20** / **$0.30** textured; H3.5 **$0.30** / **$0.40**; convert **$0.05–$0.10** ([API pricing](https://developers.tripo3d.ai/en/pricing)) | Not fully verified on consumer ToS in this pass — **read current terms before commercial use** | Upload to vendor; retention/training: **confirm current policy** before upload |
| **[Hyper3D Rodin](https://hyper3d.ai/)** | Yes | GLB, FBX, OBJ, STL, USDZ, … ([mint.gg comparison](https://mint.gg/best-ai-3d-model-generators)) | Business plan API (**$120**/mo listed on [pricing](https://hyper3d.ai/pricing)) | Creator **$30**/mo (est. ~60 models); Free previews; fal list prices in third-party tests ~**$0.40**/mesh for Gen-2.5 ([Patch](https://patch.gg/blog/best-image-to-3d-model-game-assets)) | Paid plans: commercial use stated ([feature FAQ](https://hyper3d.ai/features/image-to-3d)); confirm Terms | API: payloads/outputs retained **7 days**, **not used to train** ([data retention](https://docs.hyper3d.ai/en/legal/data-retention-policy)). Web ToS still allows service improvement uses — read before upload |
| **fal.ai gateways** (Meshy / Tripo / Rodin / TRELLIS.2 endpoints) | Via providers | Typically GLB | Yes | Example list prices in [Patch Oct/Nov 2026 test](https://patch.gg/blog/best-image-to-3d-model-game-assets): Meshy 7.1 ~**$1.20**, Tripo H3.1 ~**$0.60**, Rodin Gen-2.5 ~**$0.40**, TRELLIS.2 ~**$0.35** (settings-specific) | Inherit upstream + fal terms — **verify** | Upload through fal; check fal + model ToS |

**Independent mesh notes (not Dent-specific):** Patch’s Blender import tests found Tripo denser/sharper in clay, Meshy lighter (~118k tris) with remesh/UV friendliness, Rodin cheaper mid density ([Patch](https://patch.gg/blog/best-image-to-3d-model-game-assets)). Preferable for Dent: run **2–3 candidates** (e.g. Tripo + Meshy + Rodin) and pick by **front clay vs photo**, not marketing.

### 3.2 Open-source / self-host

| Tool | License (as published) | Hardware | Fit for Dent laptop |
|------|------------------------|----------|---------------------|
| **TRELLIS / TRELLIS.2** (Microsoft) | MIT for model/code; some deps own licenses ([mint.gg](https://mint.gg/best-ai-3d-model-generators)) | TRELLIS ≥**16 GB** NVIDIA; TRELLIS.2 ≥**24 GB**; Linux-tested | **Not feasible** on Iris Xe |
| **Hunyuan3D** open weights | Territorial license restrictions (EU/UK/KR exclusions reported for open models — [mint.gg](https://mint.gg/best-ai-3d-model-generators)) | Multi‑GB VRAM (shape vs texture differ by version) | Unlikely on Iris Xe; license geography must be checked |
| **TripoSR** (Stability / community) | Open weights widely used; MIT-family in many packages | Lighter than TRELLIS.2 but still GPU-oriented for useful quality | Possible only via **cloud** runners, not Iris Xe for competitive quality |

**Conclusion on free local:** Free **weights** exist, but free **local** generation matching hosted quality is blocked by GPU. Free **hosted** tiers (Meshy Free) exist with attribution / limited commercial terms.

### 3.3 Photogrammetry

| Option | Requirement | Relevance |
|--------|-------------|-----------|
| Meshroom / RealityCapture / Polycam | **Many** overlapping photos | Best geometric fidelity **if** the physical rock can be reshot |
| Single approved PNG only | N/A | Photogrammetry **cannot** run from one image |

---

## 4. Proposed reconstruction workflow (assessed)

| Step | Who | Automation by Cursor? | Notes |
|------|-----|----------------------|-------|
| 1. Submit approved PNG to image-to-3D | **Founder / human** (account, upload, payment) | **No** (this assessment forbids upload/purchase) | Prefer cutout/transparent BG if tool supports; keep original unflipped |
| 2. Generate initial mesh | External service | Optional later via API once keys exist | Export **GLB** (+ OBJ backup) |
| 3. Import into Blender 5.3 | Cursor | **Yes** | New `Dent_Rock_V2_5_3_…` or later name — **never overwrite** V2–V2.5 |
| 4. Align front to `CAM_Front_Ortho` | Cursor | **Yes** | Fix glTF Y-up → Dent axes; identity transform; **do not** LR-overwrite review fronts |
| 5. Refine formations / fractures | Cursor + human judgment | **Partial** | Scriptable plane/crevice tools; final eye is founder |
| 6. Rear / sides continuation | Cursor + human | **Partial** | Label as **authored**, not recovered |
| 7. High-res GLB | Cursor | **Yes** | Separate export path; materials only after shape approval |
| 8. Connectivity / topology validate | Cursor | **Yes** | Manifold, parts, wall faces, absolute + bbox IoU |
| 9. 360° review package | Cursor | **Yes** | Clay first; TRUE CAM immutable + separate LR compare artifacts |

### Where Cursor stops and external tools start

- **External (necessary):** neural reconstruction from the photograph.  
- **Cursor (strong):** alignment, forensic-safe rendering, metrics, manifold cleanup, turntables, preservation, reporting.  
- **Cursor cannot:** run TRELLIS.2-class models on Iris Xe; invent true unseen geology from one photo; replace founder visual approval.

---

## 5. Blender-only comparison (given failures + hardware)

| Approach | Realistic for Dent target? |
|----------|----------------------------|
| More procedural mass / remesh scripts | **No** — failed through V2.5; forensics show structural causes |
| Manual digital sculpt from ortho reference plates | **Possible in principle** for a human sculptor; **slow** on Iris Xe / CPU Cycles; rear still invented; high skill / time cost |
| bpy-scripted “automatic” sculpt matching photo | **Not credible** after V2–V2.5; silhouette lock drifts into extrusion or soft mush |

**Verdict:** Blender remains the **refinement and validation** environment. It should **not** be the sole generator of the initial photographic volume on this hardware.

---

## 6. Cost & tool requirements (no purchase made)

### Free / low-cost exploration (still requires account if used later)

- Meshy Free: 100 credits/mo; Free outputs **CC BY 4.0** with attribution ([docs](https://docs.meshy.ai/en/webapp/pricing)).  
- fal / Rodin free previews (export limits apply — [Hyper3D pricing](https://hyper3d.ai/pricing)).  
- Open weights: free compute only if you have a suitable NVIDIA GPU (not Iris Xe).

### Paid ballpark for a Dent pilot (estimate)

| Path | Rough outlay | Source |
|------|--------------|--------|
| Tripo API 3 textured trials (H3.1) | ~**$0.90** + convert | [Tripo pricing](https://developers.tripo3d.ai/en/pricing) |
| Meshy Pro 1 month + few gens | **$20** + credits | [Meshy plans](https://help.meshy.ai/en/articles/12062933-which-meshy-plan-is-right-for-you-free-vs-pro-vs-premium-vs-ultra) |
| fal single-shot comparisons | ~**$0.35–$1.20** each | [Patch](https://patch.gg/blog/best-image-to-3d-model-game-assets) |
| Rodin Creator | **$30**/mo | [Hyper3D pricing](https://hyper3d.ai/pricing) |

**Formats needed for Dent:** GLB primary (viewer), OBJ optional (Blender edit), PNG turntables, JSON metrics.

**API for future automation:** Meshy Pro+, Tripo Developers, Rodin Business — Cursor can later wrap download → Blender align → review package once the founder authorises keys and uploads.

### Privacy / IP checklist (before any upload)

1. Confirm the approved PNG may leave the machine (product IP).  
2. Prefer vendors with **no training on API uploads** where documented (e.g. Rodin API retention policy).  
3. Prefer **paid private commercial** license for game/product use (Meshy paid private vs Free CC BY).  
4. Do not upload unrelated secrets; only the rock reference.  
5. Re-read current ToS on the day of use — policies change.

---

## 7. Suggested pilot plan (when founder authorises — not executed now)

1. **Founder** creates one paid or free trial account (recommend: Tripo pay-as-you-go **and/or** Meshy Pro for commercial clarity).  
2. Submit **unmodified** `approved-rock-reference.png` (optionally background-masked duplicate — keep original).  
3. Export **2–3** GLBs (different vendors or quality settings).  
4. **Cursor** imports each into a **new** blend name, aligns to `CAM_Front_Ortho`, produces TRUE CAM clay + absolute/bbox IoU **without** mutating source review history.  
5. Founder picks the best **front resemblance**.  
6. Only then: refine fractures, author rear, manifold, textured GLB, 360° package.  
7. Stop for approval; no density / physics / Railway.

---

## 8. What not to do

- Do not create V2.6 procedural geometry.  
- Do not overwrite V1–V2.5 assets.  
- Do not LR-overwrite TRUE front renders.  
- Do not treat bbox IoU as absolute registration.  
- Do not claim the rear was “scanned” from one photo.  
- Do not touch Stage 1, physics, Postgres, Railway, or deploy.

---

## 9. Bottom-line recommendation

**Best route to the founder’s exact visual target under current constraints:**

> Use a **hosted image-to-3D service** (pilot: **Tripo** and/or **Meshy**, optional **Rodin**) to obtain a photographic-biased GLB, then use **Blender 5.3 + Cursor** only for Dent-compliant alignment, silhouette validation, geological refinement, authored rear continuation, and review packaging.

**Blender-only procedural generation is exhausted.** Manual sculpt-only is possible but slower and still single-view limited; it is inferior as the *first* step on Iris Xe compared with a hosted neural bootstrap.

**No model is approved. No image was submitted. No cost was incurred.**

---

## 10. Files / git

| Item | Path |
|------|------|
| This assessment | `web-preview/modeling/IMAGE_TO_3D_WORKFLOW_ASSESSMENT.md` |
| Prior forensics | `web-preview/modeling/v2_5_review/V25_1_FORENSIC_REPORT.md` |

Git: assessment is untracked under `web-preview/` until the founder requests a commit. **Do not commit/push/merge/deploy** as part of this task.
