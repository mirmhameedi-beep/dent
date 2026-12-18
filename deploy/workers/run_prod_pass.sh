#!/bin/sh
# Production snapshot worker cron: reconcile → claim-capture-upload → recover.
# Targets production DSN + S3 (Subagent A data plane). Does NOT flip public URL/DNS.
#
# Live by default (DENT_WORKERS_DRY_RUN unset/0). Set DENT_WORKERS_DRY_RUN=1 only
# while staging before the data plane is ready — never claim that as live.
# Set DENT_WORKERS_AWAIT_DATA_PLANE=1 to exit clearly blocked without mutations.
set -eu

ASSET="${DENT_CANONICAL_ASSET:-/app/backend/physics/assets/dent_stone_v1.bin}"
export DENT_DEPLOYMENT_MODE="${DENT_DEPLOYMENT_MODE:-production}"
# Workers never authorise the public URL flip (Subagent A / parent owns that).
export DENT_CUTOVER_AUTHORISED="${DENT_CUTOVER_AUTHORISED:-false}"
export PYTHONPATH="${PYTHONPATH:-/app/backend}"

cd /app/backend

if [ "${DENT_WORKERS_AWAIT_DATA_PLANE:-0}" = "1" ]; then
  printf '%s\n' \
    '{"command":"prod-pass","ok":false,"blocked":"awaiting_data_plane","dry_run":false,"live":false,"cutover_authorised":false,"url_flip":false}'
  echo "prod-pass blocked: DENT_WORKERS_AWAIT_DATA_PLANE=1 (waiting on Subagent A Postgres/S3)" >&2
  exit 2
fi

case "${DENT_CUTOVER_AUTHORISED}" in
  false|0|no|off|"") ;;
  *)
    echo "DENT_CUTOVER_AUTHORISED=${DENT_CUTOVER_AUTHORISED} refused on workers (URL flip is not this service)" >&2
    exit 2
    ;;
esac

if [ -z "${DENT_STAGE21_DSN:-}" ]; then
  echo "DENT_STAGE21_DSN is required for production snapshot workers" >&2
  exit 2
fi
if [ -z "${DENT_OBJECT_STORAGE:-}" ] || [ "${DENT_OBJECT_STORAGE}" != "s3" ]; then
  echo "production workers require DENT_OBJECT_STORAGE=s3 (got '${DENT_OBJECT_STORAGE:-}')" >&2
  exit 2
fi

EXTRA=""
LIVE=true
if [ "${DENT_WORKERS_DRY_RUN:-0}" = "1" ]; then
  EXTRA="--dry-run"
  LIVE=false
  echo "WARNING: DENT_WORKERS_DRY_RUN=1 — staged listing only, not the live pipeline" >&2
fi

# --allow-production: deliberate Wave 7 prod cron; still does not flip DNS/URL.
exec python -m persistence.snapshot_workers prep-pass \
  --asset "$ASSET" \
  --allow-production \
  $EXTRA
