# Dent V2.5 — Modelling Blueprint

**Status:** planning only · awaiting founder approval of the formation map · **no geometry created**

**Authoritative reference:** `web-preview/references/approved-rock-reference.png`

This blueprint translates the photographic formation map into a Blender construction plan.
It does **not** prescribe an arbitrary formation count beyond what the photograph shows.

---

## 1. Design law

- The photograph is the exact rock to reproduce — not a style mood board.
- Every modelling decision is judged by resemblance to that photograph.
- Technical metrics (IoU, manifold) are necessary but never sufficient.
- Front measurement uses unrotated mesh + `CAM_Front_Ortho` (+Y → −Y, silhouette in XZ).
- Do not use temporary mesh rotation, image flipping, or camera tricks to improve scores.

---

## 2. Photographic formations → volumetric structures

### F1 Dominant rear-right peak

- **Role:** Tallest fractured formation; leans; sits behind foreground slab
- **Depth note:** Appears behind F2; absolute Y depth authored from occlusion, not measured
- Build as a **tall, broad, leaning geological mass** (not a spike, not a centred dome).
- Apex near image uv ≈ (0.69, 0.02) / bbox u ≈ 0.86.
- Author rear depth greater than F2; keep rear-right placement.
- Carve large fracture planes: steep outer-right face; stepped inner face toward F4.
- Lean matches photo: apex slightly toward outer right; ridge descends inward.

### F2 Central foreground slab

- **Role:** Large prominent fractured block; forward-most major mass
- **Depth note:** Closest major volume to camera; overlaps base of F1 and sits in front of F4
- Build as a **thick angular slab** with one dominant forward planar face.
- Keep the face orientation: slightly tilted up/left as lit in the photo.
- Place **front-most** in Y; overlapping the visual base of F1.
- Preserve jagged leading/lower edge (landmark fore_slab_lower_tip).
- Do not round this into a metaball lobe.

### F3 Secondary left formations

- **Role:** Raised angular cluster on left; lower than peak; distinct from central slab
- **Depth note:** Steps in depth; some faces flush with F2, recesses suggest partial recession — authored
- Model as **at least two interlocking sub-masses** (F3a outer, F3b inner shoulder) if separate planes remain readable.
- Lower than F1; raised irregular edges as in photo.
- Natural transition into F6 base and abutment with F2 (crevice C1).

### F4 Central upper / mid-ridge

- **Role:** Substantial fractured mass behind F2 and left of F1
- **Depth note:** Occluded by F2 at bottom; merges into F1 toward right — mid depth
- Substantial mass **behind F2**, left of F1.
- Flatter upper surfaces; feed into F1 via shoulder transition (peak_inner_shoulder).
- Upper silhouette notch C3 must remain readable.

### F5 Right lower formation

- **Role:** Lower right mass extending outward under / beside peak base
- **Depth note:** Reads as mid/rear buttress under F1; exact Y authored
- Blocky lower-right extension under the peak drop-off.
- Supports F1 visually; completes right silhouette extent.
- Avoid turning into a thin fin or decorative spike.

### F6 Broad irregular base

- **Role:** NOT a rectangular platform/slab. Continuous irregular underlying rock following the photo lower contour; organically connects F2–F5.
- **Depth note:** Spans footprint as irregular volume; underside authored continuation — no artificial flat platform in intended view
- Wide, uneven foundation with natural toothed contact — **no cylindrical / flat Z plant**.
- Connects all upper masses into one continuous body.
- Underside: authored continuation consistent with silhouette base; no artificial terrace sheet.

---

## 3. Geometry construction method (when modelling is approved)

1. **Blockout each photographic formation as a bespoke angular volume**
   - Hand-shaped mesh or carefully edited poly mass following the annotated contour.
   - Not unmodified cubes/spheres; not metaballs-as-final; not noise-only sculpt.
2. **Assign Y depth from the relationship map** (front → rear order in § relationship diagram).
3. **Cut / flatten large fracture planes** on each mass to match visible photo faces.
4. **Carve crevices C1–C5** as geometric recesses between masses (not texture darkening).
5. **Integrate** into one watertight body (boolean/join + validated seal).
   - Prefer preserving large planes over coarse voxel remesh that terraces them away.
6. **Validate** connectivity, non-manifold = 0, outward normals, no floating parts.
7. **Measure front** only with `CAM_Front_Ortho` on identity transform.

### Front silhouette constraints

- Target: recover photographic silhouette (prior V2.1 outline quality) **without** 2.5D extrusion.
- Apex near bbox-normalised x ≈ 0.86.
- Broad base proportions and major recesses C1–C3 must align.
- Do not sacrifice recognisable 3D photographic composition merely to raise IoU.

### Fracture planes & crevices

- Planes: large, non-uniform, worn; avoid repeated uniform bevels and gaming low-poly look.
- Crevices: real geometric gaps/overlaps between formations at C1–C5.
- Distinguish ochre mineral staining from actual openings.

### Rear and sides

- Continue the same geological character — not a back-face extrusion of the front silhouette.
- Explicitly mark authored surfaces in review notes.

---

## 4. How prior failures will be avoided

| Prior | Failure | V2.5 avoidance |
|-------|---------|----------------|
| V2.1 | Outline via occupancy extrusion (2.5D) | Real overlapping volumes with Y depth; no column extrusion |
| V2.2 | Rounded metaball masses | Blocky photographic slabs with large planes |
| V2.3 | Soft shape; peak ~0.74; IoU~0.63 | Peak placement & plane structure driven by this map |
| V2.4 | Angular chunks but wrong composition | Formation arrangement locked to annotated photo map |

Do **not** auto-reuse V2.4 formation centres. V2.4 may only be an optional volumetric clay to carve against after map approval.

---

## 5. Uncertainties (must stay labelled)

- Exact Y depth magnitudes for each formation
- Rear faces not visible in photograph
- Underside contact detail beyond silhouette base
- Side returns beyond left/right silhouettes

---

## 6. Deliverables after founder approval (future step)

- Separate `Dent_Rock_V2_5_Development.blend` / `Dent_Rock_V2_5_Visual.glb`
- `web-preview/modeling/v2_5_review/` clay multi-angle package
- Preserve V1–V2.4 untouched
- No physics density, no Stage 1 changes, no deploy

---

## 7. Approval gate

Founder must confirm that `reference_formation_map.png` correctly names and bounds the intended formations before any V2.5 mesh work begins.

