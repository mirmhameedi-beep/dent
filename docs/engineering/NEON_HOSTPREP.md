# Neon host-prep (link only)

**Status:** Project linked. Local DSN names mapped. Durability probe
**fail-closed**. This is not a cutover, Render deploy, or Railway restore.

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

Product path requires `SHOW` values:

- `synchronous_commit=on`
- `fsync=on`
- `wal_level` ∈ {`replica`,`logical`}

Neon reports `fsync=off` (platform default: Neon documents that it syncs to
its storage engine instead of local `fsync`). Dent does **not** weaken the
gate to accept `fsync=off`. Host-prep therefore fails closed until a Postgres
that reports `fsync=on` is available, or a founder-authorised contract change
lands. Do not `SET fsync` / `SET synchronous_commit` to chase a pass.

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
