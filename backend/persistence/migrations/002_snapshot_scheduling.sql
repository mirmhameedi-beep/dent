-- Dent Stage 2.2.1 — durable snapshot scheduling (Gate 2.2.1 only)
-- Additive; does not rewrite 001_stage21_foundation.sql
-- Source of truth: docs/engineering/STAGE2_SNAPSHOT_ARCHITECTURE.md

-- Latest verified snapshot sequence (NULL = no verified snapshot published yet).
ALTER TABLE stones
  ADD COLUMN IF NOT EXISTS last_snapshot_seq bigint NULL;

-- Scheduling baseline (genesis when no verified snapshot). NOT a verified snapshot.
ALTER TABLE stones
  ADD COLUMN IF NOT EXISTS snapshot_schedule_baseline_seq bigint NOT NULL DEFAULT 0;

ALTER TABLE stones
  ADD COLUMN IF NOT EXISTS snapshot_schedule_baseline_life_spent bigint NOT NULL DEFAULT 0;

ALTER TABLE stones
  ADD COLUMN IF NOT EXISTS snapshot_schedule_baseline_at timestamptz;

-- Backfill baseline timestamp from stone creation for existing rows.
UPDATE stones
SET snapshot_schedule_baseline_at = created_at
WHERE snapshot_schedule_baseline_at IS NULL;

ALTER TABLE stones
  ALTER COLUMN snapshot_schedule_baseline_at SET DEFAULT now();

ALTER TABLE stones
  ALTER COLUMN snapshot_schedule_baseline_at SET NOT NULL;

ALTER TABLE stones
  DROP CONSTRAINT IF EXISTS stones_last_snapshot_seq_nonneg;

ALTER TABLE stones
  ADD CONSTRAINT stones_last_snapshot_seq_nonneg
  CHECK (last_snapshot_seq IS NULL OR last_snapshot_seq >= 0);

ALTER TABLE stones
  DROP CONSTRAINT IF EXISTS stones_schedule_baseline_seq_nonneg;

ALTER TABLE stones
  ADD CONSTRAINT stones_schedule_baseline_seq_nonneg
  CHECK (snapshot_schedule_baseline_seq >= 0);

ALTER TABLE stones
  DROP CONSTRAINT IF EXISTS stones_schedule_baseline_life_nonneg;

ALTER TABLE stones
  ADD CONSTRAINT stones_schedule_baseline_life_nonneg
  CHECK (snapshot_schedule_baseline_life_spent >= 0);

ALTER TABLE stones
  DROP CONSTRAINT IF EXISTS stones_last_snapshot_pair;

-- Pointer consistency: both null, or both set with seq >= 0.
ALTER TABLE stones
  ADD CONSTRAINT stones_last_snapshot_pair
  CHECK (
    (last_snapshot_id IS NULL AND last_snapshot_seq IS NULL)
    OR (last_snapshot_id IS NOT NULL AND last_snapshot_seq IS NOT NULL)
  );

CREATE TABLE IF NOT EXISTS snapshot_jobs (
  job_id              uuid PRIMARY KEY,
  stone_id            uuid NOT NULL REFERENCES stones(stone_id),
  threshold_reasons   text[] NOT NULL DEFAULT '{}',
  requested_seq       bigint NOT NULL,
  pin_seq             bigint NULL,
  status              text NOT NULL,
  lease_owner         text NULL,
  lease_until         timestamptz NULL,
  attempt_count       integer NOT NULL DEFAULT 0,
  next_retry_at       timestamptz NULL,
  last_error          text NULL,
  created_at          timestamptz NOT NULL DEFAULT now(),
  updated_at          timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT snapshot_jobs_requested_seq_nonneg CHECK (requested_seq >= 0),
  CONSTRAINT snapshot_jobs_pin_seq_nonneg CHECK (pin_seq IS NULL OR pin_seq >= 0),
  CONSTRAINT snapshot_jobs_attempt_nonneg CHECK (attempt_count >= 0),
  CONSTRAINT snapshot_jobs_status_known CHECK (
    status IN (
      'pending',
      'claimed',
      'capturing',
      'serializing',
      'uploading',
      'verifying',
      'publishing',
      'completed',
      'retry_scheduled',
      'failed',
      'needs_intervention'
    )
  )
);

CREATE INDEX IF NOT EXISTS snapshot_jobs_stone_status_idx
  ON snapshot_jobs (stone_id, status);

CREATE INDEX IF NOT EXISTS snapshot_jobs_pending_retry_idx
  ON snapshot_jobs (next_retry_at)
  WHERE status IN ('pending', 'retry_scheduled');

-- At most one active (non-terminal) job per stone.
CREATE UNIQUE INDEX IF NOT EXISTS snapshot_jobs_one_active_per_stone_idx
  ON snapshot_jobs (stone_id)
  WHERE status IN (
    'pending',
    'claimed',
    'capturing',
    'serializing',
    'uploading',
    'verifying',
    'publishing',
    'retry_scheduled'
  );
