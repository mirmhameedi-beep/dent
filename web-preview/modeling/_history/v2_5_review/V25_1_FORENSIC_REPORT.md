# Dent V2.5.1 — Front Projection and 3D Geometry Forensic Audit

**Status:** V2.5 Stage A **NOT approved** · inspection only · **geometry not modified** · blend/GLB timestamps unchanged  

**Authoritative reference:** `web-preview/references/approved-rock-reference.png`  
**Model inspected:** `web-preview/modeling/Dent_Rock_V2_5_Development.blend` (`ROCK_V2_5`)  
**Diagnostics:** `web-preview/modeling/v2_5_review/v2_5_1_audit/`

Historical Stage A review files and `silhouette_metrics.json` were **not overwritten**. Corrected measurements live only under `v2_5_1_audit/`.

---

## Executive verdict

The “diagonally elongated” front and divergent overlay are **not a single bug**. They come from **three stacked causes**:

1. **Camera handedness** — `CAM_Front_Ortho` Rz=180 mirrors image X (`right ≈ (−1,0,0)`).  
2. **Review-pipeline contamination** — `orient_front_helper.py` **overwrote** `front_clay.png` / `front_sil.png` with an LR-mirrored copy after scoring.  
3. **Real geometry mismatch** — mesh PCA is diagonal in XZ; cube-based formations + voxel remesh produce broad planar / boxy masses and soft edges; bbox-normalized IoU is only **~0.65** even after LR.

Absolute silhouette overlay on the photo canvas is **additionally mis-framed** relative to the photo mask (different ortho fit vs photo bbox). That overlay must not be read as a pure registration of identical projections.

---

## 1. Front alignment findings

### 1.1 Mesh transforms (verified)

| Property | Value |
|----------|--------|
| Object | `ROCK_V2_5` |
| Location / rotation / scale | `(0,0,0)` / `(0,0,0)` / `(1,1,1)` |
| Delta transforms | identity |
| Parent | none |
| `matrix_world` | **identity** |

There is **no** temporary object Rx(90) in the saved blend. Front discrepancy is **not** from a baked object rotation.

### 1.2 Camera (verified)

| Property | Value |
|----------|--------|
| Camera | `CAM_Front_Ortho` |
| Type | ORTHO |
| Euler | **(90°, 0°, 180°)** |
| Look | ≈ `(0, −1, 0)` |
| Up | ≈ `(0, 0, +1)` |
| Right | ≈ `(−1, 0, 0)` ← **mirrors X** |
| Ortho scale | ≈ **2.317** (fit to mesh span × 1.06) |
| Shift | 0, 0 |

This matches the V2.3 forensic contract (front = +Y → −Y, silhouette in XZ). Handedness vs the photograph requires **mirroring the model render** for comparison — **not** flipping the reference.

### 1.3 Why the supplied front looks diagonally elongated

| Factor | Effect |
|--------|--------|
| **A. Geometry PCA** | Principal axis ≈ `(−0.78, +0.51, −0.36)`; XZ angle ≈ **−155°**. Mass is inherently diagonal in the front plane (photo is also asymmetric, but V2.5 exaggerates stretch). |
| **B. Size** | Bounds ≈ X **2.04**, Y **1.71**, Z **1.30** — depth comparable to height; three-quarter views read as long ridges. |
| **C. Review PNG orientation** | Disk `v2_5_review/front_clay.png` matches **LR** of true CAM (mean abs diff vs LR ≪ vs TRUE). Founder reviewed a **mirrored** clay file, not the raw CAM buffer. |
| **D. Overlay framing** | Green contour on the photo uses absolute 1024×607 placement of a mesh-fitted ortho silhouette against a photo-derived mask — different content bbox → apparent shift/elongation even aside from shape error. |

**Conclusion:** Camera is correctly aimed; mesh is unrotated; **appearance of diagonal stretch is mostly geometric + review-image LR + absolute overlay framing**, not a wrong “top view” Rx(90) pipeline.

---

## 2. Mask registration / silhouette integrity

### 2.1 Two different comparisons were conflated

| Method | What it does | What it means |
|--------|----------------|---------------|
| **BBox-normalized IoU** (`silhouette_compare_v21.py`) | Crop each silhouette to its own content bbox → resize to 480×320 → IoU | Shape similarity only; **ignores absolute placement** |
| **Absolute overlay** | Draw model & ref edges on the photo canvas | Requires **same framing**; currently **does not** |

Colour legend (unchanged): **red = reference**, **green = model**.

### 2.2 Historical reported numbers (preserved)

From `v2_5_review/silhouette_metrics.json` (untouched):

- Reported IoU **0.646** with `orientation_used = lr`
- Direct (no flip) IoU **0.209** (peak appears left because of camera X mirror)

### 2.3 Corrected re-measurement (audit only)

From fresh TRUE CAM renders (blend not saved):

| Condition | BBox IoU | Absolute same-frame IoU | Peak (bbox) |
|-----------|----------|-------------------------|-------------|
| TRUE CAM (no image flip) | **0.209** | **0.242** | ~0.15 (mirrored) |
| LR of **model only** | **0.646** | **0.339** | ~0.853 |

- Absolute IoU ≪ bbox IoU ⇒ **overlay misregistration is real** even when LR shape score is 0.65.  
- LR bbox IoU matches historical report ⇒ historical **score** was consistent; historical **front PNG on disk** was LR-contaminated.

### 2.4 Pipeline defect (review integrity)

`orient_front_helper.py` lines that save the best orientation **back onto** `front_sil.png` / `front_clay.png` mutate the Stage A evidence. That is a **process bug**, not a mesh transform.

**Recommendation:** keep TRUE CAM renders immutable; write oriented copies only under explicit names (`front_clay_LR.png`, etc.).

---

## 3. Geometric defects (mesh itself)

Heuristics on `ROCK_V2_5` (88.5k faces, 0 non-manifold):

| Metric | Value | Meaning |
|--------|-------|---------|
| Mean edge angle | **~8.4°** | Soft transitions |
| Sharp edges (>35°) ratio | **~0.05** | Almost no hard geological breaks |
| Soft edges (<15°) | **~148k** | Remesh-smoothed field |
| Wall-like extrusion faces | **0** | Not V2.1 column walls |
| Large frontish planar faces (heuristic) | present in 3Q views | Cube heritage / weak plane restore |

### 3.1 Visible defect → process source

| Defect | Primary source in `build_v2_5_clay.py` |
|--------|----------------------------------------|
| **Rectangular / boxy masses** | `make_fractured_mass` starts from **`primitive_cube_add`** + light plane push — original faces remain readable |
| **Broad flat surfaces** | Insufficient fracture-plane strength after **voxel remesh** (`V25_Seal` / reseal ~0.012) which re-isosurfaces and softens dihedral angles |
| **Layered / terraced undersides** | Voxel remesh isosurfacing + multi-blob **F6_Core_*** chain near low Z; not a literal Z-plant, but remesh creates sheet-like base steps (see `bottom_diagnostic.png`) |
| **Weak interlocking** | **F2 EXACT boolean collapsed** (750→50 verts) → **revert + join** instead of true union; remesh then melts seams into soft merges |
| **Missing natural fracture planes** | Plane restore / crevice carve are vertex nudges only; remesh undoes most hard edges (sharp_ratio≈5%) |
| **Diagonal massing** | Landmark placement + `fit_xz_to_world` uniform scale after construction; PCA remains diagonal |

### 3.2 Formation-by-formation assessment

| Formation | Intended | Implemented? | Assessment |
|-----------|----------|--------------|------------|
| **F1** | Tall leaning rear-right peak | Peak bbox X ≈ **0.86** (good) | Present as mass at right/high Z, but reads **blocky prism** after remesh; lean weak visually |
| **F2** | Large foreground fractured slab | Objects created; **boolean failed** → join | Volume exists but **planar shield face** not photographic; overlaps poorly |
| **F3** | Distinct left formations | F3a/F3b/Link placed | Left mass present; **gap/separation** vs centre too open vs photo interlocking |
| **F4** | Mid-ridge behind F2 | Placed | Soft ridge; C3 notch weak |
| **F5** | Right lower buttress | Placed | Boxy lower-right block |
| **F6** | Irregular continuous foundation (not a box) | F6_Core chain + bridges | **Not a rectangle** (good), but remesh underside still **layered/artificial** |
| **C1–C5** | Geometric crevices | `carve_crevices` vertex push | Present as shallow dents; **not deep photographic pockets** |

F1–F6 **were attempted in approved map positions**, but construction + remesh prevent them from reading as the photograph’s interlocking geology.

---

## 4. Recommended minimal correction strategy (for a future iteration — not executed)

Do **not** start V2.6 in this task. When modelling resumes:

1. **Freeze TRUE CAM front renders**; never overwrite them with oriented copies.  
2. **Fix CAM handedness for founder review** without flipping the reference (e.g. document LR as compare-only, or rebuild camera with `right=+X` while keeping look −Y / up +Z if possible).  
3. **Stop using unmodified cube heritage** for F1–F5; hand-blockout photographic slabs with large intentional planes, then fracture.  
4. **Require successful manifold boolean (or sculpt join with overlap)** for F2 — ban silent join-after-collapse as “done”.  
5. **Avoid coarse voxel remesh as the primary integrator**; if sealing is needed, use finer voxels + immediate plane/crevice restore, or boolean-only with cleanup.  
6. **Author F6 as one irregular volume** following silhouette base — not a chain of cubes remeshed into terraces.  
7. **Separate metrics:** keep bbox IoU for shape; add absolute-frame IoU + overlay only after matching ortho framing to the photo mask bbox.

---

## 5. Diagnostic deliverables created

Under `web-preview/modeling/v2_5_review/v2_5_1_audit/`:

| File | Purpose |
|------|---------|
| `front_clay_TRUE_CAM.png` / `front_sil_TRUE_CAM.png` | Immutable CAM_Front_Ortho captures |
| `front_clay_LR.png` / `front_sil_LR.png` | Handedness-corrected copies (model only) |
| `overlay_absolute_lr.png` / `diff_absolute_lr.png` | Absolute registration diagnostics |
| `diff_bbox_norm_lr.png` | Historical IoU-method difference |
| `diagnostic_sheet.png` | Side-by-side panel (ref, sils, overlays, diffs, TRUE vs LR clay) |
| `three_quarter_diagnostic.png` / `bottom_diagnostic.png` | Planarity / underside evidence |
| `mesh_camera_probe.json` / `corrected_metrics.json` | Numeric probe + corrected scores |
| `scene_probe.json` | Earlier scene dump |

Scripts (read-only consumers): `audit_v2_5_1_render_only.py`, `audit_v2_5_1_masks.py`.

---

## 6. Exclusions confirmed

- V2.5 geometry **not** modified  
- V2.6 **not** created  
- No materials / density / physics / Railway / Stage 1 changes  
- No commit / push / merge / deploy  
- Historical `v2_5_review` metrics and Stage A images preserved (front_clay remains the LR-contaminated Stage A file; TRUE CAM kept in audit folder)

---

## 7. Bottom line for the founder

- The front camera and identity mesh transform are **correct per contract**.  
- The Stage A front PNG you reviewed was **LR-mirrored by the helper**, and the silhouette overlay mixes **absolute framing** with a **bbox-normalized score**.  
- Even after correcting those presentation issues, **geometry still fails resemblance**: soft remeshed cube-born blocks, weak F2 integration, layered underside, IoU≈0.65.  

**V2.5 remains not approved.** Stopped after diagnosis.
