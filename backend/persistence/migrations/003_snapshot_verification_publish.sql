-- Dent Stage 2.2.5 — snapshot verification + CAS publication
-- Additive; does not rewrite earlier migrations.
-- External immutable objects (Gate 2.2.4) become the canonical artifact bytes;
-- stone_snapshots remains the durable publication registry.

ALTER TABLE stone_snapshots
  ADD COLUMN IF NOT EXISTS object_key text NULL;

ALTER TABLE stone_snapshots
  ADD COLUMN IF NOT EXISTS content_type text NULL;

-- Allow registry rows that reference external objects without inlined bytea.
ALTER TABLE stone_snapshots
  ALTER COLUMN payload DROP NOT NULL;

ALTER TABLE stone_snapshots
  DROP CONSTRAINT IF EXISTS stone_snapshots_seq_eq_state_version;

ALTER TABLE stone_snapshots
  ADD CONSTRAINT stone_snapshots_seq_eq_state_version
  CHECK (seq = state_version);

ALTER TABLE stone_snapshots
  DROP CONSTRAINT IF EXISTS stone_snapshots_payload_or_object;

ALTER TABLE stone_snapshots
  ADD CONSTRAINT stone_snapshots_payload_or_object
  CHECK (
    (object_key IS NOT NULL AND length(btrim(object_key)) > 0)
    OR (payload IS NOT NULL AND octet_length(payload) > 0)
  );

ALTER TABLE stones
  DROP CONSTRAINT IF EXISTS stones_last_verified_seq_eq_sv;

ALTER TABLE stones
  ADD CONSTRAINT stones_last_verified_seq_eq_sv
  CHECK (last_verified_at_seq = last_verified_at_state_version);

ALTER TABLE stones
  DROP CONSTRAINT IF EXISTS stones_last_verified_seq_nonneg;

ALTER TABLE stones
  ADD CONSTRAINT stones_last_verified_seq_nonneg
  CHECK (last_verified_at_seq >= 0);

CREATE UNIQUE INDEX IF NOT EXISTS stone_snapshots_object_key_uidx
  ON stone_snapshots (object_key)
  WHERE object_key IS NOT NULL;
