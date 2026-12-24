# Production snapshot workers (Wave 8) — historical / legacy

**Current status:** Snapshots stay **OFF** this wave. Railway is **not** the live
host. Do not restore Railway. Production cutover remains **unauthorised**.
Current public website: https://dent-rock.onrender.com

**Historical status (Wave 8, past):** production cron `dent-snapshot-workers` was
recorded live on Railway DSN + external object store. Those notes below are
past evidence only.  
**Historical owns:** Railway cron `dent-snapshot-workers` in environment `production`.  
**Does not own:** public URL / DNS flip.  
**Not equivalent:** rock-preview `dent-snapshot-workers-prep` (removed in Wave 8 to free the Railway slot) ≠ production workers.

## Wave 8 evidence (2026-12-18 UTC)

| Item | Evidence |
|---|---|
| Slot free | Deleted rock-preview `dent-snapshot-workers-prep` (prep/dry-run only); re-add of prod workers succeeded |
| Service | `dent-snapshot-workers` in `production` (id `36a78735-0619-49ee-b961-2bbfbb834ebc`) |
| Cron | `*/15 * * * *` via `serviceInstanceUpdate`; `railway cron run` → EXITED ~10s |
| Live pass | Logs: `command="prod-pass" … dry_run=false live=true ok=true url_flip=false` |
| Pipeline | `reconcile-schedule` → `claim-capture-upload` (`final_status=completed`, `publish_status=published`) → `recover-publication` |
| Durability | Same pass: `synchronous_commit=on`, `fsync=on`, `wal_level=replica` |
| Object store | Mirrors production `dent` via `${{dent.DENT_S3_*}}` (external HTTPS host, not localhost MinIO) |
| URL flip | Workers: no public domain; `DENT_CUTOVER_AUTHORISED=false` on this service; dent domain list untouched by this partition |

## Cleared Wave 7 blockers

| Former blocker | Resolution |
|---|---|
| Free-plan resource limit | Freed non-critical rock-preview prep cron slot; `railway add --service dent-snapshot-workers` succeeded |
| Dedicated prod worker service | Created + deployed (`bundle.py --prod` / `railway up … --ci`) |
| Data plane | Production `dent` DSN + external S3 (Subagent A); workers reference same contract |

## Service

| Field | Value |
|---|---|
| Service name | `dent-snapshot-workers` |
| Environment | `production` (project Dent) |
| Image | `deploy/workers/Dockerfile` via `deploy/workers/bundle.py --prod` |
| Start command | `deploy/workers/run_prod_pass.sh` |
| Schedule | `*/15 * * * *` (UTC); process must exit |
| Config file | `deploy/workers/railway.prod.toml` (reference; set Cron Schedule via `serviceInstanceUpdate` if CaC ignored) |

## Env contract (production workers)

| Variable | Required value |
|---|---|
| `DENT_DEPLOYMENT_MODE` | `production` |
| `DENT_STAGE21_DSN` | `${{Postgres-anLs.DATABASE_URL}}` (same durable data plane as `dent`) |
| `DENT_OBJECT_STORAGE` | `s3` |
| `DENT_S3_*` | Prefer `${{dent.DENT_S3_*}}` so workers track A's store without re-copying secrets |
| `DENT_CUTOVER_AUTHORISED` | `false` on **this** service (workers do not flip URL) |
| `DENT_WORKERS_DRY_RUN` | unset / `0` for **live**; `1` only while staging |
| `DENT_WORKERS_AWAIT_DATA_PLANE` | unset when live; `1` only while Postgres/S3 not ready |

Durability fail-closed: `synchronous_commit=on`, `fsync=on`, `wal_level` ∈ {`replica`,`logical`} via `assert_deployment_ready`.

## Deploy

```bash
railway link -p Dent -e production
railway add --service dent-snapshot-workers --json
# Variables: see table above.
# Do not set public domain / DNS on this cron service.

python deploy/workers/bundle.py /tmp/dent-workers-prod-bundle --prod
railway up /tmp/dent-workers-prod-bundle --path-as-root \
  --service dent-snapshot-workers --environment production --ci

# Cron schedule once (UI or serviceInstanceUpdate): */15 * * * *
railway cron run --service dent-snapshot-workers --environment production --yes
railway cron list --service dent-snapshot-workers --environment production
```

## Live vs staged

- **Live:** `DENT_WORKERS_AWAIT_DATA_PLANE` unset, `DENT_WORKERS_DRY_RUN` unset/0, S3+DSN set → stdout `"command":"prod-pass","live":true,"dry_run":false,"url_flip":false`.
- **Staged / blocked on A:** `DENT_WORKERS_AWAIT_DATA_PLANE=1` → exit 2 with `"blocked":"awaiting_data_plane"` (honest; not a green live claim).
- **Dry-run listing only:** `DENT_WORKERS_DRY_RUN=1` → `"live":false`; do not report as live pipeline.

## Coordination with Subagent A

1. A wires production Postgres + S3 on the `dent` data plane and flips traffic when ready.
2. B points `dent-snapshot-workers` at the same DSN/S3 (Railway refs), clears await/dry-run, verifies cron live.
3. B never changes `dent` public URL / custom domain.

## Verify checklist

- [x] Cron service exists in `production` (not only rock-preview).
- [x] Latest cron run: `live:true`, `dry_run:false`, `url_flip:false`.
- [x] Jobs progress (`pending` → … → `completed`) with published object key.
- [x] Durability probe still fails closed (no softening) — reported in prod-pass JSON.
- [x] Public `dent` URL flip untouched by this service.

## CI note (Wave 8)

`launch-slo` remains a hard gate (no soften/skip). Concurrent p95 campaign is **PARKED**; residual stays **OPEN** / **SLO NOT MET** (accepted `091a800` remasure median 40.061 ms, met_count 0; historical Wave 7 AFTER median ~16.43 ms, met_count 3; historical Wave 8 remasure median ~20.06 ms, met_count 1) and is not chased here. PARKED does not authorise production cutover.
