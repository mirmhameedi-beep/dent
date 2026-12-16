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
- Retain latest **10** operational snapshots (founder-resolved Gate 2.2.7: latest 10 **published** rows by descending `seq`; no separate operational type column).
- Retain **one** archival snapshot per **1,000,000** life units (founder-resolved: **derived** role — earliest published snapshot with absolute historical `life_spent >= N × 1_000_000`; see §12).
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
| **2.2.1** | Schema + durable reconciler + coalescing + PG tests | **Complete** (`0a04f7b`) |
| **2.2.2** | DENTSNP1 golden equivalence + completed-flag validation | **Complete** (`e0f1642`) |
| **2.2.3** | Immutable pinned capture | **Complete** (`239be717`) including Gate 2.2.3.1 |
| **2.2.4** | Object storage interface | **Complete** (this commit) |
| **2.2.5** | Verify + CAS publish | **Complete** (this commit) |
| **2.2.6** | Recovery + older-snapshot fallback | **Complete** (`c56d2ed`) |
| **2.2.7** | Retention + cleanup | **Complete** (`6f2d05b`) |
| **2.2.8** | Fault inject + perf | **Conditionally complete** (correctness accepted; overall supported-tool launch p95 unmet) |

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
- Concurrent conflicting same-sequence publication is not yet covered by a dedicated threaded test (sequential conflict is covered).
- Full-pipeline PostgreSQL verification coverage is strongest for genesis and ordinary carved states.
- Object-storage provider selection remains unresolved.
- Gate **2.2.6** recovery is documented in §11; Gates **2.2.7–2.2.8** remain incomplete (retention, fault-inject/perf, production provider, workers, Railway/API).
- Public committed-strike p95 &lt; 15 ms remains unmet.
- Physics genesis asset is **frozen** (Tripo rock 2, 2026-12-12;
  `FROZEN_CANONICAL_V1_TRIPO_ROCK2_BAKE` / `ASSET_FREEZE_RECORD.json`). **Stage 2 /
  production cutover** remains incomplete and **not authorised** (`production_cutover:
  not_authorised`).

---

## 11. Gate 2.2.6 — Recovery and Fallback

**Status:** Implemented in this working tree (not yet committed).
**Module:** `backend/persistence/snapshot_recovery.py`
**Replay helper:** `replay_events_after` in `backend/persistence/reconstruction.py`
**Tests:** `backend/persistence/tests/test_snapshot_recovery.py`

### Candidate selection
- Eligible recovery bases are **published** `stone_snapshots` registry rows with a non-null `object_key`, ordered by descending `seq`.
- Uploaded-but-unpublished storage objects are never candidates.
- `stones.last_snapshot_id` / `last_snapshot_seq` is the authoritative latest publication pointer. Recovery validates that the pointer agrees with its referenced registry row and that the newest published seq matches the pointer when set.
- `last_verified_*` is **never** used to locate snapshot objects.

### Snapshot-based reconstruction
For candidate sequence P and authoritative tip T:
1. Retrieve the exact object via Gate 2.2.4 `ObjectStorage.get`.
2. Run full Gate 2.2.5 `verify_stored_snapshot` (byte integrity, DENTSNP1 semantics, historical pin at P, private reconstruct-to-P cross-check).
3. Confirm verified artifact identity against the `stone_snapshots` row.
4. Load validated DENTSNP1 into a **private** `StoneState`.
5. Replay accepted PostgreSQL events from P+1 through T via `replay_events_after` (same deterministic engine path as `reconstruct_to_seq`).
6. Independently reconstruct the physical state; compute its physical fingerprint from that reconstructed state (there is **no** current-tip fingerprint column on `stones` to compare against).
7. Check the reconstructed state against authoritative tip metadata that PostgreSQL actually stores: `seq` / `state_version`, event-chain digest, life/accounting, mass, occupancy / ISO occupancy, and completion.
8. When install succeeds and `last_verified_at_seq` is behind T, advance the physical-fingerprint watermark using the reconstructed fingerprint. Do **not** treat watermark advancement as proof that a snapshot was published at T.

### Fallback order and failure handling
1. Newest eligible published snapshot.
2. On a **permanent snapshot artifact** failure (missing object, byte-integrity, corrupt DENTSNP1, identity/metadata mismatch, etc.), skip that candidate and try the next older eligible published snapshot. Artifact failure alone does **not** quarantine the stone.
3. Transient storage / connectivity failures are recorded and are **not** marked as permanent corruption; older candidates or genesis may still be attempted.
4. When no snapshot base is usable, attempt full genesis replay (`reconstruct_to_seq` from canonical asset through T).
5. A failure that indicates **authoritative history divergence** (event-chain / command-replay disagreement with PostgreSQL) is classified separately from ordinary bad-snapshot failures. Older candidates and genesis may still be attempted because the same history must be revalidated from each base; history divergence is **not** concealed by reporting a successful snapshot recovery when history cannot be verified.
6. After eligible bases are exhausted, if no fully verified physical state can be established → **fail closed** (no cache install). Quarantine applies only under the **existing** reconstruction policy when authoritative history itself is inconsistent.

### Cache installation and concurrency
- All storage I/O, parsing, replay, and fingerprint work run **privately** outside `StoneCache.transition_lock`.
- Final install: short transaction `SELECT … FOR UPDATE` on `stones`, tip recheck, optional private extend if tip advanced, then `transition_lock` (same order as the strike path — **no lock inversion**).
- Install only when recovered `seq` / `state_version` match the locked tip and accounting/digest match.
- Concurrent recoveries cannot regress a newer cache entry.
- Failure before successful install leaves the existing cache unchanged.
- `pre_install_hook` (tests only) exercises concurrent tip advancement.

### Fingerprint watermark vs snapshot pointer
- Successful recovery **does not** move `last_snapshot_id` / `last_snapshot_seq` and does **not** insert a manufactured `stone_snapshots` row.
- After verified recovery to tip T, recovery may monotonically advance `last_verified_*` when `last_verified_at_seq < T` (CAS-style conditional update under the install transaction).
- A higher fingerprint watermark does **not** imply a snapshot was published at that sequence.

### Lock ordering
1. Private reconstruct (no locks).
2. `BEGIN` → `stones … FOR UPDATE`.
3. Tip recheck / optional rollback + private extend.
4. `transition_lock` → cache install + optional watermark update → `COMMIT`.

### Test coverage and results (Gate 2.2.6 / 2.2.6.1 working tree)
- Focused (Gate 2.2.6.1): `pytest persistence/tests/test_snapshot_recovery.py -q` → **29 passed** on disposable `dent_stage2261_accept` (adds unpublished-object exclusion, pointer-inconsistency fail-closed, FOR UPDATE≺transition_lock instrumentation, cache anti-regression).
- Full persistence (Gate 2.2.6 baseline): `pytest persistence/tests -q` → **164 passed** (~959 s) on fresh disposable `dent_stage226_recovery`.
- DENTSNP1 golden: `pytest physics/tests/test_dentsnp1_golden_equivalence.py -q` → **36 passed**.
- Covers genesis / ordinary / tail / mixed reject / fallback (invalid, missing, byte-integrity, multi-invalid, all-unusable→genesis) / transient classification / tip-ahead accounting / cache failure isolation / concurrent strike extend / concurrent recovery / no transition-lock during storage get / install FOR UPDATE before transition_lock / unpublished storage object exclusion / pointer inconsistency fail-closed / cache anti-regression / pointer preservation / watermark advance & non-regression / no manufactured snapshot row.

### Remaining limitations
- Online carve-to-completion inside Gate 2.2.6 PG tests is not exercised end-to-end (completed DENTSNP1 fixture load is covered; live tip `completed` flag is asserted against PostgreSQL).
- Process-local `transition_lock` / `StoneCache` are not global multi-process coordination; PostgreSQL tip + `FOR UPDATE` remain the cross-process authority.
- No background recovery worker or HTTP surface (out of scope).
- Production object-storage provider still unresolved.
- Gate **2.2.7** retention/cleanup is documented in §12; Gate **2.2.8** remains incomplete.
- Public committed-strike p95 &lt; 15 ms remains unmet.
- Physics genesis frozen (Tripo rock 2 / `FROZEN_CANONICAL_V1_TRIPO_ROCK2_BAKE`); production cutover not authorised.

---

## 12. Gate 2.2.7 — Snapshot Retention and Cleanup

**Status:** Implemented in this working tree (not yet committed).
**Modules:** `backend/persistence/snapshot_retention.py`, `backend/persistence/object_lifecycle.py`
**Migration:** `backend/persistence/migrations/004_snapshot_retention_cleanup.sql`
**Tests:** `backend/persistence/tests/test_snapshot_retention.py`
**Recovery coordination:** `snapshot_recovery._list_published_candidates` excludes durable cleanup intents / purged objects.

### Founder-approved retention policy (locked)

#### Operational
- Retain the **latest 10 published** snapshots per stone, ordered by descending `seq`.
- Every published `stone_snapshots` row is eligible for consideration.
- **No** operational/archival discriminator column and **no** snapshot kind/role migration for roles.

#### Archival (derived)
- Milestone `M_N = N * 1_000_000` for each positive integer `N`.
- Representative = **earliest** published snapshot (lowest `seq`) with absolute historical `life_spent >= M_N`.
- Basis is the snapshot’s own stored absolute cumulative `life_spent` (not tip life, not deltas, not time).
- The same snapshot may represent **multiple** milestones if it is the first published row to reach each.
- Do **not** invent missing snapshots or synthetic registry rows for unreached milestones.

#### Retained set
```
retain = latest_10_operational
       ∪ archival_milestone_representatives
       ∪ authoritative_latest (last_snapshot_id / last_snapshot_seq)
```
Operational and archival roles **may overlap**; a multi-role snapshot is retained once.

#### Monotonicity
- Expect `life_spent` nondecreasing as `seq` increases.
- Violation → anomaly; **automatic cleanup blocked** for that stone until investigated.

#### Pointer vs watermark
- `last_snapshot_*` remains the publication pointer and is always protected from cleanup.
- `last_verified_*` is **never** a snapshot locator and is **not** modified by cleanup.

### Retention planner
- `plan_snapshot_retention(conn, stone_id=...)` — read-only, deterministic, no object-storage I/O.
- Returns operational / archival / both / authoritative latest / unique retained set / cleanup candidates / anomalies / cleanup_blocked.

### Object lifecycle deletion
- Separate `ObjectLifecycleDeleter.delete_if_matches(key, expected_metadata)`.
- Does **not** add delete to `ObjectStorage`.
- Exact key + immutable metadata match required; prefix deletion forbidden.
- Idempotent `ALREADY_ABSENT`; conflict on metadata mismatch; typed transient failures.
- In-memory adapter implements the lifecycle capability for tests only.

### Durable cleanup protocol
1. Short TX: `stones` + snapshot `FOR UPDATE` → recheck plan → insert `snapshot_cleanup_intents` status=`authorized`.
2. Outside TX: conditional object delete via lifecycle deleter.
3. Short TX: mark intent `object_deleted`.
4. Short TX: set `stone_snapshots.object_purged_at`, clear `object_key` (provenance row retained), intent `completed`.
5. `reconcile_cleanup_intent` resumes `authorized` / `object_deleted` interruptions.
6. If a candidate becomes retained after authorize → intent `cancelled`; object not deleted.
7. Cleanup never quarantines the stone; never updates `last_verified_*`; never moves `last_snapshot_*`.

### Recovery / publication coordination
- Recovery candidates require `object_key IS NOT NULL`, `object_purged_at IS NULL`, and no blocking cleanup intent.
- Authoritative latest snapshot cannot be authorised for cleanup.
- Concurrent cleanup attempts are idempotent via intent row locking.
- No object-storage I/O inside strike transactions; no `transition_lock` during plan/delete/reconcile.
- **No durable recovery lease.** In-flight safety relies on private reconstruction + safe fallback when a selected object disappears before install.
- Missing object after candidate selection maps to `SnapshotObjectMissingError` / `SNAPSHOT_OBJECT_MISSING` (permanent for that candidate, not transient storage, not history corruption); fallback continues; stone is not quarantined; pointers/watermarks unchanged by the miss.

### Gate 2.2.7.1 — concurrency proofs
Deterministic barrier / `FOR UPDATE` hook tests (no timing races):

1. **In-flight recovery × cleanup** (`test_inflight_recovery_vs_cleanup_deletes_selected_snapshot`): recovery selects cleanup-eligible P2 and pauses on the first storage `get`; cleanup authorises + conditionally deletes P2 via the real durable lifecycle; recovery resumes, classifies the miss, falls back to P1, installs verified tip state. Cleanup does not move `last_snapshot_*` / fingerprint watermark.
2. **Already-loaded object × cleanup** (`test_already_loaded_snapshot_survives_cleanup_before_install`): recovery fully verifies/replays P2 privately; cleanup then deletes P2’s object; install still succeeds from private state + authoritative PostgreSQL events (safe completion without a lease).
3. **Publication × cleanup** (both lock orders):
   - `test_publish_obtains_lock_before_cleanup_authorization` — publish holds `stones … FOR UPDATE` first; cleanup waits on an independent connection; after publish commits, cleanup rechecks the retention plan, may still authorise an eligible older candidate, and never deletes the new authoritative latest.
   - `test_cleanup_obtains_lock_before_publication` — cleanup authorisation holds the stone row first; publish waits; after authorise commits, CAS publication advances the pointer; subsequent cleanup of the older intent cannot delete the new latest.

PostgreSQL behaviour established: both paths serialise on `SELECT … FOR UPDATE` of the `stones` row using independent connections; retention eligibility is recomputed after the lock is acquired; object deletion stays outside the authorisation transaction.

### Schema (004)
- `stone_snapshots.object_purged_at`
- Relaxed payload-or-object check to allow purged provenance rows
- `snapshot_cleanup_intents` (`authorized` | `object_deleted` | `completed` | `cancelled`)

### Orphan objects
- No unrestricted storage listing; unregistered objects are **not** auto-deleted (out of scope).

### Test coverage and results (Gate 2.2.7 / 2.2.7.1 working tree)
- Focused retention (+ concurrency): see latest verification report in the Gate 2.2.7.1 run.
- Combined retention / recovery / publication and full persistence suites re-run on disposable PostgreSQL after 2.2.7.1.
- Founder retention policy above is unchanged.

### Remaining limitations
- No production cloud lifecycle adapter.
- No background retention worker / cron.
- Unregistered orphan object cleanup out of scope.
- Gate **2.2.8** is documented in §13 (conditionally complete: persistence correctness accepted by independent review; overall supported-tool launch p95 unmet).
- Public committed-strike p95 &lt; 15 ms remains unmet for all currently supported tools (`PERMITTED_TOOLS = (1, 100, 1000)`).
- Physics genesis frozen; production cutover not authorised.

---

## 13. Gate 2.2.8 — Failure Injection, Recovery Drills and Performance Qualification

**Overall status:** **CONDITIONALLY COMPLETE** (correctness qualification recorded; overall supported-tool launch p95 unmet).

**Separated status (Gate 2.2.8.1 documentation accuracy):**
- Persistence correctness qualification: **accepted** by independent review.
- Local Chisel (k=1) performance: **passed** on this host (p95 ≈ 7.19 ms).
- Overall supported-tool performance (`PERMITTED_TOOLS = (1, 100, 1000)`): **incomplete** — launch SLO unmet.
- Actual OS process-kill / fresh-process restart recovery: **not yet demonstrated**.
- Durable PostgreSQL completed-tip recovery: **not yet demonstrated**.
- Production object storage and workers: **not implemented**.
- Railway / production-like performance: **not qualified**.
- Canonical asset: **physics-genesis frozen** (production cutover not authorised).

Do **not** mark the overall launch performance requirement complete. There is **no** founder-approved waiver restricting the SLO to Chisel k=1.

### Modules / tests
| Path | Role |
|---|---|
| `backend/persistence/tests/test_snapshot_fault_inject.py` | Pipeline / CAS / cleanup interrupt / recovery interrupt / multi-connection stress |
| `backend/persistence/tests/test_snapshot_recovery_drills.py` | Twelve E2E recovery drills vs independent tip authority |
| `backend/persistence/tests/test_snapshot_perf.py` | Committed-strike perf qualification + load under snapshot activity |
| `backend/persistence/reconstruction.py` | Optional test-only `mid_replay_hook` (default `None`) |
| `backend/persistence/snapshot_recovery.py` | Optional `mid_replay_hook` + `RecoveryProcessInterrupt` (test-only) |

### Failure-boundary matrix (coverage map)

| Boundary | Covered by | Notes |
|---|---|---|
| **A. Strike TX** before begin / lock / evaluate / insert / commit / lost ack / retry / duplicate UUID / exit after commit / exit before cache apply | `test_strike_service.py`, `test_stage211_corrections.py`, Gate 2.2.8 fault inject | Existing hooks: `fail_before_commit`, `lose_commit_ack`, `fail_after_commit_before_apply` |
| **B. Pinned capture** Stage A/B / FP / export / exit before object create | `test_pinned_capture.py` | Capture remains outside strike TX; no new redesign |
| **C. Object storage** create fail / partial staging / conflict / lost ack / integrity / missing / transient | `test_object_storage.py`, Gate 2.2.8 object→publish lost-ack | In-memory adapter only — **not** production durability |
| **D. Verify + CAS** semantic/history/identity fail; exit after verify; CAS abort; concurrent / idempotent / conflict | `test_snapshot_publish.py`, Gate 2.2.8 CAS abort | Pointer never advances on invalid candidate |
| **E. Recovery** valid/corrupt/missing/fallback/genesis/history fail/interrupt mid-get/mid-replay/before-install/concurrent/cache anti-regression | `test_snapshot_recovery.py`, drills, fault inject | Bad snapshot ≠ quarantine; interrupts are class A/B only (see below) |
| **F. Retention/cleanup** authorize / delete / complete interrupts; reconcile; recovery×cleanup; publish×cleanup; duplicate workers | `test_snapshot_retention.py` (incl. 2.2.7.1), Gate 2.2.8 cleanup interrupt + stress | Cleanup never moves `last_snapshot_*` / `last_verified_*` |

### Crash / interruption classification (do not conflate)

| Class | Meaning | Gate 2.2.8 evidence |
|---|---|---|
| **A** | Deterministic injected exception during an operation | Covered (fault-inject hooks: strike TX, object create, CAS, get, mid-replay, pre-install, cleanup) |
| **B** | In-process interruption followed by another recovery / reconcile / retry call in the same test process | Covered (abort + new call; barrier stress; cleanup reconcile) |
| **C** | Actual operating-system process termination followed by a fresh process restart | **Not demonstrated** — outstanding production/reliability evidence |

Existing tests provide **A** and **B** only. They must **not** be described as proving real OS crash/restart behaviour. Test hooks (`mid_replay_hook`, `RecoveryProcessInterrupt`, and related defaults of `None`) are inert in production callers and do not change durable semantics when unused.

### Locking graph (no deadlock cycle identified)
1. Strike / recovery install: `stones … FOR UPDATE` **before** `transition_lock`.
2. Publish / cleanup authorize: independent connections contend on `stones … FOR UPDATE`; retention plan recomputed after lock.
3. Object-storage I/O never held inside a long PostgreSQL transaction.
4. Cleanup durable intents: `authorized` → `object_deleted` → `completed` (or `cancelled`).

### Recovery drills (independent authority)
Each successful drill compares recovery + cache to PostgreSQL tip accounting **and** a private `reconstruct_to_seq` fingerprint — never to the recovery result itself.

1. Genesis, no snapshot
2. One snapshot + event tail
3. Several valid snapshots
4. Newest invalid, older valid
5. All invalid → genesis
6. Cache loss after many strikes
7. Mixed accepted/rejected
8. Idempotent client retries
9. Recover after **sequential** tip advance (not itself a concurrent-strike drill; concurrent strike/recovery/cleanup activity is exercised separately in the fault-injection stress test)
10. DENTSNP1 completed-fixture round-trip + recovery of the **genesis** tip (`completed=false`) — does **not** demonstrate recovery of a durable PostgreSQL completed tip; full end-to-end durable completed-state recovery remains **unproven**
11. Interrupted cleanup → reconcile → recover
12. Storage outage → restore → recover

Preserve the measured drill pass results; do not overstate their scope beyond the bullets above.

### Performance methodology
- Local disposable PostgreSQL (loopback); pooled `StrikeService`.
- Environment recorded: OS, Python, CPU count, PostgreSQL version, Cython availability.
- Warmup discarded; measured samples: chisel **n=1000**, hammer **n=500**, drill **n=300** (documented).
- Report e2e + `LatencyProbe` phases; idempotent retry; miss/reject; concurrent strikes; strikes under capture/recovery activity.
- Slow observations retained; errors counted.
- **Launch requirement (unchanged, applies to all currently supported tools):** end-to-end committed-strike **p95 &lt; 15 ms** for `PERMITTED_TOOLS = (1, 100, 1000)`.
- Do **not** restrict the SLO to Chisel k=1. Do **not** invent or imply a founder-approved waiver.

### Performance results (measured this working tree)
Environment: Windows 11, Python 3.12.10, eight CPUs, PostgreSQL 17.11, Cython enabled, local loopback (no WAN). Artifact: `research/gate_228_perf_report.json`.

| Tool | Multiplier | n | p50 ms | p95 ms | p99 ms | Result vs &lt;15 ms p95 |
|---|---:|---:|---:|---:|---:|---|
| Chisel | 1 | 1000 | 4.98 | **7.19** | 8.07 | Local target **met** on this host |
| Hammer | 100 | 500 | 13.96 | **19.37** | 21.15 | Target **not met** |
| Drill | 1000 | 300 | 14.44 | **19.50** | 25.14 | Target **not met** |
| Idempotent retry | — | 200 | 1.87 | 3.21 | 3.53 | (reference) |
| Miss/reject | — | 200 | 2.88 | 5.13 | 8.51 | (reference) |
| Concurrent Chisel (8 workers) | 1 | 200 | ≈34.35 | **≈56.27** | ≈121.10 | Concurrent-load concern |

Chisel phase p95 (ms): pool_acquire 0.04, **row_lock ≈1.80**, idempotency 0.63, physics 0.57, **sql_writes ≈2.77**, commit 0.86, memory_apply 0.05.

- Chisel meets the &lt;15 ms target on the measured local host.
- The **overall all-supported-tools launch SLO remains unmet**.
- Hammer and Drill require performance remediation (do not weaken TX durability, idempotency, or accounting).
- Concurrent-load performance remains a concern (eight-worker Chisel p95 ≈ 56 ms).
- Production / Railway performance has **not** been qualified; local loopback ≠ production network.
- Dominant measured chisel phase: `sql_writes`. Follow-up should target SQL write count / database round-trips under the existing durability model.
- Target remains **p95 &lt; 15 ms** for all supported tools; do not relax it.

### Distinction: correctness vs performance vs production
| Layer | Status |
|---|---|
| Persistence correctness (fault inject, drills, concurrency on disposable PG) | Accepted by independent review |
| Local Chisel k=1 loopback p95 | Passed on this host |
| Overall supported-tool launch p95 | Incomplete (Hammer/Drill unmet) |
| Class C OS process-kill / restart | Not demonstrated |
| Durable completed-tip recovery | Not demonstrated |
| Cloud object-storage adapter / deployed workers | Not implemented |
| Railway / production-like network + pool sizing | Not qualified |
| Canonical asset freeze | Physics genesis frozen; production cutover not authorised |

| Established locally (A/B interrupts, in-memory adapter) | Still outstanding |
|---|---|
| PG tip durability, CAS, recovery/fallback, cleanup intents, concurrency on disposable PG | Cloud object-storage adapter durability |
| Deterministic in-memory create/delete contract | Deployed snapshot/retention workers |
| Injected exception (A) and in-process interrupt + retry (B) | Actual OS process termination + fresh-process restart (C) |
| Local loopback latency (Chisel met; Hammer/Drill unmet) | Railway / production-like network qualification |

### Asset / physics
Physics genesis is **frozen** (`FROZEN_CANONICAL_V1_TRIPO_ROCK2_BAKE`); production cutover remains **not authorised**. Drills assert tip `asset_binary_sha256` / hardness / engine identity match the declared asset used for capture, verify, and recovery.

### Test commands and outcomes (Gate 2.2.8)
Correctness evidence is distinct from performance evidence and from production qualification. The independent Gate 2.2.8 acceptance audit reviewed available execution evidence and did **not** itself re-run these suites.

```
pytest persistence/tests/test_snapshot_fault_inject.py persistence/tests/test_snapshot_recovery_drills.py -q
→ 26 passed

pytest persistence/tests/test_snapshot_perf.py -q
→ 1 passed (report written)

pytest persistence/tests -q   # fresh disposable schema dent_stage227_full
→ 222 passed

pytest physics/tests/test_dentsnp1_golden_equivalence.py -q
→ 36 passed

git diff --check
→ clean after whitespace fix
```

### Gate verdict
**CONDITIONALLY COMPLETE**

- Persistence correctness qualification: accepted by independent review.
- Local Chisel performance: passed on this host.
- Overall supported-tool launch performance: **incomplete** (p95 &lt; 15 ms unmet for Hammer k=100 and Drill k=1000; no chisel-only waiver).
- Actual process-kill recovery: not yet demonstrated.
- Durable completed-tip recovery: not yet demonstrated.
- Production object storage and workers: not implemented.
- Railway performance: not qualified.
- Canonical asset: physics-genesis frozen; production cutover not authorised.

Do **not** treat the overall launch performance gate as complete merely because Chisel passes.
