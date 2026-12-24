# Production cutover — not authorised

**Status:** Production cutover is **not authorised**. Production mode stays **OFF**.
Snapshots stay **OFF** this wave. Do not treat this file as a completed flip.

**Current public website:** `https://dent-rock.onrender.com`

**Railway:** legacy / dead. The old Railway hosts
(`dent-production-eecd0f14.up.railway.app` and
`dent-rock-rock-preview.up.railway.app`) are not the live product URL.
Do not restore Railway. Do not reset the rock. Keep current dents.

Concurrent same-stone p95 &lt; 15 ms campaign is **PARKED**. Residual
status remains **OPEN** / **SLO NOT MET** and is **not** claimed met.
Accepted remasure on trunk `091a800` (Windows host, loopback
`dent_concurrent_test`, N=200 / 8 workers / warm pool / chisel / 12 runs):
met_count 0 of 12; window min 29.893 / median 40.061 / p95 62.752 /
max 143.491 ms. Historical Wave 7 AFTER: min ~14.50 / median ~16.43 /
p95 ~17.36 / max ~17.60 ms, met_count 3. Historical Wave 8 remasure:
min ~14.94 / median ~20.06 / p95 ~24.04 / max ~39.34 ms, met_count 1.
Quiet one-shot &lt;15 ms is never MET. MET still requires every run in a
12-run window under 15 ms. PARKED does **not** authorise production cutover.

**Sequential committed-strike p95:** CI `launch-slo` remains the
local-Postgres hard gate. Do not soften 15 ms, sample sizes, or durability.
Windows-to-Neon **partial** evidence on throwaway database
`dent_slo_seq_p95` (full samples, `synchronous_commit=on`): chisel
**1732.655** / hammer **1726.498** / drill **1733.203 ms**. None under
15 ms. Partial. It does **not** replace a Render-host measurement.
Render-host sequential p95 stays **OPEN** / **NOT MEASURED**. `dent-rock`
is Free. Free has no dashboard shell, SSH, or one-off jobs. Do not
upgrade. Do not invent a host measurement.

**Not equivalent:** a Render preview URL, a historical Railway `dent` service,
or `rock-preview` / `dent-rock` ≠ authorised production cutover.

## Current public host

| | Now (live website) | After a future authorised cutover |
|---|---|---|
| Public URL | `https://dent-rock.onrender.com` | Only after founder authorisation; do not invent a completed cutover |
| Host | Render (physical-rock preview) | Unauthorised |
| Production mode | OFF | `DENT_DEPLOYMENT_MODE=production` only after authorisation |
| Snapshots | OFF this wave | Not this wave |
| Railway | Dead / legacy | Do not restore |
| Flag | `DENT_CUTOVER_AUTHORISED=false` | `true` only after prechecks and founder approval |

## Legacy Railway (dead)

Historical Wave 7 notes below describe a Railway `dent` SQLite MVP and a planned
flip onto the same Railway URL. Those URLs are no longer live. Keep the notes as
**past/legacy** procedure only.

| | Before (legacy SQLite MVP on Railway) | Intended after (Stage-2 physical rock) |
|---|---|---|
| Public URL (legacy, dead) | `https://dent-production-eecd0f14.up.railway.app` | same Railway URL was the plan; that host is dead |
| Process | `uvicorn main:app` (Nixpacks `/backend`) | `deploy/run.py` (Dockerfile: staging + proxy [+ embedded MinIO]) |
| DB | `DENT_DB=/data/dent.db` (SQLite volume) | `DENT_STAGING_DSN` / `DENT_STAGE21_DSN` → production Postgres |
| Object store | n/a | `DENT_OBJECT_STORAGE=s3` (external S3/R2 with `DENT_S3_EMBEDDED=0`; optional embedded MinIO only via `DENT_S3_EMBEDDED=1`) |
| Flag | `DENT_CUTOVER_AUTHORISED=false` | `true` only after prechecks **and** founder authorisation |

## Prechecks (must be green — cutover still unauthorised)

1. Production Postgres durability: `synchronous_commit=on`, `fsync=on`,
   `wal_level` ∈ {`replica`,`logical`} (probed via tunnel/`cutover-check`).
   Neon fail-closed profile is documented in `NEON_HOSTPREP.md`; this file does
   not authorise a cutover.
2. `DENT_OBJECT_STORAGE=s3` + reachable endpoint/bucket/keys. Prefer external
   R2 / S3 with `DENT_S3_EMBEDDED=0` (loopback `127.0.0.1`/`localhost` is
   refused). Embedded MinIO only when `DENT_S3_EMBEDDED=1` and the MinIO binary
   is in the image.
3. `python -m persistence.snapshot_workers cutover-check` (or `lockin-check`)
   exits 0 with contracts satisfied.
4. Migrations apply on boot (`staging_api` durable path).
5. HTTP smoke on the public URL after deploy: `/api/preview-meta` → 200,
   fingerprint matches frozen canonical, strikes enabled.

## Historical Railway variables (production `dent`) — not current

These names are leftover Wave 7 Railway notes. Railway is not the live host.
Do not paste secrets or DSNs into git.

```text
DENT_DEPLOYMENT_MODE=production
DENT_CUTOVER_AUTHORISED=false          # stay false; cutover is not authorised
DENT_STAGING_DSN=<production Postgres DSN — never commit the value>
DENT_STAGE21_DSN=<production Postgres DSN — never commit the value>
DENT_OBJECT_STORAGE=s3
DENT_S3_EMBEDDED=0
# External R2/S3:
# DENT_S3_ENDPOINT_URL=https://<account>.r2.cloudflarestorage.com
# DENT_S3_BUCKET=dent-snapshots
# DENT_S3_ACCESS_KEY_ID=<secret>
# DENT_S3_SECRET_ACCESS_KEY=<secret>
# DENT_S3_REGION=auto
# DENT_S3_ADDRESSING_STYLE=path
# Optional embedded MinIO (requires minio binary in image / DENT_MINIO_BIN):
# DENT_S3_EMBEDDED=1
# DENT_S3_ENDPOINT_URL=http://127.0.0.1:9000
# DENT_S3_DATA_DIR=/data/minio
# Keep DENT_DB=/data/dent.db untouched for SQLite rollback
# DENT_STAGING_ALLOW_RESET must stay unset/off
```


## Flip procedure (unauthorised — do not run)

1. Land code PR (CI green). Parent serializes merge to `vibe/dent-mvp-a7e03e`.
   Before launch, also measure committed-strike p95 &lt; 15 ms for chisel, hammer
   and drill on production-like storage: the same Postgres provider, plan and
   region as production, called from the production app host, with
   `synchronous_commit=on` and full sample sizes. Use a separate database, never
   the live rock. A green CI `launch-slo` does not replace this.
   Windows-to-Neon partial evidence is recorded above and does **not**
   replace a Render-host measurement. Render-host sequential p95 stays
   **OPEN** / **NOT MEASURED** because `dent-rock` is Free and Free has
   no dashboard shell, SSH, or one-off jobs. Do not upgrade. Do not
   invent a host measurement.
2. Founder authorisation is still required. This document does not grant it.
3. Keep `DENT_CUTOVER_AUTHORISED=false` and production mode OFF until that
   authorisation exists.
4. Do not restore Railway. Do not point the public website back at the dead
   Railway URLs.
5. After a future authorised deploy, verify `/api/preview-meta` and proxied
   staging health (200 + fingerprint).
6. Set `DENT_CUTOVER_AUTHORISED=true` only at an authorised flip moment.
7. Critical smoke: preview loads; one strike via public API path succeeds.
   Do not reset the rock; keep current dents.

Historical Wave 7 Railway deploy (legacy only; do not execute to restore Railway):

```bash
python deploy/bundle.py /tmp/dent-prod-cutover-w7
railway up /tmp/dent-prod-cutover-w7 --path-as-root \
  --service dent --environment production --ci
```

## Rollback notes (legacy Railway SQLite MVP)

These steps are historical. The Railway URL is dead. Do not use them to restore
Railway as the live host.

1. Set `DENT_CUTOVER_AUTHORISED=false`.
2. Historical SQLite MVP start command on Railway `dent`:

   ```text
   /bin/sh -c "exec uvicorn main:app --host 0.0.0.0 --port $PORT"
   ```

   (rootDirectory `/backend`, Nixpacks / prior GitHub deploy). Keep
   `DENT_DB=/data/dent.db` — the volume file is not deleted by Stage-2.
3. Unset or leave idle: `DENT_DEPLOYMENT_MODE`, `DENT_STAGING_DSN`,
   `DENT_STAGE21_DSN`, `DENT_OBJECT_STORAGE`, `DENT_S3_*`, `DENT_S3_EMBEDDED`.
4. The legacy Railway URL
   `https://dent-production-eecd0f14.up.railway.app/` is dead. Do not treat
   HTTP 200 on that host as a current health check.
5. Production Postgres + `/data/minio` may remain for a later retry; they are
   unused by the SQLite path.

## Notes

- Free-plan Railway historically could not add Postgres until the mesh-only
  `dent-rock-preview` service was removed; full Stage-2 preview later moved off
  Railway. Those Railway preview URLs are dead.
- External object store (R2 / S3) is the production default:
  `DENT_S3_EMBEDDED=0` and a non-loopback endpoint. Production contracts refuse
  `127.0.0.1`/`localhost` unless embedded MinIO is explicitly enabled.
  Embedded MinIO remains an optional fallback when the binary is in the image —
  no durability knob softening.
- Concurrent launch-slo residual stays **OPEN** / **SLO NOT MET** (campaign
  **PARKED**); do not soften `synchronous_commit` or launch-slo gates.
  Documented-only; not a hard assert. Quiet one-shot &lt;15 ms is never MET.
  PARKED does **not** authorise production cutover.
- Sequential Render-host p95 stays **OPEN** / **NOT MEASURED**. CI
  `launch-slo` remains the local-Postgres hard gate. Windows-to-Neon
  numbers above are partial and do not replace a Render-host measurement.
- Production mode stays OFF. Snapshots stay OFF this wave. Cutover remains
  unauthorised.
