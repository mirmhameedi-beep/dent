# Dent — Physical Rock Web Preview

Isolated browser preview of the **physics-genesis-frozen** Tripo rock 2 asset
(`dent_stone_v1.bin`, status `FROZEN_CANONICAL_V1_TRIPO_ROCK2_BAKE`, freeze
2026-12-12). This is **staging / preview only** — founder decisions still record
`production_cutover: not_authorised` and `main_merge: not_authorised`
(`backend/physics/assets/ASSET_FREEZE_RECORD.json`). The current public website
is https://dent-rock.onrender.com. Railway preview hosts are legacy / dead.

This package is separate from the legacy SQLite sphere prototype (`backend/main.py`)
and does not open that database. It loads the frozen canonical physics asset through
the existing physics asset loader, converts ISO density occupancy into mesh/volume
exports, and serves a Three.js viewer (optionally proxying strikes to durable staging).
The shared Wall is `GET /api/staging/wall` on the physical-rock host. Strikes send a
persistent browser `contributor_id`; the Wall lists short public ids, not raw secrets.

## Authoritative rock-design reference

**The rock is Tripo rock 2 (generated 2026-12-12), used unedited. The authoritative references are
`references/current-rock-reference.png` (source photo) and `modeling/current_rock/dent_rock.glb`
(the 3D rock; review renders in `references/current-rock-renders.png`).**
The previous reference (`references/archive/approved-rock-reference_SUPERSEDED.png`) is superseded and kept only for history.

- All visual modelling decisions must be checked against these references.
- The approved design must be reproduced faithfully, not reinterpreted.
- This reference controls silhouette, shape, proportions, geological formations,
  colour and surface character.
- Back and sides must continue the same geological design.

Older research stills, review captures, and geometry-comparison sheets are
engineering evidence only — they are **not** competing design authorities.

## Layout

| Path | Responsibility |
|------|----------------|
| `references/current-rock-reference.png`, `modeling/current_rock/` | Authoritative rock-design reference (Tripo rock 2) |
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

To strike the frozen stone from the viewer, run durable staging on `:8090`, then
open the preview. Clicks go through the preview proxy to `POST /staging/strike_aim`
(with a per-click `client_strike_uuid`). The preview origin is `:8080`; staging stays
isolated from production.

```bash
# backend, durable
set DENT_STAGING_DSN=postgresql://dent_stage21:dent_stage21_local_only@127.0.0.1:5432/dent_stage21
set DENT_STAGING_ALLOW_RESET=1
uvicorn staging_api:app --host 127.0.0.1 --port 8090

# web-preview
python server.py
```

Optional: `DENT_STAGING_URL` (default `http://127.0.0.1:8090`) and `DENT_STAGING_TOKEN`.

### Hardening (preview proxy and staging API)

The proxy is the only thing a browser talks to, so it carries the guards. Staging itself should stay bound to `127.0.0.1`.

| Concern | Behaviour | Knobs |
| --- | --- | --- |
| Restore genesis (`POST /api/staging/reset`) | Not public. Allowed for a direct loopback request (local dev), or with `X-Dent-Admin-Token`, or if you opt in. The page hides the button unless the server says this client may use it. | `DENT_PREVIEW_ADMIN_TOKEN` (when set, the token is always required), `DENT_PREVIEW_PUBLIC_RESET=1` |
| Rate limits (per client, token bucket) | Strikes 20 burst / 8 per s, density 30 / 8 per s, reads 40 / 10 per s, reset 3 / 20 s. Excess gets `429` with `Retry-After`; nothing is spent. | `DENT_PREVIEW_<STRIKE\|DENSITY\|READ\|RESET>_BURST` and `_PER_SEC` (`BURST=0` turns a limit off) |
| Client identity behind a reverse proxy | Keyed on the socket peer by default so a forged `X-Forwarded-For` cannot dodge limits. Behind a trusted reverse proxy (Render, and historically Railway) set `DENT_TRUST_PROXY=1` to key on the last forwarded hop. | `DENT_TRUST_PROXY` |
| Request size | Strike bodies are capped at 4 KB, reset at 1 KB (`413`). | |
| Information leaks | `/api/staging/health` is a whitelisted projection (no asset path, stone or principal ids). Upstream failures return a generic 502. | |
| Shared Wall | `GET /api/staging/wall` is public and uses the read rate-limit bucket. Reset and recover stay off the proxy. | |
| Browser | CSP (the import map is allowed by hash, no `unsafe-inline` for scripts), `nosniff`, no-referrer, same-origin framing. three.js is vendored under `static/vendor/three` instead of loaded from a CDN. | |
| Staging inputs | Strike vectors must be finite and within ±1000 world units; `NaN`/`Infinity` bodies now return 422 instead of 500. Density packing is numpy-fast and cached per state version. The staging token is compared in constant time. | |

Durable end-to-end check (throwaway stone id, cleans up after itself, needs the local Postgres):

```bash
python tools/durable_e2e.py
```

It strikes through the proxy, checks the exact life ledger and idempotent replay, kills and restarts staging to prove the tip and density survive, and checks the reset policy.

`generate_mesh.py` writes:

- `static/mesh/dent_rock_genesis.glb`
- `static/mesh/asset_identity.json`
- `static/mesh/geometry_report.json`

## Display method

**Option A volume raymarch** at density ISO=120 on the frozen canonical `72³` field.
Visual appearance must be judged against
`references/current-rock-reference.png` / `modeling/current_rock/`, not against obsolete competing rock-design images.
**Physics genesis frozen 2026-12-12:** the canonical physics asset `dent_stone_v1.bin` is the Tripo rock 2 72³ bake (fingerprint `0deede75…4b6a13`, L0 = 1e9; manifest `FROZEN_CANONICAL_V1_TRIPO_ROCK2_BAKE`). Production cutover and `main` merge remain **not authorised**. The previous canonical (Tripo v2, `9efc8783…`) and its freeze record/tool are archived in `backend/physics/assets/archive/`; its site mesh is in `static/mesh_archive_tripo_v2/`. The site's default `/mesh` is rock 2 (density from `generate_mesh.py`, plus display-only 192³ volumes `dent_color_rgba8.bin` and `dent_normal_rgba8.bin` baked from the original 4096 Tripo albedo / normal / roughness maps; physics never reads them). Look controls via URL: `ccon`, `csat`, `ulift`, `cgamma`, `cgain`, `sharp`. `detail=1` restores the old synthetic grain overlay. Zoomed-out views restore colour contrast with a footprint-aware unsharp (`sharp=0` turns it off). Orbit zoom is limited to about `(R*1.05)/1.3` to `R*2.45`, with `R` the rock span: 30% more close-in zoom than the first clear-band clamp, and a far stop before the rock shrinks into a muddy silhouette.

**iOS look:** the iOS store loads those same display-only volumes. Colour remains
`/mesh/color_meta.json` + `/mesh/dent_color_rgba8.bin?v=<assets.color>`. Normals are
`/mesh/normal_meta.json` + `/mesh/dent_normal_rgba8.bin?v=<assets.normal>`.
`detail.png` still loads as the legacy overlay. Each 192³ volume is 28,311,552 decoded
bytes. iOS genesis bundles colour (hash `0dc9628c44eb`), normals (hash
`7467f23294cd`), and `detail.png`. Live refresh still downloads the
28,311,552-byte normal volume. Website gzip first-load figures above are
browser wire bytes, not an iOS on-device measurement.

**Authenticity rules (locked for this preview):**
- Sample the exported density volume directly — **no display-only geometry sculpt**.
- Do not invent peaks, ridges, or protrusions absent from the physical field.
- Visual material must follow the authoritative reference (charcoal / mineral character);
  material never mutates density.
- `?mode=geometry` renders limestone-neutral inspection shading for shape review.

**Deliberate exception: visible strike dents (product decision, display-only).** A real carve is
tiny next to the 72³ voxel size (one Chisel strike removes about 1e-3 of the 0-240 density scale,
far below a pixel), so on the true density a strike is invisible. For player feedback the viewer
paints amplified dark holes with a pale "fresh stone" rim (`static/js/dents.js`, tint in `shaders.js`).

- **Live scars are server-shared hit stamps**, not a density-derived peak merge that every viewer
  recomputes identically. Staging keeps a process-local mark log (`backend/staging_marks.py`) that
  matches the client stamp rules (`sameSpot` ≈ 0.55 voxels: only a re-hit that close upgrades size
  in place; nearby hits each keep their own hole). Accepted strikes return `display_marks`; viewers
  also sync `GET /staging/marks` (preview proxy: `/api/staging/marks`). Every client paints that tip
  while the staging process is up — shared scars, not “everyone always sees the same dents because
  density alone implies them.”
- Marks live in a list the shader reads (not one mark per grid cell), so two holes in the same voxel
  cell can both draw. Tool sizes follow the Chisel / Hammer / Drill ladder; radius is capped (`rd1`,
  ~0.65 voxel). Physics density is **not** carved — nothing opens in the geometry; picking and
  `window.__dentPreview.density()` still use the true field.
- **Process-local only:** a staging restart clears the mark log until new strikes land. On **cold load**,
  if the server mark list is empty, the viewer may **peak-fallback** from `current − genesis` carve
  peaks so existing wear is still visible. That fallback is not the live shared path; restore-to-genesis
  clears the server log and the viewer syncs the empty tip (no peak fallback on reset).
- `?dents=0` turns display scars off (purely physical look).
- Tuning lives in `DENT_PARAMS`. `backend/tests/web/dents.test.mjs` and
  `backend/tests/test_staging_marks.py` pin stamp rules / shared tip behaviour;
  `tools/make_dent_fixtures.py` regenerates `backend/tests/web/fixtures/dent_carves.json`.
- Flying stone chips, dust puffs and grit are a separate 2D overlay (`static/js/strikefx.js`); they
  appear when the server confirms the strike; the shared mark tip arrives with the strike payload /
  marks sync.

`generate_mesh.py` exports:
- `static/mesh/dent_density_f32.bin` — authoritative density volume for the GPU
- `static/mesh/volume_meta.json`
- a validation Marching Cubes GLB (not the primary display path)

Requires `scikit-image` + `numpy` only for generation. Physics genesis is **frozen**; Stage 2 /
production cutover is still incomplete and not authorised by the freeze record.

Local review: `http://127.0.0.1:8080/` (and `?mode=geometry`). Review stills under `review/`.

## Egress budget

Measured with the browser's Resource Timing (wire bytes):

| | before | now |
|---|---|---|
| Cold first load | about 33 MB | about 8.9 MB |
| Reload with warm cache | about 29 MB | about 0.12 MB |
| After each strike | about 1.5 MB | chisel about 1.6 KB, hammer about 10 KB, drill about 18 KB; a refused strike adds nothing |

How: big assets under `/mesh` are gzipped once per file version and served from memory (colour volume
28.3 MB to 3.0 MB, normal/roughness volume 28.3 MB to 5.6 MB); text and the density endpoint are gzipped on the fly; the page requests the colour
and normal volumes as `?v=<content hash>` (from `/api/preview-meta` `assets`) and the server marks
those `immutable`, everything else `no-cache` (ETag revalidation, 304); the live density is fetched once
instead of static then live; the colour and normal downloads run in parallel; three.js is the minified
build. After a strike the viewer asks `GET /api/staging/delta?since=<version>&epoch=<epoch>` and
patches only the changed cells (8 bytes each: u32 volume index + f32 density; 204 = already current,
410 = fetch the full density again, which happens after a reset, a staging restart, or when the viewer
is too far behind). The strike response already carries the new life and version, so there is no
separate `/stone` call. The server builds the delta by diffing consecutive density snapshots
(`backend/staging_delta.py`), so it is identical for in-memory and durable staging. `tests/test_proxy_hardening.py` (egress section) fails if gzip, caching or the 10 MB first-load
budget regress. The budget rose from 6 MB because the original Tripo normal/roughness volume is now on the first-load path. `static/mesh_archive_tripo_v2/` and the genesis GLB are excluded from the deploy image.

Client identity for rate limits: with `DENT_TRUST_PROXY=1` the last `X-Forwarded-For` hop is used. If a CDN
such as Cloudflare sits in front, that hop is the CDN edge and every visitor would share one bucket, so
also set `DENT_CLIENT_IP_HEADER=cf-connecting-ip` (the value must parse as an IP, else the last hop is
used). Only do this when the origin accepts traffic from the CDN alone; otherwise a client can set the
header itself.

Container: `deploy/Dockerfile` compiles the Cython fast core in a separate stage (same recipe as the
Stage 1 Linux CI) and fails the build if it does not load. `--build-arg FAST_CORE=0` builds the
pure-Python fallback instead (identical results, slower strikes).

Shared rock: other people's strikes appear without a reload. A visible tab asks the same delta endpoint
every `poll_ms` (server-set in `/api/preview-meta`, default 4 s, jittered ±20 %). An unchanged check is a
204 of about 300 bytes; after 5 quiet checks in a row the interval stretches to at most 4x, and any
change snaps it back. Hidden tabs do not poll and catch up with one delta when they come back. Polls and
the viewer's own strikes are serialized, so a delta never lands on a stale volume, and a transient
error never triggers a full download. The life counter follows the `X-Dent-Life-Remaining` header.
`DENT_PREVIEW_POLL_MS` sets the interval (clamped to 1000-60000; `0` turns live updates off). Cost per
viewer is about 300 B x 15 checks/min = 4.5 KB/min while idle.

Capacity (measured with `tools/load_sim.py`, which starts its own throwaway servers and simulates viewers
that poll like `viewer.js`; one laptop running both the servers and the load generator, pure-Python
physics, in-memory staging, 2 strikes/s of Chisel):

| Viewers | Server CPU (one core = 100%) | p95 delta poll | p95 strike | Strike reaches viewers (p50 / p95) |
|---|---|---|---|---|
| 200 | 32% | 81 ms | 72 ms | 2.0 s / 4.0 s |
| 500 | 65% | 75 ms | 74 ms | 2.0 s / 4.0 s |
| about 1000 | about 100%, errors begin | seconds | seconds | not trustworthy: the test machine itself is saturated |

Two things made that possible. Viewers asking the same question within a second share one staging answer
(`_SharedReads` in `server.py`: one delta per `since`, and the full density gzipped once instead of per
viewer; any strike or reset through the proxy drops it, so nobody is answered from before their own
strike). And the rest of the cost is the proxy, not staging (about 54% vs 6% CPU at 1000 viewers), so
that is where to look first if more headroom is needed. Egress while viewers watch is set by the strike
rate and the tools used, not by viewer count alone: about 25 KB per viewer per minute at 2 Chisel strikes/s
(Hammer and Drill deltas are larger). One full density download (about 120 KB) happens per viewer on load
and after a reset. Treat these as a floor measured on a laptop, and re-run on the real host.

Fonts are self-hosted under `static/fonts/` (the same Latin woff2 files Google Fonts served, 69 KB in
total, cached immutably, preloaded). The page makes no third-party request and the CSP only allows
`'self'` for styles and fonts. A font's MIME type is registered explicitly in `server.py`, because
`nosniff` plus a wrong type makes browsers reject it.

Rendering cost: the raymarch is the heavy part, so while nobody is interacting (no drag, wheel, strike
in flight or strike effects) the viewer renders at most 30 frames per second; any interaction returns
it to the display's full rate. The pixel ratio and the look are unchanged. Hidden tabs already pause.

## Live preview (Render)

The live physical-rock website is https://dent-rock.onrender.com.

That host is the current public preview. It is **not** an authorised production
cutover. Production mode stays OFF. Snapshots stay OFF this wave. Keep current
dents; do not reset the rock.

## Railway (legacy / historical)

Railway preview deploys are **legacy**. The old Railway URLs are dead. Do not
restore Railway as the live preview.

See `RAILWAY_PREVIEW.md` for the historical Railway notes, and `Dockerfile` /
`railway.toml` in this folder for leftover Railway config only.
