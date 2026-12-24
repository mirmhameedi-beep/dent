# Durable completion / idempotency store (production path)

**Status:** Production-path store **hardened** on Stage 2.1 PostgreSQL (`StrikeService` + `strike_idempotency` + `stones`).  
**Not authorised:** production cutover, claiming concurrent p95 &lt; 15 ms met.  
**Live public website:** https://dent-rock.onrender.com (physical-rock preview; not an authorised production cutover).  
Railway hosts are legacy / dead. Do not restore Railway.

## What the store guarantees

| Guarantee | Mechanism |
|---|---|
| PostgreSQL is authoritative | In-memory `StoneState` is a hot cache only |
| Evaluate → persist → `COMMIT` → apply | Failed TX never advances memory |
| Durable COMMIT | Session must keep `synchronous_commit=on`, `wal_level` ∈ {`replica`,`logical`}, and either `fsync=on` or Neon `fsync=off` + `synchronous_standby_names=walproposer` (`persistence/durability.py`; enforced on pool configure + direct sessions) |
| Exactly-once scoped UUID | PK `(stone_id, principal_id, client_strike_uuid)`; retries replay; payload mismatch → 409 |
| D3 permanent UUID retention | Compaction **tombstones** full responses after grace; product code never `DELETE`s `strike_idempotency` rows |
| Terminal completion | `stones.completed` / `completed_at` durable; further strikes record `outcome_kind=completed` (no new event) |
| Crash before COMMIT | Tip + idempotency unchanged |
| Crash after COMMIT before apply | Tip durable; next strike reconstructs / UUID replay (H3) |
| Same-stone concurrency | `SELECT … FOR UPDATE` on `stones`; duplicate UUID → one event + replays |

## Tests (honest)

Primary suite: `backend/persistence/tests/test_durable_store.py` (plus existing `test_strike_service.py`, `test_stage211_corrections.py`).

Covers crash-before-commit, crash-after-commit, lost COMMIT ack, connection loss, concurrent duplicate UUID, cross-instance distinct strikes, unique-constraint replay, D3 tombstones, completed-stone outcomes, and durability-setting fail-closed checks.

**Concurrent campaign PARKED; residual OPEN / SLO NOT MET:** concurrent same-stone committed-strike p95 &lt; 15 ms — documented only in `launch-slo`; not hard-asserted; must not be chased by weakening durability. Accepted remasure on trunk `091a800` (Windows host, loopback `dent_concurrent_test`, N=200 / 8 workers / warm pool / chisel / 12 runs): met_count **0** of **12**; window min **29.893** / median **40.061** / p95 **62.752** / max **143.491 ms**. Historical Wave 7 AFTER: min ~**14.50** / median ~**16.43** / p95 ~**17.36** / max ~**17.60 ms**, met_count **3** (`research/w7_concurrent_residual_report.json`). Historical Wave 8 remasure: min ~**14.94** / median ~**20.06** / p95 ~**24.04** / max ~**39.34 ms**, met_count **1** (`research/w8_concurrent_residual_report.json`). Quiet one-shot &lt;15 ms is never MET. MET still requires every run in a 12-run window under 15 ms. Residual stays **OPEN**. PARKED does **not** authorise production cutover.

## Cutover gaps (store side only)

These remain **after** this store hardening; closing them is a separate founder-gated cutover wave:

1. Production DSN / Railway service must run with the durability settings above (verify at boot; do not `SET synchronous_commit` off). **Codified:** `persistence/production_env.py` (`assert_production_dsn_durability`) + `DENT_DEPLOYMENT_MODE=production` — see `docs/engineering/CUTOVER_PREP_WORKERS.md`. Not a traffic flip.
2. `DENT_STAGING_ALLOW_RESET` must stay **off** in production (staging-only DELETE of `strike_idempotency` is allowlisted in flip-detection tests and is not the product path).
3. Object-storage provider selection: production **defaults fail closed to requiring `DENT_OBJECT_STORAGE=s3`** under `DENT_DEPLOYMENT_MODE=production` (`assert_production_object_storage_contract`). Encryption/KMS and live bucket choice remain founder decisions. Prep workers: `deploy/workers/` on rock-preview only.
4. Public production traffic cutover to the physical rock / durable store is **not** authorised by this document.
5. Concurrent contention SLO remains unmet (campaign **PARKED** / residual **OPEN** / **SLO NOT MET**); cutover must not pretend otherwise. PARKED does **not** authorise production cutover.
6. Sequential Render-host p95 stays **OPEN** / **NOT MEASURED**. Windows-to-Neon partial evidence on `dent_slo_seq_p95` (chisel **1732.655** / hammer **1726.498** / drill **1733.203 ms**, none under 15 ms) does **not** replace a Render-host measurement. CI `launch-slo` remains the local-Postgres hard gate.

## Module map

| Piece | Path |
|---|---|
| Durability contract | `backend/persistence/durability.py` |
| D3 + request contracts | `backend/persistence/contracts.py` |
| Strike + idempotency TX | `backend/persistence/stone_service.py`, `strike_batch.py` |
| Schema | `backend/persistence/migrations/001_stage21_foundation.sql` |
| Store-focused tests | `backend/persistence/tests/test_durable_store.py` |
