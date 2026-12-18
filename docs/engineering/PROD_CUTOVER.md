# Production cutover (Wave 7) — data plane + traffic flip

**Status:** Wave 7 authorises a deliberate production traffic flip after
prechecks. Concurrent same-stone p95 &lt; 15 ms remains **PARKED / OPEN**
(~18.7 ms median under load) and is **not** claimed met.

**Not equivalent:** `rock-preview` / `dent-rock` ≠ production cutover.

## Before / after

| | Before (SQLite MVP) | After (Stage-2 physical rock) |
|---|---|---|
| Public URL | `https://dent-production-eecd0f14.up.railway.app` | same URL |
| Process | `uvicorn main:app` (Nixpacks `/backend`) | `deploy/run.py` (Dockerfile: staging + proxy [+ embedded MinIO]) |
| DB | `DENT_DB=/data/dent.db` (SQLite volume) | `DENT_STAGING_DSN` / `DENT_STAGE21_DSN` → production Postgres |
| Object store | n/a | `DENT_OBJECT_STORAGE=s3` (external S3/R2/Railway bucket with `DENT_S3_EMBEDDED=0`; optional embedded MinIO only via `DENT_S3_EMBEDDED=1`) |
| Flag | `DENT_CUTOVER_AUTHORISED=false` | `true` only after prechecks |

## Prechecks (must be green)

1. Production Postgres durability: `synchronous_commit=on`, `fsync=on`,
   `wal_level` ∈ {`replica`,`logical`} (probed via tunnel/`cutover-check`).
2. `DENT_OBJECT_STORAGE=s3` + reachable endpoint/bucket/keys. Prefer external
   Railway bucket / R2 / S3 with `DENT_S3_EMBEDDED=0` (loopback
   `127.0.0.1`/`localhost` is refused). Embedded MinIO only when
   `DENT_S3_EMBEDDED=1` and the MinIO binary is in the image.
3. `python -m persistence.snapshot_workers cutover-check` (or `lockin-check`)
   exits 0 with contracts satisfied.
4. Migrations apply on boot (`staging_api` durable path).
5. HTTP smoke on the public URL after deploy: `/api/preview-meta` → 200,
   fingerprint matches frozen canonical, strikes enabled.

## Railway variables (production `dent`)

```text
DENT_DEPLOYMENT_MODE=production
DENT_CUTOVER_AUTHORISED=false          # flip to true only at cutover moment
DENT_STAGING_DSN=${{Postgres-anLs.DATABASE_URL}}
DENT_STAGE21_DSN=${{Postgres-anLs.DATABASE_URL}}
DENT_OBJECT_STORAGE=s3
DENT_S3_EMBEDDED=0
# Railway bucket (preferred Wave 8) — use variable references, not pasted secrets:
# DENT_S3_ENDPOINT_URL=${{dent-snapshots.ENDPOINT}}   # e.g. https://t3.storageapi.dev
# DENT_S3_BUCKET=${{dent-snapshots.BUCKET}}           # e.g. dent-snapshots-<hash>
# DENT_S3_ACCESS_KEY_ID=${{dent-snapshots.ACCESS_KEY_ID}}
# DENT_S3_SECRET_ACCESS_KEY=${{dent-snapshots.SECRET_ACCESS_KEY}}
# DENT_S3_REGION=${{dent-snapshots.REGION}}           # e.g. iad / auto
# DENT_S3_ADDRESSING_STYLE=virtual
# Or external R2/S3:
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


## Flip procedure

1. Land code PR (CI green). Parent serializes merge to `vibe/dent-mvp-a7e03e`.
2. Ensure production Postgres (`Postgres-anLs`) is healthy; durability probe green.
3. Set production `dent` variables above with `DENT_CUTOVER_AUTHORISED=false`
   (`railway variable set ... --skip-deploys` until ready).
4. Bundle + deploy Stage-2 image onto production `dent`:

   ```bash
   python deploy/bundle.py /tmp/dent-prod-cutover-w7
   railway up /tmp/dent-prod-cutover-w7 --path-as-root \
     --service dent --environment production --ci
   ```

5. Verify `/api/preview-meta` and proxied staging health (200 + fingerprint).
6. Set `DENT_CUTOVER_AUTHORISED=true` (redeploy/restart). Confirm health JSON
   reports `"cutover_authorised": true`, `"production": true`.
7. Critical smoke: preview loads; one strike via public API path succeeds.

## Rollback (SQLite MVP)

1. Set `DENT_CUTOVER_AUTHORISED=false`.
2. Restore production `dent` start command to SQLite MVP:

   ```text
   /bin/sh -c "exec uvicorn main:app --host 0.0.0.0 --port $PORT"
   ```

   (rootDirectory `/backend`, Nixpacks / prior GitHub deploy). Keep
   `DENT_DB=/data/dent.db` — the volume file is not deleted by Stage-2.
3. Unset or leave idle: `DENT_DEPLOYMENT_MODE`, `DENT_STAGING_DSN`,
   `DENT_STAGE21_DSN`, `DENT_OBJECT_STORAGE`, `DENT_S3_*`, `DENT_S3_EMBEDDED`.
4. Redeploy the previous SQLite image/commit; confirm
   `https://dent-production-eecd0f14.up.railway.app/` returns HTTP 200 HTML.
5. Production Postgres + `/data/minio` may remain for a later retry; they are
   unused by the SQLite path.

## Notes

- Free-plan Railway could not add Postgres until the mesh-only
  `dent-rock-preview` service was removed; full Stage-2 preview remains on
  `dent-rock` (`rock-preview` env only).
- External object store (Railway bucket / R2 / S3) is the production default:
  `DENT_S3_EMBEDDED=0` and a non-loopback endpoint. Production contracts refuse
  `127.0.0.1`/`localhost` unless embedded MinIO is explicitly enabled.
  Embedded MinIO remains an optional fallback when the binary is in the image —
  no durability knob softening.
- Concurrent launch-slo residual stays **OPEN**; do not soften
  `synchronous_commit` or launch-slo gates.
