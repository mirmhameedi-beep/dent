# Dent staging physics API

In-memory FastAPI surface over the **frozen** `dent_stone_v1.bin` (`StoneState`).

- **Not** production SQLite (`main.py`)
- **Not** Postgres / Stage 2 durable strike service
- Restart or `POST /staging/reset` restores genesis

## Run locally

```bash
cd backend
pip install -r requirements.txt
uvicorn staging_api:app --host 127.0.0.1 --port 8090
```

Optional:

```bash
set DENT_STAGING_TOKEN=dev-secret
```

Then send header `X-Dent-Staging-Token: dev-secret`.

## Endpoints

| Method | Path | Purpose |
|--------|------|---------|
| GET | `/staging/health` | Liveness + asset fingerprint |
| GET | `/staging/stone` | Current life / version / fingerprint |
| POST | `/staging/strike` | Authoritative evaluate+apply (`origin_fix`, `dir_fix`, `tool_k`) |
| POST | `/staging/strike_aim` | Convenience aim with `u,v,w` in `[0,1]` + `tool_k` |
| POST | `/staging/reset` | Reload frozen genesis |
| GET | `/staging/docs` | OpenAPI |

## Example

```bash
curl -s http://127.0.0.1:8090/staging/health
curl -s -X POST http://127.0.0.1:8090/staging/strike_aim ^
  -H "Content-Type: application/json" ^
  -d "{\"u\":0.5,\"v\":0.45,\"w\":0.55,\"tool_k\":1}"
```

## Next (durable staging)

Wire `persistence.StrikeService` + Postgres when founder authorises a durable staging environment. This file is the thin physics-first gate.
