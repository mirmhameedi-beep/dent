# Dent

One stone. One billion taps. Nobody who starts it will finish it.

Every tap anywhere in the world carves a permanent dent into a single shared stone.
The counter is global and permanent; the Wall records everyone who ever added a dent.
App Store pitch in one line: *a multi-generational group project with no purpose.*

## What this README describes

The **iOS app + `backend/main.py` SQLite sphere** path below is the **legacy prototype**
(spherical stone, SQLite dents). It is **not** the physical-rock staging preview.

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

`app/Dent/DentStore.swift` still uses the **legacy Railway sphere URL**:

```swift
enum API {
    static let baseURL = URL(string: "https://dent-production-eecd0f14.up.railway.app")!
}
```

That client talks to `/stone`, `/tap`, and `/wall` only. Leave that URL in place
until the physical-rock iOS rewrite. Do **not** point it at
https://dent-rock.onrender.com — those sphere routes 404 on Render. The Railway
host is dead for the public website; the iOS sphere client has not been rewritten.

## iOS app

Generate the Xcode project with [XcodeGen](https://github.com/yonaskolb/XcodeGen), then build
to a device or simulator:

```bash
cd app
xcodegen generate
open Dent.xcodeproj
# Cmd+U to run the unit tests
```

Features in this build:
- **Full 3D stone** (SceneKit): drag to spin it, real lighting — dents wrap the sphere and
  stay put as it rotates. Tap **anywhere on the stone** to dent wherever you touched.
- The website renders the same 3D stone on `<canvas>` with the identical math — drag to spin,
  click to dent; app and web see the same object.
- Every tap carves a dent: **server-persisted**, so the stone you see is the stone *everyone*
  sees — the newest 400 dents worldwide load from `/stone`.
- Offline-first tapping: taps always work; if the network is down they persist in a local
  queue (`UserDefaults`) and flush automatically when the backend is reachable again.
- Global counter reconciles by `max()` — it can never visibly move backwards.
- Device identity survives uninstall via Keychain, so Wall names persist.
- Rigid haptics, tap-squash animation, VoiceOver labels, pull-to-refresh Wall.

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
