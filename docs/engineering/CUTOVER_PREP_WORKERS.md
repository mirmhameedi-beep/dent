# Cutover prep — snapshot workers (infra only)

**Status:** Wave 4–5 prep/lock-in docs retained as historical contract.  
Railway is **not** the live host. Snapshots stay **OFF** this wave. Production
cutover remains **unauthorised**. Current public website:
https://dent-rock.onrender.com  
Wave 8 **removed** rock-preview Railway service `dent-snapshot-workers-prep` to free a
free-plan slot for production `dent-snapshot-workers` (see
[`CUTOVER_PROD_WORKERS.md`](./CUTOVER_PROD_WORKERS.md)). This file is **reference only** —
do not treat prep cron as production live proof. Do not restore Railway.  
Wave 7 Railway cutover notes are historical and remain **unauthorised**; see
[`PROD_CUTOVER.md`](./PROD_CUTOVER.md).  
**Not equivalent:** rock-preview ≠ production cutover.  
**Lock-in / prep flag:** `DENT_CUTOVER_AUTHORISED=false` on rock-preview workers
(truthy refused in prep). Production may set truthy only after S3 + DSN
prechecks on the deliberate flip path.

## What this prep covers

| Piece | Role |
|---|---|
| `claim-capture-upload` | Designed job loop: `pending → claimed → capturing → serializing → uploading` [(→ verify/publish → `completed`)] |
| `recover-publication` | Crash-after-upload outbox recovery (`uploading`/`verifying`/`publishing`) |
| `reconcile-schedule` | Gate 2.2.1 create/coalesce pending jobs |
| `prep-pass` | One-shot: reconcile → claim-capture-upload → recover-publication (cron exit) |
| Production env contract | `DENT_DEPLOYMENT_MODE=production` → S3 required + DSN durability lock-in |

## Local / staged CLI (non-traffic)

From `backend` with a disposable DSN and explicit storage:

```bash
# Dry-run: list claimable jobs; no DB/object mutations from claim path
set DENT_OBJECT_STORAGE=memory
set DENT_OBJECT_STORAGE_ALLOW_MEMORY=1
set DENT_STAGE21_DSN=postgresql://...
set DENT_DEPLOYMENT_MODE=prep

python -m persistence.snapshot_workers claim-capture-upload --all --dry-run \
  --asset physics/assets/dent_stone_v1.bin

# Full designed loop against disposable store (still not production traffic)
python -m persistence.snapshot_workers claim-capture-upload --all \
  --asset physics/assets/dent_stone_v1.bin

# Cron-shaped one-shot
python -m persistence.snapshot_workers prep-pass \
  --asset physics/assets/dent_stone_v1.bin
```

`--no-publish` stops after durable upload and leaves the job for `recover-publication`.

## Railway prep service (rock-preview) — historical / removed

**Service name:** `dent-snapshot-workers-prep`  
**Service id:** `5dbd0fd8-2c6d-4ab5-a6c9-29e82e35fd9e`  
**Environment:** `rock-preview` only (project Dent)  
**Image:** `deploy/workers/Dockerfile` via `deploy/workers/bundle.py`  
**Schedule:** `*/15 * * * *` (UTC), process must exit  
**Config file:** `deploy/workers/railway.toml` (reference; **new** Railway services no longer apply `railway.toml` — set Cron Schedule in the service Settings UI)

### Deploy (CLI)

```bash
railway login
railway link -p Dent -e rock-preview
railway add --service dent-snapshot-workers-prep --json
railway service link dent-snapshot-workers-prep

# Variables (service → Variables). Do NOT set these on production `dent`.
#   DENT_DEPLOYMENT_MODE=prep
#   DENT_STAGE21_DSN=${{Postgres.DATABASE_URL}}   # rock-preview Postgres
#   DENT_OBJECT_STORAGE=s3   # or memory + ALLOW_MEMORY=1 for disposable drills only
#   DENT_S3_* as required when s3
# Optional: DENT_WORKERS_DRY_RUN=1 for claim dry-run listing only

python deploy/workers/bundle.py /tmp/dent-workers-prep-bundle
railway up /tmp/dent-workers-prep-bundle --path-as-root \
  --service dent-snapshot-workers-prep --environment rock-preview --ci

# Required once (dashboard): Settings → Cron Schedule = */15 * * * *
# Then off-schedule:
railway cron run --service dent-snapshot-workers-prep --environment rock-preview --yes
railway cron list --service dent-snapshot-workers-prep --environment rock-preview
```

### Verified prep deploy (Wave 4)

- Deployment id: `d49f85c8-ce6d-406f-b8db-86e048e555b9` (SUCCESS, exited)
- Logs: `prep-pass` with `"cutover_authorised": false`, `"dry_run": true`
- rock-preview DSN durability probe: `synchronous_commit=on`, `fsync=on`, `wal_level=replica`
- Wave 4 historical: Railway production `dent` service / public URL **unchanged** (Railway is now dead; current public website is https://dent-rock.onrender.com)

### Wave 5 lock-in (no traffic flip)

| Piece | Lock-in state |
|---|---|
| Cron | Service settings `cronSchedule=*/15 * * * *` (UTC) on `dent-snapshot-workers-prep` / rock-preview — set via `serviceInstanceUpdate`, not by flipping `dent` |
| Start command | `deploy/workers/run_prep_pass.sh` persisted on the service |
| Prep vars | `DENT_DEPLOYMENT_MODE=prep`, `DENT_WORKERS_DRY_RUN=1`, `DENT_CUTOVER_AUTHORISED=false` |
| Production `dent` vars (pre-flip) | `DENT_CUTOVER_AUTHORISED=false`; see `PROD_CUTOVER.md` for Wave 7 flip vars |
| CLI probe | `python -m persistence.snapshot_workers lockin-check` / `cutover-check` (contracts + DSN durability; prep refuses truthy cutover) |

### Health / verification

- Cron run exits 0; JSON on stdout includes `"cutover_authorised": false`.
- Prep env must never share the production public domain.
- rock-preview Postgres is isolated from production `dent` / `dent-volume`.
- `railway cron list --service dent-snapshot-workers-prep --environment rock-preview` shows schedule `*/15 * * * *`.

## Production env contract (lock-in for a *future* flip)

Code: `backend/persistence/production_env.py` + `durability.py`.

When traffic flip is authorised (Wave 7+), production **must** set the contract in
[`PROD_CUTOVER.md`](./PROD_CUTOVER.md):

| Variable | Required value |
|---|---|
| `DENT_CUTOVER_AUTHORISED` | `false` until flip moment; truthy only on production after S3 + DSN prechecks (prep still refuses truthy) |
| `DENT_DEPLOYMENT_MODE` | `production` |
| `DENT_OBJECT_STORAGE` | `s3` (memory refused; `ALLOW_MEMORY` ignored; unset refused) |
| `DENT_S3_ENDPOINT_URL` / `BUCKET` / keys | valid S3-compatible (embedded MinIO or external) |
| `DENT_STAGE21_DSN` | Postgres with `synchronous_commit=on`, `fsync=on`, `wal_level` ∈ {`replica`,`logical`} |
| `DENT_STAGING_ALLOW_RESET` | unset / off |

`assert_deployment_ready` / `assert_production_dsn_durability` fail closed if not.
Prep paths still call `assert_cutover_not_authorised`.

## Still required alongside / after flip

1. Production S3 + DSN wired on live `dent` (see `PROD_CUTOVER.md`) — DSN done; live external S3/R2 still residual if embedded MinIO unavailable.
2. Deliberate URL/process cutover off SQLite MVP onto Stage-2 (`deploy/run.py`) — Wave 7 data-plane owner.
3. Workers against production DSN/object store — see [`CUTOVER_PROD_WORKERS.md`](./CUTOVER_PROD_WORKERS.md); rock-preview cron is not production cutover.
4. Concurrent same-stone p95 campaign is **PARKED**; residual remains **OPEN** / **SLO NOT MET**. Accepted remasure on trunk `091a800`: met_count 0 of 12; window min 29.893 / median 40.061 / p95 62.752 / max 143.491 ms. Historical Wave 7 AFTER (median ~16.43 ms; min ~14.50 / p95 ~17.36 / max ~17.60; met_count 3). Historical Wave 8 remasure median ~20.06 ms, met_count 1. Do not claim met; do not soften durability. Quiet one-shot &lt;15 ms is never MET. PARKED does not authorise production cutover.
