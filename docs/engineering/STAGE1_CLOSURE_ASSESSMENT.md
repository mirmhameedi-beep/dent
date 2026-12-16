# Dent — Stage 1 Physics-Engine Closure Assessment

**Document status:** Formal Stage 1 closure — **APPROVED** (isolated physics-engine milestone)  
**Date:** 2026-11-30  
**Revision:** 2026-11-30 (founder-approved conditions + review wording corrections)  
**Repository:** `mirmhameedi-beep/dent`  
**Worktree:** `dent-stage1-physics-core`  
**Branch:** `implementation/stage1-physics-core`  
**Assessment HEAD:** `ef8780235c66f33840ec0373404438b6b96763d6`  
**Physics implementation:** `e415abb6321bb6e6932bafa757ebf57914c6fa04`  
**Validation workflow commit:** `ef8780235c66f33840ec0373404438b6b96763d6`  
**Linux CI run:** https://github.com/mirmhameedi-beep/dent/actions/runs/46294490064 (conclusion: **success**)

This assessment is based on direct inspection of the implementation under `backend/physics/`, the dedicated Linux validation workflow, and the downloaded CI artifacts (`toolchain-versions.txt`, `build-gcc.txt`, `fast-core-check.txt`, `pytest-results.txt`, `benchmark-cython-500.json`).

> **Post-closure amendment (documentation honesty, 2026-12-12+):** At Stage 1 closure the
> canonical asset was correctly recorded as provisional. **Physics genesis has since been
> founder-frozen** as Tripo rock 2 (`FROZEN_CANONICAL_V1_TRIPO_ROCK2_BAKE`; see
> `backend/physics/assets/ASSET_FREEZE_RECORD.json` and `dent_stone_v1.manifest.json`). That
> freeze is **not** production cutover: `production_cutover` / `main_merge` remain
> `not_authorised`, and Stage 2 remains incomplete. Historical §0 / §12 wording below is left
> as the closure record; do not read “provisional” as the current asset status.

---

## 0. Formal closure verdict (founder-approved)

**Stage 1 is formally closed as an isolated physics-engine milestone**, subject to the following **explicit conditions**:

| Condition | Status |
|---|---|
| Canonical rock asset remains provisional | **Required** — `PROVISIONAL_STAGE1_TEST_ASSET_NOT_FROZEN` |
| Hardness LUT configuration remains provisional | **Required** — seed/policy not product-frozen |
| PostgreSQL persistence is not implemented | **Acknowledged** — Stage 2 |
| Production API integration is not complete | **Acknowledged** |
| Railway deployment is not authorised by this closure | **Acknowledged** |
| Closing Stage 1 does **not** authorise merging into `main` | **Acknowledged** |
| Stage 2 coding requires separate founder authorisation | **Acknowledged** |

| Category | Status |
|---|---|
| Isolated deterministic physics engine (pure Python + Cython) | **Verified and passed** |
| Windows Python 3.12 validation (local supporting host) | **Verified and passed** |
| Linux Ubuntu + GCC + Python 3.12 validation (acceptance host) | **Verified and passed** |
| Pure-Python ↔ Cython bit-for-bit equivalence | **Verified and passed** (8 test functions / 10 collected cases) |
| Physics / connectivity / startup latency targets | **Verified and passed** (Linux) |
| Canonical rock asset freeze | **Provisional — not frozen** *(at Stage 1 closure; physics genesis later frozen 2026-12-12 — see post-closure amendment)* |
| PostgreSQL persistence / idempotency / snapshots | **Not implemented** (Stage 2) |
| Production API / live-app integration | **Not implemented** |
| End-to-end committed-strike p95 &lt; 15 ms | **Not tested** (Stage 2 hard launch gate) |

Stage 1 delivered an isolated, correctness-locked, performance-validated physics core. It did **not** deliver durable shared-stone persistence, production integration, or Railway cutover. The canonical asset was still provisional at closure; physics genesis was frozen later (2026-12-12) without authorising production cutover.

---

## 1. Physics architecture and implementation

### Verified and passed

The Stage 1 core lives entirely under `backend/physics/` and is deliberately decoupled from `backend/main.py` (which still uses SQLite and has no imports of `physics.StoneState`).

| Module | Role |
|---|---|
| `constants.py` | Locked 72³ grid, fixed-point scales, permitted tools, expected metrics *(closure: provisional; later: frozen rock 2)* |
| `fixed_math.py` | Integer `isqrt` / `icbrt`, tool scale, Euclidean allowance |
| `raycast.py` | Pure-integer trilinear ISO=120 raycast |
| `carving.py` | Candidate kernel + two-phase water-fill; `HAS_FAST_CORE` dispatch |
| `connectivity.py` | Padded 74³ masks; local then global `C_iso` / `C_nz` BFS |
| `asset.py` | Binary asset pack/load/verify; canonical physical-state SHA-256 |
| `state.py` | `StoneState`: non-mutating `evaluate_strike`, fenced `apply_proposal`, snapshots, replay |
| `_fast_core.pyx` | Optional Cython acceleration of hot kernels only |
| `setup.py` / `pyproject.toml` | Isolated GCC/MSVC build surface |

Authoritative strike flow:

1. `evaluate_strike(...)` builds a `StrikeProposal` and **never mutates** live density.
2. Callers may discard the proposal (miss, reject, simulated commit failure).
3. `apply_proposal(proposal)` enforces `base_state_version` fencing and applies packed deltas only for accepted proposals.
4. Full-grid physical-state SHA-256 is **not** on the default hot path (`compute_fingerprint=False`).

### Implemented but not yet integrated

- The physics package is importable and tested in isolation.
- No production route, WebSocket path, or SQLite/PostgreSQL adapter consumes it.
- Dirty-chunk Marching Cubes and client mesh broadcast are out of Stage 1 scope.

### Provisional decisions *(at Stage 1 closure; see post-closure amendment)*

- At closure, asset and hardness configuration remained provisional (see §12). Physics genesis
  was later frozen 2026-12-12; production cutover remains not authorised (Stage 2 Part C).
- Physics engine version is implicit in the package; there is not yet a durable `engine_version` column or registry (Stage 2 concern).

---

## 2. Pure-Python reference and Cython acceleration

### Verified and passed

- Every accelerated path retains a pure-Python reference (`*_py` or equivalent).
- `HAS_FAST_CORE` is set only when `_fast_core` imports successfully; otherwise the package falls back automatically.
- Accelerated surfaces (and only these):
  1. Candidate-kernel generation
  2. Integer water-filling
  3. Global `C_iso` / `C_nz` connectivity
  4. Packed delta apply + fingerprint byte formatting / hardness transpose
- Raycast remains pure Python by design.
- NumPy is **not** a runtime dependency.
- Linux CI compiled with GCC 15.2.0 and loaded `_fast_core.cpython-312-x86_64-linux-gnu.so` with `HAS_FAST_CORE: True`.
- Equivalence suite (`test_equivalence_py_vs_cython.py`): **8 test functions / 10 collected pytest cases** covering k∈{1,100,1000}, misses, Tier A/B, AA-shell, Case A/B, terminal disposal, and 100-strike replay — **passed on Linux**.

### Not yet tested

- Cross-machine binary reproducibility of the `.so` artifact itself (CI rebuilds from source each run; that is the intended reproducible path).
- Railway image build of the extension (deployment config intentionally untouched).

---

## 3. Fixed-point material and lifetime accounting

### Verified and passed

Locked constants (from `constants.py` + verified asset):

| Quantity | Value |
|---|---|
| Grid | 72³ = 373,248 cells |
| `FIX` / `DFIX` | 65,536 |
| `ISO_THRESH_DFIX` | 120 × 65,536 = 7,864,320 |
| `L0` | 1,000,000,000 |
| `M0_dfix` | 749,766,705,152 |
| `q_base` | 749 |
| `remainder` | 766,705,152 |
| Euclidean identity | `749 × 1e9 + 766,705,152 == M0` |
| Permitted tools | `{1, 100, 1000}` |

Exact conservation invariant enforced by `StoneState`:

```text
mass_dfix + consumed_ordinary + terminal_disposal == M0_dfix
```

Allowance uses integer Euclidean division with remainder bonus for the first `remainder` life units. Ordinary removal and terminal disposal are tracked separately. Tests cover unpermitted tools, allowance edge cases, sub-ISO lifecycle conservation, and terminal finishing-strike accounting.

### Provisional decisions

- Hardness LUT is seeded (`hardness_seed = 7`, Q8 range 193..437) as part of the provisional asset bake; final hardness policy may still change before freeze.

---

## 4. Raycasting and hit validation

### Verified and passed

- `resolve_iso_ray` is pure-integer, trilinear ISO-surface raycasting with quantized normals.
- Independent reference comparison tests pass for multiple canonical aim points.
- Genuine misses return `reason="miss"`, `k_eff=0`, zero life/action mutation, and unchanged density.
- Non-mutating evaluation + `base_state_version` fencing are tested.

### Implemented but not yet integrated

- Client-to-server fixed-point ray payload contract is defined in earlier design notes but not wired into live APIs.

---

## 5. Water-filling and material conservation

### Verified and passed

- Radial AA-shell kernel with hardness-weighted smoothstep; **strict `w > 0` exclusion** (no silent `max(1, …)`).
- Phase A saturation + Phase B floor with deterministic tie-break `(-r, -w, spec_idx)`.
- Local capacity gate: if kernel mass &lt; allowance on a non-finishing strike → `insufficient_local_capacity`, zero mutation.
- Canonical 12-strike local-effect / anti-starvation matrix for k∈{1,100,1000} across peak / face / crevice / ridge: **passed**.
- Cython water-fill matches pure Python bit-for-bit, including overflow fallback to Python arbitrary precision when needed.

---

## 6. C_iso and C_nz connectivity invariants

### Verified and passed

- Live non-completed stone must satisfy `C_iso == 1` and `C_nz == 1`.
- Local bounded BFS is the fast path; global 74³ padded BFS is the exact fallback (`force_global_connectivity` available for tests/benchmarks).
- Linux measured global connectivity fallback:
  - Reachable Tier A split reject: **p50 1.047 ms / p95 1.093 ms** (target &lt; 80 ms) — **PASS**
  - Forced ISO-crossing global BFS: **p50 0.758 ms / p95 0.781 ms** — **PASS**

---

## 7. Topology rejection and genuine misses

### Verified and passed

| Outcome | Behaviour | Evidence |
|---|---|---|
| Genuine miss | `reason=miss`, `k_eff=0`, zero mutation | `test_raycast.py`, equivalence suite |
| Tier A topology reject | Reachable with permitted tools only; bit-for-bit rollback | `test_topology_rejection.py` |
| Tier B topology reject | Synthetic k=50,000 rollback-mechanism stress only | labelled as non-production tool |
| Insufficient local capacity | No spreading outside kernel | waterfill tests |

### Provisional decisions

- Tier B uses an unpermitted tool under `allow_unpermitted_tool=True` solely to stress rollback. It is **not** a production strike path.

---

## 8. Detached sub-ISO handling and terminal disposal

### Verified and passed

- **Case A** (`m_det_pre ≤ allowance`): causal detached cells charged into the same strike allowance; ISO/NZ re-checked; accepted with swept cells recorded.
- **Case B** (`m_det_pre > allowance`): clean `topology_reject`, zero mutation.
- Pre-existing unrelated islands are never removed by the current strike.
- Terminal disposal: finishing strike clears remaining mass into `terminal_disposal` (not ordinary consumption), sets `completed=True`, subsequent strikes return `reason=completed`.

---

## 9. Deterministic replay and snapshot verification

### Verified and passed

- Packed LE delta codec (`encode_deltas` / `decode_deltas`).
- Snapshot format `DENTSNP1`: zlib-compressed sparse density + header accounting + payload SHA-256 + canonical physical-state fingerprint.
- Snapshot export/load verifies fingerprint and rejects tampering.
- Deterministic 100-strike mixed replay tested, including simulated commit-failure fencing (proposal evaluated, not applied).
- Linux snapshot timings (Cython): export p50 **40.447 ms**; load+verify p50 **27.458 ms**; 100-strike replay + final FP p50 **48.838 ms**.

### Implemented but not yet integrated

- Snapshot bytes exist as an **in-process verification format** only. There is no `stone_snapshots` table, adaptive snapshot policy, or PostgreSQL crash-recovery service. Those belong to Stage 2. Stage 1 does **not** claim database recovery.

---

## 10. Fingerprint caching and physical-state integrity

### Verified and passed

Canonical algorithm (unchanged): occupied cells in lex order as ASCII `{i},{j},{k},{d};`, SHA-256 hex.

| Path | Behaviour |
|---|---|
| Default `evaluate_strike` | `compute_fingerprint=False` — no full-grid hash |
| `apply_proposal` | Marks fingerprint dirty (or adopts proposal FP if explicitly computed) |
| `physical_fingerprint_with_version()` | Lazily recomputes exact FP bound to `state_version` |
| Snapshot export / load / `verify_full_fingerprint` | Always exact canonical FP |
| Event-chain digest | **Not implemented in Stage 1**; physical-state FP is the only integrity digest today |

Linux separate fingerprint latency (**measured**): **p50 7.435 ms / p95 8.687 ms** (independent of physics execution).

Provisional initial physical fingerprint *(Stage 1 closure asset; now archived)*:

`aab34781c745876a69b47027ad1fd6778636ea7b54fb36fc753b6d516b023a20`

**Current frozen genesis** (Tripo rock 2, 2026-12-12; see `ASSET_FREEZE_RECORD.json`):

`0deede75d5069f5ef9fd7855c2a828ff04c9cc8f0850c62ea202a7cb1e4b6a13`

---

## 11. Windows and Linux validation

### Verified and passed — Linux (authoritative Stage 1 acceptance host)

| Item | Result |
|---|---|
| CI run | `46294490064` — **success** |
| Python | 3.12.16 |
| GCC | 15.2.0 |
| Cython | 3.3.2 |
| Extension load | `HAS_FAST_CORE: True` |
| Tests | **62/62 passed** in 5.90 s |
| Physics k=1 (500 mixed) | p50 **0.093 ms** / p95 **0.149 ms** |
| Physics k=100 (500 mixed) | p50 **0.520 ms** / p95 **0.632 ms** |
| Physics k=1000 (500 mixed) | p50 **0.521 ms** / p95 **0.628 ms** |
| Complete asset startup | p50 **54.112 ms** / p95 **61.529 ms** (target &lt; 250 ms) |
| Global connectivity fallback | p95 **1.093 ms** (target &lt; 80 ms) |

All Stage 1 latency targets **passed** on Linux. The PostgreSQL commit SLO was correctly labelled in the benchmark report as **Stage 2 only (not measured)**.

### Verified and passed — Windows (local supporting host)

Earlier local Python 3.12.10 validation on Windows 11:

- Pure-Python fallback: 52 passed + 10 Cython equivalence skipped.
- Compiled Cython (Zig/Clang): 62/62 passed.
- Physics and startup targets also passed on Windows, with higher absolute latencies than Linux (expected host difference). Final Stage 1 acceptance uses the **Linux GCC** numbers above.

### Not yet tested

- Railway / production container build of `_fast_core`.
- Multi-instance process behaviour (no shared durable state yet).

---

## 12. Remaining limitations and unverified assumptions

### Provisional product dependencies (explicit Stage 1 closure conditions)

1. **Canonical asset not frozen (as of Stage 1 closure).** Manifest status at closure was
   `PROVISIONAL_STAGE1_TEST_ASSET_NOT_FROZEN`. **Later:** physics genesis frozen 2026-12-12
   (`FROZEN_CANONICAL_V1_TRIPO_ROCK2_BAKE`); production cutover still not authorised. See the
   post-closure amendment at the top of this document and Stage 2 architecture Part C.
2. Hardness LUT seed and Q8 distribution remain part of the provisional bake (seed/policy still
   subject to product review relative to production cutover; genesis freeze locked the bake that
   includes the then-current LUT).

### Not yet tested / not implemented

1. **PostgreSQL authoritative persistence** — no schema, no transactions, no WAL measurements.
2. **Durable idempotency registry** — in-memory tests simulate commit fencing only.
3. **Event-chain digest** — not implemented in Stage 1.
4. **Adaptive snapshot policy** and recovery SLOs against a real database.
5. **End-to-end committed-strike p95 &lt; 15 ms** (founder-approved as a hard public-launch gate; unproven).
6. **Concurrent multi-writer / multi-instance** behaviour.
7. **Production API integration**, auth, rate limits, and tool entitlements against the new engine.
8. **Replay performance at millions–hundreds of millions of events** — only in-memory microbenchmarks exist.
9. Assumption that Linux CI runner timings predict Railway latency — plausible for physics, **not** a substitute for Stage 2 DB benchmarks.

### Implemented but not yet integrated

- Entire `backend/physics` package.
- Snapshot binary format (in-process verification only).
- Linux-only validation workflow (`.github/workflows/stage1-physics-linux-validation.yml`), which does **not** alter production `ci.yml`.

---

## 13. Evidence inventory

| Evidence | Location / ID |
|---|---|
| Physics commit | `e415abb` |
| Workflow / HEAD commit | `ef87802` (`ef8780235c66f33840ec0373404438b6b96763d6`) |
| Linux Actions run | `46294490064` (success) |
| Test count | 62 passed |
| Asset binary SHA-256 *(closure provisional; now archived)* | `215599b8db7e3557452ec96bdc31cc1963ba03a488b6f1312b8b75e41b7c4f07` |
| Payload SHA-256 *(closure provisional; now archived)* | `f9c4c90d568b80b072072eb2e4adaf3de2fba403c4f734df92f7ced14db03349` |
| Physical FP SHA-256 *(closure provisional; now archived)* | `aab34781c745876a69b47027ad1fd6778636ea7b54fb36fc753b6d516b023a20` |
| Source pickle SHA-256 *(closure provisional)* | `25cb8f6051b2c84bc7fae0a8d3d86ce461c2f58ee98449d9fd5d42a4931a5b2f` |
| Frozen genesis FP *(post-closure, 2026-12-12)* | `0deede75d5069f5ef9fd7855c2a828ff04c9cc8f0850c62ea202a7cb1e4b6a13` |
| Frozen genesis binary SHA-256 | `5a6d084d606176ca3bd1ba8a036785178e773f1923ad6542122786f167511465` |

---

## 14. Closure record

**Stage 1 is formally closed** as a completed **isolated physics-engine** milestone under the conditions in §0.

This closure:

1. Limits Stage 1 scope to the isolated deterministic engine, tests, Cython acceleration, and Linux/Windows validation evidence cited above.
2. At closure, kept the provisional asset and hardness configuration as **open product dependencies** (physics genesis later frozen 2026-12-12; production cutover still open — see post-closure amendment).
3. Does **not** claim Stage 2 complete.
4. Does **not** authorise merge to `main`, Railway deployment, or production cutover.
5. Does **not** authorise Stage 2 coding — that requires a **separate** founder authorisation after the revised Stage 2 architecture is accepted.

**Next gate:** founder acceptance of revised `docs/engineering/STAGE2_POSTGRESQL_ARCHITECTURE.md`, then separate authorisation to implement Stage 2.
