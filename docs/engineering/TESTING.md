# Running the tests

Two pytest roots, each with its own `pytest.ini` (default = fast tier).

| What | Command | Needs |
| --- | --- | --- |
| Backend fast tier (physics, persistence, staging API, legacy MVP) | `pytest backend` | `pip install -r backend/requirements.txt -r backend/persistence/requirements.txt httpx pytest` and a PostgreSQL at `DENT_STAGE21_DSN` (default `postgresql://dent_stage21:dent_stage21_local_only@127.0.0.1:5432/dent_stage21`). Postgres tests skip themselves if it is unreachable. |
| Same, without a database | `pytest backend -m "not postgres"` | no PostgreSQL |
| Slow tier | `pytest backend -m slow` | long golden replays (about 55 s each), concurrency races, opt-in Tier A |
| Tier A on the frozen rock | `DENT_RUN_SLOW_TIER_A=1 pytest backend -m slow` | about 2.5 min |
| Capture benchmark, full gate sample | `DENT_PERF_SAMPLES=200 DENT_PERF_WARMUP=10 pytest backend -m perf -s` | about 5.5 min. The default run uses 20 samples as a smoke check. |
| Everything | `pytest backend -m "slow or not slow"` | |
| Preview proxy | `pytest web-preview/tests` | `pip install -r web-preview/requirements.txt httpx pytest` |
| Preview mesh generation | `pytest web-preview/tests -m slow` | numpy and scikit-image (skips if absent) |
| Durable end-to-end (proxy to staging to Postgres, with restart) | `python web-preview/tools/durable_e2e.py` | local PostgreSQL; uses a throwaway stone id and removes it |
| Stage 1 Cython equivalence | see `.github/workflows/stage1-physics-linux-validation.yml` | compiled `_fast_core`; skipped elsewhere |

Markers (registered in `backend/pytest.ini`): `slow`, `postgres` (added automatically to any test that uses the
database fixtures), `perf`.

Archived Stage 1 rock: tests that deliberately run on the old needle-tip rock (topology campaign, golden DENTSNP1
vectors, terminal/replay) use the shared `archived_provisional_asset` fixture in `backend/physics/tests/conftest.py`.
Everything else runs on the frozen canonical `dent_stone_v1.bin`.

CI (`.github/workflows/ci.yml`): pull requests and pushes to `main` run the backend fast tier against a PostgreSQL
service container, the preview proxy tests, the node web tests and the iOS tests. A weekly schedule and
`workflow_dispatch` run the slow tier (`backend-slow`).
