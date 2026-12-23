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
| `DENT_STAGE21_DSN` | Fallback URI. Tests never read it; they use `DENT_TEST_DSN` |
| `DENT_STAGING_STONE_ID` | Shared staging stone UUID (default fixed) |
| `DENT_STAGING_PRINCIPAL_ID` | Staging principal UUID (default fixed) |
| `DENT_STAGING_ALLOW_RESET=1` | Allow `POST /staging/reset` to wipe that stone |
| `DENT_STAGING_TOKEN` | Optional `X-Dent-Staging-Token` gate |
| `DENT_STAGING_ASSET` | Optional asset path override |

Durable strikes **require** `client_strike_uuid` (idempotency key).

Every memory and durable strike **requires** `contributor_id` (UUID). Missing or
invalid `contributor_id` fails closed with 422. `DENT_STAGING_PRINCIPAL_ID` stays
the StrikeService / event-chain principal; it is not the Wall key.

Replay of the same `client_strike_uuid` does not increment Wall counts twice.
Accepted events from before contributor identity existed are omitted from named
Wall rows and counted in `unattributed_strikes`. Public rows show `public_id` =
first 8 lowercase hex chars of SHA-256(`contributor_id`). No PII, no login.

## Endpoints

| Method | Path | Purpose |
|--------|------|---------|
| GET | `/staging/health` | Liveness + mode + tip |
| GET | `/staging/stone` | Current life / version / fingerprint |
| POST | `/staging/strike` | Evaluate+apply (`origin_fix`, `dir_fix`, `tool_k`) |
| POST | `/staging/strike_aim` | Aim with `u,v,w` in `[0,1]` + `tool_k`. Optional `origin_world` + `dir_world` use a camera ray. |
| GET | `/staging/density` | Current tip density as preview float32 volume |
| GET | `/staging/wall` | Ranked physical-rock Wall (`?limit=` default 50, max 100) |
| POST | `/staging/reset` | Reload genesis (durable needs allow flag) |
| POST | `/staging/recover` | Durable only. Body `{ "stone_id": "<uuid>" }` (omit to use the staging stone). Calls `recover_stone_state`. Response includes `stone_id`, `outcome`, and the other recovery result fields. `X-Dent-Staging-Token` when `DENT_STAGING_TOKEN` is set. Not on the public preview proxy. Not a cutover. |
| GET | `/staging/docs` | OpenAPI |

## Example (durable)

```bash
curl -s http://127.0.0.1:8090/staging/health
curl -s -X POST http://127.0.0.1:8090/staging/strike_aim ^
  -H "Content-Type: application/json" ^
  -d "{\"u\":0.5,\"v\":0.45,\"w\":0.55,\"tool_k\":1,\"client_strike_uuid\":\"11111111-1111-4111-8111-111111111111\",\"contributor_id\":\"aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa\"}"
curl -s "http://127.0.0.1:8090/staging/wall?limit=50"
```

Repeat the same UUID → `idempotent_replay: true`, tip unchanged.

`GET /staging/wall` payload:

```json
{
  "ok": true,
  "limit": 50,
  "contributor_count": 1,
  "unattributed_strikes": 0,
  "entries": [
    {
      "public_id": "a1b2c3d4",
      "strike_count": 3,
      "dent_count": 3,
      "last_contribution_at": "2026-12-21T08:00:00Z"
    }
  ]
}
```

Rank: `strike_count` DESC, then `last_contribution_at` ASC, then `public_id` ASC.
The preview proxy exposes the same Wall at `GET /api/staging/wall` (read bucket).
Legacy SQLite `GET /wall` in `main.py` is not the physical-rock Wall.
