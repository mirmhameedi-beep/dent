-- Dent Stage 2.2.7 — snapshot retention cleanup intent + provenance after purge
-- Additive; does not rewrite earlier migrations.
-- Retention roles (operational / archival) are DERIVED — no kind/role columns.

ALTER TABLE stone_snapshots
  ADD COLUMN IF NOT EXISTS object_purged_at timestamptz NULL;

ALTER TABLE stone_snapshots
  DROP CONSTRAINT IF EXISTS stone_snapshots_payload_or_object;

ALTER TABLE stone_snapshots
  ADD CONSTRAINT stone_snapshots_payload_or_object
  CHECK (
    object_purged_at IS NOT NULL
    OR (object_key IS NOT NULL AND length(btrim(object_key)) > 0)
    OR (payload IS NOT NULL AND octet_length(payload) > 0)
  );

CREATE TABLE IF NOT EXISTS snapshot_cleanup_intents (
  snapshot_id       uuid PRIMARY KEY REFERENCES stone_snapshots(snapshot_id),
  stone_id          uuid NOT NULL REFERENCES stones(stone_id),
  seq               bigint NOT NULL,
  object_key        text NOT NULL,
  payload_sha256    char(64) NOT NULL,
  content_type      text NULL,
  status            text NOT NULL,
  detail            text NULL,
  authorized_at     timestamptz NOT NULL DEFAULT now(),
  object_deleted_at timestamptz NULL,
  completed_at      timestamptz NULL,
  updated_at        timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT snapshot_cleanup_seq_nonneg CHECK (seq >= 0),
  CONSTRAINT snapshot_cleanup_status_known CHECK (
    status IN ('authorized', 'object_deleted', 'completed', 'cancelled')
  )
);

CREATE INDEX IF NOT EXISTS snapshot_cleanup_intents_stone_status_idx
  ON snapshot_cleanup_intents (stone_id, status);
