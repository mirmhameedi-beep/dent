# Dent Rock — Blender Sculpting Guide

This folder is a **modelling workspace**, not the completed Dent rock.

Authoritative visual reference (sole design authority):

`web-preview/references/approved-rock-reference.png`

Packed into the Blender project as the locked front image empty  
`REF_Front_Approved_Rock`.

Do **not** treat research stills, density meshes, or review captures as competing
design authorities.

---

## Open the project

1. Launch Blender 5.3:
   `C:\Program Files\Blender Foundation\Blender 5.3\blender.exe`
2. Open:
   `web-preview/modeling/Dent_Rock_Sculpt.blend`
3. Confirm the Outliner collections:
   - `01_Reference` — locked approved photo, origin, ground guide
   - `02_Geometry` — **empty** (sculpt the rock here)
   - `03_Materials` — neutral clay preview material datablock
   - `04_Lighting` — Eevee studio lights
   - `05_Cameras` — orthographic + three-quarter review cameras

Default render engine is **Eevee** (suitable for Intel Iris Xe).  
Do not switch the default project to a heavy Cycles configuration.

---

## View the locked front reference

1. Press `Numpad 1` for Front Orthographic view, **or** select camera
   `CAM_Front_Ortho` and press `Numpad 0`.
2. The approved photograph is the image empty `REF_Front_Approved_Rock`
   (viewport sculpt reference) plus locked `REF_Front_RenderPlate`
   (Eevee-visible plate for camera review stills).
3. Both are **locked** (`hide_select`, transform locks) so they cannot be moved
   by accident.
4. While sculpting, you may hide `REF_Front_RenderPlate` if it occludes the mesh;
   keep `REF_Front_Approved_Rock` visible as the front guide.
5. If you need to temporarily adjust opacity/visibility, unlock only after
   intentional decision, then re-lock.

The image keeps the original **1024×607** proportions.

---

## Orthographic and review cameras

| Camera | Purpose |
|--------|---------|
| `CAM_Front_Ortho` | Match the reference photograph |
| `CAM_Rear_Ortho` | Continuity of geology on the back |
| `CAM_Left_Ortho` / `CAM_Right_Ortho` | Side continuity |
| `CAM_ThreeQuarter_A` / `CAM_ThreeQuarter_B` | Form / silhouette review |

Select a camera → `Numpad 0` to look through it.  
For still reviews: set scene camera, render with Eevee (`F12`).

Preview renders from verification live under:

`web-preview/modeling/review_renders/`

---

## Recommended sculpting workflow

1. **Block large masses first** against the front reference — broad base,
   interlocking angular formations, tall leaning rear-right peak, secondary
   left/centre fractures.
2. Stay in **Sculpt Mode** on a single high-resolution mesh created inside
   `02_Geometry` (e.g. remeshed volume). Prefer Dyntopo or Voxel Remesh with
   artist-controlled resolution — not procedural noise rocks.
3. Check **Front** often against the photo; rotate to rear/left/right to keep
   one continuous geological character (no flat billboard back).
4. Carve **deep natural crevices** and sharp broken planes last, after primary
   silhouette reads correctly.
5. Assign `MAT_Neutral_Clay_Preview` while judging form; apply final PBR
   materials only after silhouette approval.

### Target formation (from the approved photo)

- Broad, substantial base
- Large interlocking fractured formations
- Prominent tall, leaning rear-right peak
- Secondary fractured formations on the left and centre
- Sharp broken surfaces and deep natural crevices
- **One continuous geological body**

---

## Preserve one connected rock

- Sculpt a **single manifold mesh** (one object).
- Avoid separate boulder piles, floating fragments, or disconnected chips.
- Periodically check in Edit Mode that there is one connected component.
- Crevices may be deep, but they must not split the mesh into multiple bodies.

---

## Review renders

1. Engine: **Eevee**
2. Resolution: start at 50–100% of 1920×1080
3. Render each camera listed above
4. Compare **front** render side-by-side with
   `references/approved-rock-reference.png`
5. Save review stills under:
   `web-preview/modeling/review_renders/`
   (or a dated subfolder)

Do not call the rock founder-approved until that review happens.

---

## Where to save final mesh and textures

When sculpting is complete (after visual approval):

| Asset | Suggested path |
|-------|----------------|
| Final `.blend` (versioned copy) | `web-preview/modeling/exports/Dent_Rock_Visual_vNNN.blend` |
| High-resolution mesh (OBJ/FBX) | `web-preview/modeling/exports/mesh/` |
| Browser GLB | `web-preview/modeling/exports/Dent_Rock_Visual.glb` |
| PBR textures | `web-preview/modeling/exports/textures/` |

Keep this visual model **separate** from the Stage 1 V1 density / physics asset.  
Do not replace or regenerate physics density from this sculpt until a later,
explicitly approved task.

---

## Rebuild the empty workspace (optional)

If the `.blend` must be regenerated from scratch:

```bash
"C:\Program Files\Blender Foundation\Blender 5.3\blender.exe" --background --python web-preview/modeling/build_sculpt_project.py
"C:\Program Files\Blender Foundation\Blender 5.3\blender.exe" --background --python web-preview/modeling/verify_sculpt_project.py
```

This rebuilds the workspace only — it does **not** create the rock.
