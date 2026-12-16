# Dent — Image-to-3D Pilot Plan (Tripo vs Meshy vs Rodin)

**Status:** **FOUNDER APPROVED lean (USD ≤5)** — 2026-12-09  
**Approved path:** Tripo (~$0.30) + fal Rodin (~$0.40); **Meshy deferred** (Pro $20 exceeds lean)  
**External actions:** blocked only on missing `TRIPO_API_KEY` + `FAL_KEY` (no keys on this machine yet)  
**Date:** 2026-12-09  

Authoritative input (sole visual):  
`web-preview/references/approved-rock-reference.png`  

Pilot copy for the pilot (identical bytes intended):  
`web-preview/modeling/image_to_3d_pilot/input/approved-rock-reference.png`  

Common text (where a prompt field exists):  
`web-preview/modeling/image_to_3d_pilot/input/common_generation_prompt.txt`  

Machine-readable proposal:  
`web-preview/modeling/image_to_3d_pilot/proposed_settings.json`

Prior assessment:  
`web-preview/modeling/IMAGE_TO_3D_WORKFLOW_ASSESSMENT.md`

---

## 1. Gate (stop here until approved)

**Do not proceed** with uploads or billing until the founder explicitly approves:

1. The three services and proposed settings below.  
2. A **maximum spend ceiling** (recommended **USD 55**, or lean **USD 5** path).  
3. Permission to **upload** the approved rock photograph to the chosen vendors.  
4. Permission to create **paid** accounts / buy credits if required.

After generation completes, **stop again** for founder visual review. No candidate is the Dent rock until the founder says so.

---

## 2. Rechecked availability (2026-12-08)

| Service | Image→3D | Input | Output | API | Pricing (verified) | Commercial |
|---------|----------|-------|--------|-----|--------------------|------------|
| **Tripo** | Yes | PNG/JPEG/WebP ≤20 MB; recommend ≥256×256 | Signed **GLB** URL; convert OBJ/FBX/… | Pay-as-you-go Developers API | H3.1 textured **$0.30**; H3.5 textured **$0.40**; convert **$0.05–$0.10** ([pricing](https://developers.tripo3d.ai/en/pricing)) | Confirm Terms on approval day |
| **Meshy** | Yes | JPG/PNG/WebP ≤20 MB; ≥32 px/side | **GLB** (default) + maps | API needs **Pro+** | Pro **$20**/mo; Image→3D textured 2K/4K **30 credits** ([API pricing](https://docs.meshy.ai/en/api/pricing)); Free plan **CC BY 4.0** | Paid: private commercial ownership ([web pricing](https://docs.meshy.ai/en/webapp/pricing)) |
| **Rodin** | Yes (Gen-2.5) | 1–5 images; optional prompt | **GLB**/FBX/OBJ/… | Native API on **Business ~$120**/mo | Gen-2.5 base **0.5 credit**/gen ([API spec](https://docs.hyper3d.ai/en/api-specification/rodin-gen2-5)); Creator web **$30**/mo ([pricing](https://hyper3d.ai/pricing)); third-party fal/FlyMy often ~**$0.40**/run | Paid commercial use stated; confirm Terms |

**Dent PNG check:** 1024×607, ~1.0 MB → within Tripo and Meshy limits.

---

## 3. Proposed identical test protocol

| Rule | Detail |
|------|--------|
| Input | Same `approved-rock-reference.png` only — **no** V2–V2.5 meshes |
| Prompt | Exact text in `common_generation_prompt.txt` wherever accepted |
| Count | **One primary generation per vendor** (optional Tripo H3.5 second run only if approved) |
| Raw retention | Store under `candidates/<vendor>/raw/` — **never** remesh/decimate/smooth originals |
| Inspection | Separate copies under `candidates/<vendor>/inspection/` — non-destructive alignment only for first compare |
| Camera | `CAM_Front_Ortho`, identity transform after axis fix; **no LR overwrite** of review fronts |
| Metrics | Absolute same-canvas IoU **and** bbox-normalised IoU — report both; do not conflate |

### Unavoidable setting differences (documented)

Vendors do not share one parameter schema (Tripo model IDs vs Meshy `ai_model`/`texture_model` vs Rodin Gen-2.5 tiers). Seeds may be unavailable. Rodin’s cheapest pilot path may be **web Creator** or **fal**, not native API (Business seat).

---

## 4. Exact proposed settings

### A. Tripo (primary)

- Model: **`v3.1-20260211`** (recommended stable in current docs)  
- `texture=true`, `pbr=true`, `texture_quality=standard`  
- `enable_image_autofix=false`  
- Attach common prompt if the API accepts it; else image-only and record omission  
- Download GLB to `candidates/tripo/raw/`  
- **Est. cost:** **~$0.30** (+ optional OBJ convert $0.05)

Optional (extra approval): H3.5 `v3.5-20261108` textured (~$0.40) as a second Tripo sample.

### B. Meshy

- `ai_model`: **`meshy-7.1`**  
- `should_texture`: **true**  
- `texture_model`: **`meshy-7`**  
- `texture_resolution`: **`2k`**  
- `texture_prompt`: common prompt (fits ≤800 char limit)  
- `target_formats`: **GLB**  
- No Ultra geometry surcharge unless approved  
- **Account:** Pro (**$20**/mo) for API + private commercial rights  
- **Est. cost:** **$20** subscription month (credits covered) *or* use existing Pro credits (30 credits / textured gen)

**Not recommended for product pilot:** Meshy Free (CC BY 4.0 attribution).

### C. Rodin

- Tier: **`Gen-2.5-Medium`**  
- `mesh_mode`: **Raw**  
- `quality`: **medium**  
- `geometry_file_format`: **glb**  
- Single image + common prompt  
- **Preferred pilot path:** Hyper3D **Creator** web pay-by-result (**~$30**/mo) *or* one-shot fal/FlyMy (~**$0.40**, verify live) — avoids Business **$120** API seat for a single comparison  
- If founder wants native API automation immediately: Business plan required  

---

## 5. Maximum cost request

| Option | Ceiling | Includes |
|--------|---------|----------|
| **Recommended** | **USD 55** | Tripo (~$0.35) + Meshy Pro month ($20) + Rodin Creator month ($30) + contingency |
| **Lean** | **USD 5** | Tripo (~$0.30) + Rodin via fal (~$0.40) + Meshy only if Free/CC BY accepted **or** defer Meshy until Pro approved |
| **API-heavy** | **USD 145+** | Above + Rodin Business ($120) — **not recommended** for first pilot |

**Founder: please reply with ceiling (55 / 5 / custom) and which Rodin path (Creator / fal / Business).**

---

## 6. Folder layout (scaffolded)

```
image_to_3d_pilot/
  PILOT_PLAN.md                 ← this file
  PILOT_RESULTS.md              ← stub until generation
  proposed_settings.json
  input/
    approved-rock-reference.png
    common_generation_prompt.txt
  candidates/
    tripo/{raw,inspection}/
    meshy/{raw,inspection}/
    rodin/{raw,inspection}/
  comparisons/                  ← side-by-side sheets after eval
```

V1–V2.5 assets remain untouched. No Stage 1 / physics / Railway / commit.

---

## 7. Post-approval execution checklist (not started)

1. Create accounts / fund only as approved.  
2. Upload **only** the approved PNG (identical for all three).  
3. Run one gen each; save metadata JSON (provider, model version, cost, time, file size).  
4. Copy GLB+textures into `candidates/*/raw/` unmodified.  
5. Build `Dent_ImageTo3D_Pilot_Eval.blend`; import inspection copies; align; TRUE CAM review package.  
6. Fill `PILOT_RESULTS.md` + comparisons; **stop for founder visual approval**.

---

## 8. Approval checklist (founder)

Please confirm:

- [ ] Approve uploading `approved-rock-reference.png` to Tripo, Meshy, and Rodin (or named subset).  
- [ ] Approve spend ceiling: **$55** / **$5** / other: ______  
- [ ] Approve Meshy **Pro** for commercial rights (recommended): Yes / No  
- [ ] Rodin path: **Creator $30** / **fal ~$0.40** / **Business $120** / Skip  
- [ ] Optional Tripo H3.5 second sample (~$0.40): Yes / No  

**Until this is approved, Cursor will not upload, subscribe, or call any external API.**
