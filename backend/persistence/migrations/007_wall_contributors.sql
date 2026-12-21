-- Physical-rock Wall contributors.
-- Separate from legacy SQLite tappers / GET /wall in backend/main.py.
-- StrikeService / event-chain principal_id stays DENT_STAGING_PRINCIPAL_ID.
-- Replay cannot double-count: UNIQUE (stone_id, client_strike_uuid).
-- Existing accepted events with no mapping stay unattributed.

CREATE TABLE IF NOT EXISTS wall_contributors (
  stone_id uuid NOT NULL REFERENCES stones(stone_id),
  contributor_id uuid NOT NULL,
  public_id char(8) NOT NULL,
  strike_count integer NOT NULL,
  first_seen timestamptz NOT NULL DEFAULT now(),
  last_contribution_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (stone_id, contributor_id),
  CONSTRAINT wall_contributors_strike_count_positive CHECK (strike_count >= 1),
  CONSTRAINT wall_contributors_public_id_hex CHECK (public_id ~ '^[0-9a-f]{8}$')
);

CREATE INDEX IF NOT EXISTS wall_contributors_rank_idx
  ON wall_contributors (stone_id, strike_count DESC, last_contribution_at ASC, public_id ASC);

CREATE TABLE IF NOT EXISTS wall_strike_contributors (
  stone_id uuid NOT NULL REFERENCES stones(stone_id),
  event_seq bigint NOT NULL,
  contributor_id uuid NOT NULL,
  client_strike_uuid uuid NOT NULL,
  PRIMARY KEY (stone_id, event_seq),
  CONSTRAINT wall_strike_contributors_uuid_unique UNIQUE (stone_id, client_strike_uuid)
);
