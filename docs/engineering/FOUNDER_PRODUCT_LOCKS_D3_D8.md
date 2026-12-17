# Founder product locks D3–D8

**Status:** **LOCKED** (Wave 2 authorization)  
**Single source of truth:** `backend/physics/product_locks.py`  
**Flip-detection tests:** `backend/physics/tests/test_product_locks.py`

These are non-negotiable production-path locks. Changing any value requires an
explicit founder re-authorization — not a drive-by default tweak.

| ID | Lock | Product encoding |
|---|---|---|
| **D3** | Permanent UUID retention **ON** | `D3_PERMANENT_UUID_RETENTION = True`; mirrored as `PERMANENT_UUID_RETENTION` in `persistence/contracts.py`. Policy B compaction **tombstones** expired full responses; product code must **never** `DELETE FROM strike_idempotency`. |
| **D4** | Production grid **L=72** | `D4_GRID_L = 72`; `physics.constants.GRID_L` is assigned from this lock and refuses any other value at import. Canonical asset `L` must match. |
| **D5** | Grained-material lattice **OFF** | `D5_GRAINED_LATTICE_ENABLED = False`. Production physics has no `grain_factor` / `grain_id` bond lattice. Visual shader “grain” noise is presentation-only and is **not** this lock. |
| **D6** | Cap safety margin **12%** | `D6_CAP_SAFETY_MARGIN_PERCENT = 12`; `apply_cap_safety_margin` / `production_mass_cap_dfix` are the only approved Model-A-style mass-cap derivation helpers. Stage 1 strike allowance remains the exact Euclidean life-unit identity (`q_base * L0 + remainder == M0`). |
| **D7** | Fragments **hittable**; vanish only at **zero mass** | `D7_FRAGMENTS_HITTABLE = True`, `D7_FRAGMENT_VANISH_ONLY_AT_ZERO_MASS = True`. ISO mass that remains in the density field is ray-hittable. No age/distance/TTL magic despawn. Mass leaves the field only when density reaches 0 (carve / allowance-charged disposal). Topology still rejects ISO-visible multi-body splits (single sculpted body). |
| **D8** | Adaptive-targeting **OFF** | `D8_ADAPTIVE_TARGETING_ENABLED = False`. Authoritative raycast performs zero hit redirection / nearest-cell snapping. Misses stay misses — no fake accepts. |

## Where the knobs lived before this lock-in

| Topic | Prior location | Notes |
|---|---|---|
| D3 | Stage 2 Policy B (`STAGE2_POSTGRESQL_ARCHITECTURE.md` §3.1); `strike_idempotency.is_tombstone` | Behaviour already tombstoned; lock makes the founder decision explicit and fail-closed. |
| D4 | `physics.constants.GRID_L = 72`; frozen asset bake | Already 72; now bound to `D4_GRID_L`. |
| D5 | Stage 0.3 research `s03_rock.py` `grain=` flag (default false) | Research-only; production physics never grew a grain lattice. |
| D6 | Stage 0.3 REPORT recommendation (12% mass-cap margin) | Named helper now owns the constant for any mass-cap derivation. |
| D7 | Stage 0.3 fragment product policy (open) | Locked as hittable + zero-mass-only vanish; no TTL despawn path. |
| D8 | Stage 0.3 E-history adaptive aim (client-side research); raycast already no-redirect | Locked OFF for product UX/engine. |

## Out of scope (do not conflate)

- Store/workers cutover wiring, Railway cutover, pointing production at physical rock
- Concurrent same-stone p95 campaigns / `strike_coalescer` latency work
- Softening CI, launch-slo, or durability gates
