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
- **Product invariant:** One shared rock ⇒ one tip authority; in-process commit coalescing reduces queue wait under that invariant and does not promise N× single-strike latency.
- Global monotonic accepted-strike sequence; `seq = state_version`.
- Authoritative recovery: canonical asset + ordered accepted commands via `evaluate_strike`.
- Cell deltas are verification data only.
- Event-chain digest ≠ physical fingerprint.
- Engine-version mismatch fails closed.
- `last_verified_*` only after calculation/verification for that exact seq/version; monotonic CAS.
- Idempotency / permanent tombstones independent of snapshot retention.
- No SQLite dual-write.
- Immutable provider-independent object storage. An opt-in S3-compatible adapter exists (§15). Production provider choice, encryption, and cutover remain **unauthorised**.
- Public committed-strike p95 **&lt; 15 ms** for chisel k=1, hammer k=100, and drill k=1000 is **hard-gated in CI** (`launch-slo`; met after remediation). **Concurrent** same-stone multi-worker contention is **SLO NOT MET** / residual **OPEN** unless 12-run reliability evidence proves every primary &lt;15 ms (prior tip **15.434 ms**; Wave 5 quiet ~10 ms once; Wave 6 COPY without pre-lock plan — 12-run min ~**16.8** / median ~**18.7** / max ~**30 ms**, met_count 0). Concurrent campaign is **PARKED**; residual stays **OPEN** / **SLO NOT MET**. Historical Wave 7 AFTER min ~**14.50** / median ~**16.43** / p95 ~**17.36** / max ~**17.60 ms**, met_count **3**. Historical Wave 8 remasure min ~**14.94** / median ~**20.06** / p95 ~**24.04** / max ~**39.34 ms**, met_count **1**. Accepted remasure on trunk `091a800`: met_count **0** of **12**; window min **29.893** / median **40.061** / p95 **62.752** / max **143.491 ms**. **Documented only**, not hard-asserted. Snapshots do not claim to solve contention. PARKED does **not** authorise production cutover. Soft measurement must not be read as overall SLO pass (see §11).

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
| **2.2.1** | Schema + durable reconciler + coalescing + PG tests | **Complete** (`0a04f7b`) |
| **2.2.2** | DENTSNP1 golden equivalence + completed-flag validation | **Complete** (`e0f1642`) |
| **2.2.3** | Immutable pinned capture | **Complete** (`239be717`) including Gate 2.2.3.1 |
| **2.2.4** | Object storage interface | **Complete** (interface). Opt-in S3-compatible adapter added later (§15); not a cutover. |
| **2.2.5** | Verify + CAS publish | **Complete** (this commit) |
| **2.2.6** | Recovery + older-snapshot fallback | **Conditionally complete** — in-process published-snapshot recovery, older-snapshot fallback, fingerprint-watermark rules (§12), and Class C local OS process-kill / fresh-interpreter recovery (§14) are in this tree. **Still open:** deployed scheduler/Railway recovery worker (a local one-shot `recover` CLI and staging `POST /staging/recover` exist; §12; neither is a cutover). Class A/B recovery tests use in-memory storage, plus parallel moto coverage for published recovery, older-snapshot fallback, and bad-artifact skip (not a live bucket). Class C uses a test-only directory store and, in parallel, moto S3 shared by the killed process and the fresh interpreter (§14). That moto server is not a live bucket. The opt-in S3 adapter (§15) is not a cutover. |
| **2.2.7** | Retention + cleanup | **Conditionally complete** — planner, durable cleanup intents, in-memory exact-match delete, an opt-in S3 lifecycle deleter, a separate-process cleanup entrypoint, and an opt-in unregistered-key / probe-leftover sweep are in this tree (§13, §15). **Still open:** production cutover, deployed Railway worker. The sweep is not deployed and is not a cutover. |
| **2.2.8** | Fault inject + perf | **Conditionally complete** — class A/B fault injection, in-process recovery drills, and Class C local OS process-kill / fresh-interpreter recovery are in this tree (§14). The hard `launch-slo` CI job (permitted tools, §11) **passes** after hammer/drill remediation; soft measurement stays separate. The late-life completed-tip drill (§12) passed once locally in 14.5 s (test body 10.4 s). Weekly `backend-slow` is wired to run it with `DENT_RUN_COMPLETED_TIP=1`; this commit does not claim that job has run. **Still open:** production cutover. **Concurrent** same-stone 8-worker p95 &lt; 15 ms remains a **documented residual** (prior tip **15.434 ms**; Wave 6 12-run min ~**16.8** / median ~**18.7** / max ~**30 ms**, met_count 0 — campaign **PARKED** / residual **OPEN** / **SLO NOT MET**; accepted `091a800` remasure median **40.061 ms**, met_count **0**; §11) — still not hard-asserted. Class C snapshot bytes live in a test-only directory store or in moto S3 shared across processes (§14). That moto server is not a live bucket and not a cutover. |

---

## 6. Unresolved founder decisions

> **Resolved (Wave 2) — D3–D8 product locks:** permanent UUID retention ON, L=72,
> grain lattice OFF, 12% cap margin, fragments hittable / vanish only at zero mass,
> adaptive-targeting OFF. Source of truth: `docs/engineering/FOUNDER_PRODUCT_LOCKS_D3_D8.md`
> and `backend/physics/product_locks.py`.

- Object-storage provider for production. An S3-compatible adapter is implemented and opt-in (§15). Which bucket/provider to operate, encryption / KMS, and cutover are still unresolved.
- Operational snapshot payload: PostgreSQL `bytea` vs external objects.
- Encryption / KMS.
- RTO / RPO after restore drills.
- Archival cost caps; recovery-time targets.
- Operations ownership (snapshots + partition DDL).
- Copy-under-lock as normal capture path with reconstruction fallback (**implemented as proposed default in Gate 2.2.3**).
- Authorisation for gates after 2.2.3.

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
**COMPLETE** (committed as `0a04f7b`).

### Explicitly not in Gate 2.2.1 (historical note)
Workers/storage/recovery were out of scope; Gate 2.2.2 later proved DENTSNP1 continuation.

---

## 8. Gate 2.2.3 — immutable pinned-state capture

**Status:** Implemented on working tree (uncommitted) against baseline `e0f1642`.

### Implementation
| Path | Role |
|---|---|
| `backend/persistence/pinned_capture.py` | Pin metadata, Stage A/B capture, LE density bytes, DENTSNP1 export-from-capture |
| `backend/persistence/stone_service.py` | `StrikeService.capture_pinned_state` wrapper |
| `backend/persistence/tests/test_pinned_capture.py` | Genuine PostgreSQL capture / concurrency / identity tests |
| `backend/persistence/__init__.py` | Exports |

### Structure
- **Stage A `CapturedPhysicalState`:** immutable `density_le` (`bytes`, LE uint32×`GRID_N`) + scalars + exact-P event-chain digest + asset/hardness/engine IDs; no fingerprint yet.
- **Stage B `PinnedStoneCapture`:** Stage A fields + physical fingerprint computed **after** releasing locks.
- Density is never an `array('I')` alias of live state.

### Exact-P event-chain
- Tip `P`: `stones.event_chain_digest`.
- Historical `P≥1`: `strike_events.event_chain_digest` where `seq=P` (never tip digest).
- `P=0`: genesis digest construction.

### Lock rule
**Never wait on PostgreSQL stone-row locks while holding `transition_lock`.**  
Order: read pin metadata (PG) → release → short transition lock for live copy **or** private `reconstruct_to_seq` without transition lock → fingerprint/export outside locks.

### Acceptance tests (measured)
- Focused: `pytest persistence/tests/test_pinned_capture.py -q` → **21 passed** (Gate 2.2.3 baseline).
- Full persistence on fresh DB `dent_stage223_clean`: **72 passed**.
- Density buffer: **1 492 992 bytes** (`GRID_N * 4`).
- Public committed-strike per-tool p95 &lt; 15 ms: tracked by CI `launch-slo` (§11). Concurrent contention and production cutover are **not** claimed here.

### Explicitly not in Gate 2.2.3
Workers, object storage, upload, metadata CAS publish, `last_verified_*` publication, recovery/fallback, retention, production scheduler/API/Railway, asset freeze, latency remediation. Gates **2.2.4–2.2.8** were out of scope for this gate (Gate **2.2.4** is documented in §9).

---

## 8.1 Gate 2.2.3.1 — immutable capture integrity hardening + performance verification

**Status:** Implemented on the same uncommitted working tree (preserves Gate 2.2.3). HEAD remains `e0f1642`.

### Integrity hardening (Stage B)
Stage B (`verify_captured_physical_state` → `finalize_pinned_capture`) independently verifies the physical state represented by immutable `CapturedPhysicalState.density_le` **after** `transition_lock` release:

1. Density byte length `GRID_N * 4` and LE uint32 decode.
2. Every density value ≤ `DENS_MAX_DFIX`.
3. Recomputed mass / occupied / ISO counts match Stage A scalars.
4. Euclidean identity, material conservation, life bounds.
5. Ordinary + terminal accounting via conservation equation.
6. Completion rules (empty mass/cells and `life_spent == L0` when completed).
7. Topology via a **private** `StoneState` built from captured density + dummy hardness (never installed in shared cache), reusing Stage 1 `_assert_state_invariants` / `connectivity_counts`:
   - Non-completed: `C_iso == 1` and `C_nz == 1`.
   - Completed: Stage 1 empty/completed rules only (no forced connectivity).
8. Physical fingerprint computed from the exact captured density bytes (empty completed → `sha256(b"")`).

Any failed check raises `CaptureError`; callers never receive a partially trusted `PinnedStoneCapture`.

### Lock discipline (unchanged, instrumented)
- Transition-lock hold: live density encode + scalar Stage A construction only.
- Stage B verification, fingerprint, and DENTSNP1 export: fully outside the lock (deterministic instrumentation tests).

### Performance measurements
`CaptureTimings` now records `stage_b_verify_s` and `total_elapsed_s` in addition to lock wait/hold, density encode, fingerprint, and export.

Measured on disposable PG `dent_audit_223` / host Windows 11, Python 3.12.10, 8 CPUs, Cython available (`dent_py312_venv`), warmup 10 + **200** measured tip captures (`use_fast_core=False` for deterministic Python path in Stage B timing; Cython still present in the environment):

| Measurement | n | p50 | p95 | p99 |
|---|---:|---:|---:|---:|
| Transition-lock wait | 200 | 0.015 ms | 0.020 ms | 0.022 ms |
| Transition-lock hold | 200 | 0.817 ms | 1.213 ms | 1.660 ms |
| Density copy/LE encode | 200 | 0.756 ms | 1.134 ms | 1.557 ms |
| Stage B invariant verification | 200 | 500.2 ms | 958.2 ms | 1111.5 ms |
| Physical fingerprint | 200 | 86.6 ms | 168.0 ms | 206.9 ms |
| DENTSNP1 export/compression | 200 | 79.5 ms | 140.1 ms | 181.3 ms |
| Full capture elapsed | 200 | 685.6 ms | 1265.3 ms | 1484.7 ms |
| Additional memory / capture | — | **1 492 992 bytes** (`density_le` = `GRID_N*4`; estimate) | | |

Strike impact (n=60 each; **not** a &lt;15 ms launch claim):

| Mode | p50 | p95 | p99 |
|---|---:|---:|---:|
| Baseline strikes (no capture) | 5.87 ms | 23.57 ms | 25.72 ms |
| Strikes with interleaved capture | 5.75 ms | 18.60 ms | 19.00 ms |

Interpretation: transition-lock hold stays at copy/encode scale (~1 ms p95). Stage B topology/invariant verification, fingerprint, and export are fully outside the lock and dominate wall time. Interleaved capture did not show a clear strike-p95 regression in this sample. This Gate 2.2.3.1 strike sample is **not** the launch-SLO qualification; current hard-gate status is §11 / CI `launch-slo`.

### Regression (Gate 2.2.3.1 working tree)
- `pytest persistence/tests/test_pinned_capture.py -q` → **43 passed** (~248 s) on `dent_audit_223`.
- `pytest persistence/tests -q` → **94 passed** (~771 s) on reset disposable `dent_stage223_clean`.
- `pytest physics/tests -q` → **98 passed** (~311 s).

### Explicitly still not in Gate 2.2.3.1
Out of scope for this gate: snapshot workers, object storage (see Gate **2.2.4** / §9), upload/publication, CAS / `last_verified_*` (see Gate **2.2.5** / §10), recovery, retention/cleanup, production scheduling/API, Railway, asset freeze, launch-latency remediation.

---

## 9. Gate 2.2.4 — storage interface and immutable snapshot objects

**Status:** **Complete** against baseline `239be717` (local commit on `implementation/stage1-physics-core`).

### Responsibilities
| Path | Role |
|---|---|
| `backend/persistence/object_storage.py` | Provider-independent contract: keys, immutable metadata, create-if-absent API, typed errors, atomicity requirements for adapters |
| `backend/persistence/object_storage_memory.py` | **Test-only** in-memory adapter (volatile, not durable, not a production provider) |
| `backend/persistence/tests/test_object_storage.py` | In-memory contract tests (no cloud credentials). S3 coverage is §15. |
| `backend/persistence/__init__.py` | Exports |

Storage handles **immutable byte objects + metadata** only. Pinned capture / DENTSNP1 export remain Gate 2.2.3. Writing an object does **not** publish a verified snapshot or advance `last_verified_*` / CAS pointers.

### Immutable-object semantics
- **Create-only:** `ObjectStorage.put_if_absent` — no overwrite API.
- **Idempotent retry:** identical payload + identical canonical metadata → success with `created=False`.
- **Conflict:** same key with different bytes or metadata → `ImmutableObjectConflictError`; never silent replace.
- **Atomic visibility:** adapters must not expose a key until payload + metadata are complete (memory adapter stages privately then publishes under lock).
- **Integrity:** record `content_sha256` (exact stored bytes) + `size_bytes` + content type / format identity; `get` re-verifies hash and size. This is **object-byte** integrity only — full DENTSNP1 semantic verification is Gate **2.2.5**.

### Object-key convention
```
dent/v1/stones/{stone_id}/snapshots/seq_{P}_sv_{P}/DENTSNP1_v{format_version}.bin
```
- One immutable artifact per `(stone_id, seq=state_version, format_version)`.
- Not a mutable "latest" location.
- Key must match metadata identity fields or the put is rejected.

### Content type
`application/vnd.dent.snapshot.dentsnp1` (`DENTSNP1` magic, format version 1).

### Test adapter limitations
`InMemoryObjectStorage` is process-local and non-durable. It remains the default for unit tests and for `build_object_storage()` when `DENT_OBJECT_STORAGE` is unset. The opt-in S3-compatible adapter is §15. Production provider selection and cutover remain **unauthorised**.

### Verification (Gate 2.2.4 working tree)
- `pytest persistence/tests/test_object_storage.py -q` → **17 passed**.
- `pytest persistence/tests -q` on disposable `dent_stage223_clean` → **111 passed**.
- Physics suite not re-run (no physics/DENTSNP1 format changes in this gate).

### Remaining later gates (at Gate 2.2.4 close)
At Gate 2.2.4 completion, Gates **2.2.5–2.2.8** were still incomplete. Gate **2.2.5** is documented in §10.

---

## 10. Gate 2.2.5 — snapshot verification and CAS publication

**Status:** **Complete** against baseline `dd75e375` (local commit on `implementation/stage1-physics-core`).

### Responsibilities
| Path | Role |
|---|---|
| `backend/persistence/snapshot_publish.py` | Verify stored DENTSNP1 objects; monotonic CAS publish |
| `backend/persistence/migrations/003_snapshot_verification_publish.sql` | Additive registry columns + invariants |
| `backend/persistence/tests/test_snapshot_publish.py` | Verification + CAS concurrency tests |
| `backend/persistence/__init__.py` | Exports |

### Verification inputs / outputs
- **In:** object key, expected `(stone_id, seq=state_version)`, canonical asset, `ObjectStorage`, DSN.
- **Out:** `VerifiedSnapshotArtifact` or typed failure (`SnapshotObjectMissingError`, `SnapshotStorageTransientError`, `SnapshotByteIntegrityError`, `SnapshotArtifactError`, `SnapshotIdentityMismatchError`, `SnapshotMetadataMismatchError`).
- Storage `get` supplies byte integrity; verifier additionally checks key/metadata identity.
- DENTSNP1 semantics via `StoneState.from_snapshot(..., verify_invariants=True)`.
- Historical pin metadata via `read_pin_metadata` at exact P (never tip digest).
- Private `reconstruct_to_seq` cross-check; **no** shared-cache install; **no** `transition_lock`; **no** storage I/O inside the publish TX.

### Authoritative snapshot publication pointer
- `stones.last_snapshot_id` and `stones.last_snapshot_seq` identify the authoritative **latest verified, published snapshot**.
- The referenced artifact is the corresponding row in `stone_snapshots` (object key, hashes, digests, accounting identity).
- These fields advance only through the Gate 2.2.5 transactional CAS publication operation (`SELECT … FOR UPDATE`, then update iff `last_snapshot_seq IS NULL OR last_snapshot_seq < P`).
- The published sequence **must never regress**.
- Same-sequence identical publication is **idempotent**; same-sequence conflicting artifact identity is **rejected** (`SnapshotSameSeqConflictError`).
- A valid older candidate after a newer publish is **superseded** (not invalid).

### Physical-fingerprint verification watermark
- `last_verified_physical_fingerprint`, `last_verified_at_seq`, and `last_verified_at_state_version` form a monotonic **physical-fingerprint verification watermark**.
- This watermark is **not** a second snapshot publication pointer and must **not** be treated as interchangeable with `last_snapshot_*`.
- It does **not** have to equal `last_snapshot_seq` in every lifecycle state.
- On Gate 2.2.5 publication, the watermark advances only when its existing verified sequence is **behind** candidate P (`last_verified_at_seq < P`); otherwise it is left unchanged.
- Genesis may have physical state verified at sequence 0 (bootstrap sets `last_verified_*` to the genesis fingerprint) while `last_snapshot_id` / `last_snapshot_seq` remain **NULL** (no verified snapshot published yet).
- Future recovery or cold-start verification (Gate **2.2.6**) may advance the fingerprint watermark at the recovered tip **without** publishing a new snapshot. A higher fingerprint watermark therefore does **not** imply that a snapshot at that sequence has been published.

### Consistency requirements
- Snapshot pointer and fingerprint watermark have **distinct meanings** and separate invariants; each logical record must be updated only under its own transaction-safe rules.
- Scheduling baseline advances together with successful `last_snapshot_*` publication (not merely because the fingerprint watermark moved).
- Failed verification never updates the publication pointer, fingerprint watermark, or scheduling baseline.

### CAS publication (summary)
- `SELECT ... FOR UPDATE` on `stones`.
- No object-storage I/O inside the publication transaction.
- On success: insert/confirm `stone_snapshots` registry row; CAS-advance `last_snapshot_*`; advance scheduling baseline; conditionally advance `last_verified_*` as above.

### Schema (003)
- `stone_snapshots.object_key`, `content_type`; `payload` nullable with payload-or-object check; `seq = state_version`.
- `stones.last_verified_at_seq = last_verified_at_state_version`.

### Verification (Gate 2.2.5 working tree)
- `pytest persistence/tests/test_snapshot_publish.py -q` → **27 passed**.
- `pytest persistence/tests -q` on disposable `dent_stage223_clean` → **138 passed**.
- `pytest physics/tests/test_dentsnp1_golden_equivalence.py -q` → **36 passed**.

### Remaining limitations / non-blocking findings
- Concurrent conflicting same-sequence publication is covered by `test_concurrent_conflicting_same_seq_exactly_one_wins` (preview). Sequential conflict remains covered as well.
- Full-pipeline PostgreSQL verification coverage is strongest for genesis and ordinary carved states.
- Object-storage provider selection for production remains unresolved. The default adapter is still in-memory. An opt-in S3-compatible adapter exists (§15) and is not a cutover.
- Gates **2.2.6–2.2.8** are **conditionally complete** in this tree for in-process recovery, retention, class A/B fault injection, and Class C local process-kill recovery (§12–§14). They are **not** a claim that production cloud cutover or concurrent contention SLO is done. The S3 adapter in §15 is opt-in. Class C moto coverage is a localhost server shared by two processes (§14), not a cutover.
- Hard launch gate: CI `launch-slo` asserts e2e committed-strike p95 &lt; 15 ms for **chisel k=1, hammer k=100, drill k=1000** (met after remediation; no chisel-only waiver). **Concurrent** 8-worker same-stone p95 remains **unmet** (prior tip **15.434 ms**; campaign **PARKED** / residual still **OPEN** / **SLO NOT MET**; accepted `091a800` remasure median **40.061 ms**, met_count **0**; historical Wave 7 AFTER median ~16.43 ms, met_count 3; documented only, not hard-asserted). PARKED does **not** authorise production cutover.
- Physics genesis asset is **frozen** (Tripo rock 2, 2026-12-12;
  `FROZEN_CANONICAL_V1_TRIPO_ROCK2_BAKE` / `ASSET_FREEZE_RECORD.json`). Persistence tests load this preview file. Its SHA-256 currently matches the stage1 copy, so no provisional fingerprint constants were retargeted. **Stage 2 /
  production cutover** remains incomplete and **not authorised** (`production_cutover:
  not_authorised`).

---

## 11. Launch SLO gate (Wave 3 integrity — per-tool hard gate; concurrent documented only)

**Status:** Gate docs remain **CONDITIONALLY COMPLETE** on correctness/measurement. **Per-tool** launch p95 (chisel k=1, hammer k=100, drill k=1000) is **met** in required CI job `launch-slo` after hammer/drill remediation (commit `ea95158` and follow-ups). **Concurrent** same-stone 8-worker contention remains **SLO NOT MET** / residual **OPEN** (prior tip **15.434 ms**; Wave 6 kept COPY, rolled back pre-lock plan — 12-run min ~**16.8** / median ~**18.7** / max ~**30 ms**, met_count 0). Concurrent campaign is **PARKED**; residual stays **OPEN** / **SLO NOT MET** — **documented only**, not a hard assert. Historical Wave 7 AFTER (median ~**16.43 ms**, met_count **3**). Historical Wave 8 remasure median ~**20.06 ms**, met_count **1**. Accepted `091a800` remasure median **40.061 ms**, met_count **0**. **Production cutover is not authorised.** PARKED does not authorise production.

| Piece | Role |
|---|---|
| `backend/persistence/tests/test_snapshot_perf.py` | Soft **measurement** only (`perf`/`slow`). Green ≠ launch qualification. Report uses `chisel_k1_local_p95_met` — do **not** read as overall SLO. |
| `backend/persistence/tests/test_launch_slo_qualification.py` | Hard assert: chisel k=1, hammer k=100, drill k=1000 each e2e p95 &lt; 15 ms. Concurrent section: one-shot primary sample only; claim fields stay **SLO NOT MET** / residual **OPEN**. |
| `backend/persistence/tests/launch_slo_helpers.py` | Shared primary harness (`measure_concurrent_same_stone`) + reliability aggregation (`reliability_window_summary`). |
| `research/w6_concurrent_reliability.py` | Load-reliability measurement: 12× primary (N=200, 8 workers, warm pool) → min / median / p95 of run p95s + fraction &lt;15 ms. Wave 8 remeasurement uses this method; JSON must record actual `git_sha` / `strike_path_edits`. Not a CI gate. |
| CI job `launch-slo` | Runs the hard assert on PR / push to `main` / schedule / `workflow_dispatch`. Required workflow gate; no `continue-on-error`. Concurrent comment language: **SLO NOT MET** / residual **OPEN** on one-shot; campaign **PARKED**. PARKED does **not** authorise production cutover. |

- Concurrent multi-worker load is **documented separately** (8 workers, same stone). It is not a hard assert and does **not** block the per-tool gate — and **must not** be read as contention SLO met from a quiet one-shot.
- **Harness / method:** Primary = N=200 authoritative same-stone strikes, 8 workers, warm pool (`min_size=max_size`). Reliability = 12 consecutive primaries; report min / median / p95 of those e2e p95 values and the fraction &lt;15 ms. **MET** only if every run &lt;15 ms; otherwise **SLO NOT MET** / residual **OPEN**. Quiet one-shot &lt;15 ms is never MET.
- **Concurrent same-stone p95 &lt; 15 ms** remains a **documented residual** (prior tip **15.434 ms**; was **23.8 ms** at `397973c`; n=200). Wave 5: **`COPY FROM STDIN`** + fenced tip + optimistic pre-`FOR UPDATE` plan — quiet best ~**10.0 ms**, under-load 12-run median ~**45 ms**. Wave 6 **rolled back pre-lock plan**, kept COPY, restored lock order row lock → `transition_lock`; 12-run reliability min ~**16.8** / median ~**18.7** / max ~**30 ms**, met_count 0 (see `research/w6_concurrent_residual_report.json`). It is **not** hard-asserted and **not** claimed met. Chasing it by weakening `synchronous_commit`, TX durability, idempotency, or accounting is **forbidden**.
- **Concurrent campaign PARKED (residual remains OPEN / SLO NOT MET):** Campaign is **PARKED**. PARKED does **not** authorise production cutover. Residual stays **OPEN**. Claim stays **SLO NOT MET**. Quiet one-shot &lt;15 ms is never MET. MET still requires every run in a 12-run window under 15 ms. Method stays N=200 / 8 workers / warm pool / 12-run window. Concurrent stays documented-only. Do **not** add a concurrent hard-assert.
- **Historical Wave 8 (numbers kept):** BEFORE on trunk `0365e95`: min ~**19.29** / median ~**52.42** / p95 ~**105.09** / max ~**122.31 ms**, met_count **0**. Wave 8 remasure on the same Windows host: min **14.94** / median **20.06** / p95 **24.04** / max **39.34 ms**, met_count **1**. That remasure JSON has no phase traces. Unlock-before-COPY and private-clone trials were not landed. Evidence: `research/w8_concurrent_residual_report.json`.
- **Accepted remasure on trunk `091a800`:** Windows host, loopback `dent_concurrent_test`, N=200, 8 workers, warm pool, chisel, 12 runs. met_count **0** of **12**. Per-run e2e p95 ms: **29.893, 143.491, 51.124, 35.795, 40.061, 32.531, 31.781, 62.752, 46.989, 37.760, 50.996, 35.777**. Window of those p95s: min **29.893** / median **40.061** / p95 **62.752** / max **143.491**. **OPEN** / **SLO NOT MET**.
- **Diagnosis remasure on `091a800`:** Same harness, phases kept. 12-run remasure met_count **0**. Per-run e2e p95 ms: **24.779, 22.826, 22.098, 22.964, 21.540, 21.281, 20.274, 64.728, 25.839, 29.483, 35.411, 19.200**. Window: min **19.200** / median **22.964** / p95 **35.411** / max **64.728**. Quiet runs stay above 15 ms with `sql_writes` (mostly copy) as the largest steady phase (median `sql_writes` p95 **8.314 ms**). The slow tail moved in commit: run 8 e2e p95 **64.728** with commit p95 **41.703**; `sql_writes` p95 stayed **9.331**. `physics_evaluate` and `pre_write_cpu` stayed under 1 ms p95.
- **Loaded Cython binary kept as-is:** `backend/physics/_fast_core.cp312-win_amd64.pyd`, size **394240**, date **2026-11-29 19:07:47**, SHA-256 `DDB1EA8D09438FAC05FCE23E5F84B41FE8C3E9BF0AE5716CF5A54F7E8CB08908`. `encode_packed_deltas_fast` is absent. This record does **not** claim the Nov 29 pyd was rebuilt from the Dec 16 pyx.
- **Windows-to-Neon partial sequential p95:** throwaway database `dent_slo_seq_p95`, full samples, `synchronous_commit=on`. Chisel **1732.655** / hammer **1726.498** / drill **1733.203 ms**. None under 15 ms. Label: **partial**. It does **not** replace a Render-host measurement. CI `launch-slo` remains the local-Postgres hard gate. Do not soften 15 ms, sample sizes, or durability.
- **Render-host sequential p95:** **OPEN** / **NOT MEASURED**. `dent-rock` is Free. Free has no dashboard shell, SSH, or one-off jobs. Do not upgrade. Do not invent a host measurement.
- **In-process commit coalescing** (`strike_coalescer.py`, wired from `stone_service`, `397973c`): waiting same-stone strikers share one `FOR UPDATE`, one batch of durable event and idempotency rows, one fenced tip update, and one synchronous commit; fence loss rolls back the whole batch — under the product invariant (§1). Multi-batch planning mutates the live tip in place (restore-on-rollback) instead of forking the density grid under the row lock. Qualification trajectory (same workload, warm pool, n=200): baseline ~632 ms p95 → ~133 ms → ~38.1 ms → **23.8 ms** after coalescing → **15.434 ms** after in-place planning (tip `0842ab9`) → Wave 5 quiet best ~**10.0 ms** (not reliable) → Wave 6 load reliability ~**18.7 ms** median (still unmet). Wave 7 after 12-run median ~**16.43 ms**, met_count **3** — residual **OPEN**. Wave 8 remasure median **20.06 ms**, met_count **1**. Accepted `091a800` remasure median **40.061 ms**, met_count **0**. Campaign **PARKED**. **15 ms is still not reliably met** (not hard-gated). Residual **OPEN** / **SLO NOT MET**. PARKED does **not** authorise production cutover.
- Reduced sample counts on PR (`DENT_LAUNCH_SLO_N_*`) keep runtime bounded; the threshold stays **15 ms** (reduced N increases variance — never used to loosen the gate).
- Do **not** weaken TX durability, idempotency, or accounting to chase latency (including the concurrent residual).
- `test_snapshot_perf.py` also interleaves in-process `recover_stone_state` once a published snapshot exists. That interleave is class A/B measurement only. It is not Class C OS-kill recovery and it is not an overall launch-SLO pass. Class C evidence is the subprocess drill in §14.

---

## 12. Gate 2.2.6 — recovery and fallback

**Status:** **Conditionally complete** in this preview tree.

In-process recovery from published snapshots, older-snapshot fallback, genesis replay, and monotonic `last_verified_*` watermark advancement are implemented. Class C local OS process termination followed by a fresh interpreter is demonstrated in §14. That drill is not a cloud object-storage cutover.

`python -m persistence.snapshot_workers recover` runs the same `recover_stone_state` path in a separate process, for one `--stone-id` or for `--all`, after `build_worker_object_storage` opens the store. It does not capture, upload, or move `last_snapshot_*`. The `StoneCache` it fills is process-local and ends when the process exits. The command is not a Railway service and not a production cutover.

`python -m persistence.snapshot_workers recover-publication` resumes the publication outbox: `snapshot_jobs` left in `uploading` / `verifying` / `publishing` with a pin whose object is already durable get `verify_and_publish_snapshot`, then the job is marked `completed`. This is the designed crash-between-complete-and-publish recovery path. It does not capture or upload. `reconcile-schedule` runs Gate 2.2.1 `reconcile_stone_transactional` only (create/coalesce pending jobs). `claim-capture-upload` advances `pending → claimed → capturing → serializing → uploading` [(→ verify/publish → `completed`)]; `--dry-run` lists without mutating. `prep-pass` chains reconcile → claim-capture-upload → recover-publication for non-production Railway cron (`deploy/workers/`, rock-preview). None of these authorise production cutover. See `docs/engineering/CUTOVER_PREP_WORKERS.md`.

`POST /staging/recover` on the staging API calls `recover_stone_state` for one `stone_id` (default: the configured staging stone). It uses the canonical asset already loaded for the other staging paths and `build_object_storage`, so an unset `DENT_OBJECT_STORAGE` stays in-memory. The route is not on the public preview proxy, not a Railway worker, and not a production cutover. Default object storage is unchanged. Cutover is not authorised.

| Path | Role |
|---|---|
| `backend/persistence/snapshot_recovery.py` | Candidate selection, private reconstruct, cache install |
| `backend/persistence/snapshot_workers.py` | Separate-process `recover`, `recover-publication`, and `reconcile-schedule`. Not deployed. Not a cutover. |
| `backend/persistence/snapshot_publication_recovery.py` | Outbox publication recovery for stuck `uploading`/`verifying`/`publishing` jobs. Not a cutover. |
| `backend/persistence/tests/test_publication_recovery_workers.py` | Crash-between-complete-and-publish, duplicate UUID / D3, final-tap race (exactly one winner). |
| `backend/staging_api.py` | `POST /staging/recover`. Staging HTTP only. Not on the public proxy. Not a cutover. |
| `backend/persistence/reconstruction.py` | `replay_events_after` plus test-only `mid_replay_hook` (default no-op) |
| `backend/persistence/tests/test_snapshot_recovery.py` | Disposable PostgreSQL recovery and fallback (in-memory storage). `test_slow_drill_completed_tip_recovery` is the late-life completed-tip drill (`slow`, `completed_tip`, `DENT_RUN_COMPLETED_TIP=1`). |
| `backend/persistence/tests/test_snapshot_recovery_s3.py` | Published-snapshot recovery, older-snapshot fallback, and bad-artifact skip against moto. Not the default factory. Not a live bucket. |

### What this gate does
- Eligible bases are **published** `stone_snapshots` rows with a non-null `object_key`, newest `seq` first. Uploaded-but-unpublished objects are not candidates.
- `last_snapshot_*` is the publication pointer. Recovery does not move it and does not insert a manufactured snapshot row.
- `last_verified_*` is the fingerprint watermark. After a verified install it may advance when it is behind the tip. A higher watermark does not mean a snapshot was published at that sequence.
- A permanently bad snapshot artifact is skipped. The next older published snapshot, then genesis replay, may still be tried. Artifact failure alone does not quarantine the stone.
- History divergence is classified separately from a bad artifact. If no fully verified state can be installed, recovery fails closed.
- Storage I/O, parse, replay, and fingerprint work run privately. Install takes `stones … FOR UPDATE` before `transition_lock`.

### Still open (do not read the gate row as these)
- A local one-shot `recover` CLI exists (above), and staging exposes `POST /staging/recover`. No scheduler or Railway worker runs recovery. That HTTP route is not on the public proxy. Invoking the CLI or the staging route does not authorise cutover.
- Production cloud object storage is not the default. An opt-in S3-compatible adapter exists (§15). Class A/B recovery tests still use the in-memory adapter, and `test_snapshot_recovery_s3.py` adds parallel moto coverage for published-snapshot recovery, older-snapshot fallback, and bad-artifact skip. That moto run is not a live bucket. Class C uses a test-only directory store and a parallel moto server (§14), not a live bucket. Cutover is not authorised.
- Completed-tip recovery is `test_slow_drill_completed_tip_recovery`. It sets `stones.opening_life_spent` and `life_spent` to L0−1500 with genesis density, seq 0, and `completed` false (the physics golden late-life shape, without a fake `state_version` jump). Two drill strikes then go through `stone_service`: ordinary k_eff 1000, then `terminal_disposal` k_eff 500, which is what sets `stones.completed`. Publish, clear the cache, `recover_stone_state`, and match `reconstruct_to_seq` including `completed=True` and fingerprints. `opening_life_spent` defaults to 0, so other stones still replay from genesis life. This is not a 1_000_000-strike genesis carve. Marked `slow` and `completed_tip`. Default addopts deselect it. It also skips unless `DENT_RUN_COMPLETED_TIP=1`; that skip is not a pass. Weekly `backend-slow` sets the env and selects the test. Local green run on this Windows host: 14.5 s total, 10.4 s in the test body, PostgreSQL at the default `DENT_STAGE21_DSN`. That run closes the “drill never executes” gap. It does not prove a full-L0 carve from life 0. The weekly job has not been observed to run this commit. Not a cutover, not Railway, and not the concurrent 15 ms chase. `test_recovery_completed_stone` stays fixture-only.
- Process-local `transition_lock` / `StoneCache` are not multi-process coordination.

---

## 13. Gate 2.2.7 — retention and cleanup

**Status:** **Conditionally complete** in this preview tree.

The founder retention policy and the durable cleanup protocol are implemented against a lifecycle deleter. The in-memory deleter remains the test default. `S3ObjectStorage` implements the same conditional delete, and `python -m persistence.snapshot_workers retain-cleanup` can run as a separate process. `sweep-orphans` lists snapshot keys that have no registry row and leftover startup probes; `--dry-run` does not delete, and `--apply` exact-match deletes only keys strictly older than the 15-minute apply grace. None of this is deployed, and none of it is a production cutover.

| Path | Role |
|---|---|
| `backend/persistence/snapshot_retention.py` | Planner and cleanup protocol |
| `backend/persistence/object_lifecycle.py` | Exact-match delete, separate from create-only `ObjectStorage` |
| `backend/persistence/migrations/004_snapshot_retention_cleanup.sql` | `object_purged_at` and `snapshot_cleanup_intents` |
| `backend/persistence/tests/test_snapshot_retention.py` | Policy, cleanup, and concurrency proofs |
| `backend/persistence/object_storage_memory.py` | Test-default `ObjectLifecycleDeleter` |
| `backend/persistence/object_storage_s3.py` | Opt-in S3 conditional delete (§15). Not the default. |
| `backend/persistence/snapshot_workers.py` | Separate-process retain-cleanup entrypoint. Railway is not deployed. |

### Policy (unchanged)
- Retain the latest **10** published snapshots by descending `seq`.
- Archival representative for milestone `N * 1_000_000` is the earliest published snapshot whose own `life_spent` is at least that milestone.
- Also always retain the authoritative latest (`last_snapshot_id` / `last_snapshot_seq`).
- A life-spent decrease as `seq` increases blocks automatic cleanup for that stone.
- Cleanup never moves `last_snapshot_*` or `last_verified_*`.

### Protocol
1. Short transaction: lock the stone and snapshot, recheck the plan, insert an `authorized` intent.
2. Outside the transaction: conditional exact-metadata object delete.
3. Short transactions mark `object_deleted`, then set `object_purged_at`, clear `object_key`, and complete the intent.
4. `reconcile_cleanup_intent` resumes an interrupted `authorized` or `object_deleted` intent.
5. If the candidate becomes retained after authorise, the intent is `cancelled` and the object is not deleted.

Recovery skips rows with a blocking cleanup intent, a purged object, or a null `object_key`. There is no durable recovery lease. A selected object that disappears before install is a permanent miss for that candidate; fallback continues.

### Still open
- Production cutover is not authorised. In-memory remains the default. The S3 deleter runs only when `DENT_OBJECT_STORAGE=s3` is set and the endpoint proves conditional writes (§15).
- No Railway worker, cron, or scheduler is deployed. The process entrypoint is optional and local.
- `sweep-orphans --dry-run` lists snapshot keys with no `stone_snapshots.object_key`, skipping cleanup intents retention still owns (including cancelled intents) and canonical keys of active snapshot jobs. `--apply` deletes an orphan only when a fresh check still leaves it unprotected, the object is strictly older than 15 minutes (`ORPHAN_APPLY_GRACE`, from S3 `LastModified` or the in-memory publish time), a second check after a 0.25s pause still leaves it unprotected, and the stored metadata matches the object just read. The pass freezes its clock before that pause. Objects inside the grace, or with no stored timestamp, are skipped; `--dry-run` still lists them and does not delete. Startup probe leftovers under `dent-internal/conditional-write-probe/<uuid>` are swept one exact key at a time and are not covered by the grace window. Completed-intent leftovers whose registry key was already cleared are eligible once they are older than the grace. This is opt-in, not scheduled, and not a cutover. Residual: an unregistered object already older than the grace, with no active job and no protected intent, can still be deleted if `stone_snapshots.object_key` is inserted after the post-pause re-read. The same hole remains when `LastModified` skew makes a new object look older than the grace.

---

## 14. Gate 2.2.8 — fault injection, drills, and performance

**Status:** **Conditionally complete.** Persistence class A/B coverage is in this tree. Class C local process-kill / fresh-interpreter recovery is demonstrated below, on the directory store and on shared moto S3. Per-tool launch p95 hard gate passes CI (§11). Concurrent contention SLO is not met. Production cutover is not authorised.

| Path | Role |
|---|---|
| `backend/persistence/tests/test_snapshot_fault_inject.py` | Injected interrupts across strike, object create, CAS, recovery, and cleanup |
| `backend/persistence/tests/test_snapshot_recovery_drills.py` | End-to-end drills checked against PostgreSQL and an independent `reconstruct_to_seq` |
| `backend/persistence/tests/test_snapshot_perf.py` | Soft measurement only (`perf` / `slow`). See §11. |
| `backend/persistence/tests/test_launch_slo_qualification.py` | Hard per-tool p95 assert (CI `launch-slo`). See §11. |
| `backend/persistence/snapshot_publish.py` | Test-only `after_stone_lock_hook` after `stones … FOR UPDATE` |
| `backend/persistence/tests/test_snapshot_class_c.py` | Class C subprocess drills (`slow` / `class_c`). Directory store plus the same four scenarios on moto S3. Not `s3_live`. Disposable schema. |
| `backend/persistence/tests/class_c_worker.py` | Process A commits the tip; process B is a new interpreter calling `recover_stone_state`. Bytes go to the directory store or to `S3ObjectStorage`. |
| `backend/persistence/tests/class_c_directory_storage.py` | Test-only fsynced directory store. Not S3 and not production. |
| `backend/persistence/tests/class_c_moto_s3.py` | Moto HTTP server on 127.0.0.1 shared by process A and process B. Not `mock_aws()` and not a live bucket. |

### Crash classes (do not conflate)

| Class | Meaning | This tree |
|---|---|---|
| **A** | Deterministic injected exception | Covered by fault-inject hooks |
| **B** | In-process interrupt, then another call in the same process | Covered (retry, reconcile, barrier stress) |
| **C** | OS process kill, then a fresh process | Demonstrated on this Windows host: `subprocess.kill` (TerminateProcess) and `os._exit`, disposable schema, fresh interpreter, `recover_stone_state` checked against the pre-death tip and `reconstruct_to_seq`. The same `subprocess.kill()` is SIGKILL on POSIX; that host was not part of this run. A parallel moto HTTP drill shares one bucket between the two processes. Not a live bucket and not a PostgreSQL-server crash. |

Hooks (`mid_replay_hook`, `after_stone_lock_hook`, `before_get`, `RecoveryProcessInterrupt`) default to no-ops. They do not change durable semantics when unused.

### Class C drill

Process A and process B are separate Python interpreters. They share a disposable PostgreSQL schema (`dent_class_c_<hex>`, `search_path` set on the DSN, dropped at the end) and either a directory on disk or one moto HTTP server. The shared `public` tables are not the write target. `stone_snapshots.payload` stays NULL, which is the normal publish path. The numbered steps below are the directory-store drill. The moto drill uses the same stop and the same recovery checks, with the byte store replaced by that server.

1. Process A bootstraps a stone, commits chisel strikes, and — except in the genesis scenario — captures, fsyncs, and CAS-publishes one snapshot, then commits a further tail (including one miss). It writes the committed tip (sequence, event-chain digest, life, mass, occupancy, iso, completed, snapshot pointer) to a ready file and fsyncs that file.
2. The parent either `subprocess.kill`s process A while it is still alive, or process A calls `os._exit` (`atexit` must not run). For the partial scenario the parent kills process A after a newer object has been fsynced only under `.partial` and after an uncommitted `quarantined=true` update is open.
3. The parent waits until process A's PostgreSQL backends are gone, then checks the committed tip, that `quarantined` is false, and that only renamed directory objects are visible.
4. Process B starts with an empty `StoneCache`, calls `recover_stone_state`, and independently calls `reconstruct_to_seq`. Both must match the pre-death tip. Recovery must not move `last_snapshot_*`.

| Scenario | Stop | What recovery must do |
|---|---|---|
| `durable_hang` | Parent kill after the ready file | Published snapshot plus event tail |
| `durable_os_exit` | `os._exit` after the ready file | Same, with no atexit marker |
| `partial_open_tx` | Parent kill during unpublished object and open transaction | Last published snapshot plus committed tail; partial key invisible; open update rolled back |
| `genesis_hang` | Parent kill, no snapshot | Genesis replay of the committed strikes |

Marked `slow` and `class_c`. Default addopts (`not slow and not launch_slo and not s3_live`) keep this off the PR fast tier. Command: `pytest -o addopts= -m class_c backend/persistence/tests/test_snapshot_class_c.py`.

The directory drills are process-death evidence (another process can read what was fsynced and committed). They are not an S3 round-trip. The moto drills below are a round-trip through `S3ObjectStorage` on moto's HTTP server. Neither drill is a power-loss certificate, a live bucket, a PostgreSQL server crash, or launch-p95 evidence. Neither authorises production cutover.

### Moto S3 (not live)

The same four scenarios also run with `S3ObjectStorage` against one moto HTTP server bound to 127.0.0.1 (`class_c_moto_s3.py`). `mock_aws()` is not used, because it does not survive `os._exit` or a process kill. The parent starts moto, both children construct the real adapter with that endpoint and bucket, and the parent lists snapshot keys on the bucket after the kill. Not `s3_live`, not AWS, MinIO, or LocalStack, and not a cutover.

For `partial_open_tx` on moto, process A holds the same uncommitted `quarantined=true` update, then enters production `put_if_absent`. The test client sleeps before the snapshot `PutObject` is sent. This adapter does not use multipart upload, so there is no visible partial object: the halted key is absent, no multipart upload remains, and recovery still uses the last published snapshot plus the committed tail.

### Performance
- Do **not** mark concurrent contention launch p95 complete or authorise production cutover.
- Hard requirement (CI `launch-slo`): e2e committed-strike p95 &lt; 15 ms for every permitted tool (`PERMITTED_TOOLS = (1, 100, 1000)`). Met in CI after remediation.
- There is no chisel-only waiver.
- Concurrent same-stone load: reported in qualification output only; prior tip full-sample p95 **15.434 ms** after in-place multi-batch tip planning (was **23.8 ms** at `397973c`; prior reports ~130 ms / ~38.1 ms before pool warm-up and coalescing) — **unmet** vs 15 ms after Wave 6 (12-run min ~16.8 / median ~18.7 / max ~30 ms; met_count 0; campaign **PARKED** / residual **OPEN** / **SLO NOT MET**; accepted `091a800` remasure median 40.061 ms, met_count 0), not hard-gated.
- Railway / production-like network performance is not qualified.
- `test_snapshot_perf.py` is soft measurement only. `launch-slo` is the required hard per-tool assert.

### Local verification (this working tree)
PostgreSQL 17.11 at `DENT_STAGE21_DSN` default (`127.0.0.1:5432/dent_stage21`).

```
pytest backend/persistence/tests/test_object_storage.py
      backend/persistence/tests/test_snapshot_retention.py
      backend/persistence/tests/test_snapshot_recovery.py
      backend/persistence/tests/test_snapshot_fault_inject.py
      backend/persistence/tests/test_snapshot_recovery_drills.py -q
→ 99 passed, 1 failed in 608s
```

The failure was `test_drill_storage_unavailable_then_restored`: `SnapshotPublicationError: unknown stone_id=…` while publishing. An isolated rerun of that test passed in 22s. The missing stone row matches another session truncating the shared `dent_stage21` database during the suite. It is not a reproduced recovery-logic defect. Do not treat the suite as a clean pass while that shared database is in use.

Default `pytest` addopts collect those correctness tests (they are not marked `slow`). `test_snapshot_perf.py` and `test_launch_slo_qualification.py` stay deselected (`slow` / `launch_slo`). `s3_live` is also deselected; moto adapter tests are not.

A reduced-sample smoke of `test_snapshot_perf.py` (`DENT_LAUNCH_SLO_N_CHISEL=8` and similarly small hammer/drill/concurrent counts) passed in 25s. That only checks the harness, including the in-process recovery interleave. It is **not** a p95 qualification and must not be cited as launch SLO evidence. The hard `launch-slo` assert was not run.

Class C on this Windows host (`subprocess.kill` is TerminateProcess here; POSIX SIGKILL is the same call and was not run on this machine):

```
pytest -o addopts= -m class_c backend/persistence/tests/test_snapshot_class_c.py -q
→ 4 passed, 3 deselected in 68s
```

The four drills were `durable_hang`, `durable_os_exit`, `partial_open_tx`, and `genesis_hang`. Each fresh interpreter reported `matches_independent` and `matches_ready_tip`. Snapshot scenarios recovered tip seq 4 from snapshot seq 2 with 2 events replayed. The partial-object drill left `quarantined` false and did not publish the halted key. Genesis replay recovered tip seq 3 with no snapshot. Disposable schemas were dropped. Default addopts still deselect these drills (`--collect-only` keeps the 3 directory-store contract tests and drops the Class C tests). This run does not qualify launch p95 and does not authorise cutover.

The same marker on this Windows host later ran those four directory drills and the four moto drills together (`S3ObjectStorage` on a 127.0.0.1 moto HTTP server shared by the two processes; not `mock_aws()`, not `s3_live`):

```
pytest -o addopts= -m class_c backend/persistence/tests/test_snapshot_class_c.py -q
→ 8 passed, 3 deselected in 140s
```

The passing moto tests checked the same tip contract: snapshot scenarios recovered tip seq 4 from snapshot seq 2 with 2 events replayed; genesis recovered tip seq 3 with no snapshot object; `quarantined` stayed false. The moto partial drill killed process A before `PutObject` was sent, left that key absent, and left no multipart upload. Selecting `-m s3_live` on this file collects nothing. The fast tier still runs only the 3 directory-store contract tests (3 passed, 8 deselected). This run does not qualify launch p95 and does not authorise cutover.

### Also still open
- Durable PostgreSQL completed-tip recovery is the late-life drill in §12 (`test_slow_drill_completed_tip_recovery`). It passed once locally in 14.5 s (test body 10.4 s): opening life L0−1500, then two `stone_service` drill strikes, the second `terminal_disposal` setting `stones.completed`, then publish, cache clear, `recover_stone_state`, and `reconstruct_to_seq` agreeing including `completed=True` and fingerprints. That is not a 1_000_000-strike genesis carve. Weekly `backend-slow` sets `DENT_RUN_COMPLETED_TIP=1` so the test is selected; this commit does not claim that job has run. Without the env the test skips, and the skip is not a pass. Cutover is not authorised. The concurrent 15 ms chase remains a documented residual (prior tip 15.434 ms; Wave 6 still unmet; campaign **PARKED** / residual **OPEN** / **SLO NOT MET**; §11). PARKED does **not** authorise production cutover.
- Cloud object storage is opt-in only (§15). It is not the default, and no Railway snapshot/retention worker is deployed.
- Class C covers local process death and a fresh interpreter on a disposable schema (§14), including moto S3 shared by the two processes. It does not cover killing PostgreSQL, power loss, a background recovery worker, or a live bucket.
- Per-tool launch p95 is hard-gated and passes CI (§11). Concurrent contention p95 &lt; 15 ms remains a documented residual (prior tip 15.434 ms; Wave 6 accepted min ~16.8 / median ~18.7 / max ~30 ms, met_count 0; campaign **PARKED** / residual **OPEN** / **SLO NOT MET**; accepted `091a800` remasure median 40.061 ms, met_count 0; §11), **not** met, **not** claimed, and **not** hard-gated.
- Canonical asset file is the frozen preview rock. Production cutover remains not authorised (`production_cutover: not_authorised`).

---

## 15. Opt-in S3-compatible object storage (not a cutover)

**Status:** Implemented on this preview tree. **Not production.** Default storage is still in-memory. `production_cutover: not_authorised`. No Railway worker is defined or deployed. This section does not authorise switching CI, recovery tests, or the live app onto a bucket.

### What landed
| Path | Role |
|---|---|
| `backend/persistence/object_storage_s3.py` | S3-compatible `ObjectStorage` and `ObjectLifecycleDeleter` (boto3). Single conditional `PutObject` (`If-None-Match: *`). Conditional `DeleteObject` (`If-Match`). Lists the snapshot prefix and the startup-probe prefix. Probe leftover delete is one exact key, also `If-Match`. No multipart, no overwrite, no unconditional snapshot delete. |
| `backend/persistence/object_storage_config.py` | Env selection. Unset → new in-memory store. `s3` with missing or unsafe settings raises `ObjectStorageConfigError` and does not fall back. |
| `backend/persistence/snapshot_workers.py` | Separate-process `verify-publish`, `recover-publication`, `reconcile-schedule`, `recover`, `retain-cleanup`, and `sweep-orphans`. None of these are a cutover (§12, §13). Capture/claim of pending jobs remains open. |
| `backend/persistence/tests/test_object_storage_s3.py` | Adapter contract against moto. Runs in the default suite. Not a live bucket. |
| `backend/persistence/tests/test_snapshot_recovery_s3.py` | Class A/B recovery against that adapter (published snapshot, older-snapshot fallback, bad-artifact skip). Direct `S3ObjectStorage` construction. Not the default factory. Not a live bucket. |
| `backend/persistence/tests/test_object_storage_s3_live.py` | Opt-in live round-trip (`s3_live`). Fails if selected without a working endpoint. |
| `backend/persistence/tests/test_snapshot_workers.py` | Worker refuses implicit memory and incomplete S3 settings before opening PostgreSQL. |

Startup refuses the process unless the endpoint honors conditional create. The probe object is `dent-internal/conditional-write-probe/<uuid>` and is deleted before snapshot traffic. That prefix is not a snapshot key.

Worker processes refuse implicit memory. An empty in-memory store would report every object absent, and retention would still complete the PostgreSQL purge. `DENT_OBJECT_STORAGE=memory` is accepted only with `DENT_OBJECT_STORAGE_ALLOW_MEMORY=1`, and the process prints that this is not production.

`verify-publish` verifies an object that is already stored and CAS-publishes it. It does not capture, serialize, upload, or advance `snapshot_jobs`.

`recover` calls `recover_stone_state` for one `--stone-id` or for `--all`. It does not capture, upload, or move `last_snapshot_*`. It is not a Railway service and it does not authorise cutover.

### Environment
| Variable | Required when | Meaning |
|---|---|---|
| `DENT_OBJECT_STORAGE` | Workers: always. Library: optional, default `memory` | `memory` or `s3`. Any other value fails closed. |
| `DENT_OBJECT_STORAGE_ALLOW_MEMORY` | Worker + memory | Must be `1` or the worker refuses memory. |
| `DENT_S3_ENDPOINT_URL` | `s3` | Absolute `http` or `https` URL. No embedded credentials. For AWS, set the regional endpoint explicitly (`https://s3.<region>.amazonaws.com`). |
| `DENT_S3_BUCKET` | `s3` | Lowercase bucket name. Not created by the adapter. |
| `DENT_S3_ACCESS_KEY_ID` | `s3` | Access key. Not logged. |
| `DENT_S3_SECRET_ACCESS_KEY` | `s3` | Secret key. Not logged. |
| `DENT_S3_REGION` | no | Default `us-east-1`. |
| `DENT_S3_ADDRESSING_STYLE` | no | `path` (default) or `virtual`. |
| `DENT_STAGE21_DSN` | workers | PostgreSQL DSN. Not printed. |
| `DENT_S3_INTEGRATION` | live test only | Must be `1` together with `-m s3_live`. |

Install the adapter with the persistence requirements (boto3 and moto). Do not add them to `backend/requirements.txt`. The live SQLite app does not import the S3 client unless `s3` is selected.

### How to run
From `backend`, after `pip install -r persistence/requirements.txt`:

```
pytest persistence/tests/test_object_storage.py persistence/tests/test_object_storage_s3.py persistence/tests/test_snapshot_workers.py -q
```

That moto run is the automated cloud-adapter coverage. It does not contact AWS, MinIO, or LocalStack.

Class A/B recovery against the same moto adapter (PostgreSQL required; the tests skip if the database is down). This does not select the default factory and is not a live bucket:

```
pytest persistence/tests/test_snapshot_recovery_s3.py -q
```

Live bucket (disposable), fails closed if the endpoint is down or ignores conditional writes:

```
# PowerShell
$env:DENT_S3_INTEGRATION = "1"
$env:DENT_S3_ENDPOINT_URL = "http://127.0.0.1:9000"
$env:DENT_S3_BUCKET = "dent-snapshots"
$env:DENT_S3_ACCESS_KEY_ID = "minio"
$env:DENT_S3_SECRET_ACCESS_KEY = "minio-secret"
$env:DENT_S3_ADDRESSING_STYLE = "path"
pytest -o addopts= -m s3_live persistence/tests/test_object_storage_s3_live.py -q
```

Worker processes (no Railway unit):

```
$env:DENT_OBJECT_STORAGE = "s3"
$env:DENT_S3_ENDPOINT_URL = "http://127.0.0.1:9000"
$env:DENT_S3_BUCKET = "dent-snapshots"
$env:DENT_S3_ACCESS_KEY_ID = "minio"
$env:DENT_S3_SECRET_ACCESS_KEY = "minio-secret"
$env:DENT_STAGE21_DSN = "postgresql://..."
python -m persistence.snapshot_workers verify-publish --stone-id <uuid> --seq <n> --asset <path-to-dent_stone_v1.bin>
python -m persistence.snapshot_workers recover-publication --stone-id <uuid> --asset <path-to-dent_stone_v1.bin>
python -m persistence.snapshot_workers reconcile-schedule --all
python -m persistence.snapshot_workers retain-cleanup --stone-id <uuid>
python -m persistence.snapshot_workers retain-cleanup --all --interval 60
python -m persistence.snapshot_workers sweep-orphans --dry-run
python -m persistence.snapshot_workers sweep-orphans --apply
```


`--all` is required when `--stone-id` is omitted. Exit `0` success, `1` operational failure (including a blocked retention plan), `2` configuration. One-shot is the default. `--interval` repeats cleanup until a failure or interrupt. A blocked plan does not delete that stone.

### Still not production
- No cutover. The default factory and the existing in-memory unit tests stay on in-memory storage. Class A/B moto recovery tests construct `S3ObjectStorage` directly and do not change that default. Class C (§14) keeps its directory store and also runs the same four scenarios against this adapter on a moto server. That is not a live bucket and not a cutover.
- No Railway service, cron, or process supervisor is deployed. Running the module locally is optional.
- Capture, serialization, and upload are not performed. `snapshot_jobs` is not claimed or completed by these entrypoints.
- Encryption / KMS / SSE is not configured.
- Bucket versioning is not supported. Conditional deletes assume an unversioned bucket.
- Unregistered snapshot keys and startup-probe leftovers are listed only when `sweep-orphans` is invoked. `--apply` is required before any delete, and it refuses snapshot keys that are not strictly older than the 15-minute apply grace. A crashed startup probe can leave a key under `dent-internal/conditional-write-probe/<uuid>`; that command can remove the exact key. This is not scheduled and not a cutover.
- Corrupt objects (metadata or bytes) are not auto-deleted.
- Per-tool launch p95 passes CI `launch-slo`; concurrent contention remains unmet (campaign **PARKED** / residual **OPEN** / **SLO NOT MET**; documented only). PARKED does **not** authorise production cutover. The Class C moto drills (§14) show process A and process B can share this adapter through a moto server. They are not live-bucket evidence and not launch-p95 evidence.
- The endpoint must implement S3 conditional writes and conditional deletes (AWS conditional writes, or a compatible MinIO / LocalStack release). There is no fallback path.
