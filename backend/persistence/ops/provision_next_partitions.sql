-- Run as the owner of strike_events (ops / DBA), never inside a strike TX.
-- Pre-creates the next 100M-seq partitions so tip never hits an unmapped boundary.
-- No DEFAULT partition (missing provisioning must fail loudly).

SELECT pg_advisory_lock(x'44454E5450415254'::bigint);

CREATE TABLE IF NOT EXISTS strike_events_p100000001_200000001
  PARTITION OF strike_events FOR VALUES FROM (100000001) TO (200000001);

CREATE TABLE IF NOT EXISTS strike_events_p200000001_300000001
  PARTITION OF strike_events FOR VALUES FROM (200000001) TO (300000001);

SELECT pg_advisory_unlock(x'44454E5450415254'::bigint);

SELECT c.relname, pg_get_expr(c.relpartbound, c.oid) AS bound
FROM pg_class c
JOIN pg_inherits i ON i.inhrelid = c.oid
JOIN pg_class p ON p.oid = i.inhparent
WHERE p.relname = 'strike_events'
ORDER BY 1;
