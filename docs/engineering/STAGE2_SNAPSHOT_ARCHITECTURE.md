# Dent — Stage 2.2 Snapshot and Recovery Architecture (Frozen Contract)

**Status:** Founder-approved Stage 2.2.0 contract  
**Frozen:** 2026-12-01  
**Branch baseline:** `implementation/stage1-physics-core` @ `294ce0965cedfbf78b4d5d89c89add7c22231d6f`  
**Depends on:** Stage 2.1.1 persistence foundation; `docs/engineering/STAGE2_POSTGRESQL_ARCHITECTURE.md`

This document freezes the Stage 2.2.0 architecture. Implementation proceeds only via founder-authorised gates.

---

## 1. Approved decisions (do not reopen)

### Snapshot policy
- Asynchronous pinned snapshots.
- Trigger when the **first** of these is reached since the **scheduling baseline** (last verified snapshot, or distinct genesis baseline if none):
  - 25,000 accepted strikes (`seq` delta);
  - 1,000,000 life units spent;
  - 10 minutes elapsed **and** accepted progress beyond the baseline (`tip_seq > baseline_seq`).
- Retain latest **10** operational snapshots.
- Retain **one** archival snapshot per **1,000,000** life units.
- Pin every snapshot to exact committed `seq = state_version = P`.
- Verify physical fingerprint **and** event-chain digest at P before publish.
- Sequence-safe CAS publication of the latest verified pointer.
- Strike `COMMIT` never waits for snapshot FP/compress/upload.
- Reuse Stage 1 `DENTSNP1` **only after** Gate 2.2.2 golden-equivalence proof.

### Persistence and recovery
- One canonical shared stone (v1); PostgreSQL durable authority.
- Global monotonic accepted-strike sequence; `seq = state_version`.
- Authoritative recovery: canonical asset + ordered accepted commands via `evaluate_strike`.
- Cell deltas are verification data only.
- Event-chain digest ≠ physical fingerprint.
- Engine-version mismatch fails closed.
- `last_verified_*` only after calculation/verification for that exact seq/version; monotonic CAS.
- Idempotency / permanent tombstones independent of snapshot retention.
- No SQLite dual-write.
- Immutable provider-independent object storage (provider **unresolved**).
- Public committed-strike p95 **&lt; 15 ms** remains unmet; snapshots do not claim to solve it.

### Capture and recovery semantics
- Immutable pinned-state capture (copy-under-lock or private reconstruct-to-P); never live export during concurrent apply.
- Separate **job**, **artifact**, and **latest-pointer** state models.
- Independent recovery fallback across older verified snapshots before quarantine.
- Snapshot-local rejection ≠ automatic stone quarantine.
- Exact-sequence accounting/digests/FP at P even when tip is P+N.

### Scheduling
- Database reconciler is authoritative; process-local queues are not required for correctness.
- Coalesced pending jobs: at most one active job per stone.
- No per-strike outbox flood.
- If `tip_seq == baseline_seq`, do **not** create another snapshot solely because time elapsed.
- Genesis scheduling baseline ≠ verified snapshot at sequence zero.

---

## 2. DENTSNP1 status

**DENTSNP1 completeness is conditional pending Gate 2.2.2 golden-equivalence tests.**

Do not claim those tests have passed. Gate **2.2.2** is a **hard dependency** before snapshot capture APIs, workers, or storage publication.

---

## 3. Three state models

### Job lifecycle (work)
`pending → claimed → capturing → serializing → uploading → verifying → publishing → completed`  
Also: `retry_scheduled`, `failed`, `needs_intervention`.

### Artifact lifecycle (one snapshot)
`incomplete → uploaded → verified | rejected | unusable` (retention may later delete object while preserving provenance).

### Latest verified pointer
`stones.last_snapshot_id` + `stones.last_snapshot_seq` advanced only by CAS (`last_snapshot_seq < P`). Older verified artifacts remain fallback-eligible until retention removes them.

---

## 4. Durable scheduling (Gate 2.2.1)

### Scheduling baseline (distinct from verified pointer)
| Concept | Meaning |
|---|---|
| Verified pointer | `last_snapshot_id` / `last_snapshot_seq` — NULL until a verified snapshot is published |
| Scheduling baseline | `snapshot_schedule_baseline_seq`, `snapshot_schedule_baseline_life_spent`, `snapshot_schedule_baseline_at` |
| Genesis | Baseline seq=0, life=0, time=`created_at` — **not** a verified snapshot |

Baseline advances **only** when a future gate publishes a verified snapshot (updates pointer **and** baseline together).

### Threshold calculations
```
baseline_seq  = snapshot_schedule_baseline_seq
baseline_life = snapshot_schedule_baseline_life_spent
baseline_at   = snapshot_schedule_baseline_at
tip_seq       = stones.seq
tip_life      = stones.life_spent

if tip_seq <= baseline_seq:
    not eligible   # no accepted progress

delta_seq  = tip_seq - baseline_seq
delta_life = tip_life - baseline_life
delta_time = now() - baseline_at

eligible if delta_seq >= 25000
        or delta_life >= 1000000
        or delta_time >= 10 minutes
```

### Coalescing
At most one active job per stone (`pending`, `claimed`, `capturing`, `serializing`, `uploading`, `verifying`, `publishing`, `retry_scheduled`). Reconcile merges threshold reasons and raises `requested_seq` to `max(existing, tip_seq)` without changing `pin_seq` once set.

### Implementation (Gate 2.2.1)
- Migration: `backend/persistence/migrations/002_snapshot_scheduling.sql`
- Reconciler: `backend/persistence/snapshot_schedule.py`
- Strike path **unchanged** (no per-strike enqueue required).

---

## 5. Implementation gates

| Gate | Scope | Status |
|---|---|---|
| **2.2.0** | Architecture freeze (this document) | **Complete** |
| **2.2.1** | Schema + durable reconciler + coalescing + PG tests | **Complete — ready for founder review (uncommitted)** |
| **2.2.2** | DENTSNP1 golden proof | Hard dependency before capture — **not started** |
| **2.2.3** | Immutable pinned capture | Not authorised |
| **2.2.4** | Object storage interface | Not authorised |
| **2.2.5** | Verify + CAS publish | Not authorised |
| **2.2.6** | Recovery + older-snapshot fallback | Not authorised |
| **2.2.7** | Retention + backlog | Not authorised |
| **2.2.8** | Fault inject + perf | Not authorised |

---

## 6. Unresolved founder decisions

- Object-storage provider.
- Operational snapshot payload: PostgreSQL `bytea` vs external objects.
- Encryption / KMS.
- RTO / RPO after restore drills.
- Archival cost caps; recovery-time targets.
- Operations ownership (snapshots + partition DDL).
- Whether copy-under-lock is the normal fast capture path (proposal: yes, with reconstruct fallback).
- Authorisation for gates after 2.2.1.

---

## 7. Gate 2.2.1 completion notes

**Status:** Implemented on working tree (uncommitted) against baseline `294ce0965cedfbf78b4d5d89c89add7c22231d6f`.

### Files
| Path | Role |
|---|---|
| `backend/persistence/migrations/002_snapshot_scheduling.sql` | Additive schema: scheduling baseline columns, `snapshot_jobs`, one-active partial unique index |
| `backend/persistence/snapshot_schedule.py` | Pure `evaluate_thresholds` + transactional `reconcile_stone` / `reconcile_stone_transactional` |
| `backend/persistence/stone_service.py` | Minimal bootstrap INSERT for genesis baseline columns only (strike path otherwise unchanged) |
| `backend/persistence/tests/test_snapshot_schedule.py` | Genuine PostgreSQL 17 Gate 2.2.1 tests |
| `backend/persistence/tests/conftest.py` | Truncate includes `snapshot_jobs` |
| `backend/persistence/__init__.py` | Export reconciler symbols |
| `backend/persistence/partitions.py` | Minimal DDL fix: partition `FOR VALUES` bounds must be literals (bind params invalid); unmasked when local table ownership was corrected for migration 002 |

### Threshold calculations (exact)
```
delta_seq  = tip_seq - snapshot_schedule_baseline_seq
delta_life = tip_life_spent - snapshot_schedule_baseline_life_spent
delta_time = now - snapshot_schedule_baseline_at

if tip_seq <= baseline_seq: not eligible   # includes tip==baseline time-only case
else eligible if any of:
  delta_seq  >= 25_000     → reason "strikes"
  delta_life >= 1_000_000  → reason "life"
  delta_time >= 10 minutes → reason "time"
```
Genesis: `baseline_seq=0`, `baseline_life=0`, `baseline_at=created_at`; `last_snapshot_id`/`last_snapshot_seq` remain NULL (not a verified snapshot). First job still requires `tip_seq > 0`. Baseline advances only when a future gate publishes a verified snapshot.

### Reconciliation and coalescing
- Authoritative path: periodic DB reconcile reading tip + baseline; no per-strike outbox; no process-local queue required for correctness.
- Create `pending` job at `requested_seq = tip_seq` with threshold reasons when eligible and no active job.
- If an active job exists: merge reasons; set `requested_seq = max(existing, tip_seq)`; **never** clear or overwrite `pin_seq`.
- Job creation does **not** advance the scheduling baseline.

### Concurrency
1. `reconcile_stone` **rejects** `conn.autocommit is True` before any lock/DML so `FOR UPDATE` can span insert/coalesce.
2. Prefer `reconcile_stone_transactional(dsn, …)` which opens a normal connection (`autocommit=False`), reconciles, then commits or rolls back. This is **not** PostgreSQL autocommit mode.
3. `SELECT … FOR UPDATE` on `stones` (short TX).
4. `SELECT … FOR UPDATE` on any active `snapshot_jobs` row for that stone.
5. Insert or coalesce atomically; partial unique index `snapshot_jobs_one_active_per_stone_idx` is the durable backstop.
6. No locks held across physics, FP, serialize, upload, or object storage (none of which exist in this gate).

### Tests (PostgreSQL 17)
Verified on disposable DB `dent_stage221_clean` via `DENT_STAGE21_DSN` (existing `dent_stage21` left unmodified):
- Focused: `python -m pytest persistence/tests/test_snapshot_schedule.py -q` → **15 passed** (~14s).
- Full: `python -m pytest persistence/tests -q` → **51 passed, 0 failed, 0 skipped** (~56s).
- `partitions.py` Stage 2.1.1 DDL literal fix remains **out of Gate 2.2.1 commit scope** (separate change).

### Gate 2.2.1 completion
**COMPLETE — ready for founder review / separate commits.** Changes remain uncommitted.

### Explicitly not in Gate 2.2.1 (remaining limitations)
No snapshot workers; no capture APIs; no `export_snapshot`/`from_snapshot` changes; no DENTSNP1/DENTSNP2 format changes; **no DENTSNP1 golden-equivalence proof (Gate 2.2.2)**; no physical fingerprint computation for snapshots; no event-chain snapshot verification; no compression; no object storage/adapters; no upload/download; no latest-pointer publication; no recovery/fallback; no retention deletion; no production scheduler/cron/Railway; no API integration; no asset freeze; no 15 ms launch-latency claim. DENTSNP1 completeness remains **conditional** pending Gate 2.2.2.
