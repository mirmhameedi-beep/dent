# Dent V3 — Forensic Audit (Read-Only)

**Date:** 2026-12-09  
**Status:** founder has visually rejected V3 · audit only · **no mesh/GLB/material changes performed**  
**Blender:** 5.3.0  
**Worktree:** `dent-preview-physical-rock-web`

---

## 1. Executive diagnosis

V3’s failure is **a combination of wrong geometry and broken materials/export shading**, not a mis-aimed front camera.

| Question | Answer |
|----------|--------|
| Wrong geometry / proportions? | **Yes (primary).** Mesh principal axis in XZ is ≈ **−150°**; mass is diagonally anisotropic. TRUE-front bbox IoU ≈ **0.285**; LR score IoU ≈ **0.372**. |
| Camera / orientation bug? | **No.** `CAM_Front_Ortho` look ≈ (0,−1,0), up ≈ +Z, right ≈ −X; `ROCK_V3` world matrix is identity. |
| Thin / shell-like volume? | **Yes (significant).** Thickness probe: hit fraction **0.62**, median thickness ≈ **0.027**, p10 ≈ **0.0016**. Abs. volume ≈ **0.46** vs bbox ≈ **4.6** (~10% fill). |
| Topology disaster? | **Partially.** One connected component; **250** non-manifold edges (52 boundary + 198 multi-face). Local, not “670 islands,” but evidence of prism/remesh/grow construction scars. |
| Normals / shading? | **Yes (contributor).** ~**40%** of faces are inwardish vs mesh centroid (15106 / 37524). |
| Materials / textures? | **Yes (primary for black gloss).** On disk, `v3_roughness.png` and `v3_height.png` are **all zeros**; albedo is near-black (mean RGB ≈ 0.07). Roughness map → Principled Roughness ⇒ **≈0 (mirror)**. Photo projection samples the reference’s **black studio background** onto side/rear via `UVMap_Photo`. |
| GLB faithful? | **Partially.** Same overall bounds (with Z-up→Y-up conversion). **Does not embed `v3_albedo`**; baseColor is the **photo** on `TEXCOORD_1`. Roughness texture is the zero map. |
| Recoverable sculpt base? | **No as a photographic starting point.** Large-scale form is wrong; fixing black shading alone would not make it the approved rock. |

**Bottom line:** Presentation bugs amplify the look (black mirrors, photo-on-background), but the elongated diagonal silhouette is **in the mesh**. V3 is not a sound repair base for Dent’s visual rock.

---

## 2. Files and methods inspected

### Files (read-only)

- `web-preview/modeling/Dent_Rock_V3_Development.blend` (3,386,695 bytes, mtime 2026-12-09 03:07:03 — **unchanged** after audit)
- `web-preview/modeling/exports/Dent_Rock_V3_Visual.glb` (2,707,992 bytes, mtime 2026-12-09 03:07:02 — **unchanged**)
- `web-preview/modeling/v3_review/*` (renders, metrics, reports, textures)
- `web-preview/modeling/build_v3_photoreal_rock.py`
- `web-preview/modeling/silhouette_compare_v21.py`
- `web-preview/references/approved-rock-reference.png`
- `web-preview/modeling/v2_5_review/reference_landmarks.json` (formation intent)
- `web-preview/modeling/v2_5_review/reference_silhouette.png` (scoring mask)

### Methods

1. Blender 5.3 background **read-only** inspection script (temp only; blend **not** saved).
2. Independent GLB binary parse (JSON + BIN chunks; no re-export).
3. Silhouette score reproduction with system Python against saved PNGs.
4. Texture pixel statistics (PIL) for albedo/roughness/height.
5. Render luminance statistics on front / hero / 3Q PNGs.

Temporary outputs lived under `%TEMP%\dent_v3_forensic_audit\` and were deleted after this report was written.

---

## 3. Blender geometry and topology findings

### Object

| Property | Measurement |
|----------|-------------|
| Object | `ROCK_V3` (MESH) |
| Location / rotation / scale | `(0,0,0)` / `(0,0,0)` / `(1,1,1)` |
| Delta transforms | identity |
| Parent | none |
| `matrix_world` | **identity** (confirmed) |
| Unapplied modifiers | **EdgeSplit** (split angle retained; unapplied) |

### Counts (saved blend — measured in Blender 5.3)

| Metric | Claimed (`geometry_topology_report.json`) | Actual (this audit) |
|--------|-------------------------------------------|---------------------|
| Vertices | 36881 | **36881** |
| Edges | 74674 | **74674** |
| Polygons | 37524 | **37524** |
| Connected components | 1 | **1** (size 36881) |
| Non-manifold edges (`e.is_manifold == False`) | 250 | **250** |
| Zero-area faces | 0 | **0** |
| Duplicate verts @ 1e−5 | — | **0** |
| Local bbox dims XYZ | [2.038, 1.614, 1.414] | **same** |

**Method:** `bmesh.from_mesh` on `ROCK_V3.data`; component flood-fill on verts; `e.is_manifold` / link-face histogram.

### Non-manifold classification

| Class | Count |
|-------|------:|
| Boundary (1 face) | 52 |
| Multi-face (>2 faces) | 198 |
| Wire (0 faces) | 0 |
| Manifold (2 faces) | 74424 |
| Non-manifold verts | 492 |

**Interpretation:** Defects are **local construction scars** (boolean/remesh/grow leftovers), not hundreds of disconnected islands. They do **not** by themselves explain the wrong silhouette. They do show the mesh is **not** a clean watertight solid.

### Volume / thickness

| Probe | Result |
|-------|--------|
| Abs. signed-volume estimate | ≈ **0.463** |
| Bbox volume (product of dims) | ≈ **4.64** |
| Approx. volumetric fill | ~**10%** |
| Ray thickness samples | 200 |
| Opposite-hit fraction | **0.62** |
| Thickness median / p10 / p90 | **0.027** / **0.0016** / **0.480** |

**Confirmed:** V3 is a **single connected mesh object** with **some** opposite-surface depth, but large regions behave like **thin shells / flaps** (silhouette-grow artefacts). It is **not** equivalent to a dense geological solid matching the photo’s compact mass.

### Edges / planes

| Metric | Value |
|--------|------:|
| Sharp-edge ratio (>35°) | 0.292 |
| Soft-edge ratio (<15°) | 0.708 |
| Mean edge angle | ≈ 27.9° |

Sharper than V2.5 remesh clay (~5% sharp historically), but still soft relative to the photo’s crisp fracture language.

### Normals

| Outwardish vs centroid | Inwardish vs centroid |
|------------------------:|----------------------:|
| 22418 | 15106 |

**Confirmed contributor** to dark / wrongly lit patches when viewing sides and three-quarter angles.

---

## 4. Camera, orientation, and proportion findings

### `CAM_Front_Ortho` (measured from transform)

| Property | Value |
|----------|-------|
| Type | ORTHO |
| Euler (deg) | ≈ (90, 0, 180) |
| Look | ≈ (0, **−1**, 0) |
| Up | ≈ (0, 0, **+1**) |
| Right | ≈ (**−1**, 0, 0) |
| Ortho scale | ≈ **2.576** |
| Location | ≈ (0, 3.11, 0.69) |

**Camera contract is satisfied.** The diagonal appearance is **not** from aiming the wrong axis or from a temporary object rotation.

### Why the front looks elongated / diagonal

**Confirmed geometry cause:**

- PCA axis0 (local) ≈ (−0.824, +0.314, −0.471)
- XZ angle of axis0 ≈ **−150.3°**
- Anisotropy λ0/λ2 ≈ **6.75**

The mass is **inherently diagonal in the front (XZ) plane**, same class of defect called out in the V2.5.1 forensic for procedural rocks—here reproduced by contour-prism placement + silhouette grow, not by camera mirroring alone.

Camera right = −X means the **TRUE** front PNG has the peak on the **image left** unless an LR scoring copy is used (see §8). That handedness is expected under the contract; it is **not** the same issue as PCA diagonal stretch.

### GLB orientation

GLB bounds dims ≈ **[2.038, 1.413, 1.614]** with identity node transform; axis permutation matches Blender Z-up → glTF Y-up export. No unexpected uniform scale. PCA in GLB space still shows a strong diagonal primary axis (xz angle ≈ −164° in exported coordinates).

---

## 5. Black-surface diagnosis

### Confirmed material facts

| Asset | Measurement |
|-------|-------------|
| `v3_albedo.png` | Mean RGB ≈ **(0.078, 0.071, 0.073)** — extremely dark charcoal |
| `v3_roughness.png` | **All pixels 0** (min=max=0) |
| `v3_height.png` | **All pixels 0** |
| Principled Metallic | **0** (unlinked) |
| Principled Roughness | **linked** to zero roughness map → effective roughness **≈ 0** |
| Principled Alpha / Transmission | 1.0 / 0.0 |
| Backface culling | **off** |
| Material blend | HASHED |
| Base color graph | `LayerWeight.Facing` mixes **photo** (`UVMap_Photo`) vs **albedo**; photo is `approved-rock-reference.png` |

### What this does in three-quarter / hero views

1. **Mirror-black faces (confirmed):** Near-black albedo + roughness ≈ 0 ⇒ sharp specular highlights on dark surfaces → “obsidian / glass shard” look in `hero.png`, `three_quarter_*.png`.
2. **Photo-background sampling (confirmed mechanism):** `UVMap_Photo` maps object XZ into the reference image. Faces whose projected UVs land on the photo’s **black studio void**, or graze the silhouette, shade black. Facing-based mix pushes sides toward this behaviour.
3. **Missing albedo in GLB (confirmed):** Exported material uses **photo** as `baseColorTexture` on `texCoord: 1`; `v3_albedo` is **not** among embedded images. Zero roughness map **is** embedded.

### Geometry vs material separation

| Symptom | Primary cause |
|---------|---------------|
| Glossy black planes in 3Q/hero | **Material** (zero roughness + dark albedo + photo BG) |
| Fragment / shard silhouette flaps | **Geometry** (silhouette grow / thin sheets) + specular on those sheets |
| Overall diagonal strip | **Geometry** (PCA), not lighting |

Render stats (saved PNGs): among pixels with lum>0.02, **dark_fg_frac** ≈ 0.86–0.96 and mean foreground luminance ≈ 0.04–0.06 — consistent with a near-black, high-spec response, not a lit matte basalt photo.

**Hypothesis (not separately A/B tested without modifying files):** Eevee area lights + zero roughness exaggerate specular; a neutral clay override would still show wrong shape but far less “black glass.” Not executed (read-only rule).

---

## 6. Geological formation and depth assessment

Intent (from landmarks / blueprint): F1 rear-right peak, F2 forward slab, F3 left, F4 mid-ridge, F5 right buttress, F6 irregular base; crevices C1–C5 as geometry.

| Formation intent | Audit finding |
|------------------|---------------|
| Compact grounded mass like the photo | **Fail.** Diagonal PCA; TRUE IoU 0.285; fill moments lower than ref (0.205 vs 0.304 on normalised masks). |
| F1 dominant leaning peak at rear-right | Peak **x** after LR scoring ≈ 0.866 ≈ ref 0.862, but TRUE peak appears on the mirrored side; mass lean is diagonal strip, not photo block composition. |
| F2 forward volumetric slab | Depth order was authored in the build script, but thickness median is tiny — **not** a convincing thick shield volume. |
| F3 / F4 / F5 distinct interlocking blocks | Soft edge field + remesh seal blurs photographic block planes; crevices were displacement recesses, not deep carved gaps. |
| F6 broad irregular base | Base width fraction (model) **0.056** vs ref **0.133** in reported metrics — **undershoot**. |
| C1–C5 | Present as shallow displacement, not photo-scale geometric canyons. |
| Side / rear geological continuity | Authored continuation exists as mesh, but reads as thin/dark/incorrect under materials; not photographically verified (as previously labelled). |

**Confirmed:** Major landmarks are **not** realised as faithful 3D photographic formations. Front contour features were pursued via silhouette grow more than volumetric F1–F6 sculpture.

---

## 7. Independent GLB inspection

| Property | Value |
|----------|-------|
| Generator | Khronos glTF Blender I/O v5.3.43 |
| Nodes | 1 (`ROCK_V3.001`), identity transform |
| Meshes / primitives | 1 / 1 (named `F6_Foundation_Mesh.001` — naming leftover from foundation mesh datablock) |
| Vertices / triangles | **35465** / **29836** (decimated browser copy vs blend 36881 / 37524) |
| Attributes | POSITION, NORMAL, TEXCOORD_0, TEXCOORD_1 |
| Materials | 1 `MAT_V3_Geological`, `doubleSided: true`, metallicFactor **0** |
| Embedded images | `v3_height`, **`approved-rock-reference`**, `v3_roughness` — **no `v3_albedo`** |
| Extensions | `KHR_materials_specular`, `KHR_texture_transform` (required) |

**Faithfulness:** Geometry bounds match the blend after axis conversion and decimation. Materials are a **degraded / differently wired** export of the Blender graph (photo as baseColor; zero roughness; height used as normal source). The GLB will not look better than the Blender renders and can look worse in other viewers.

---

## 8. Reference alignment and scoring verification

| Item | Finding |
|------|---------|
| TRUE front file | `v3_review/front.png` (1024×607) |
| LR scoring copy | `v3_review/front_LR_for_score_only.png` |
| LR is exact H-flip of TRUE? | **Yes** (pixel check) |
| Reported IoU 0.37184… | **Exact match** to LR bbox IoU reproduction |
| TRUE front bbox IoU | **0.28455** (does **not** match the reported 0.37) |
| Absolute same-canvas IoU | ≈ 0.30 (TRUE), ≈ 0.30 (LR) |
| Mask | `v2_5_review/reference_silhouette.png` @ 1024×607 |
| Helper | `silhouette_compare_v21.py` — bbox-normalise to 480×320 then IoU |
| Build policy | Documents LR for score only; does not overwrite `front.png` |

**Confirmed:** Founder-facing TRUE front is the correct camera buffer. The **0.37** figure is a **scoring-orientation** number (LR), not proof that TRUE front matches the photo. Even the optimistic LR score remains far below a usable visual match.

Peak convention: reported peak_x ≈ 0.866 uses the **LR** normalised mask. TRUE peak_x ≈ 0.134 — expected under CAM right = −X.

---

## 9. Confirmed defects versus unresolved hypotheses

### Confirmed

1. Identity mesh + correct `CAM_Front_Ortho` contract.
2. Diagonal PCA / anisotropic mass in XZ (geometry).
3. Single component; 250 non-manifold edges as classified above.
4. Thin median thickness / low volumetric fill.
5. Inconsistent face orientation vs centroid (~40% inwardish).
6. Roughness and height texture files are zero; albedo extremely dark.
7. Material graph uses Facing-mixed photo projection.
8. Reported IoU 0.37 is LR-only; TRUE IoU ≈ 0.28.
9. GLB omits albedo; uses photo + zero roughness.
10. Blend/GLB files were not modified by this audit (mtimes unchanged).

### Hypotheses (plausible, not separately experiment-proven under read-only rules)

1. Silhouette-grow created the thin peripheral flaps that read as “shards.”
2. Voxel seal after overlapping prisms destroyed photographic plane structure more than the report admitted.
3. A clay/override material would make 3Q readable but still geometrically wrong.
4. Multi-face non-manifold edges come specifically from crevice displacement or EdgeSplit interaction with prior remesh topology.

---

## 10. Repairability assessment

| Issue | Local repair? | Substantial rebuild? |
|-------|---------------|----------------------|
| Zero roughness/height maps | Yes (regenerate textures / unlink) | — |
| Photo BG on sides | Yes (remove Facing×photo or mask) | — |
| GLB material wiring | Yes (re-export after material fix) | — |
| 250 non-manifold edges | Possibly local cleanup | Risk of collapse if remeshed again |
| Diagonal PCA / wrong F1–F6 composition | **No** | **Yes** |
| Thin volumetric fill / shell flaps | **No** as polish | **Yes** |
| Photographic silhouette fidelity | **No** | **Yes** |

**Material-only repair would change the black look but would not produce the approved rock.**  
**Geometry repair of this mesh would be substantial reconstruction**, not polish.

---

## 11. Recommended next path

### Path A — Repair V3

**Not recommended** as the product path.  
Underlying XZ proportions and formation arrangement are wrong. Material fixes are real but cosmetic relative to founder rejection of shape.

### Path B — Reconstruct manually in Blender

**Viable if external upload remains forbidden.**  
Start from a **clean** high-res base (or the sculpt project template), not from `ROCK_V3` as the form authority. Use locked front reference + `CAM_Front_Ortho`. Expect multi-hour human sculpting; automated V3 method should not be repeated.

### Path C — Reopen gated image-to-3D pilot

**Recommended primary path** given: (1) Iris Xe precludes local TRELLIS-class tools, (2) repeated Blender automation (V2–V3) failed photographic composition, (3) a controlled Tripo/Meshy/Rodin pilot was already prepared and only needs founder cost/upload approval, (4) V3 audit shows the blocker is **geometry acquisition**, not missing Dent engineering.

**Conditions that would change this recommendation**

- Founder forbids any external photo upload → fall back to **Path B**.
- Founder accepts “stylised geological mass” instead of photo fidelity → Path B with lowered bar.
- A future multi-view capture of the physical rock appears → photogrammetry outranks both B and C.

**Audit recommendation:** **Path C**, with Path B as the Blender-only alternative. **Do not treat V3 as the sculpt starting authority.**

---

## 12. Explicit statement of files and systems left untouched

- No modifications to `Dent_Rock_V3_Development.blend` or `Dent_Rock_V3_Visual.glb`.
- No regeneration, re-export, sculpt, remesh, material edit, or texture rewrite inside the repo.
- Only **new** repo file from this task: `web-preview/modeling/v3_review/V3_FORENSIC_AUDIT.md`.
- V1 and V2–V2.5 assets/scripts/reviews untouched.
- Stage 1 / engineering worktree untouched.
- Density, physics, PostgreSQL, DENTSNP1, snapshots untouched.
- No Railway / deploy / commit / push / checkout / reset / stash / clean.

**Stop. Founder approval required before any further modelling.**
