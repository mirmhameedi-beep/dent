# Running the tests

Two pytest roots, each with its own `pytest.ini` (default = fast tier).

| What | Command | Needs |
| --- | --- | --- |
| Backend fast tier (physics, persistence, staging API, legacy MVP) | `pytest backend` | `pip install -r backend/requirements.txt -r backend/persistence/requirements.txt httpx pytest` and a disposable PostgreSQL at `DENT_TEST_DSN` (see [Test database guard](#test-database-guard)). Without one, run `pytest backend -m "not postgres and not slow and not launch_slo and not s3_live"`. |
| Same, without a database | `pytest backend -m "not postgres"` | no PostgreSQL |
| Slow tier | `pytest backend -m slow` | long golden replays (about 55 s each), concurrency races, opt-in Tier A |
| PR correctness subset | `pytest backend -m pr_correctness` | post-commit race + golden mid-snapshot (~1–2 min). Still marked `slow`, so excluded by default addopts. |
| Tier A on the frozen rock | `DENT_RUN_SLOW_TIER_A=1 pytest backend -m slow` | about 2.5 min |
| Capture benchmark, full gate sample | `DENT_PERF_SAMPLES=200 DENT_PERF_WARMUP=10 pytest backend -m perf -s` | about 5.5 min. The default run uses 20 samples as a smoke check. |
| Soft committed-strike perf measurement (does **not** assert SLO) | `pytest backend -m "perf and slow" -s persistence/tests/test_snapshot_perf.py` (override addopts) or `pytest -o addopts= -m perf -s backend/persistence/tests/test_snapshot_perf.py` | Postgres; writes `research/gate_228_perf_report.json`. Green ≠ launch SLO met. |
| Launch SLO hard assert (chisel/hammer/drill p95 &lt; 15 ms) | `pytest -o addopts= -m launch_slo -s backend/persistence/tests/test_launch_slo_qualification.py` | Postgres. Required CI workflow gate; passes after hammer/drill remediation. Optional reduced N via `DENT_LAUNCH_SLO_N_CHISEL` / `_HAMMER` / `_DRILL` (threshold stays 15 ms; smaller N ↑ variance). Concurrent 8-worker load in the report is **documented only** — single-shot always **SLO NOT MET** / residual **OPEN** (quiet one-shot &lt;15 ms does not count). Concurrent campaign is **PARKED**; residual stays **OPEN** / **SLO NOT MET**. Historical Wave 7 AFTER min ~**14.50** / median ~**16.43** / p95 ~**17.36** / max ~**17.60 ms**, met_count **3** (`research/w7_concurrent_residual_report.json`). Historical Wave 8 BEFORE min ~**19.29** / median ~**52.42** / p95 ~**105.09** / max ~**122.31 ms**, met_count **0**; Wave 8 remasure min ~**14.94** / median ~**20.06** / p95 ~**24.04** / max ~**39.34 ms**, met_count **1** (`research/w8_concurrent_residual_report.json`; that remasure JSON has no phase traces). Accepted remasure on trunk `091a800` (Windows host, loopback `dent_concurrent_test`, N=200 / 8 workers / warm pool / chisel / 12 runs): met_count **0** of **12**; window min **29.893** / median **40.061** / p95 **62.752** / max **143.491 ms** — residual **OPEN** / **SLO NOT MET**. PARKED does **not** authorise production cutover. |
| Concurrent load-reliability harness (Wave 6 script; not a CI gate) | `python research/w6_concurrent_reliability.py` | Postgres + warm pool. **Primary:** N=200, 8 workers (`DENT_LAUNCH_SLO_CONCURRENT_*`). **Reliability:** 12 consecutive primaries → min / median / p95 of per-run e2e p95 + fraction &lt;15 ms (`research/w6_concurrent_reliability_report.json`). MET only if every run &lt;15 ms; otherwise **SLO NOT MET** / residual **OPEN**. Wave 8 remeasurement uses this method. JSON must record actual `git_sha` and `strike_path_edits` (`harness_metadata_honesty` in output). |
| S3 snapshot adapter (moto) | `pytest backend/persistence/tests/test_object_storage_s3.py backend/persistence/tests/test_snapshot_workers.py -q` | boto3 and moto from `backend/persistence/requirements.txt`. In-process moto. No cloud account. Included in the default suite. A green run is not a live bucket. |
| Class A/B snapshot recovery on moto | `pytest backend/persistence/tests/test_snapshot_recovery_s3.py -q` | Postgres plus boto3 and moto. In-process moto, not `s3_live`. Constructs `S3ObjectStorage` directly; the default factory stays in-memory. Included in the default suite. A green run is not a live bucket or a cutover. |
| S3 adapter against a real endpoint | `pytest -o addopts= -m s3_live backend/persistence/tests/test_object_storage_s3_live.py` | `DENT_S3_INTEGRATION=1` plus `DENT_S3_ENDPOINT_URL`, bucket, and keys. Fails if the endpoint is down or rejects conditional writes. Deselected by default; deselection is not live coverage. Disposable MinIO steps are below. |
| Class C process-kill recovery | `pytest -o addopts= -m class_c backend/persistence/tests/test_snapshot_class_c.py` | Postgres. Marked `slow` and `class_c` (off the PR fast tier). Local process death and a fresh interpreter. Directory store plus a shared moto S3 server (not `s3_live`, not a live bucket). Not a launch-SLO result. |
| Completed-tip recovery | `pytest -o addopts= -m "slow and completed_tip" backend/persistence/tests/test_snapshot_recovery.py::test_slow_drill_completed_tip_recovery` | `DENT_RUN_COMPLETED_TIP=1` and Postgres. Sets `stones.opening_life_spent` to L0−1500 (genesis density, `completed` false, seq 0), then two drill strikes through `stone_service` (ordinary k_eff 1000, then `terminal_disposal` k_eff 500) until `stones.completed`. Publish, clear cache, `recover_stone_state`, match `reconstruct_to_seq` including `completed=True` and fingerprints. Local green run: 14.5 s (test body 10.4 s). Not a 1_000_000-strike genesis carve. Marked `slow`, so default addopts deselect it. Without the env it skips, and the skip is not a pass. Weekly `backend-slow` sets the env and selects the test. That job has not been observed to run this commit. Not a cutover. |
| Everything | `pytest backend -m "slow or not slow"` | still excludes `launch_slo` and `s3_live` unless you also select them |
| Preview proxy | `pytest web-preview/tests` | `pip install -r web-preview/requirements.txt httpx pytest` |
| Preview mesh generation | `pytest web-preview/tests -m slow` | numpy and scikit-image (skips if absent) |
| Durable end-to-end (proxy to staging to Postgres, with restart) | `python web-preview/tools/durable_e2e.py` | `DENT_TEST_DSN`; uses a throwaway stone id and removes it |
| Cython `_fast_core` build + py↔Cython equivalence | `cd backend/physics && python setup.py build_ext --inplace`, then `PYTHONPATH=backend pytest backend/physics/tests/test_equivalence_py_vs_cython.py` | `build-essential`, `setuptools`, `Cython`. Params with `use_fast_core=True` skip (or fail when `DENT_REQUIRE_FAST_CORE=1`) if the extension is missing — they do not silently re-run pure Python. |

### Test database guard

Database tests migrate and `TRUNCATE` their target. They read only `DENT_TEST_DSN`, for example `postgresql://USER:PASSWORD@127.0.0.1:5432/dent_test`. They never fall back to `DENT_STAGE21_DSN` or `DENT_STAGING_DSN`, which name application databases and may be live.

`backend/persistence/tests/db_guard.py` refuses the target before any connection opens unless every host is loopback **and** the database name ends in `_test`. There is no override. An unset variable, a refused target or an unreachable database **fails**; none of them skip. Any new harness that writes to Postgres must get its DSN from `require_test_dsn()`. Never give a database you want to keep a name ending in `_test`.

### Opt-in `s3_live` with disposable MinIO

Default object storage stays in-memory. These variables are for the live test process only. They do not switch the app factory and they do not authorise cutover. The bucket must already exist; the adapter does not create it. The MinIO release must honor `PutObject` `If-None-Match: *` and `DeleteObject` `If-Match`. If it does not, pytest fails, and that failure is the result.

From `backend`, on a host where Docker can start a container:

```powershell
docker run -d --name dent-minio-s3-live --rm -p 9000:9000 `
  -e MINIO_ROOT_USER=minio `
  -e MINIO_ROOT_PASSWORD=minio-secret `
  quay.io/minio/minio server /data

docker run --rm --entrypoint sh quay.io/minio/mc -c `
  "mc alias set local http://host.docker.internal:9000 minio minio-secret && mc mb --ignore-existing local/dent-snapshots"

$env:DENT_S3_INTEGRATION = "1"
$env:DENT_S3_ENDPOINT_URL = "http://127.0.0.1:9000"
$env:DENT_S3_BUCKET = "dent-snapshots"
$env:DENT_S3_ACCESS_KEY_ID = "minio"
$env:DENT_S3_SECRET_ACCESS_KEY = "minio-secret"
$env:DENT_S3_REGION = "us-east-1"
$env:DENT_S3_ADDRESSING_STYLE = "path"
pytest -o addopts= -m s3_live persistence/tests/test_object_storage_s3_live.py -q

docker stop dent-minio-s3-live
```

`DENT_OBJECT_STORAGE` is not required for this module. The test builds `S3ObjectStorage` from `DENT_S3_*`. Stop the container when the run finishes. Use a bucket you can throw away.

Markers (registered in `backend/pytest.ini`): `slow`, `postgres` (added automatically to any test that uses the
database fixtures), `perf`, `pr_correctness` (small PR-gated slow subset), `launch_slo` (hard launch gate; excluded by default addopts), `s3_live` (real S3-compatible endpoint; excluded by default; selecting it without a working endpoint fails), `class_c` (OS process-kill recovery; also marked `slow`, so the default fast tier skips it; the weekly `backend-slow` job runs it with the other slow tests), `completed_tip` (late-life opening then two drill strikes to a completed tip; also marked `slow`; runs only with `DENT_RUN_COMPLETED_TIP=1`, which weekly `backend-slow` sets — skipping without the env is not a pass).

## Founder product locks D3–D8

Locked values live in `backend/physics/product_locks.py`. Flip-detection coverage:

```text
pytest backend/physics/tests/test_product_locks.py -q
```

See `docs/engineering/FOUNDER_PRODUCT_LOCKS_D3_D8.md`. These tests are part of the
default backend fast tier — a flipped lock fails CI honestly.

## Fast core fail-closed

- **Container / deploy image:** build asserts `HAS_FAST_CORE` when `FAST_CORE=1`, and sets `DENT_REQUIRE_FAST_CORE` from that build arg so staging refuses to boot if the `.so` did not load.
- **Staging API:** when `DENT_REQUIRE_FAST_CORE=1` (CI `physics-fast-core`, container), boot raises if Cython is missing. Omit the env var locally to keep pure-Python staging workable.
- **Physics tests:** an autouse gate on `use_fast_core=True` params skips without Cython, or fails under `DENT_REQUIRE_FAST_CORE=1`.

Archived Stage 1 rock: tests that deliberately run on the old needle-tip rock (topology campaign, golden DENTSNP1
vectors, terminal/replay) use the shared `archived_provisional_asset` fixture in `backend/physics/tests/conftest.py`.
Everything else runs on the frozen canonical `dent_stone_v1.bin`.

## CI (`.github/workflows/ci.yml`)

Postgres service containers use our own GHCR copy of `postgres:16`, `ghcr.io/mirmhameedi-beep/dent-ci-postgres`, pinned by digest and pulled with the workflow token. `.github/workflows/mirror-postgres.yml` makes that copy and checks the digest. The deploy image base still uses `public.ecr.aws/docker/library/...`. Anonymous pulls from Docker Hub (429/401), and later from `public.ecr.aws` ("Data limit exceeded"), were failing CI when several Postgres jobs and PRs ran at once — that red was registry, not product. Workflow `concurrency` keeps **one active run per PR** (`cancel-in-progress: true`): a new push cancels the older run for that same PR so we do not stack pulls. Cross-PR runs may still overlap; the GHCR copy is what keeps anonymous pull limits from failing the Postgres jobs. Do **not** skip Postgres jobs or add `continue-on-error` to paper over registry flake.

Pull requests and pushes to `main` (not the weekly schedule) run:

| Job | What |
| --- | --- |
| `backend` | Fast tier against a PostgreSQL service |
| `physics-fast-core` | Compile `_fast_core`, assert `HAS_FAST_CORE`, run equivalence tests (`DENT_REQUIRE_FAST_CORE=1`) |
| `backend-pr-correctness` | post-commit race + golden mid-snapshot`[False]` (marker `pr_correctness`; Cython `[True]` stays with `physics-fast-core` / local builds) |
| `durable-e2e` | `web-preview/tools/durable_e2e.py` against disposable Postgres (starts proxy + staging) |
| `launch-slo` | Hard assert: e2e committed-strike **p95 &lt; 15 ms** for chisel k=1, hammer k=100, drill k=1000 (required workflow gate; passes after remediation). No `continue-on-error`. No chisel-only waiver. PR/push use reduced N (same threshold); schedule/`workflow_dispatch` use full N. Concurrent 8-worker same-stone load is in the report only and is labeled **SLO NOT MET** / residual **OPEN** on the one-shot path (campaign **PARKED**; reliability = `research/w6_concurrent_reliability.py`; historical Wave 8 remasure median ~20.06 ms, met_count 1; accepted `091a800` remasure median **40.061 ms**, met_count **0**). PARKED does **not** authorise production cutover. |
| `web-preview` / `web` / `app` / `container` | preview proxy, node web, iOS, deploy image smoke |

Weekly schedule and `workflow_dispatch` run `backend-slow` (`-m "(slow or perf)"` with `DENT_RUN_SLOW_TIER_A=1`, `DENT_RUN_COMPLETED_TIP=1`, and 200-sample perf). Full Tier A / heavy perf stay off the PR path. `completed_tip` is the late-life drill (local run 14.5 s), not a 1_000_000-strike carve. The env is what makes that test run; without it the test skips, and the skip is not a pass. This commit does not claim the weekly job has already run the redesigned test.

### Launch SLO integrity (do not soften)

- **Product invariant** (Stage 2.2 architecture): One shared rock ⇒ one tip authority; in-process commit coalescing reduces queue wait under that invariant and does not promise N× single-strike latency.
- Soft measurement (`test_snapshot_perf.py`, marker `perf`/`slow`) is not launch qualification. Its report field is `chisel_k1_local_p95_met` — **not** the hard gate.
- Hard qualification is only `test_launch_slo_qualification.py` / CI job **`launch-slo`** (chisel k=1, hammer k=100, drill k=1000, each p95 &lt; 15 ms). The workflow job is required, has no `continue-on-error`, and has no chisel-only waiver. GitHub branch protection on `vibe/dent-mvp-a7e03e` requires `app` and `launch-slo (per-tool p95&lt;15ms hard gate)`. This commit does not skip `launch-slo` or `app`.
- Concurrent same-stone contention is **documented only** in qualification output; it is **not** hard-asserted. Status language is fixed: **SLO NOT MET** / residual **OPEN** unless a 12-run reliability window proves every primary e2e p95 &lt; 15 ms. Quiet one-shots must not be cited as MET. **Harness / method:** primary N=200 / 8 workers / warm pool via `launch_slo_helpers.measure_concurrent_same_stone`; reliability via `python research/w6_concurrent_reliability.py` → 12-run window of min / median / p95 of run p95s + fraction &lt;15 ms. Wave 5: COPY + pre-lock plan (quiet best ~10 ms; 12-run median ~**45 ms**). Wave 6 under load: pre-lock plan forced reconstruct under `FOR UPDATE` — **partial rollback** (drop pre-lock plan, keep COPY); 12-run min ~**16.8** / median ~**18.7** / max ~**30 ms** (met_count 0) — residual still **OPEN**. See `research/w6_concurrent_residual_report.json`. Do not claim concurrent SLO met or production cutover authorised.
- **Concurrent campaign PARKED (residual remains OPEN / SLO NOT MET):** Campaign status is **PARKED**. PARKED does **not** authorise production cutover. Residual stays **OPEN**. Claim stays **SLO NOT MET**. Quiet one-shot &lt;15 ms is never MET. MET still requires every run in a 12-run window under 15 ms. Concurrent remains documented-only; do **not** add a concurrent hard-assert.
- **Historical Wave 8 (numbers kept):** Same-host Cython BEFORE on trunk `0365e95` (N=200 / 8 workers / warm pool): min ~**19.29** / median ~**52.42** / p95 ~**105.09** / max ~**122.31 ms**, met_count **0**. Wave 8 remasure on the same Windows host: min **14.94** / median **20.06** / p95 **24.04** / max **39.34 ms**, met_count **1**. That remasure JSON has no phase traces. Unlock-before-COPY and private-clone trials were not landed. Wave 7 AFTER window remains historical: min ~**14.50** / median ~**16.43** / p95 ~**17.36** / max ~**17.60 ms**, met_count **3**. Evidence: `research/w8_concurrent_residual_report.json`.
- **Accepted remasure on trunk `091a800`:** Windows host, loopback `dent_concurrent_test`, N=200, 8 workers, warm pool, chisel, 12 runs. met_count **0** of **12**. Per-run e2e p95 ms: **29.893, 143.491, 51.124, 35.795, 40.061, 32.531, 31.781, 62.752, 46.989, 37.760, 50.996, 35.777**. Window of those p95s: min **29.893** / median **40.061** / p95 **62.752** / max **143.491**. **OPEN** / **SLO NOT MET**.
- **Diagnosis remasure on `091a800`:** Same harness, phases kept. 12-run remasure met_count **0**. Per-run e2e p95 ms: **24.779, 22.826, 22.098, 22.964, 21.540, 21.281, 20.274, 64.728, 25.839, 29.483, 35.411, 19.200**. Window: min **19.200** / median **22.964** / p95 **35.411** / max **64.728**. Quiet runs stay above 15 ms with `sql_writes` (mostly copy) as the largest steady phase (median `sql_writes` p95 **8.314 ms**). The slow tail moved in commit: run 8 e2e p95 **64.728** with commit p95 **41.703**; `sql_writes` p95 stayed **9.331**. `physics_evaluate` and `pre_write_cpu` stayed under 1 ms p95.
- **Loaded Cython binary kept as-is:** `backend/physics/_fast_core.cp312-win_amd64.pyd`, size **394240**, date **2026-11-29 19:07:47**, SHA-256 `DDB1EA8D09438FAC05FCE23E5F84B41FE8C3E9BF0AE5716CF5A54F7E8CB08908`. `encode_packed_deltas_fast` is absent. This record does **not** claim the Nov 29 pyd was rebuilt from the Dec 16 pyx.
- **Trace:** the `launch-slo` job writes the per-strike trace and uploads it as `launch-slo-trace-attempt-N`, on pass or fail. The job log also prints the slow strikes (15 ms or more) and `commit_dominated`. The trace only records; it does not change the samples, the threshold or the result. Do not run `launch_slo_tail_monitor.py`, its disk probe or `launch_slo_tail_pg_observe.py` in this job.
- **Rerun rule:** a failed `launch-slo` may be rerun once, and only if its trace says `commit_dominated: true` (COMMIT took at least half of every slow strike). Record both attempts and their numbers in the PR. If the second attempt fails, or the cause is anything else, stop and report. There is no third attempt.
- **Before public launch:** this job runs on shared CI storage, where slow disk flushes can fail it or a quiet disk can flatter it. Measure the same p95 &lt; 15 ms requirement on production-like storage before launch. See [PROD_CUTOVER.md](PROD_CUTOVER.md#flip-procedure-unauthorised--do-not-run). CI `launch-slo` remains the local-Postgres hard gate. Do not soften 15 ms, sample sizes, or durability.
- **Windows-to-Neon partial sequential p95:** throwaway database `dent_slo_seq_p95`, full samples, `synchronous_commit=on`. Chisel **1732.655** / hammer **1726.498** / drill **1733.203 ms**. None under 15 ms. Label: **partial**. It does **not** replace a Render-host measurement. Not a MET claim.
- **Render-host sequential p95:** **OPEN** / **NOT MEASURED**. `dent-rock` is Free. Free has no dashboard shell, SSH, or one-off jobs. Do not upgrade. Do not invent a host measurement.
- Do not weaken `synchronous_commit`, TX durability, idempotency, or accounting to chase latency (including the concurrent residual).
- Production-path durable store contract and crash/idempotency/concurrency tests: `backend/persistence/tests/test_durable_store.py` (see `docs/engineering/DURABLE_STORE.md`). Durability settings are fail-closed via `persistence/durability.py` (`SHOW` only; never `SET` to chase a pass). Default `backend` suite includes `test_session_durability_contract_on_product_path`, `test_durability_assert_refuses_async_commit` (fail closed if `synchronous_commit` is weakened), and `backend/persistence/tests/test_durability_profiles.py` (`SHOW`-only fake connection; `test_classic_profile_fsync_on_passes`; `test_neon_profile_still_requires_synchronous_commit_on`).
