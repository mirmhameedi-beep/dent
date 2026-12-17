# Dent — Stage 2 PostgreSQL Persistence Architecture

**Document status:** Design only — **not implemented**  
**Date:** 2026-11-30  
**Revision:** 2026-11-30 (founder-approved decisions + C1–C3 / H1–H4 corrections + final clarifications: tombstones, cold-start FP, rate-limit testing, event canonicalisation)  
**Branch context:** `implementation/stage1-physics-core` @ `ef87802`  
**Prerequisite:** Stage 1 physics engine formally closed per `STAGE1_CLOSURE_ASSESSMENT.md`  
**Explicit non-goals of this document:** schema migration, code changes, Railway changes, production cutover, Stage 2 coding

This document designs the durable shared-stone persistence layer that will make PostgreSQL the authoritative record for Dent’s collaborative carving state, while the Stage 1 `StoneState` engine remains the deterministic evaluator.

**Legend used below:**
- **Approved decision** — founder-approved design direction.
- **Design resolution** — technical correction required by review (C1–C3, H1–H4, medium findings).
- **Estimate** — planning figure; must be re-measured on staging PostgreSQL.
- **Measured (Stage 1)** — Linux CI evidence only; not a PostgreSQL proof.
- **Open question** — still requires founder input before or during implementation.

---

## 0. Design principles

1. **PostgreSQL is authoritative.** In-memory `StoneState` is a hot cache of the last committed durable state.
2. **Evaluate → persist → apply.** Physics proposals never mutate live memory until after a successful DB `COMMIT`.
3. **Idempotency covers every terminal physics outcome**, not only accepted strikes — after authentication.
4. **Physical-state fingerprint ≠ event-chain digest.** Both are retained; neither substitutes for the other.
5. **`last_verified_physical_fingerprint` is written only after a full canonical FP is actually calculated and verified** (C1).
6. **Partitioning must not weaken global uniqueness** of authenticated idempotency keys.
7. **One authoritative writer path** for the shared stone; no SQLite dual-write.
8. **No production integration until independent Stage 2 acceptance gates pass.**
9. **End-to-end committed-strike p95 &lt; 15 ms is a hard public-launch requirement** and remains **unproven** until measured.

---

## 0.1 Founder-approved Stage 2 decisions

| # | Topic | Approved decision |
|---|---|---|
| 1 | Idempotency retention | **Policy B:** full idempotency responses throughout active stone life + **90 days** after terminal completion; thereafter **permanent compact UUID tombstones**; accepted-event history retained permanently (PostgreSQL + immutable archival) |
| 2 | Snapshots | **Async** creation; trigger `min(25,000 strikes, 1,000,000 life units, 10 minutes)`; pinned-state protocol required |
| 3 | Latency | E2E committed-strike **p95 &lt; 15 ms** is a **hard public-launch requirement**; unproven until staging Postgres measurement; internal work may continue; public launch needs pass or **separate explicit waiver** |
| 4 | Stone model | **Exactly one** global shared stone for v1; keep `stone_id` for extensibility; **single globally monotonic `seq`**; no multi-stone product functionality |
| 5 | Asset freeze | **Physics genesis frozen** 2026-12-12 (`FROZEN_CANONICAL_V1_TRIPO_ROCK2_BAKE`). That freeze does **not** authorise production-durable cutover; Stage 2 / Railway / `main` merge still need separate founder approval (`production_cutover: not_authorised`) |
| 6 | Historical archive | **Immutable compressed object storage** for verified old event partitions; active recovery data stays in PostgreSQL; provider chosen at implementation |
| 7 | Legacy shadow | **No SQLite dual-write**; isolated staging + feature-flagged rollout; only one authoritative writer |

---

## 1. Authoritative state model

### 1.1 Durable stone row (`stones`)

One row for the v1 global shared stone (`stone_id` retained for future extensibility).

| Column | Type | Meaning |
|---|---|---|
| `stone_id` | `uuid` PK | Stone identity (single row in v1) |
| `created_at` / `updated_at` | `timestamptz` | Audit |
| `engine_version` | `text` | Physics package/build that last mutated the stone |
| `asset_id` | `text` | Logical asset name, e.g. `dent_stone_v1` |
| `asset_format_version` | `int` | Binary format version |
| `asset_binary_sha256` | `char(64)` | Full `.bin` file hash |
| `asset_payload_sha256` | `char(64)` | Payload hash |
| `asset_physical_fingerprint` | `char(64)` | Initial canonical physical-state FP |
| `hardness_lut_sha256` | `char(64)` | Hash of hardness LUT bytes |
| `seq` | `bigint` | **Globally monotonic** accepted-event sequence for this stone (0 at genesis) |
| `state_version` | `bigint` | Monotonic accepted-apply version; equals `seq` under this design |
| `L0`, `M0_dfix`, `q_base`, `remainder_dfix` | `bigint` | Accounting constants |
| `life_spent`, `action_count` | `bigint` | Progress |
| `mass_dfix`, `consumed_ordinary_dfix`, `terminal_disposal_dfix` | `bigint` | Material accounting |
| `occupied_count` / `iso_count` | `int` | Cached occupancy |
| `completed` | `boolean` | Terminal flag; **completed stone never accepts another strike** |
| `completed_at` | `timestamptz` NULL | When completion became durable |
| `event_chain_digest` | `char(64)` | SHA-256 over accepted-event chain through `seq` |
| `last_verified_physical_fingerprint` | `char(64)` | Last **actually calculated** canonical FP |
| `last_verified_at_seq` | `bigint` | Seq at which that FP was verified |
| `last_verified_at_state_version` | `bigint` | Version at which that FP was verified |
| `last_snapshot_id` | `uuid` NULL | Newest verified snapshot pointer |
| `quarantined` | `boolean` | Integrity failure; refuse strikes |

**Invariant:**

```text
mass_dfix + consumed_ordinary_dfix + terminal_disposal_dfix = M0_dfix
q_base * L0 + remainder_dfix = M0_dfix
```

### 1.2 C1 — Physical-state fingerprint integrity (**design resolution**)

| Rule | Requirement |
|---|---|
| Hot strike path | Uses `evaluate_strike(..., compute_fingerprint=False)`. Does **not** claim a verified physical FP. |
| `last_verified_physical_fingerprint` | Updated **only** when a full canonical physical-state SHA-256 has been calculated and verified (snapshot worker, integrity checkpoint, recovery). |
| Binding | Every stored verified FP carries exact `(seq, state_version)`. |
| Hot `UPDATE stones` | Updates accounting, `seq`/`state_version`, and `event_chain_digest` only. Does **not** rewrite `last_verified_*` unless this transaction explicitly computed and verified FP (not the default). |
| Event-chain digest | Updated on every accepted event; **separate** from physical-state FP. |
| H4 cadence | See §6.7 — verification cadence for physical FP. |

### 1.3 Durable vs cached vs reconstructible

| Data | Durable in PG | Cached in process | Reconstructible? |
|---|---|---|---|
| `stones` accounting tip | Yes | Yes (mirror) | Expensive from events + genesis |
| Accepted-event log | Yes | No (streamed on recovery) | Primary history |
| Idempotency outcomes | Yes | Optional LRU | No — must be durable for retries |
| Full density grid | Snapshots + replay | Yes (`StoneState`) | Yes |
| Hardness LUT | Asset / hash | Yes | From asset file |
| Physical-state FP | Yes when verified | Dirty/versioned cache | Always from density |
| Event-chain digest | Yes | Yes | By scanning accepted events |
| Mesh | No | Yes | From density |

### 1.4 Relationship to Stage 1 `StoneState`

Stage 1 provides non-mutating `evaluate_strike`, fenced `apply_proposal`, dirty/versioned `physical_fingerprint_with_version()`, and snapshot export/load.

Stage 2 wraps these with:

```text
BEGIN
  lock stone (SELECT ... FOR UPDATE)
  authenticate + entitlement checks
  idempotency lookup (scoped key)
  refresh in-memory cache if stones.seq != memory.seq   # C3
  proposal = evaluate_strike(..., compute_fingerprint=False)
  durable writes for this outcome
COMMIT
if COMMIT ok and proposal.ok:
  apply_proposal(proposal)
```

---

## 2. Atomic strike transaction

### 2.1 Concurrency control (**approved technical choice**)

**Primary lock:** `SELECT ... FOR UPDATE` on the `stones` row.

Advisory locks are not required for the v1 strike path. Application mutex alone is rejected for multi-instance Railway workers.

### 2.2 End-to-end transaction sequence

```text
Client
  |  POST strike {stone_id, client_strike_uuid, ray_fix, tool_class, auth}
  v
API worker
  |
  |  Authenticate principal → principal_id (REQUIRED before idempotency)
  |  If auth fails → return 401; DO NOT insert idempotency (C2)
  |
  |  BEGIN
  |  SELECT * FROM stones WHERE stone_id=$1 FOR UPDATE
  |
  |  If stones.quarantined OR stones.completed:
  |       handle completed/quarantine paths (no new accepts)
  |
  |  -- C3: refresh local cache if stale
  |  If memory.seq != stones.seq OR memory missing:
  |       reload StoneState from verified snapshot + replay to stones.seq
  |       verify event_chain_digest tip; optionally verify physical FP per cadence
  |
  |  request_hash = canonical_hash(auth_principal, stone_id, uuid, ray_fix, tool_class, ...)
  |  SELECT idempotency WHERE stone_id AND principal_id AND client_strike_uuid
  |  If found:
  |       If request_hash matches → return stored response
  |       If request_hash differs → return 409 conflict (do not re-evaluate)
  |       COMMIT/ROLLBACK; return
  |
  |  Validate rate limit (may return 429 WITHOUT reserving UUID — C2)
  |  Resolve tool entitlement → k_req ∈ {1,100,1000}; invalid tool after auth
  |       may be stored as deterministic rejection (authenticated)
  |
  |  proposal = evaluate_strike(..., compute_fingerprint=False)
  |
  |  INSERT strike_idempotency (scoped key, request_hash, outcome, compact response)
  |  If proposal.ok (accepted / terminal_disposal):
  |       INSERT strike_events (seq = stones.seq + 1, command + accounting,
  |                            event_chain_digest_n, physical_fingerprint_after = NULL)
  |       UPDATE stones SET seq, state_version, life_*, mass_*, action_count,
  |                         event_chain_digest = digest_n,
  |                         completed / completed_at if finishing
  |                         -- DO NOT update last_verified_* here (C1)
  |       WHERE stone_id=$1 AND state_version=$base
  |       Assert rows_affected == 1
  |       Enqueue snapshot_due check (async; non-blocking)
  |  Else:
  |       -- miss / topology_reject / insufficient_local_capacity / completed / invalid_tool
  |       -- idempotency only; stones tip unchanged
  |
  |  COMMIT
  |
  |  If COMMIT failed / connection lost → see §2.4 (H3); memory unchanged
  |  If COMMIT ok and proposal.ok → apply_proposal(proposal)
  |  Return response
```

```mermaid
sequenceDiagram
  participant C as Client
  participant API as API Worker
  participant PG as PostgreSQL
  participant Mem as In-memory StoneState

  C->>API: strike(uuid, ray, tool) + auth
  alt auth fails
    API-->>C: 401 (no idempotency row)
  else authenticated
    API->>PG: BEGIN; SELECT stones FOR UPDATE
    API->>API: if memory.seq != stones.seq: reload+replay
    API->>PG: SELECT idempotency(stone, principal, uuid)
    alt uuid exists same hash
      PG-->>API: stored response
      API-->>C: exact prior result
    else uuid exists different hash
      API-->>C: 409 conflict
    else new uuid
      API->>Mem: evaluate_strike (no mutate, no FP)
      Mem-->>API: StrikeProposal
      alt accepted
        API->>PG: INSERT event; INSERT idempotency; UPDATE stones tip (no last_verified FP)
      else reject/miss/completed
        API->>PG: INSERT idempotency only
      end
      API->>PG: COMMIT
      alt COMMIT ok and accepted
        API->>Mem: apply_proposal
      else COMMIT fail
        Note over Mem: unchanged
      end
      API-->>C: response
    end
  end
```

### 2.3 Failure rule (non-negotiable)

> A failed database transaction must never leave the in-memory rock advanced while PostgreSQL remains unchanged.

Enforcement:

1. Mutation only via `apply_proposal` after successful `COMMIT`.
2. `evaluate_strike` is side-effect free.
3. Crash between `COMMIT` and `apply_proposal`: another worker/process recovers memory from DB tip (C3 / §6); never an uncommitted mutation.
4. Tests must simulate lock failure, unique violation, mid-transaction exception, post-commit crash before apply, and connection loss.

### 2.4 H3 — Uncertain COMMIT and retry procedure (**design resolution**)

When the client or worker cannot tell if `COMMIT` succeeded:

1. Do **not** mutate memory.
2. Reconnect with a new session.
3. `BEGIN`; `SELECT stones FOR UPDATE` (optional if only reading idempotency for response).
4. Look up idempotency by `(stone_id, principal_id, client_strike_uuid)`.
5. If row exists with matching `request_hash` → return stored response; refresh memory to `stones.seq` if needed.
6. If row missing → treat as new attempt under lock (re-evaluate against current tip).
7. If row exists with different `request_hash` → `409 conflict`.
8. Never invent a second accepted event for the same scoped UUID.

Transient DB errors before COMMIT: rollback (implicit), leave memory unchanged, return retryable error; client may retry with **same** UUID and payload.

---

## 3. Durable idempotency

### 3.1 Approved Policy B (founder decision #1) — full responses + permanent tombstones

> **D3 product lock (Wave 2):** permanent UUID retention is **ON**. Encoding:
> `physics.product_locks.D3_PERMANENT_UUID_RETENTION` and
> `persistence.contracts.PERMANENT_UUID_RETENTION`. Compaction may tombstone
> expired full responses; product code must never delete `strike_idempotency`
> rows. See `docs/engineering/FOUNDER_PRODUCT_LOCKS_D3_D8.md`.

**Approved retention layers:**

| Layer | Retention | Contents |
|---|---|---|
| Full idempotency response | Entire **active** stone lifetime + **90 days** after terminal completion (`completed_at`) | Compact response payload sufficient to replay the original client result |
| Compact UUID **tombstone** | **Indefinite / permanent** | Minimum fields below — enough that an expired UUID can **never** be treated as a new request |
| Accepted-event history | **Permanent** | PostgreSQL active/hot partitions + immutable object-storage archival |

Rules:

- **Never** drop full responses or tombstones while the stone is active.
- Completed stone **never** accepts another strike (physics + DB gate).
- After full-response expiry, late retries **must not** be re-evaluated as physics.
- **Do not claim** that deleting the complete idempotency record (full response **and** tombstone) still provides indefinite duplicate protection. Without a tombstone (or equivalent permanent reservation), a reused UUID could be treated as new.

**Minimum tombstone fields** (required after full-response expiry):

| Field | Purpose |
|---|---|
| `stone_id` | Scope |
| `principal_id` | Authenticated principal scope |
| `client_strike_uuid` **or** a securely stored deterministic digest of that UUID | Identity of the prior request |
| `request_hash` | Canonical payload hash |
| `outcome_kind` | Original outcome category (accepted, miss, topology_reject, …) |
| `event_seq` | Original accepted sequence if applicable (NULL for non-accepts) |
| `evaluated_at_version` | Original evaluation `state_version` |

**Behaviour after full-response expiry (tombstone remains):**

| Case | Response |
|---|---|
| Matching previously used UUID + matching `request_hash` | Return **`idempotency_expired`** (not the full original body); **never** re-evaluate |
| Same UUID + **different** `request_hash` | Return **conflict** (`409`); **never** re-evaluate; do not overwrite tombstone |
| Unknown UUID on completed/archived stone | Return deterministic `completed` / `stone_archived`; **never** create a new accept |
| Active stone (full response present) | Normal idempotency: same hash → original result; different hash → conflict |

**Late-retry behaviour within the 90-day full-response window:**

| Case | Response |
|---|---|
| Idempotency hit (full response) | Return original stored outcome |
| Unknown UUID; stone completed | Return `completed` rejection (deterministic); may store under Policy B until grace ends |
| Active stone | Normal idempotency rules |

### 3.1.1 Tombstone storage growth (**estimate** — analyse separately from full responses)

| Item | Planning note | Class |
|---|---|---|
| Full response row | Larger: outcome payload + metadata (~300–800 bytes **estimate**) | Dropped/compacted after active life + 90 days |
| Tombstone row | Smaller: key + hashes + category + seq/version (~100–200 bytes **estimate**) | Grows monotonically for every unique authenticated UUID ever seen |
| Primary index | PK on `(stone_id, principal_id, client_strike_uuid)` (or UUID digest) remains hot for lookups | Index size tracks tombstone cardinality |
| Implication | Tombstone table + index cost must be capacity-planned independently of full-response retention and of `strike_events` archival | **Estimate** until measured on staging |

### 3.2 C2 — UUID poisoning prevention (**design resolution**)

| Rule | Behaviour |
|---|---|
| Authenticate **before** any idempotency insert | Required |
| Scope key | `(stone_id, principal_id, client_strike_uuid)` |
| Canonical request hash | Hash of normalised payload (ray_fix, tool_class/k mapping inputs, API version, stone_id, uuid, principal_id) |
| Same UUID + same hash (full response present) | Return original result |
| Same UUID + different hash | `409 conflict`; do not re-evaluate; do not overwrite |
| Same UUID after full-response expiry (tombstone) | `idempotency_expired` if hash matches; `409 conflict` if hash differs |
| Auth failure | **No** idempotency row / tombstone; cannot reserve another user’s UUID |
| Transient rate-limit (429) | **No** idempotency row / tombstone; UUID not reserved |
| Invalid tool (after auth) | May store deterministic rejection under scoped key |
| All terminal physics outcomes | Stored: accepted, miss, topology_reject, insufficient_local_capacity, completed, invalid_tool |
| Concurrent duplicates | Serialized by `stones` `FOR UPDATE`; loser reads winner’s idempotency row |
| Retry after DB connection loss | §2.4 |
| Retry after completion + full-response expiry | Tombstone path above; never new accept |

### 3.3 Registry schema (example DDL — do not execute)

```sql
CREATE TABLE strike_idempotency (
  stone_id              uuid        NOT NULL,
  principal_id          uuid        NOT NULL,
  client_strike_uuid    uuid        NOT NULL,
  request_hash          char(64)    NOT NULL,
  outcome_kind          text        NOT NULL,
  -- accepted | miss | topology_reject | insufficient_local_capacity |
  -- completed | invalid_tool | conflict_payload
  http_status           int         NOT NULL,
  evaluated_at_seq      bigint      NOT NULL,
  evaluated_at_version  bigint      NOT NULL,
  k_req                 int         NOT NULL,
  k_eff                 int         NOT NULL,
  reason                text        NOT NULL,
  detail                text        NOT NULL,
  event_seq             bigint      NULL,
  response_compact      bytea       NULL,   -- NULL after tombstone compaction
  response_sha256       char(64)    NULL,   -- NULL after tombstone compaction
  is_tombstone          boolean     NOT NULL DEFAULT false,
  created_at            timestamptz NOT NULL DEFAULT now(),
  full_response_expires_at timestamptz NULL, -- completed_at + 90 days; NULL while active
  tombstoned_at         timestamptz NULL,
  PRIMARY KEY (stone_id, principal_id, client_strike_uuid)
);

CREATE INDEX strike_idempotency_full_response_expires_at_idx
  ON strike_idempotency (full_response_expires_at)
  WHERE full_response_expires_at IS NOT NULL AND is_tombstone = false;

-- Tombstones are permanent: no expiry delete of the keyed row.
```

Separate from `strike_events` so `RANGE(seq)` partitioning cannot break uniqueness.

Compaction job (after `full_response_expires_at`): null out `response_compact` / `response_sha256`, set `is_tombstone = true`, retain minimum tombstone fields. **Never DELETE** the keyed row if indefinite duplicate protection is required.

### 3.4 Compact responses

Store versioned compact response bytes (outcome fields, k_req/k_eff, reason/detail, hit data as needed) while the full-response window is active. For accepts, reference `event_seq`; deltas live in `strike_events`. Do not store full density grids. After tombstone compaction, clients receive `idempotency_expired` rather than the original body.

---

## 4. Event log and integrity

### 4.1 Accepted-strike command log only

`strike_events` stores **accepted** physical mutations (including terminal disposal). Misses/rejects live only in `strike_idempotency`.

### 4.2 Proposed event fields (example DDL — do not execute)

```sql
CREATE TABLE strike_events (
  stone_id               uuid        NOT NULL,
  seq                    bigint      NOT NULL,  -- globally monotonic for v1 stone
  client_strike_uuid     uuid        NOT NULL,
  principal_id           uuid        NOT NULL,
  engine_version         text        NOT NULL,
  asset_binary_sha256    char(64)    NOT NULL,
  hardness_lut_sha256    char(64)    NOT NULL,
  base_state_version     bigint      NOT NULL,
  next_state_version     bigint      NOT NULL,
  origin_x_fix          int         NOT NULL,
  origin_y_fix          int         NOT NULL,
  origin_z_fix          int         NOT NULL,
  dir_x_fix             int         NOT NULL,
  dir_y_fix             int         NOT NULL,
  dir_z_fix             int         NOT NULL,
  k_req                  int         NOT NULL,
  k_eff                  int         NOT NULL,
  allowance_dfix         bigint      NOT NULL,
  removed_dfix           bigint      NOT NULL,
  ordinary_removed_dfix  bigint      NOT NULL,
  terminal_disposal_dfix bigint      NOT NULL,
  life_spent_after       bigint      NOT NULL,
  action_count_after     bigint      NOT NULL,
  mass_after_dfix        bigint      NOT NULL,
  completed_after        boolean     NOT NULL,
  reason                 text        NOT NULL,
  cell_deltas            bytea       NOT NULL,
  detached_swept_p       bytea       NULL,
  event_chain_digest     char(64)    NOT NULL,
  physical_fingerprint_after char(64) NULL, -- NULL on hot path; set only if computed
  created_at             timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (stone_id, seq)
) PARTITION BY RANGE (seq);
```

### 4.3 Event-chain digest and versioned canonical encoding

Hash algorithm: **SHA-256**. Digest value stored as lowercase hex `char(64)` in PostgreSQL (same convention as physical-state FP strings).

**Genesis anchor (`seq = 0`, encoding version `1`):**

```text
event_chain_digest_0 = SHA256(
  canonical_genesis_v1_bytes(
    encoding_version = 1,
    stone_id,
    asset_binary_sha256,
    hardness_lut_sha256,
    asset_physical_fingerprint,
    engine_version_at_create
  )
)
```

**Recursive step:**

```text
event_chain_digest_n = SHA256(
  event_chain_digest_(n-1)_raw32 ||
  canonical_event_v1_bytes(event_n)
)
```

where `event_chain_digest_(n-1)_raw32` is the prior digest as **32 raw bytes** (not hex ASCII).

#### 4.3.1 Canonical event encoding `DENT_EVENT_CHAIN_ENC_V1` (design freeze required before implementation)

**Excluded from the hashed event body:** `event_chain_digest` itself; optional `physical_fingerprint_after` (C1 — may be NULL and is not part of history integrity); `created_at` (wall clock must not affect determinism).

**Included field order (strict):**

| # | Field | Width / type | Signedness | Endianness / encoding |
|---|---|---|---|---|
| 0 | `encoding_version` | `uint16` | unsigned | little-endian; value `1` |
| 1 | `stone_id` | 16 bytes | — | RFC 4122 UUID raw bytes |
| 2 | `seq` | `uint64` | unsigned | little-endian |
| 3 | `client_strike_uuid` | 16 bytes | — | UUID raw bytes |
| 4 | `principal_id` | 16 bytes | — | UUID raw bytes |
| 5 | `engine_version` | `uint32 length` + UTF-8 bytes | — | length little-endian; no trailing NUL |
| 6 | `asset_binary_sha256` | 32 bytes | — | raw digest bytes (decode from hex for hashing) |
| 7 | `hardness_lut_sha256` | 32 bytes | — | raw digest bytes |
| 8 | `base_state_version` | `uint64` | unsigned | little-endian |
| 9 | `next_state_version` | `uint64` | unsigned | little-endian |
| 10–15 | `origin_x/y/z_fix`, `dir_x/y/z_fix` | `int32` × 6 | **signed** | little-endian |
| 16 | `k_req` | `int32` | signed | little-endian |
| 17 | `k_eff` | `int32` | signed | little-endian |
| 18–24 | allowance / removed / ordinary / terminal / life_spent_after / action_count_after / mass_after | `int64` × 7 | **signed** | little-endian |
| 25 | `completed_after` | `uint8` | — | `0` or `1` |
| 26 | `reason` | `uint32 length` + UTF-8 | — | length little-endian |
| 27 | `cell_deltas` | `uint32 length` + bytes | — | Stage 1 `encode_deltas` payload exactly |
| 28 | `detached_swept_p` | `uint32 length` + bytes | — | see null representation |

**Null representation:**

- `detached_swept_p` NULL → length `0` and zero payload bytes.
- No other hashed field is nullable in v1 accepts.

**Genesis encoding (`encoding_version=1`):** `uint16` version; `stone_id` 16 bytes; three 32-byte raw SHA-256 fields (`asset_binary`, `hardness_lut`, `asset_physical_fingerprint`); `engine_version` as length-prefixed UTF-8.

**Requirement:** freeze **golden test vectors** (hex inputs → expected genesis digest and at least three chained event digests) **before** the event-chain hasher is implemented or relied upon in recovery. Changing field order, widths, endianness, UUID form, or null rules requires a new `encoding_version` and dual-read strategy.

Detection: altered/missing/reordered events break digest or `seq` contiguity. Physical drift with intact chain is caught only by physical-state FP verification (C1/H4 / §6.7–6.8).

---

## 5. Partitioning and indexes

### 5.1 H2 — V1 single global stone (**design resolution**)

**Approved:** exactly one global shared stone; single globally monotonic `seq`.

Therefore `PARTITION BY RANGE (seq)` on `strike_events` is acceptable for v1: seq values are a single namespace.

| Table | Partitioning (v1) | Uniqueness |
|---|---|---|
| `stones` | None | PK `stone_id` |
| `strike_events` | `RANGE (seq)` | PK `(stone_id, seq)` |
| `strike_idempotency` | None initially | PK `(stone_id, principal_id, client_strike_uuid)` |
| `stone_snapshots` | None or `RANGE (seq)` | PK `snapshot_id`; unique `(stone_id, seq)` |

### 5.2 Future multi-stone (not product scope now)

Before introducing a second live stone, partitioning **must** change, for example:

```text
PARTITION BY HASH (stone_id) → sub-RANGE (seq)
```

or per-stone seq namespaces with composite range strategies. Archiving “old seq partitions” under per-stone counters that restart at 1 would otherwise delete/archive a new stone’s early history. **Do not enable multi-stone product functionality until this redesign ships.**

### 5.3 Active vs archived partitions

- Active: latest one or two seq ranges in PostgreSQL.
- Archive to object storage only after verification (§6 / §5.4).
- Indexes: PK; `(stone_id, created_at)`; optional BRIN `(seq)`.

### 5.4 Object-storage archive (founder decision #6)

| Step | Requirement |
|---|---|
| Pre-detach verification | Contiguous `seq` range; tip digest matches recomputation; ≥ **2** newer verified snapshots cover beyond range end |
| Manifest | `stone_id`, seq_start/seq_end, row count, content checksum(s), compression codec, created_at, verifier identity |
| Store | Immutable compressed object(s); provider chosen at implementation |
| Detach | Only after manifest verified and object existence confirmed |
| Restore | Download → checksum → restore partition/table → re-verify digest over range → optional FP spot-check |
| RTO/RPO | **Not frozen here.** Planning budget may use an **estimate** (e.g. restore+verify one partition in tens of minutes on staging-class hardware) only until restore drills produce measured numbers for **founder approval** |
| Monitoring | Archive lag, failed verifies, missing manifests, restore drill results |

Active operational recovery data (tip events within snapshot policy window + operational snapshots) remains in PostgreSQL.

---

## 6. Snapshots and crash recovery

### 6.1 Approved trigger (founder decision #2)

```text
min(25,000 accepted strikes, 1,000,000 life_units, 10 minutes)
```

since last **verified** snapshot. Snapshot work must **not** block normal strike commits.

Retention: latest **10** operational snapshots; **one** archival checkpoint per **1,000,000** life units (subject to measured storage).

### 6.2 H1 — Pinned-state asynchronous snapshot protocol (**design resolution**)

```mermaid
sequenceDiagram
  participant Strike as Strike TX
  participant Q as Snapshot Queue
  participant W as Snapshot Worker
  participant PG as PostgreSQL
  participant Obj as Optional Object Store

  Strike->>PG: COMMIT accepted event at seq S_tip
  Strike->>Q: enqueue snapshot_due(S_tip) non-blocking
  Note over Strike: strike path returns; no snapshot I/O
  W->>Q: claim job
  W->>PG: read stones tip; choose pin seq P <= tip
  W->>W: build StoneState at exact seq P
  Note over W: from memory only if memory.seq==P and mirrors DB;\notherwise snapshot load + replay to P
  W->>W: compute physical FP + verify event_chain_digest at P
  W->>W: compress payload outside strike TX
  W->>PG: INSERT stone_snapshots (seq=P, fp, digests, payload hash)
  W->>PG: CAS UPDATE stones SET last_snapshot_id=new\nWHERE last_snapshot_seq < P
  Note over W: duplicate jobs at same P are harmless if payloads verify equal
  alt archival checkpoint
    W->>Obj: store immutable copy + manifest
  end
```

Rules:

1. Capture immutable state at exact `(seq=P, state_version=P)`.
2. Compress **outside** the strike transaction.
3. Verify canonical physical-state FP **and** event-chain digest for `P` before publishing.
4. Advance `last_snapshot_id` with **compare-and-swap** (`last_snapshot_seq < P`).
5. Duplicate snapshot creation at same `P` is harmless if verification matches.
6. Detect stale jobs (P behind an already-published newer snapshot) and worker failures (lease/heartbeat; re-queue).
7. Never wait for snapshot completion inside the strike `COMMIT` path.

### 6.3 Snapshot format

Reuse Stage 1 `DENTSNP1` as payload core + DB metadata (`snapshot_id`, `stone_id`, `seq`, `state_version`, accounting, `engine_version`, asset hashes, `event_chain_digest`, **required** `physical_fingerprint`, `payload_sha256`).

**Measured (Stage 1 Linux):** one mid-life compressed snapshot **157,817 bytes**; export p50 **40.447 ms**; load+verify p50 **27.458 ms**. Early/late life sizes differ — **do not assume constant size**.

### 6.4 Recovery procedure

```mermaid
flowchart TD
  A[Cold start / declare stone ready for traffic] --> B[Load stones row]
  B --> C{quarantined?}
  C -->|yes| X[Refuse traffic]
  C -->|no| D[Load latest verified snapshot with seq <= tip]
  D --> E[Verify snapshot payload hash + snapshot physical FP at snapshot seq + asset/engine compatibility]
  E -->|fail| Q[Quarantine stone]
  E -->|ok| F[Hydrate StoneState]
  F --> G[Replay all strike_events with seq > snapshot.seq ORDER BY seq]
  G --> H[Verify event-chain continuity + per-event accounting outcomes vs stones tip]
  H -->|fail| Q
  H -->|ok| I[Calculate full canonical physical-state FP at recovered tip]
  I --> J[Record last_verified_* at exact tip seq and state_version]
  J --> K[Declare ready / serve strikes]
```

### 6.5 C3 — Multi-instance coherence (**design resolution**)

| Rule | Requirement |
|---|---|
| Authority | PostgreSQL tip under `SELECT ... FOR UPDATE` |
| Cache ownership | Each API process may hold a local `StoneState`; it is never authoritative |
| After `FOR UPDATE` | If `memory.seq != stones.seq` (or missing/mismatched digest meta) → **reload** from verified snapshot + replay **before** `evaluate_strike` |
| Apply | Only the worker that committed an accept applies that proposal locally; others discover the new tip on next lock and reload/replay |
| Forbidden | Relying solely on in-memory locks, best-effort pub/sub, or assuming a single Railway instance |
| Cold start | Follow §6.8 before declaring the stone ready for traffic |

### 6.6 Post-commit crash before `apply_proposal`

Durable state is already correct. Any instance that next locks the stone sees `stones.seq` ahead of empty/stale memory and reloads (C3). Clients retrying the same scoped UUID receive the idempotent accept response (or tombstone/`idempotency_expired` after full-response expiry).

### 6.7 H4 — Physical-state fingerprint verification cadence (**design resolution**)

| When | Action |
|---|---|
| Every accepted strike (hot path) | **No** full-grid FP; do not update `last_verified_*` |
| Every verified snapshot | **Required** full FP at snapshot seq; update `last_verified_*` to that `(seq, version)` |
| Cold start / declare ready | **Required** full tip FP after replay — see §6.8 (**approved v1 rule**) |
| Stale-cache reload under `FOR UPDATE` (warm instance) | Replay missing events; **required** tip accounting + event-chain match; full tip FP required if process has no verified tip FP yet, otherwise may defer full tip FP to next snapshot/integrity job **only** if cold-start §6.8 already published a tip `last_verified_*` for this seq (never invent a historical comparison) |
| Periodic integrity job | **Recommended:** full FP at least every **1,000,000 life units** or daily, whichever first (**estimate** schedule; tune after ops data) |

**Do not** claim a “historical tip fingerprint comparison” against `last_verified_*` when no matching fingerprint was stored for that exact `(seq, state_version)`. Comparisons are only valid at the same bound version, or by freshly calculating the FP at the seq under test.

### 6.8 Cold-start physical-state verification (**approved v1 rule**)

Before a stone is declared ready for traffic after recovery / process cold start:

1. **Verify the loaded snapshot** (payload checksum, snapshot physical FP at snapshot seq, engine/asset compatibility).
2. **Replay all commands** with `seq` greater than the snapshot sequence, in order.
3. **Verify event-chain continuity** to the tip and **per-event accounting outcomes** against the durable `stones` tip (life, mass, action_count, completed, digest).
4. **Calculate the full canonical physical-state fingerprint at the recovered tip.**
5. **Record** that fingerprint with its exact `seq` and `state_version` into `last_verified_*`.
6. **Quarantine** the stone if any snapshot, replay, chain, accounting, or tip-FP step fails.

This calculates a **new** verified tip fingerprint; it does not assume a prior tip FP row existed for that seq on the hot path.

---

## 7. Performance and scaling

### 7.1 Targets

| Metric | Target | Status |
|---|---|---|
| Physics only | p50 &lt; 5 / p95 &lt; 10 ms | **Measured (Stage 1 Linux)** — met |
| E2E committed strike | **p95 &lt; 15 ms** | **Hard public-launch requirement; not measured** |
| Global connectivity fallback | &lt; 80 ms | **Measured (Stage 1 Linux)** — met |
| Asset startup | &lt; 250 ms | **Measured (Stage 1 Linux)** — met |

Linux physics headroom (~0.5–0.6 ms p95 for k=100/1000) leaves budget for lock + idempotency + insert + commit, but **WAL flush and lock wait dominate risk**. Do not claim achievability until measured on staging Postgres.

Internal development may continue before the e2e target is met. **Public launch cannot proceed** without passing it or a **separate explicit founder waiver**.

### 7.2 Benchmark plan (staging Postgres)

1. Single-stone committed accepts (k=1/100/1000) with DB commit.  
2. Concurrent writers 2/4/8.  
3. Concurrent readers under write load.  
4. Duplicate UUID storms (same hash / conflicting hash).  
5. Miss/reject idempotency paths.  
6. Snapshot worker impact on strike p95 (must remain non-blocking).  
7. Crash recovery after 0 / 1k / 25k / 100k events since snapshot.  
8. Archive detach/restore drills.  
9. Publish breakdown: physics / lock wait / DB / apply.

### 7.3 Storage notes (**estimates** unless marked measured)

| Item | Figure | Class |
|---|---|---|
| Mean changed cells k=1/100/1000 | 40.7 / 1937.8 / 2061.3 | **Measured (Stage 1 Linux bench)** |
| Mid-life snapshot size | 157,817 bytes | **Measured (Stage 1)** |
| Event bytes ≈ 200 + 12×changed_cells | — | **Estimate** |
| All k=100 lifetime raw deltas | ~230 GB order | **Estimate** |
| WAL/replication overhead | +20–40% of writes | **Estimate** |
| Full idempotency response row | ~300–800 bytes | **Estimate** |
| Permanent idempotency tombstone row | ~100–200 bytes | **Estimate** — plan growth separately from full responses (§3.1.1) |

Snapshots + partition archival are **mandatory** at lifetime scale. Re-measure on staging Postgres before capacity commitments.

---

## 8. Security, entitlements, rate limits

### 8.1 Server authority

Clients never choose authoritative tool strength or life consumption. Server maps entitlements → `k ∈ {1,100,1000}`.

### 8.2 Rate limits and abuse

**Approved design constraints:**

- Rate limits are **configurable** (not hard-coded magic numbers in application logic).
- Enforcement is **server-side** (never trust client throttling).
- **Do not invent final numerical production budgets** in this document.
- Numeric budgets are a **public-launch prerequisite** (see remaining open decisions): they must be established from load/abuse tests and then founder-approved.

429 / transient throttle responses do **not** create idempotency rows or tombstones (C2).

**Required tests before setting numeric limits (public launch gate inputs):**

| Test | Purpose |
|---|---|
| Sustained per-principal request load | Find fair sustained cap without starving honest clients |
| Burst / spike per principal | Size burst tokens without tipping e2e p95 |
| Global single-stone accept flood (mixed k) | Protect shared stone; observe lock wait + WAL |
| Miss / topology-reject storm | Bound idempotency/tombstone insert rate and index growth |
| Duplicate UUID retry storm | Confirm idempotency path stays cheap under retries |
| Multi-instance contention (2–8 workers) under throttle | Ensure limits remain correct with `FOR UPDATE` |
| Auth-fail / unauthenticated flood | Confirm no UUID reservation; measure auth path cost |

Publish measured saturation curves from staging; **then** propose numeric configs for founder approval. Until then, configs may exist as staging-only placeholders clearly labelled non-production.

### 8.3 Stale client `expected_state_version`

If provided and mismatches tip: return a conflict/refresh signal (**product UX**). Server authority remains the DB lock + tip; client version is advisory only.

---

## 9. Monitoring and integrity alerts (**medium finding**)

Minimum signals before public launch:

| Signal | Alert when |
|---|---|
| Stone quarantined | Immediate page |
| Event-chain digest mismatch | Immediate page |
| Physical FP mismatch at checkpoint/reload | Immediate page |
| Snapshot lag beyond 2× policy window | Warning → page if sustained |
| Snapshot worker lease failures | Warning |
| Lock wait p95 / strike e2e p95 | Warning vs budget; page if launch SLO breached in prod |
| Idempotency table growth / insert rate | Capacity warning |
| Archive verify failures | Page |
| `completed` stone accept attempts | Metric (should be zero accepts) |

---

## 10. Integration sequence (no SQLite dual-write)

| Step | Work | Gate |
|---|---|---|
| S2.0 | Architecture + founder decisions accepted | This document |
| S2.1 | Isolated Postgres (non-production) | Connectivity |
| S2.2 | Schema + repositories (no public API change) | DDL review; freeze `DENT_EVENT_CHAIN_ENC_V1` **golden test vectors** (§4.3.1) before hasher use |
| S2.3 | Strike TX wrapper + C3 reload | Fault injection green |
| S2.4 | Idempotency matrix + concurrent duplicates + conflict hashes | Pass |
| S2.5 | Async snapshots + recovery + quarantine | Pass |
| S2.6 | Staging Postgres e2e benchmarks | Publish p95; hard gate for launch |
| S2.7 | Feature-flagged **new** API in isolated staging | **No** SQLite dual-write |
| S2.8 | Asset freeze (before production-durable state) | Freeze record |
| S2.9 | Founder production cutover authorisation | Separate written approval |

---

## Part C — Canonical asset (physics genesis frozen; production cutover incomplete)

| Field | Value |
|---|---|
| Path | `backend/physics/assets/dent_stone_v1.bin` |
| Status | `FROZEN_CANONICAL_V1_TRIPO_ROCK2_BAKE` (physics genesis freeze 2026-12-12) |
| Freeze record | `backend/physics/assets/ASSET_FREEZE_RECORD.json` |
| Binary SHA-256 | `5a6d084d606176ca3bd1ba8a036785178e773f1923ad6542122786f167511465` |
| Payload SHA-256 | `a9a44e86fafa3d1600510feadba48db62b89ed2165bac755b6d23db4f2f13c06` |
| Physical FP | `0deede75d5069f5ef9fd7855c2a828ff04c9cc8f0850c62ea202a7cb1e4b6a13` |
| Archived Stage 1 provisional | `assets/archive/dent_stone_v1_stage1_provisional.bin` (status was `PROVISIONAL_STAGE1_TEST_ASSET_NOT_FROZEN`) |

**Current honesty:** physics genesis is founder-frozen (Tripo rock 2). Decisions still record
`production_cutover: not_authorised` and `main_merge: not_authorised`. Stage 2 completion and
production-durable cutover remain separate gates — do not treat the genesis freeze as production
cutover.

---

## Acceptance gates G0–G9 (revised)

| Gate | Requirement |
|---|---|
| **G0** | Stage 1 formally closed with provisional-asset condition recorded |
| **G1** | Critical architecture issues C1–C3 and H1–H4 resolved in approved design; seven decisions recorded |
| **G2** | Failed commits never advance memory; post-commit crash recovers to tip |
| **G3** | All terminal **authenticated** physics outcomes durably idempotent; permanent tombstones after full-response expiry; auth/429 never reserve UUIDs; payload conflict = 409; expired match = `idempotency_expired` |
| **G4** | Multi-instance correctness proven (2–8 workers; stale cache reload) |
| **G5** | Snapshots + replay verified; **cold start** computes and records tip physical FP (§6.8); event-chain digest verified; quarantine on divergence |
| **G6** | PostgreSQL e2e committed-strike **p95 measured**; **&lt;15 ms is a hard public-launch gate and remains unproven** until staging measurement (separate waiver only if explicitly granted) |
| **G7** | Canonical asset **physics-genesis frozen** before any production-durable physical state (genesis freeze recorded 2026-12-12; **production cutover still a separate G9**) |
| **G8** | Feature-flagged staging soak; single authoritative writer; **no** SQLite dual-write; configurable server-side rate limits exercised in abuse tests (numeric budgets founder-approved before public launch) |
| **G9** | Separate explicit founder authorisation for production/Railway cutover **and** for starting Stage 2 implementation |

---

## Remaining open decisions (classified)

| Item | Classification |
|---|---|
| Object-storage provider selection | **Deferred to implementation planning** (architecture requires immutable object storage; vendor not chosen here) |
| RTO/RPO targets for archive restore | **Require measurement on staging + founder approval** (restore drill numbers are estimates until then) |
| Numeric rate-limit / abuse budgets | **Required before public launch**; configurable server-side limits + load/abuse test evidence; no invented production numbers in this doc |
| End-to-end committed-strike p95 &lt; 15 ms | **Hard public-launch gate; unproven** until measured against actual PostgreSQL staging |
| Canonical asset freeze | **Physics genesis done** (2026-12-12); **production cutover still not authorised** — Stage 2 / Railway / `main` remain separate gates |
| Stage 2 implementation / coding start | **Requires separate founder authorisation** (this document does not grant it) |
| Event canonical encoding golden vectors | **Required before event-chain implementation** (layout specified in §4.3.1; vectors must be frozen in S2.2) |
| E2E latency waiver | **Not granted**; only a future separate explicit founder waiver could override the hard gate |

---

## Document control

- No DDL in this document has been executed.
- No application code, physics code, assets, production CI, Railway config, Stage 1 closure document, or research worktree files were modified to produce this revision.
- Stage 2 implementation is **not** authorised by this documentation update alone.
