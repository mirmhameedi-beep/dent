# Production snapshot workers (Wave 7)

**Status:** Wave 7 — traffic cutover authorised; this document covers **workers only**.  
**Owns:** Railway cron `dent-snapshot-workers` in environment `production`, live claim→capture→upload.  
**Does not own:** public URL / DNS flip (Subagent A / parent).  
**Not equivalent:** rock-preview `dent-snapshot-workers-prep` ≠ production workers.

## Wave 7 blockers (honest)

| Blocker | Evidence | Unblock |
|---|---|---|
| Railway free-plan resource limit | `railway add --service dent-snapshot-workers` → `Free plan resource provision limit exceeded` (re-tried after A added `Postgres-anLs`) | Parent upgrades Railway plan or frees a service slot, then re-run add + deploy |
| Prod `dent` deploy health (Subagent A) | After A wired `DENT_STAGE21_DSN` + `DENT_OBJECT_STORAGE=s3` (+ embedded MinIO vars), production `dent` latest deploy status **FAILED** / stopped | A restores healthy production `dent` deploy; then B can attach workers to the same DSN/S3 |
| Dedicated prod worker service | Not created (blocked by free-plan limit above) | Same as row 1 |

**Data-plane vars on `dent` (Wave 7 progress by A):** `DENT_DEPLOYMENT_MODE=production`, `DENT_STAGE21_DSN`, `DENT_OBJECT_STORAGE=s3`, `DENT_S3_*` present; `DENT_CUTOVER_AUTHORISED` still `false` on last check. Workers still cannot go live without a cron service slot + healthy target.

Until the free-plan + healthy-dent blockers clear: stage with `DENT_WORKERS_AWAIT_DATA_PLANE=1` (exit 2, no mutations). Do **not** claim live prod pipeline green.

## Service

| Field | Value |
|---|---|
| Service name | `dent-snapshot-workers` |
| Environment | `production` (project Dent) |
| Image | `deploy/workers/Dockerfile` via `deploy/workers/bundle.py --prod` |
| Start command | `deploy/workers/run_prod_pass.sh` |
| Schedule | `*/15 * * * *` (UTC); process must exit |
| Config file | `deploy/workers/railway.prod.toml` (reference; set Cron Schedule in UI / service settings if CaC ignored) |

## Env contract (production workers)

| Variable | Required value |
|---|---|
| `DENT_DEPLOYMENT_MODE` | `production` |
| `DENT_STAGE21_DSN` | Production Postgres (same durable data plane as `dent` after A wires it) |
| `DENT_OBJECT_STORAGE` | `s3` |
| `DENT_S3_*` | endpoint / bucket / keys for prod object store |
| `DENT_CUTOVER_AUTHORISED` | `false` on **this** service (workers do not flip URL) |
| `DENT_WORKERS_DRY_RUN` | unset / `0` for **live**; `1` only while staging |
| `DENT_WORKERS_AWAIT_DATA_PLANE` | `1` while Subagent A Postgres/S3 not ready (exit 2, no mutations); unset when live |

Durability fail-closed: `synchronous_commit=on`, `fsync=on`, `wal_level` ∈ {`replica`,`logical`} via `assert_deployment_ready`.

## Deploy

```bash
railway link -p Dent -e production
railway add --service dent-snapshot-workers --json
# Variables: see table above. Prefer ${{Postgres.DATABASE_URL}} once prod Postgres exists.
# Do not set public domain / DNS on this cron service.

python deploy/workers/bundle.py /tmp/dent-workers-prod-bundle --prod
railway up /tmp/dent-workers-prod-bundle --path-as-root \
  --service dent-snapshot-workers --environment production --ci

# Cron schedule once (UI or serviceInstanceUpdate): */15 * * * *
railway cron run --service dent-snapshot-workers --environment production --yes
railway cron list --service dent-snapshot-workers --environment production
```

## Live vs staged

- **Live:** `DENT_WORKERS_AWAIT_DATA_PLANE` unset, `DENT_WORKERS_DRY_RUN` unset/0, S3+DSN set → stdout JSON `"command":"prod-pass","live":true,"dry_run":false,"url_flip":false`.
- **Staged / blocked on A:** `DENT_WORKERS_AWAIT_DATA_PLANE=1` → exit 2 with `"blocked":"awaiting_data_plane"` (honest; not a green live claim).
- **Dry-run listing only:** `DENT_WORKERS_DRY_RUN=1` → `"live":false`; do not report as live pipeline.

## Coordination with Subagent A

1. A wires production Postgres + S3 on the `dent` data plane and flips traffic when ready.
2. B points `dent-snapshot-workers` at the same DSN/S3, clears await/dry-run, verifies cron live.
3. B never changes `dent` public URL / custom domain.

## Verify checklist

- [ ] Cron service exists in `production` (not only rock-preview).
- [ ] Latest cron run: `live:true`, `dry_run:false`, `url_flip:false`.
- [ ] Jobs progress (`pending` → … → `completed`) or idle empty pass with exit 0.
- [ ] Durability probe still fails closed (no softening).
- [ ] Public `dent` URL flip untouched by this service.
