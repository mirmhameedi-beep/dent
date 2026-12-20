# Neon host-prep (link only)

**Status:** Project linked. Local DSN names mapped. Durability probe uses the
fail-closed Neon profile. This is not a cutover, Render deploy, or Railway restore.

## Linked project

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

## Local env names

Map the Neon DSN into these gitignored names (values never belong in git, PRs, or chat):

- `DENT_STAGE21_DSN`
- `DENT_STAGING_DSN`

`.env` and `.env.*` are gitignored. Do not commit them.

## Durability (fail-closed)

Product path `SHOW` values (never `SET` to chase a pass):

- `synchronous_commit=on`
- `wal_level` ∈ {`replica`,`logical`}
- Classic Postgres: `fsync=on`
- Neon profile: `fsync=off` **only** when `synchronous_standby_names=walproposer`
  (safekeeper quorum). `fsync=off` without walproposer fails closed.

Neon documents `fsync=off` and `synchronous_standby_names='walproposer'` as
platform settings: compute streams WAL to safekeepers instead of local fsync.
Dent does not weaken `synchronous_commit` or `wal_level`.

## Free-tier limits (honest)

Free plan, per [Neon plans](https://neon.com/docs/introduction/plans):

- 100 CU-hours/project/month; autoscale up to 2 CU
- Scale to zero after 5 minutes; cannot disable on Free
- 1 GB Postgres storage/project
- 5 GB public egress/project/month
- History window 6 hours
- No uptime SLA

These limits are not production capacity.

## Still blocked

- Railway dump restore still needs Railway compute.
- No Render deploy. No cutover. Concurrent same-stone p95 remains PARKED.
- This machine’s ISP DNS may not resolve Neon compute hostnames.
