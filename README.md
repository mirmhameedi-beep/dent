# Dent

One stone. One billion taps. Nobody who starts it will finish it.

Every tap anywhere in the world carves a permanent dent into a single shared stone.
The counter is global and permanent; the Wall records everyone who ever added a dent.
App Store pitch in one line: *a multi-generational group project with no purpose.*

## What this README describes

The **iOS store** now talks to the physical-rock preview host. `backend/main.py`
is the **legacy SQLite sphere** prototype and is **not** the physical-rock staging preview.

The **physical rock** (72³ density asset, raymarch viewer, staging strikes) lives under
`web-preview/`. The **current public website** is
https://dent-rock.onrender.com. Physics genesis for that asset is
**founder-frozen** (Tripo rock 2, 2026-12-12; see
`backend/physics/assets/ASSET_FREEZE_RECORD.json`), but **production cutover and `main`
merge are still not authorised**. The live Render website is the physical-rock
preview, not a completed production cutover. See `web-preview/README.md`.

Railway hosts (`dent-production-eecd0f14.up.railway.app` and
`dent-rock-rock-preview.up.railway.app`) are **legacy / dead**. Do not restore
Railway. Production mode stays OFF. Snapshots stay OFF this wave. Keep current
dents; do not reset the rock.

## Repo layout

```
app/          SwiftUI iOS app (iOS 17+, XcodeGen project, unit tests included)
backend/      FastAPI: legacy SQLite sphere prototype (`main.py`) + physics / staging
web-preview/  Physical-rock browser preview (staging only; not production cutover)
```

## ⚠️ Before running the app

The iOS store talks to the **physical-rock preview** at
https://dent-rock.onrender.com (`/api/preview-meta`, `/api/staging/*`, `/mesh/*`).
The shared Wall is `GET /api/staging/wall` on that host. Sphere routes `/stone`,
`/tap`, and `/wall` are not used. This is the staging preview host, **not** a
production cutover. Keep current dents; do not reset the rock.

Render Free can sleep for about 15 minutes and take about a minute to wake.
The client uses generous timeouts (90s request / 180s resource) so a wake delay
is retried rather than treated as a permanent outage.

## iOS app

Generate the Xcode project with [XcodeGen](https://github.com/yonaskolb/XcodeGen), then build
to a device or simulator:

```bash
cd app
xcodegen generate
open Dent.xcodeproj
# Cmd+U to run the unit tests
```

Features:
- Physical-rock client for https://dent-rock.onrender.com: live 72³ density,
  Option A ISO 120 volume raymarch, display-only colour and normal/roughness volumes,
  serialized delta sync, shared marks, and `POST /api/staging/strike_aim`.
- iOS look: the store loads the same display-only 192³ PBR volumes as the website.
  `GET /api/preview-meta` supplies `assets.color`, `assets.normal`, and `assets.detail`.
  Colour stays `GET /mesh/color_meta.json` then
  `GET /mesh/dent_color_rgba8.bin?v=<color hash>`. Normals are
  `GET /mesh/normal_meta.json` then `GET /mesh/dent_normal_rgba8.bin?v=<normal hash>`.
  `detail.png` still loads as the website legacy overlay when normals are missing.
  Live repo hashes for those files are colour `0dc9628c44eb`, normal `7467f23294cd`,
  detail `b0090f25cc06`. Each 192³ RGBA8 volume is **28,311,552** decoded bytes
  (`normal_meta.json` / `color_meta.json` `grid_l` 192, `byte_length` 28311552).
  A volume is only swapped in when its exact byte length and the published SHA-256 prefix
  (at least 12 hex characters) both match; `detail.png` has no published length, so its hash
  alone decides. Missing or wrong bytes keep the current look and do not blank density.
  Taps stay blocked until live density is ready.
- Launch bytes: the app bundles colour (`dent_color_rgba8.bin`, 28,311,552 bytes, hash
  `0dc9628c44eb`), normals (`dent_normal_rgba8.bin`, 28,311,552 bytes, hash `7467f23294cd`),
  and `detail.png` (844,573 bytes). When `preview-meta` publishes those hashes, launch
  downloads **0** display-volume bytes (it was 57,467,677 decoded bytes). A different hash
  downloads that one volume once. If `preview-meta` publishes no hash there is nothing to
  verify against, so nothing is downloaded and the bundled volumes stay. This README does
  not claim an iOS gzip wire measurement or an on-device phone look pass.
- Density is `r32Float`. A12-A16 GPUs cannot filter 32-bit float textures, so the renderer
  checks `supports32BitFloatFiltering` and otherwise interpolates from eight exact reads in
  the shader. Both paths draw the same trilinear ISO 120 surface. The tap picker reads the
  nearest voxel on the same voxel centres, exactly as the website does, so near the
  silhouette a tap can land up to about one voxel outside the drawn edge.
- The stone is the frozen physical rock, not a SceneKit sphere. Density is the
  geometry source. Display scars do not mutate density.
- Tap picking uses a camera ray against ISO 120, then sends that same
  `origin_world` / `dir_world` with the strike. A miss does not strike.
- Life is `life_remaining` / `L0` from the server. Pending strikes never spend
  life or paint a scar until the payload says `applied`.
- Every strike persists `client_strike_uuid` and the original aim
  (`u,v,w`, `tool_k`, `origin_world`, `dir_world`) before submit. A later camera
  pose cannot rewrite a queued ray. Idempotent replay does not spend a second dent.
- Offline queue, 429 backoff, 422 reject, and completed-stone stop stay in place.
- Tools: Chisel `1` (default), Hammer `100`, Drill `1000`.
- Device identity still survives uninstall via Keychain. That Keychain
  `DeviceID` is sent as `contributor_id` on every `POST /api/staging/strike_aim`.
  Queued strikes persist the same `contributor_id` and `client_strike_uuid`.
- The shared Wall lives on the physical-rock host
  https://dent-rock.onrender.com via `GET /api/staging/wall`. The Wall tab
  lists public contributor ids (`public_id`), strike/dent counts, and last
  contribution time. If earlier dents have no contributor identity, the Wall
  says so. It does not invent names and does not call the legacy SQLite `/wall`.
  Bundled genesis density may still draw the rock, but taps stay blocked until
  live density is ready. Unit tests mock the API and never POST `strike_aim` to
  production.

Production cutover is not authorised. Free Render + Neon Free is preview capacity.

## Backend

```bash
cd backend
pip install -r requirements.txt
uvicorn main:app --host 0.0.0.0 --port 8000
```

SQLite in WAL mode with a 5s busy timeout (`DENT_DB` env var to relocate the file). Endpoints:

| Method | Path     | Purpose                                        |
|--------|----------|------------------------------------------------|
| GET    | `/`      | live public counter website (the web can tap too) |
| GET    | `/stone` | `{total, target, remaining, dents[<=400]}`     |
| POST   | `/tap`   | validated tap → dent row + counter, `429` over limit |
| GET    | `/wall`  | top tappers, `?limit=50`                       |

Rate limiting is a per-IP **and** per-device sliding window, `DENT_TAPS_PER_SECOND` taps/sec
per key (default 12). It is in-memory and per-process: run a single worker behind a proxy, or
swap `allow()` for Redis before scaling past one box.

Tests: `pytest backend` (9 tests — counter integrity, dent persistence, wall ranking,
validation, rate limiting, docs-off, site serving).

## Deploying

The **legacy SQLite sphere** prototype can run on a container host — one process
serves the API, the SQLite store, and the sphere website. That path is not the
live public product. The live physical-rock website is
https://dent-rock.onrender.com. Railway is not the live host. Production cutover
is not authorised.

For launch-scale traffic on `/tap`, front it with Redis `INCR`
and flush batches; the SQLite fallback here is deliberately simple for a first deploy.

## CI

`.github/workflows/ci.yml` runs the backend suite on Linux and the app's unit tests on a
macOS runner (`xcodegen generate` + `xcodebuild test` against the iPhone 16 Simulator).
The app job also renders the rock offscreen through the production Metal pipeline and uploads
the frames and measurements as the `ios-render-frames` artifact. Simulator frames are for
review; they are not a phone pass.
