#!/bin/sh
# One-shot snapshot worker prep pass for Railway cron (rock-preview).
# Exits when done. Does not authorise production cutover.
set -eu

ASSET="${DENT_CANONICAL_ASSET:-/app/backend/physics/assets/dent_stone_v1.bin}"
MODE="${DENT_DEPLOYMENT_MODE:-prep}"
export DENT_DEPLOYMENT_MODE="$MODE"
# Lock-in: never leave cutover flag ambiguous on the cron path.
export DENT_CUTOVER_AUTHORISED="${DENT_CUTOVER_AUTHORISED:-false}"
export PYTHONPATH="${PYTHONPATH:-/app/backend}"

cd /app/backend

# Fail closed on missing DSN / storage before doing work.
if [ -z "${DENT_STAGE21_DSN:-}" ]; then
  echo "DENT_STAGE21_DSN is required for snapshot workers prep" >&2
  exit 2
fi
if [ -z "${DENT_OBJECT_STORAGE:-}" ]; then
  echo "DENT_OBJECT_STORAGE is required (s3, or memory with ALLOW_MEMORY=1 for disposable prep)" >&2
  exit 2
fi
case "${DENT_CUTOVER_AUTHORISED}" in
  false|0|no|off|"") ;;
  *)
    echo "DENT_CUTOVER_AUTHORISED=${DENT_CUTOVER_AUTHORISED} refused (lock-in; no traffic flip)" >&2
    exit 2
    ;;
esac

EXTRA=""
if [ "${DENT_WORKERS_DRY_RUN:-0}" = "1" ]; then
  EXTRA="--dry-run"
fi

exec python -m persistence.snapshot_workers prep-pass \
  --asset "$ASSET" \
  $EXTRA
