# Dent V2.3 — Forensic Geometry and Orientation Audit

**Status:** NOT approved · inspection only · no V2.4 · mesh not modified · blend/GLB timestamps unchanged

Audit outputs: `web-preview/modeling/v2_3_audit/`

---

## 1. Camera / orientation diagnosis

### Object transform
`ROCK_V2_3` is identity in the saved blend:

- Location `(0,0,0)`, rotation `(0,0,0)`, scale `(1,1,1)`
- No parent, no constraints, world matrix = identity

The mesh is **not** rotated in the file. Orientation problems in review images are from **how the “front” was rendered**, not from a baked object transform.

### Construction intent vs cameras

| Item | Intent / finding |
|------|------------------|
| Silhouette plane | **XZ** |
| Depth | **Y** (rear ≈ negative Y) |
| Intended front | Camera at **+Y**, look **−Y**, world **+Z** up |
| `CAM_Front_Ortho` in blend | Loc `(0, 3.4, 0.67)`, euler `(90°, 0, 180°)`, look ≈ `(0, −1, 0)` — **correct geometric front** |
| `CAM_V23_TrueFront` | Loc above object, euler `(0,0,0)`, look `(0,0,−1)` — **top view** |
| How `v2_3_review/front_*.png` was made | Temporary **object Rx(90°)** + top ortho, then **image flip_ud** for IoU |

**Conclusion:** The camera named / used for the founder’s “front” review package was **not** a pure orthographic view of the unrotated mesh along −Y. It used the Rx(90) pipeline. That can make the rock read as diagonally skewed / three-quarter-like even though the stored mesh transform is identity.

`CAM_Front_Ortho` already implements the correct front. Track-to helpers that report look `(0,0,−1)` while claiming “+Y front” are **unreliable** and produced invalid “front” probes earlier in the audit.

### PCA / proportions
- BBox size ≈ `(1.56, 0.88, 1.10)` (X, Y, Z)
- Photo world span intent ≈ `(2.02, —, 1.35)` — model is **narrower** than the photo rock footprint
- Principal axis ≈ `(-0.81, +0.35, −0.47)` — longest extent is **diagonal in XZ** (~1.78), matching the photo’s diagonal massing but exaggerating “stretch” if framing/camera is wrong
- Peak X within bbox ≈ **0.74** (photo target ≈ **0.86**)

### Corrected front projection (mesh unchanged)
Rendered with `CAM_Front_Ortho` (look −Y) and mirrored for best silhouette match (`lr`):

- `blend_CAM_Front_Ortho_clay.png` / `_sil.png`
- `corrected_front_clay_oriented_lr.png`
- `side_by_side_CAM_Front_Ortho_lr.png`

**Camera correction alone does not make the rock look like the photograph.** It only clarifies the true XZ front of the current soft volume.

---

## 2. Geometry diagnosis

Measured on the unrotated mesh:

| Check | Value | Meaning |
|-------|-------|---------|
| Non-manifold | 0 | Topology closed |
| Y extrusion-wall faces | 0 | Not V2.1 occupancy columns |
| Mean / median sharpness | **0.054 / 0.037** | Extremely soft; almost no hard edges |
| Peak X norm | **0.74** vs photo **0.86** | Peak still too central |
| Near-horizontal large faces (heuristic) | 0 counted | Layers are subtler remesh terraces, not huge XZ slabs |

### Defects and origins

| Defect | Origin |
|--------|--------|
| Rounded “metaball” masses | V2.2 overlapping metaballs → remesh; V2.3 plane/displace passes too weak to break roundness |
| Weak interlocking / few fracture planes | Automated “fracture planes” only nudged verts; remesh re-smoothed them |
| Insufficient tall leaning peak | Peak attractor under-powered; right extent of bbox too small |
| Horizontal layering / stair-steps on sides & underside | **Voxel remesh** after sculpt + **base Z-planting** → terraced isosurface / flat underside when viewed off-axis |
| Long planar undersides | Remesh + ground clamp, not silhouette extrusion walls |
| Diagonal “stretch” in review fronts | Mix of (a) real diagonal PCA of mesh, (b) Rx(90) front pipeline presentation, (c) incomplete right-side mass vs photo |

**Not** caused by materials or lighting.

---

## 3–4. Silhouette measurements

| View | Best image orient | IoU | Peak_x (model) |
|------|-------------------|-----|----------------|
| Prior V2.3 report (`v2_3_review`, Rx90+flip) | already oriented | **0.632** | **0.742** |
| Correct `CAM_Front_Ortho` (−Y) | `lr` | **0.630** | **0.742** |
| Rx90 pipeline sil | `ud` | **0.631** | **0.742** |
| V2.2 (prior) | — | 0.499 | 0.50 |
| V2.1 (prior) | — | 0.821 | ~0.86 |

**Old vs corrected:** After aligning a true −Y front, IoU stays ≈ **0.63**. The earlier score was not a false high from a wildly wrong camera; the Rx90 path was an equivalent XZ projection up to flip/mirror. **Resemblance failure is geometric, not an IoU bookkeeping error.**

---

## 5. Geological formation comparison (photo vs V2.3)

| Formation | Photo | V2.3 |
|-----------|-------|------|
| Broad irregular base | Wide, rugged, toothed | Soft, incomplete width, terraced underside |
| Dominant leaning rear-right peak | Sharp angular, ~0.86 | Rounded mound, ~0.74 |
| Secondary left formations | Stepped jagged peaks + notch | Weak lumpy secondary, thin protrusions |
| Central interlocking masses | Blocky angular volumes + deep gaps | Melted transitions, shallow recesses |
| Fracture planes | Large flat broken faces | Almost absent (low sharpness) |
| Deep crevices | Hard shadowed splits | Soft dents |
| W/H massing | Wide rock, strong right peak | Diagonal soft ridge, truncated right |

**Needs reconstruction:** peak mass and lean; left secondary teeth; central angular blocks; deep carved crevices; broad base silhouette teeth; overall right-side extent.

---

## 6. Root cause of layered side / underside

1. **Voxel remesh** after displace rebuilds a soft isosurface → stair-step bands.  
2. **Base planting** forces a flat Z band → long planar underside in side/3Q.  
3. Not V2.1 full-depth occupancy walls (wall heuristic = 0), but remesh/sculpt inheritance from metaball volume.

---

## 7. Recommended next method (no V2.4 built)

Do **not** keep polishing V2.3 with more weak displace + remesh.

Credible path:

1. Keep **volumetric closed body** principle (reject occupancy columns).  
2. Rebuild major masses as **hard angular volumes** (booleaned or sculpted blocks) placed from the photo: base, left secondary, centre, rear-right peak — not metaballs.  
3. **Multires / clay-strip sculpt in Blender** (or equivalent) for irregular fracture planes and crevices — automation alone has repeatedly failed to create angular geology.  
4. Soft silhouette constrain in XZ **without** destroying angular faces (avoid aggressive voxel remesh after hard sculpt; use limited dissolve / remesh only for manifold heal).  
5. Always review front with **`CAM_Front_Ortho` (−Y)** on an **unrotated** object; ban Rx(90)+flip as the primary founder-facing front.

---

## 8. Continue current mesh or rebuild?

**Rebuild from a new volumetric foundation**, optionally using V2.3 only as a rough massing cage.

Worth keeping from V2.2/V2.3: closed manifold idea, rejection of 2.5D extrusion.  
Not worth continuing as the hero mesh: roundness, peak placement, remesh terraces, missing angular interlocking.

---

## Preserve / process

- V1–V2.3 blend/GLB **not overwritten** (V2.3 mtime still `2026-12-08 2:54:29`).  
- No density, physics, Stage 1, commit, push, deploy.  
- Stop after this report.
