# Render host recreate (`dent-rock`)

**Status:** Live web service at https://dent-rock.onrender.com. Public website
URL is that Render URL until a custom domain exists.

This note is the recreate path for the existing Neon-backed `dent-rock`
service. Neon project facts stay in [NEON_HOSTPREP.md](NEON_HOSTPREP.md).

Production mode stays off. Cutover stays off. Snapshot workers stay off this
wave. Do not reset the rock. Keep current dents.

Free/Hobby is not production-ready and has no SLA.

## Live service (accepted)

| Field | Value |
|---|---|
| Name | `dent-rock` |
| URL | https://dent-rock.onrender.com |
| Runtime | Docker |
| Dockerfile | `deploy/Dockerfile` |
| Docker context | repository root (`.`) |
| Region | Virginia (US East) — Blueprint value `virginia` |
| Plan | Free |
| Instances | 1 (Free cannot scale beyond one) |
| Branch | `vibe/dent-mvp-a7e03e` |
| Health check | `/api/preview-meta` |
| Auto-deploy | Off (live dashboard) |
| Database | Neon Postgres, not Render Postgres |

Do not create Render Postgres. Do not restore Railway. Do not apply the old
draft `deploy/render.yaml` that used oregon + Render Postgres.

Merging Blueprint YAML into git does **not** change the live dashboard. Do not
Auto Sync a Blueprint onto the live service unless you intend those fields to
be applied. Prefer these recreate steps over mutating a healthy live service.

## Environment names (never values)

Supply DSN **values** from the gitignored local `.env` or the Neon console.
Never put DSN values or passwords in git, PRs, chat, or these docs.

| Name | Recreate value |
|---|---|
| `DENT_STAGE21_DSN` | dashboard / Neon console only (`sync: false` in the Blueprint) |
| `DENT_STAGING_DSN` | dashboard / Neon console only (`sync: false` in the Blueprint) |
| `DENT_DEPLOYMENT_MODE` | `development` |
| `DENT_CUTOVER_AUTHORISED` | `false` |
| `DENT_S3_EMBEDDED` | `0` |
| `DENT_TRUST_PROXY` | `1` |

Leave `DENT_STAGING_ALLOW_RESET` unset. Do not set
`DENT_DEPLOYMENT_MODE=production`. Do not enable snapshot workers or Neon
Object Storage on this service this wave.

## Recreate from the Blueprint

Use this when the live web service is gone and must be rebuilt. If `dent-rock`
already exists and is healthy, do not create a second copy.

1. Confirm Neon is the existing project **One Billion Dents**
   (`broad-field-21485400`, `aws-us-east-1`). Do not create a new database on
   Render.
2. In the Render Dashboard: **New > Blueprint**. Connect
   `mirmhameedi-beep/dent`.
3. Link branch `vibe/dent-mvp-a7e03e`.
4. Set **Blueprint Path** to `deploy/render.yaml`. Render defaults to
   `render.yaml` at the repo root; that file is not this Blueprint.
5. Review the plan. It must list **one web service** named `dent-rock` and
   **no databases**.
6. When prompted, paste the Neon DSN into `DENT_STAGE21_DSN` and
   `DENT_STAGING_DSN`. The Blueprint never contains those values.
7. Deploy. Wait until `/api/preview-meta` returns HTTP 200 with
   `staging_durable` true and `reset_allowed` false.
8. Confirm Auto-Deploy is **Off**, matching the current live dashboard.

`sync: false` DSN prompts appear only on initial Blueprint creation. If you
later attach this Blueprint to an existing service, set DSN values in the
dashboard by hand.

## Recreate from the dashboard (manual)

Same live shape, without applying a Blueprint:

1. **New > Web Service**. Connect `mirmhameedi-beep/dent`.
2. Name: `dent-rock`.
3. Region: **Virginia (US East)**.
4. Branch: `vibe/dent-mvp-a7e03e`.
5. Runtime: **Docker**. Dockerfile path: `deploy/Dockerfile`. Docker context:
   `.` (repo root).
6. Instance type: **Free**. Instances: **1**.
7. Health Check Path: `/api/preview-meta`.
8. Auto-Deploy: **Off** (current live dashboard).
9. Environment: add the names in the table above. Paste DSN values from the
   Neon console or gitignored `.env`. Do not generate a Render Postgres URL.
10. Create the service. Confirm https://dent-rock.onrender.com/api/preview-meta
    (or the new `onrender.com` URL if the name `dent-rock` was unavailable).

Region cannot be changed after creation. A wrong region means recreate, not
edit.

## Free plan limits (honest)

Render Free web services, per [Render Free docs](https://render.com/docs/free):

- Spin down after 15 minutes with no inbound traffic; spin-up takes about a
  minute
- Ephemeral filesystem; local files are lost on redeploy, restart, or spin-down
- 750 Free instance hours per workspace per calendar month
- May restart at any time
- Single instance only
- Not for production; no production SLA
- No dashboard shell, SSH, or one-off jobs

Neon Free limits are in [NEON_HOSTPREP.md](NEON_HOSTPREP.md). The public rock
depends on both Free tiers.

## Sequential p95 from this host

Render-host sequential committed-strike p95 stays **OPEN** / **NOT MEASURED**.
`dent-rock` is Free. Free has no dashboard shell, SSH, or one-off jobs.
Do not upgrade. Do not invent a host measurement. Do not deploy to chase
this measurement.

Windows-to-Neon **partial** evidence on throwaway database
`dent_slo_seq_p95`: chisel **1732.655** / hammer **1726.498** / drill
**1733.203 ms**. None under 15 ms. Partial. It does **not** replace a
Render-host measurement. CI `launch-slo` remains the local-Postgres hard
gate. Do not soften 15 ms, sample sizes, or durability.

## What this host is not

- Not production cutover (`docs/engineering/PROD_CUTOVER.md` stays unauthorised)
- Not a Railway restore
- Not snapshot-worker hosting
- Not a claim that concurrent same-stone p95 &lt; 15 ms is met (campaign **PARKED**; residual **OPEN** / **SLO NOT MET**; accepted `091a800` remasure median 40.061 ms, met_count 0; historical Wave 7 AFTER median ~16.43 ms, met_count 3). PARKED does **not** authorise production cutover.
- Not a Render-host sequential p95 measurement. That claim stays **OPEN** / **NOT MEASURED**. Windows-to-Neon partial numbers do not replace it.

## Live deploy revision (honest public check)

Public JSON routes (`/api/preview-meta`, `/api/staging/health`, `/api/staging/wall`,
`/api/staging/stone`, `/api/staging/marks`) do **not** expose `git_sha`. Use indirect
signals only — never strike the live rock for measurement.

| Check | Observation |
|---|---|
| `GET /` `Last-Modified` | `2026-12-23T23:52:25Z` |
| Live revision | Live deploy remains **`c717bcd`** (`vibe/dent-mvp-a7e03e`, merge of [#49](https://github.com/mirmhameedi-beep/dent/pull/49), Manual, 51.4s). Auto-Deploy on the live dashboard is **Off**. Later docs merges, including [#52](https://github.com/mirmhameedi-beep/dent/pull/52), were not deployed. The live page loads `viewer.js?v=dent38`, and that module loads `/js/iso-pick.js?v=pick1`. |
| Current live rock (read-only) | Current live state, not the post-#49 check: `seq` 8, `state_version` 8, 8 marks, life remaining 999,997,895, fingerprint `0deede75d5069f5ef9fd7855c2a828ff04c9cc8f0850c62ea202a7cb1e4b6a13`, display hashes color `0dc9628c44eb`, normal `7467f23294cd`, detail `b0090f25cc06`. Wall: 2 contributors (`75ba51f1` 4, `5a8125f3` 2), 2 unattributed strikes. The live rock was not struck for this check. |
| Historical post-#49 deploy check | Historical check after the #49 Manual Deploy, **not** current live state. Healthy at that time: `seq` 4, `state_version` 4, 4 marks, life remaining 999,998,997, fingerprint `0deede75d5069f5ef9fd7855c2a828ff04c9cc8f0850c62ea202a7cb1e4b6a13`, display hashes color `0dc9628c44eb`, normal `7467f23294cd`, detail `b0090f25cc06`. Wall: 1 contributor (`5a8125f3`), 2 unattributed strikes. The marks `epoch` changed from `1d9bf1ac0` to `c72d01630` because the new process started; the four mark coordinates are unchanged. The live rock was not struck. |
| Concurrent same-stone p95 | Residual **OPEN** / **SLO NOT MET**. A live deploy revision is not a concurrent MET claim |

Do not infer MET concurrent SLO from deploy revision alone. Concurrent remains OPEN.
