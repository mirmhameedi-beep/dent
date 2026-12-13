# V2.1 Geometry Diagnosis (founder review)

**Status:** V2.1 NOT approved — diagnosis complete before V2.2.

## 1. Root cause

V2.1 was built by **silhouette occupancy columns** (`rebuild_v2_1_geometry.py` / `build_v2_1_rock.py`):

- For each cell of the photo mask, create a **front XZ quad** at `y_front` and a **back XZ quad** at `y_back`.
- Connect them with **side-wall quads** that run the full depth span in Y.
- Vertices are created **per-face** then welded with `remove_doubles`.

Measured on `Dent_Rock_V2_1_Development.blend` / `ROCK_V2_1`:

| Check | Value |
|-------|-------|
| Verts / faces | 38948 / 30662 |
| Non-manifold edges | **34203** |
| Edges with only 1 face | **34172** |
| Large-dy wall-like faces | **2209** |
| Depth span (Y) | ~1.77 units |

**Interpretation:** The mesh is not a closed volumetric solid. It is a **2.5D extrusion shell**: long rectangular walls parallel to the depth axis. Those walls are exactly the “parallel streaks,” “flat sheets,” and “stacked plates” in three-quarter and side views. Stair-steps are the occupancy grid. Spikes/slivers come from failed welds where adjacent cells have different `y_front`/`y_back` (shared XZ edges do not share 3D positions → open boundaries).

This is **not** a material, lighting, normal-flip, or smoothing failure. The construction method itself cannot produce interlocking geological volume.

## 2. Why front IoU rose while 3D stayed wrong

Front orthographic IoU only measures the **XZ footprint**. Occupancy columns were optimized to match that mask (intent IoU ~0.95, rendered ~0.82). Side and three-quarter cameras look along axes that expose the extrusion walls — which never existed in the photograph. A high front score is compatible with a completely wrong solid.

## 3. Method rejection

Do **not** continue with:

- Silhouette polygon extrude
- Occupancy / voxel columns through depth
- Boolean fracture of an extruded solid
- Shader/smoothing passes on V2.1

## 4. Viable V2.2 approach

**Overlapping volumetric masses → single remeshed body → fracture displace → silhouette soft-constraint.**

1. Place several overlapping solid masses (metaballs or dense spheres) for: broad base, rear-right peak, left/centre secondary formations — sizes/positions from the photo, not a 2D extrude.
2. Convert to one mesh; **voxel remesh** into a closed manifold volume.
3. Displace along **normals** (ridged / angular) for fractured planes and crevices — never create long Y-axis wall strips from a mask.
4. Soft-constrain the **front orthographic silhouette** by moving vertices in XZ toward the photo mask SDF, while keeping volumetric Y structure.
5. Validate: manifold, one body, no sheet/streak heuristics, clay multi-view including top/bottom.

## 5. Blender 5.3 / hardware

- Blender 5.3 is available and sufficient.
- Iris Xe + Eevee clay reviews are fine at moderate remesh (voxel ~0.02–0.03).
- Multires sculpt interactive work is optional; headless bpy can drive metaballs + remesh + displace.

## 6. Expected limitations

- Only one photo: sides/rear remain **authored** geological character, not photogrammetry.
- Silhouette constraint will not be perfect if volumetric masses disagree with the mask; report residual IoU honestly.
- First V2.2 pass prioritises volume over micro surface detail.

## 7. Proposed process

Preserve V2 and V2.1. Create only:

- `Dent_Rock_V2_2_Development.blend`
- `exports/Dent_Rock_V2_2_Visual.glb`
- `v2_2_review/` clay package

No materials beyond neutral clay until founder accepts volume. No physics, no commit/push/deploy.
