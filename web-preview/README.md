# Dent — Physical Rock Web Preview

Isolated, read-only browser preview of the provisional Stage 1 physical rock.

This package is separate from the frozen SQLite prototype (`backend/main.py`) and
does not open a database. It loads the committed provisional asset through the
existing physics asset loader, converts the ISO density occupancy into a GLB
mesh, and serves a Three.js viewer.

## Authoritative rock-design reference

**`references/approved-rock-reference.png` is the sole authoritative rock-design reference.**

- All visual modelling decisions must be checked against this image.
- The approved design must be reproduced faithfully, not reinterpreted.
- This reference controls silhouette, shape, proportions, geological formations,
  colour and surface character.
- Back and sides must continue the same geological design.

Older research stills, review captures, and geometry-comparison sheets are
engineering evidence only — they are **not** competing design authorities.

## Layout

| Path | Responsibility |
|------|----------------|
| `references/approved-rock-reference.png` | Authoritative rock-design reference |
| `../backend/physics/` | Physical asset loading & `StoneState` (unchanged) |
| `dent_preview/generate.py` | Orchestrates load → mesh → validate → write |
| `dent_preview/iso_faces.py` | Density → triangle mesh |
| `dent_preview/glb.py` | Mesh delivery format (GLB) |
| `static/js/viewer.js` | Browser rendering |
| `static/index.html` + `css/` | Visual presentation |
| `server.py` | Preview-only HTTP entrypoint |

## Local build

From this directory (or repo root with paths adjusted):

```bash
# optional: python -m pip install -r requirements.txt
python generate_mesh.py
python server.py
```

Open `http://127.0.0.1:8080`.

`generate_mesh.py` writes:

- `static/mesh/dent_rock_genesis.glb`
- `static/mesh/asset_identity.json`
- `static/mesh/geometry_report.json`

## Display method

**Option A volume raymarch** at density ISO=120 on the provisional `72³` field.
Visual appearance must be judged against
`references/approved-rock-reference.png`, not against obsolete competing rock-design images.

**Authenticity rules (locked for this preview):**
- Sample the exported density volume directly — **no display-only geometry sculpt**.
- Do not invent peaks, ridges, or protrusions absent from the physical field.
- Visual material must follow the authoritative reference (charcoal / mineral character);
  material never mutates density.
- `?mode=geometry` renders limestone-neutral inspection shading for shape review.

`generate_mesh.py` exports:
- `static/mesh/dent_density_f32.bin` — authoritative density volume for the GPU
- `static/mesh/volume_meta.json`
- a validation Marching Cubes GLB (not the primary display path)

Requires `scikit-image` + `numpy` only for generation. The asset remains **provisional**.

Local review: `http://127.0.0.1:8080/` (and `?mode=geometry`). Review stills under `review/`.

## Railway (isolated preview only)

Deploy **only** as a separate service (suggested name `dent-rock-preview`) with:

- Root directory / watch path aimed at `web-preview/`
- Start command that serves this preview entrypoint
- No production DB variables
- No changes to the existing `dent` production service

See `Dockerfile` and `railway.toml` in this folder.
