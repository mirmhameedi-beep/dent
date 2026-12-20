# Dent staging physics API

FastAPI surface over the **frozen** `dent_stone_v1.bin`.

- **Not** production SQLite (`main.py`)
- **Not** production cutover (unauthorised). Live public website: https://dent-rock.onrender.com
- Railway hosts are legacy / dead
- Two modes: in-memory (default) or durable Postgres via `StrikeService`

## Modes

| Mode | When | Persistence |
|------|------|-------------|
| `staging_in_memory` | no DSN | Process memory; restart/`/staging/reset` → genesis |
| `staging_postgres` | `DENT_STAGING_DSN` or `DENT_STAGE21_DSN` | Postgres tip + idempotency; restart keeps tip |

## Run locally (in-memory)

```bash
cd backend
pip install -r requirements.txt
uvicorn staging_api:app --host 127.0.0.1 --port 8090
```

## Run locally (durable)

Requires the Stage 2.1 Postgres DB (default local DSN below) and persistence deps.

```bash
cd backend
pip install -r requirements.txt
pip install -r persistence/requirements.txt

set DENT_STAGING_DSN=postgresql://dent_stage21:dent_stage21_local_only@127.0.0.1:5432/dent_stage21
set DENT_STAGING_ALLOW_RESET=1
uvicorn staging_api:app --host 127.0.0.1 --port 8090
```

On boot: apply migrations → `bootstrap_stone` → hydrate cache to tip.

### Durable env

| Env | Role |
|-----|------|
| `DENT_STAGING_DSN` | Preferred Postgres URI |
| `DENT_STAGE21_DSN` | Fallback URI (same as Stage 2.1 tests) |
| `DENT_STAGING_STONE_ID` | Shared staging stone UUID (default fixed) |
| `DENT_STAGING_PRINCIPAL_ID` | Staging principal UUID (default fixed) |
| `DENT_STAGING_ALLOW_RESET=1` | Allow `POST /staging/reset` to wipe that stone |
| `DENT_STAGING_TOKEN` | Optional `X-Dent-Staging-Token` gate |
| `DENT_STAGING_ASSET` | Optional asset path override |

Durable strikes **require** `client_strike_uuid` (idempotency key).

## Endpoints

| Method | Path | Purpose |
|--------|------|---------|
| GET | `/staging/health` | Liveness + mode + tip |
| GET | `/staging/stone` | Current life / version / fingerprint |
| POST | `/staging/strike` | Evaluate+apply (`origin_fix`, `dir_fix`, `tool_k`) |
| POST | `/staging/strike_aim` | Aim with `u,v,w` in `[0,1]` + `tool_k`. Optional `origin_world` + `dir_world` use a camera ray. |
| GET | `/staging/density` | Current tip density as preview float32 volume |
| POST | `/staging/reset` | Reload genesis (durable needs allow flag) |
| POST | `/staging/recover` | Durable only. Body `{ "stone_id": "<uuid>" }` (omit to use the staging stone). Calls `recover_stone_state`. Response includes `stone_id`, `outcome`, and the other recovery result fields. `X-Dent-Staging-Token` when `DENT_STAGING_TOKEN` is set. Not on the public preview proxy. Not a cutover. |
| GET | `/staging/docs` | OpenAPI |

## Example (durable)

```bash
curl -s http://127.0.0.1:8090/staging/health
curl -s -X POST http://127.0.0.1:8090/staging/strike_aim ^
  -H "Content-Type: application/json" ^
  -d "{\"u\":0.5,\"v\":0.45,\"w\":0.55,\"tool_k\":1,\"client_strike_uuid\":\"11111111-1111-4111-8111-111111111111\"}"
```

Repeat the same UUID → `idempotent_replay: true`, tip unchanged.
