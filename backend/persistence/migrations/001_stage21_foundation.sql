-- Dent Stage 2.1 foundation schema
-- Source of truth: docs/engineering/STAGE2_POSTGRESQL_ARCHITECTURE.md
-- Single global stone (v1); stone_id retained for extensibility.
-- Idempotency registry is NOT range-partitioned (global uniqueness required).

CREATE TABLE IF NOT EXISTS schema_migrations (
  version       text PRIMARY KEY,
  applied_at    timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS stones (
  stone_id                          uuid PRIMARY KEY,
  created_at                        timestamptz NOT NULL DEFAULT now(),
  updated_at                        timestamptz NOT NULL DEFAULT now(),
  engine_version                    text NOT NULL,
  asset_id                          text NOT NULL,
  asset_format_version              integer NOT NULL,
  asset_binary_sha256               char(64) NOT NULL,
  asset_payload_sha256              char(64) NOT NULL,
  asset_physical_fingerprint        char(64) NOT NULL,
  hardness_lut_sha256               char(64) NOT NULL,
  seq                               bigint NOT NULL,
  state_version                     bigint NOT NULL,
  "L0"                              bigint NOT NULL,
  "M0_dfix"                         bigint NOT NULL,
  q_base                            bigint NOT NULL,
  remainder_dfix                    bigint NOT NULL,
  life_spent                        bigint NOT NULL,
  action_count                      bigint NOT NULL,
  mass_dfix                         bigint NOT NULL,
  consumed_ordinary_dfix            bigint NOT NULL,
  terminal_disposal_dfix            bigint NOT NULL,
  occupied_count                    integer NOT NULL,
  iso_count                         integer NOT NULL,
  completed                         boolean NOT NULL DEFAULT false,
  completed_at                      timestamptz NULL,
  event_chain_digest                char(64) NOT NULL,
  last_verified_physical_fingerprint char(64) NOT NULL,
  last_verified_at_seq              bigint NOT NULL,
  last_verified_at_state_version    bigint NOT NULL,
  last_snapshot_id                  uuid NULL,
  quarantined                       boolean NOT NULL DEFAULT false,
  life_remaining                    bigint GENERATED ALWAYS AS ("L0" - life_spent) STORED,
  CONSTRAINT stones_seq_nonneg CHECK (seq >= 0),
  CONSTRAINT stones_state_version_nonneg CHECK (state_version >= 0),
  CONSTRAINT stones_seq_eq_state_version CHECK (seq = state_version),
  CONSTRAINT stones_life_bounds CHECK (life_spent >= 0 AND life_spent <= "L0"),
  CONSTRAINT stones_mass_conservation CHECK (
    mass_dfix + consumed_ordinary_dfix + terminal_disposal_dfix = "M0_dfix"
  ),
  CONSTRAINT stones_euclidean_identity CHECK (
    q_base * "L0" + remainder_dfix = "M0_dfix"
  ),
  CONSTRAINT stones_completed_at_consistent CHECK (
    (completed = false AND completed_at IS NULL)
    OR (completed = true AND completed_at IS NOT NULL)
  )
);

CREATE TABLE IF NOT EXISTS strike_events (
  stone_id                   uuid NOT NULL REFERENCES stones(stone_id),
  seq                        bigint NOT NULL,
  client_strike_uuid         uuid NOT NULL,
  principal_id               uuid NOT NULL,
  engine_version             text NOT NULL,
  asset_binary_sha256        char(64) NOT NULL,
  hardness_lut_sha256        char(64) NOT NULL,
  base_state_version         bigint NOT NULL,
  next_state_version         bigint NOT NULL,
  origin_x_fix              integer NOT NULL,
  origin_y_fix              integer NOT NULL,
  origin_z_fix              integer NOT NULL,
  dir_x_fix                 integer NOT NULL,
  dir_y_fix                 integer NOT NULL,
  dir_z_fix                 integer NOT NULL,
  k_req                      integer NOT NULL,
  k_eff                      integer NOT NULL,
  allowance_dfix             bigint NOT NULL,
  removed_dfix               bigint NOT NULL,
  ordinary_removed_dfix      bigint NOT NULL,
  terminal_disposal_dfix     bigint NOT NULL,
  life_spent_after           bigint NOT NULL,
  action_count_after         bigint NOT NULL,
  mass_after_dfix            bigint NOT NULL,
  completed_after            boolean NOT NULL,
  reason                     text NOT NULL,
  cell_deltas                bytea NOT NULL,
  detached_swept_p           bytea NULL,
  event_chain_digest         char(64) NOT NULL,
  physical_fingerprint_after char(64) NULL,
  created_at                 timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (stone_id, seq),
  CONSTRAINT strike_events_seq_positive CHECK (seq >= 1),
  CONSTRAINT strike_events_version_step CHECK (next_state_version = base_state_version + 1)
) PARTITION BY RANGE (seq);

-- Single large active partition for Stage 2.1 / v1 global stone.
CREATE TABLE IF NOT EXISTS strike_events_p0_100m
  PARTITION OF strike_events FOR VALUES FROM (1) TO (100000001);

CREATE INDEX IF NOT EXISTS strike_events_stone_created_at_idx
  ON strike_events (stone_id, created_at);

CREATE TABLE IF NOT EXISTS strike_idempotency (
  stone_id                 uuid NOT NULL REFERENCES stones(stone_id),
  principal_id             uuid NOT NULL,
  client_strike_uuid       uuid NOT NULL,
  request_hash             char(64) NOT NULL,
  outcome_kind             text NOT NULL,
  http_status              integer NOT NULL,
  evaluated_at_seq         bigint NOT NULL,
  evaluated_at_version     bigint NOT NULL,
  k_req                    integer NOT NULL,
  k_eff                    integer NOT NULL,
  reason                   text NOT NULL,
  detail                   text NOT NULL,
  event_seq                bigint NULL,
  response_compact         bytea NULL,
  response_sha256          char(64) NULL,
  is_tombstone             boolean NOT NULL DEFAULT false,
  created_at               timestamptz NOT NULL DEFAULT now(),
  full_response_expires_at timestamptz NULL,
  tombstoned_at            timestamptz NULL,
  PRIMARY KEY (stone_id, principal_id, client_strike_uuid),
  CONSTRAINT strike_idempotency_outcome_kind CHECK (
    outcome_kind IN (
      'accepted',
      'miss',
      'topology_reject',
      'insufficient_local_capacity',
      'completed',
      'invalid_tool',
      'conflict_payload',
      'idempotency_expired',
      'quarantined',
      'rate_limited'
    )
  ),
  CONSTRAINT strike_idempotency_tombstone_payload CHECK (
    (is_tombstone = false AND response_compact IS NOT NULL AND response_sha256 IS NOT NULL)
    OR (is_tombstone = true AND response_compact IS NULL AND response_sha256 IS NULL
        AND tombstoned_at IS NOT NULL)
  )
);

CREATE INDEX IF NOT EXISTS strike_idempotency_full_response_expires_at_idx
  ON strike_idempotency (full_response_expires_at)
  WHERE full_response_expires_at IS NOT NULL AND is_tombstone = false;

-- Schema compatibility only in Stage 2.1 (no snapshot worker yet).
CREATE TABLE IF NOT EXISTS stone_snapshots (
  snapshot_id            uuid PRIMARY KEY,
  stone_id               uuid NOT NULL REFERENCES stones(stone_id),
  seq                    bigint NOT NULL,
  state_version          bigint NOT NULL,
  life_spent             bigint NOT NULL,
  action_count           bigint NOT NULL,
  mass_dfix              bigint NOT NULL,
  engine_version         text NOT NULL,
  asset_binary_sha256    char(64) NOT NULL,
  hardness_lut_sha256    char(64) NOT NULL,
  event_chain_digest     char(64) NOT NULL,
  physical_fingerprint   char(64) NOT NULL,
  payload                bytea NOT NULL,
  payload_sha256         char(64) NOT NULL,
  created_at             timestamptz NOT NULL DEFAULT now(),
  UNIQUE (stone_id, seq)
);

ALTER TABLE stones
  DROP CONSTRAINT IF EXISTS stones_last_snapshot_fk;

ALTER TABLE stones
  ADD CONSTRAINT stones_last_snapshot_fk
  FOREIGN KEY (last_snapshot_id) REFERENCES stone_snapshots(snapshot_id)
  DEFERRABLE INITIALLY DEFERRED;
