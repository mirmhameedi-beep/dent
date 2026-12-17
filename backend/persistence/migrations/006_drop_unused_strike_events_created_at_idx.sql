-- Hot-path same-stone batches insert many strike_events rows per commit.
-- No application query orders or filters by (stone_id, created_at); lookups use
-- the primary key (stone_id, seq). Dropping this secondary index reduces insert
-- amplification under concurrent coalesced writes without changing durability
-- (synchronous_commit / WAL / fences unchanged).

DROP INDEX IF EXISTS strike_events_stone_created_at_idx;
