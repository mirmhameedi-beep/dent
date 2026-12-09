# Railway preview deployment

## Live preview (verified)

- Environment: `rock-preview` (empty; no DB/volume clone)
- Service: `dent-rock-preview`
- URL: https://dent-rock-preview-rock-preview.up.railway.app
- Production left on `dent` / `dent-production-eecd0f14.up.railway.app`
  with start command `uvicorn main:app --host 0.0.0.0 --port $PORT` and `dent-volume`

## What this URL shows

This is the **physical-rock preview** (density volume raymarch), **not** the
production SQLite sphere prototype. Re-use this Railway preview URL when the
Tripo→72³ bake mesh under `static/mesh/` is regenerated; do **not** point
production at the bake until a separate founder cutover authorisation.

There is **no Vercel** deploy in this repo for the physical rock. The older
sphere experience lives on the production Railway service and stays until cutover.

## Preview asset (bake candidate)

Default generator uses `backend/physics/assets/dent_stone_v1.bin`.
To build preview volumes from the accepted Tripo bake candidate:

```bash
set DENT_PREVIEW_ASSET_BIN=backend/physics/assets/candidates/dent_stone_tripo_v2_bake.bin
set DENT_PREVIEW_ASSET_MANIFEST=backend/physics/assets/candidates/dent_stone_tripo_v2_bake.manifest.json
python generate_mesh.py
```

Then redeploy only the preview service (`railway up ./web-preview ...`).

## Redeploy (CLI, no git push)

```bash
railway login
railway link -p <Dent project id>
railway environment rock-preview
railway service link dent-rock-preview
railway up ./web-preview --path-as-root --service dent-rock-preview --environment rock-preview --detach
```

Plan note: workspace is on Railway **trial**. Preview is an extra lightweight web
service with no database volume.
