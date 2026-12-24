# Neon host-prep and live Render host

**Status:** Neon project linked. Password rotated. Local DSN names remapped.
Render is deployed at https://dent-rock.onrender.com (`dent-rock`). Public
website URL is that Render URL until a custom domain exists.

This is not production cutover. Production mode stays off. Cutover stays off.
Snapshot workers stay off this wave. Keep current dents; do not reset the rock.

Railway dump restore is not the path. Do not restore Railway. Do not create
Render Postgres.

Recreate steps for the Render web service:
[RENDER_HOST.md](RENDER_HOST.md). Blueprint: `deploy/render.yaml`.

## Linked Neon project

| Field | Value |
|---|---|
| Org | `org-broad-art-17756740` |
| Project id | `broad-field-21485400` |
| Name | One Billion Dents |
| Region | `aws-us-east-1` |
| Branch | `production` |
| Plan | Free |
| Postgres | 18 |
| Services | Postgres only. Do not enable Better Auth, Functions, Object storage, AI Gateway, or Realtime. |

## Local and Render env names

Map the Neon DSN into these names (values never belong in git, PRs, docs, or
chat):

- `DENT_STAGE21_DSN`
- `DENT_STAGING_DSN`

`.env` and `.env.*` are gitignored. Do not commit them.

DSN values come from the gitignored local `.env` or the Neon console. The Neon
password has been rotated; older local copies are stale. Remap names after a
rotation. Never paste the new password into git or chat.

On Render, the same two names are dashboard secrets. The Blueprint marks them
`sync: false` so recreate prompts for values instead of storing them.

Non-secret Render names for this wave: `DENT_DEPLOYMENT_MODE=development`,
`DENT_CUTOVER_AUTHORISED=false`, `DENT_S3_EMBEDDED=0`, `DENT_TRUST_PROXY=1`.
Leave `DENT_STAGING_ALLOW_RESET` unset.

## Durability (fail-closed, PASS on Neon)

Product path `SHOW` values (never `SET` to chase a pass):

- `synchronous_commit=on`
- `fsync=off`
- `wal_level=replica`
- `synchronous_standby_names=walproposer`

Neon documents `fsync=off` and `synchronous_standby_names='walproposer'` as
platform settings: compute streams WAL to safekeepers instead of local fsync.
`fsync=off` without walproposer fails closed. Dent does not weaken
`synchronous_commit` or `wal_level`.

## Free-tier limits (honest)

### Neon Free

Per [Neon plans](https://neon.com/docs/introduction/plans):

- 100 CU-hours/project/month; autoscale up to 2 CU
- Scale to zero after 5 minutes; cannot disable on Free
- 1 GB Postgres storage/project
- 5 GB public egress/project/month
- History window 6 hours
- No uptime SLA

### Render Free

The live web service is on Render Free. It spins down after idle time, uses an
ephemeral filesystem, and has no production SLA. Details:
[RENDER_HOST.md](RENDER_HOST.md).

These Free/Hobby limits are not production capacity.

## This machine: Neon DNS

This machine’s ISP DNS may fail to resolve Neon compute hostnames. Local
Postgres clients may need a public DNS resolver and `PGHOSTADDR` for the
resolved address. Keep resolved addresses and DSN values out of git, docs, and
chat.

## Still blocked / not this wave

- Production mode off. Cutover off. Snapshots off.
- Concurrent same-stone p95 &lt; 15 ms campaign is **PARKED**.
  Residual remains **OPEN** / **SLO NOT MET** until a 12-run window (N=200 /
  8 workers / warm pool) is honestly MET. Accepted remasure on trunk `091a800`:
  met_count 0 of 12; window min 29.893 / median 40.061 / p95 62.752 /
  max 143.491 ms. Historical Wave 7 AFTER: min ~14.50 / median ~16.43 /
  p95 ~17.36 / max ~17.60 ms, met_count 3. Historical Wave 8 remasure:
  min ~14.94 / median ~20.06 / p95 ~24.04 / max ~39.34 ms, met_count 1.
  Do not claim MET. Quiet one-shot &lt;15 ms is never MET.
  Host-prep does not chase this residual. PARKED does **not** authorise
  production cutover.
- Windows-to-Neon **partial** sequential p95 on throwaway database
  `dent_slo_seq_p95`: chisel **1732.655** / hammer **1726.498** / drill
  **1733.203 ms**. None under 15 ms. Partial. It does **not** replace a
  Render-host measurement.
- Render-host sequential p95 stays **OPEN** / **NOT MEASURED**. `dent-rock`
  is Free. Free has no dashboard shell, SSH, or one-off jobs. Do not
  upgrade. Do not invent a host measurement.
- Full CI remains required, including `launch-slo` and durability. CI
  `launch-slo` remains the local-Postgres hard gate. Do not skip, soften
  15 ms, sample sizes, or durability.
- Custom domain is not in place; use the Render URL.
