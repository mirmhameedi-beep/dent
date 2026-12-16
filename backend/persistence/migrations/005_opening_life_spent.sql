-- Late-life baseline for the completed-tip recovery drill.
-- Default 0 keeps genesis replay unchanged. A non-zero value is life already
-- spent at seq 0 (density, action_count, and completed stay genesis). It does
-- not set completed and it is not a carve. Production bootstrap leaves 0.
-- Not a cutover.

ALTER TABLE stones
  ADD COLUMN IF NOT EXISTS opening_life_spent bigint NOT NULL DEFAULT 0;

ALTER TABLE stones
  DROP CONSTRAINT IF EXISTS stones_opening_life_bounds;

ALTER TABLE stones
  ADD CONSTRAINT stones_opening_life_bounds
  CHECK (opening_life_spent >= 0 AND opening_life_spent < "L0");

ALTER TABLE stones
  DROP CONSTRAINT IF EXISTS stones_life_covers_opening;

ALTER TABLE stones
  ADD CONSTRAINT stones_life_covers_opening
  CHECK (life_spent >= opening_life_spent);
