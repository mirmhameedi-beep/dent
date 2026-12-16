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
- Public committed-strike p95 **&lt; 15 ms** remains unmet for all permitted tools; snapshots do not claim to solve it. Soft measurement must not be read as overall SLO pass (see §11 / CI `launch-slo`).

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
| **2.2.4** | Object storage interface | **Complete** (this commit) |
| **2.2.5** | Verify + CAS publish | **Complete** (this commit) |
| **2.2.6** | Recovery + older-snapshot fallback | **Conditionally complete** — in-process published-snapshot recovery, older-snapshot fallback, and fingerprint-watermark rules are in this tree (§12). **Still open:** Class C OS process-kill / fresh-process restart, background recovery worker, cloud object storage. |
| **2.2.7** | Retention + cleanup | **Conditionally complete** — planner, durable cleanup intents, and in-memory exact-match delete are in this tree (§13). **Still open:** cloud lifecycle adapter, retention worker, unregistered orphan cleanup. |
| **2.2.8** | Fault inject + perf | **Conditionally complete** — class A/B fault injection and recovery drills are in this tree (§14). Soft measurement and the hard `launch-slo` job stay as in §11 (expected fail until all-tool p95 is met). **Still open:** Class C, durable completed-tip recovery, overall supported-tool p95 &lt; 15 ms (no chisel-only waiver). |

---

## 6. Unresolved founder decisions

- Object-storage provider.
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
- Public committed-strike p95 &lt; 15 ms: **not claimed**.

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

Interpretation: transition-lock hold stays at copy/encode scale (~1 ms p95). Stage B topology/invariant verification, fingerprint, and export are fully outside the lock and dominate wall time. Interleaved capture did not show a clear strike-p95 regression in this sample; public committed-strike p95 **&lt; 15 ms** remains unmet.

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
| `backend/persistence/tests/test_object_storage.py` | Deterministic contract tests (no cloud credentials) |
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
`InMemoryObjectStorage` is process-local and non-durable. It exists solely to prove the interface contract. Production provider selection remains an **unresolved founder decision**.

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
- Object-storage provider selection remains unresolved (in-memory adapter only).
- Gates **2.2.6–2.2.8** are **conditionally complete** in this tree for in-process recovery, retention, and class A/B fault injection (§12–§14). They are **not** a claim that Class C OS-kill recovery, cloud object storage, or overall launch p95 is done.
- Public committed-strike p95 &lt; 15 ms remains unmet for **all permitted tools** (chisel may pass locally; hammer k=100 / drill k=1000 do not). There is **no** chisel-only waiver.
- Physics genesis asset is **frozen** (Tripo rock 2, 2026-12-12;
  `FROZEN_CANONICAL_V1_TRIPO_ROCK2_BAKE` / `ASSET_FREEZE_RECORD.json`). Persistence tests load this preview file. Its SHA-256 currently matches the stage1 copy, so no provisional fingerprint constants were retargeted. **Stage 2 /
  production cutover** remains incomplete and **not authorised** (`production_cutover:
  not_authorised`).

---

## 11. Launch SLO gate (Wave 3 integrity — honest fail until remediated)

**Status:** Gate docs remain **CONDITIONALLY COMPLETE** on correctness/measurement; **overall supported-tool launch p95 is unmet**. CI job `launch-slo` is expected to **fail** until remediated.

| Piece | Role |
|---|---|
| `backend/persistence/tests/test_snapshot_perf.py` | Soft **measurement** only (`perf`/`slow`). May pass while SLO unmet. Report uses `chisel_k1_local_p95_met` — do **not** read as overall SLO. |
| `backend/persistence/tests/test_launch_slo_qualification.py` | Hard assert: chisel k=1, hammer k=100, drill k=1000 each e2e p95 &lt; 15 ms. |
| CI job `launch-slo` | Runs the hard assert on PR / push to `main` / schedule / `workflow_dispatch`. No `continue-on-error`. |

- Concurrent multi-worker load is **documented separately** (noisy under CI); it is not a hard assert and does **not** authorize claiming overall SLO met without hammer/drill.
- Reduced sample counts on PR (`DENT_LAUNCH_SLO_N_*`) keep runtime bounded; the threshold stays **15 ms** (reduced N increases variance — never used to loosen the gate).
- Do **not** weaken TX durability, idempotency, or accounting to chase latency.
- `test_snapshot_perf.py` also interleaves in-process `recover_stone_state` once a published snapshot exists. That interleave is class A/B measurement only. It is not Class C OS-kill recovery and it is not an overall launch-SLO pass.

---

## 12. Gate 2.2.6 — recovery and fallback

**Status:** **Conditionally complete** in this preview tree.

In-process recovery from published snapshots, older-snapshot fallback, genesis replay, and monotonic `last_verified_*` watermark advancement are implemented. This is not a claim that a killed OS process can be restarted onto the same stone, and it is not a cloud object-storage adapter.

| Path | Role |
|---|---|
| `backend/persistence/snapshot_recovery.py` | Candidate selection, private reconstruct, cache install |
| `backend/persistence/reconstruction.py` | `replay_events_after` plus test-only `mid_replay_hook` (default no-op) |
| `backend/persistence/tests/test_snapshot_recovery.py` | Disposable PostgreSQL recovery and fallback |

### What this gate does
- Eligible bases are **published** `stone_snapshots` rows with a non-null `object_key`, newest `seq` first. Uploaded-but-unpublished objects are not candidates.
- `last_snapshot_*` is the publication pointer. Recovery does not move it and does not insert a manufactured snapshot row.
- `last_verified_*` is the fingerprint watermark. After a verified install it may advance when it is behind the tip. A higher watermark does not mean a snapshot was published at that sequence.
- A permanently bad snapshot artifact is skipped. The next older published snapshot, then genesis replay, may still be tried. Artifact failure alone does not quarantine the stone.
- History divergence is classified separately from a bad artifact. If no fully verified state can be installed, recovery fails closed.
- Storage I/O, parse, replay, and fingerprint work run privately. Install takes `stones … FOR UPDATE` before `transition_lock`.

### Still open (do not read the gate row as these)
- Class C: actual OS process termination followed by a fresh process restart. Not demonstrated.
- Background recovery worker and HTTP surface. Not implemented.
- Production / cloud object storage. Unresolved. Tests use the in-memory adapter.
- Online carve-to-completion of a durable PostgreSQL completed tip. Not demonstrated. The completed DENTSNP1 fixture load is covered; the live tip flag is checked against PostgreSQL.
- Process-local `transition_lock` / `StoneCache` are not multi-process coordination.

---

## 13. Gate 2.2.7 — retention and cleanup

**Status:** **Conditionally complete** in this preview tree.

The founder retention policy and the durable cleanup protocol are implemented against the in-memory lifecycle deleter. There is no cloud lifecycle adapter and no retention worker.

| Path | Role |
|---|---|
| `backend/persistence/snapshot_retention.py` | Planner and cleanup protocol |
| `backend/persistence/object_lifecycle.py` | Exact-match delete, separate from create-only `ObjectStorage` |
| `backend/persistence/migrations/004_snapshot_retention_cleanup.sql` | `object_purged_at` and `snapshot_cleanup_intents` |
| `backend/persistence/tests/test_snapshot_retention.py` | Policy, cleanup, and concurrency proofs |
| `backend/persistence/object_storage_memory.py` | Test-only `ObjectLifecycleDeleter` |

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
- No production cloud lifecycle adapter. The in-memory deleter is test-only.
- No background retention worker or cron.
- Unregistered orphan objects are not listed or auto-deleted.

---

## 14. Gate 2.2.8 — fault injection, drills, and performance

**Status:** **Conditionally complete.** Persistence class A/B coverage is in this tree. Overall launch p95 is not complete. Class C is not demonstrated.

| Path | Role |
|---|---|
| `backend/persistence/tests/test_snapshot_fault_inject.py` | Injected interrupts across strike, object create, CAS, recovery, and cleanup |
| `backend/persistence/tests/test_snapshot_recovery_drills.py` | End-to-end drills checked against PostgreSQL and an independent `reconstruct_to_seq` |
| `backend/persistence/tests/test_snapshot_perf.py` | Soft measurement only (`perf` / `slow`). See §11. |
| `backend/persistence/tests/test_launch_slo_qualification.py` | Hard all-tool p95 assert. Expected fail until remediated. See §11. |
| `backend/persistence/snapshot_publish.py` | Test-only `after_stone_lock_hook` after `stones … FOR UPDATE` |

### Crash classes (do not conflate)

| Class | Meaning | This tree |
|---|---|---|
| **A** | Deterministic injected exception | Covered by fault-inject hooks |
| **B** | In-process interrupt, then another call in the same process | Covered (retry, reconcile, barrier stress) |
| **C** | OS process kill, then a fresh process | **Not demonstrated** |

Hooks (`mid_replay_hook`, `after_stone_lock_hook`, `before_get`, `RecoveryProcessInterrupt`) default to no-ops. They do not change durable semantics when unused.

### Performance
- Do **not** mark overall launch p95 complete.
- The requirement remains e2e committed-strike p95 &lt; 15 ms for every permitted tool (`PERMITTED_TOOLS = (1, 100, 1000)`).
- There is no chisel-only waiver.
- Local chisel results, when measured, are chisel-only. Hammer k=100 and drill k=1000 remain in scope.
- Railway / production-like network performance is not qualified.
- `test_snapshot_perf.py` may pass while the SLO is unmet. `launch-slo` is the hard assert and is expected to fail until hammer and drill are remediated.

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

Default `pytest` addopts collect those correctness tests (they are not marked `slow`). `test_snapshot_perf.py` and `test_launch_slo_qualification.py` stay deselected (`slow` / `launch_slo`).

A reduced-sample smoke of `test_snapshot_perf.py` (`DENT_LAUNCH_SLO_N_CHISEL=8` and similarly small hammer/drill/concurrent counts) passed in 25s. That only checks the harness, including the in-process recovery interleave. It is **not** a p95 qualification and must not be cited as launch SLO evidence. The hard `launch-slo` assert was not run.

### Also still open
- Durable PostgreSQL completed-tip recovery (full carve-to-completion) is not demonstrated.
- Cloud object storage and deployed snapshot/retention workers are not implemented.
- Class C OS process-kill / fresh-process restart is not demonstrated.
- Overall supported-tool launch p95 &lt; 15 ms is not met and is not claimed.
- Canonical asset file is the frozen preview rock. Production cutover remains not authorised.
