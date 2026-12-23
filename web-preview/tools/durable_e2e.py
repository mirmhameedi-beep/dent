#!/usr/bin/env python3
"""Durable end-to-end check: browser-facing proxy -> staging API -> Postgres.

Starts a throwaway staging API (fresh stone + principal UUIDs, so no existing
stone is touched) and a preview proxy on spare ports, then verifies:

  1. strikes through the proxy are accepted and the life ledger is exact;
  2. an idempotent replay of the same client_strike_uuid spends nothing;
  3. killing and restarting staging keeps the tip (state_version, life,
     density bytes identical) -- restart survival;
  4. a remote-looking reset is refused by the proxy (403) and a local one works;
  5. the throwaway stone is removed from Postgres at the end.

Usage:  python web-preview/tools/durable_e2e.py
Env:    DENT_TEST_DSN (required: loopback host, database name ending in _test)
Exit code 0 = all checks passed.
"""
from __future__ import annotations

import array
import hashlib
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
BACKEND = REPO / "backend"
WEB = REPO / "web-preview"
sys.path.insert(0, str(BACKEND))

from persistence.tests.db_guard import require_test_dsn  # noqa: E402

STG_PORT, WEB_PORT = 8091, 8081
STONE_ID, PRINCIPAL_ID = str(uuid.uuid4()), str(uuid.uuid4())
CONTRIBUTOR_ID = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"

failures: list[str] = []


def check(name: str, ok: bool, extra: str = "") -> None:
    print(f"[{'PASS' if ok else 'FAIL'}] {name}{(' - ' + extra) if extra else ''}")
    if not ok:
        failures.append(name)


def http(method: str, url: str, body: dict | None = None, headers: dict | None = None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return r.status, r.read(), {k.lower(): v for k, v in r.headers.items()}
    except urllib.error.HTTPError as e:
        return e.code, e.read(), {k.lower(): v for k, v in e.headers.items()}


def jget(url: str) -> dict:
    return json.loads(http("GET", url)[1])


def wait_up(url: str, secs: int = 90) -> None:
    end = time.time() + secs
    while time.time() < end:
        try:
            if http("GET", url)[0] == 200:
                return
        except Exception:
            pass
        time.sleep(0.5)
    raise RuntimeError(f"timeout waiting for {url}")


def start_staging() -> subprocess.Popen:
    env = {
        **os.environ,
        "DENT_STAGING_DSN": require_test_dsn(),
        "DENT_STAGING_STONE_ID": STONE_ID,
        "DENT_STAGING_PRINCIPAL_ID": PRINCIPAL_ID,
        "DENT_STAGING_ALLOW_RESET": "1",
    }
    env.pop("DENT_STAGING_TOKEN", None)
    p = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "staging_api:app", "--host", "127.0.0.1", "--port", str(STG_PORT)],
        cwd=BACKEND,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    wait_up(f"http://127.0.0.1:{STG_PORT}/staging/health")
    return p


def cleanup_stone() -> None:
    import psycopg

    tables = (
        "wall_strike_contributors",
        "wall_contributors",
        "staging_display_marks",
        "snapshot_jobs",
        "stone_snapshots",
        "strike_idempotency",
        "strike_events",
        "stones",
    )
    with psycopg.connect(require_test_dsn()) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace "
                "WHERE n.nspname='public' AND c.relkind IN ('r','p') AND c.relname = ANY(%s)",
                (list(tables),),
            )
            existing = {r[0] for r in cur.fetchall()}
            for t in tables:  # child tables first; scoped to OUR stone id only
                if t in existing:
                    cur.execute(f"DELETE FROM {t} WHERE stone_id = %s", (STONE_ID,))  # noqa: S608
        conn.commit()


def main() -> int:
    require_test_dsn()  # refuse before any server starts or connection opens
    procs: list[subprocess.Popen] = []
    try:
        stg = start_staging()
        procs.append(stg)
        env = {**os.environ, "DENT_STAGING_URL": f"http://127.0.0.1:{STG_PORT}", "PORT": str(WEB_PORT), "HOST": "127.0.0.1"}
        for k in ("DENT_PREVIEW_ADMIN_TOKEN", "DENT_PREVIEW_PUBLIC_RESET", "DENT_STAGING_TOKEN"):
            env.pop(k, None)
        web = subprocess.Popen(
            [sys.executable, "server.py"], cwd=WEB, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
        )
        procs.append(web)
        wait_up(f"http://127.0.0.1:{WEB_PORT}/api/staging/health")
        base = f"http://127.0.0.1:{WEB_PORT}/api/staging"

        meta = jget(f"http://127.0.0.1:{WEB_PORT}/api/preview-meta")
        check("proxy reports durable staging", meta.get("staging_durable") is True, str(meta.get("staging_mode")))
        h = jget(f"{base}/health")
        check("health projection hides internals", not any(k in h for k in ("asset_path", "stone_id", "principal_id")))
        check("fresh stone is at genesis", h.get("life_remaining") == 10**9, str(h.get("life_remaining")))

        # Viewer-style baseline: full density plus the (version, epoch) that identifies it.
        _, raw0, hdr0 = http("GET", f"{base}/density")
        vol = array.array("f")
        vol.frombytes(raw0)
        v0, epoch0 = int(hdr0["x-dent-state-version"]), hdr0["x-dent-epoch"]

        # 1. a few real strikes through the proxy.
        spent = 0
        first_uuid = str(uuid.uuid4())
        first_body = {
            "u": 0.5,
            "v": 0.45,
            "w": 0.55,
            "tool_k": 1000,
            "client_strike_uuid": first_uuid,
            "contributor_id": CONTRIBUTOR_ID,
        }
        for i, (u, w) in enumerate([(0.5, 0.55), (0.35, 0.5), (0.6, 0.4)]):
            body = first_body if i == 0 else {
                "u": u,
                "v": 0.45,
                "w": w,
                "tool_k": 100,
                "client_strike_uuid": str(uuid.uuid4()),
                "contributor_id": CONTRIBUTOR_ID,
            }
            st, raw, _ = http("POST", f"{base}/strike_aim", body)
            pl = json.loads(raw)
            if st == 200 and pl.get("applied"):
                spent += int(pl["k_eff"])
        stone = jget(f"{base}/stone")
        check("strikes accepted and ledger exact", stone["life_spent"] == spent and spent > 0, f"spent={spent}")
        public_id = hashlib.sha256(CONTRIBUTOR_ID.encode("utf-8")).hexdigest()[:8]
        wall = jget(f"{base}/wall")
        wall_blob = json.dumps(wall)
        check(
            "accepted strikes appear on the public Wall",
            wall.get("ok") is True
            and wall.get("contributor_count") == 1
            and wall.get("entries")
            and wall["entries"][0].get("public_id") == public_id
            and int(wall["entries"][0].get("strike_count") or 0) >= 1
            and CONTRIBUTOR_ID not in wall_blob
            and STONE_ID not in wall_blob,
            wall_blob,
        )
        wall_strikes = int(wall["entries"][0]["strike_count"])

        # 1b. delta: patch the baseline with what the strikes changed; must equal the full density.
        st, raw, hdr = http("GET", f"{base}/delta?since={v0}&epoch={epoch0}")
        n = int(hdr.get("x-dent-delta-count", "0")) if st == 200 else -1
        if st == 200 and len(raw) == n * 8 and n > 0:
            idx = array.array("I")
            idx.frombytes(raw[: n * 4])
            val = array.array("f")
            val.frombytes(raw[n * 4 :])
            for i, x in zip(idx, val):
                vol[i] = x
        _, raw_full, _ = http("GET", f"{base}/density")
        check("durable delta patch equals full density", st == 200 and n > 0 and vol.tobytes() == raw_full, f"cells={n}")
        check("durable delta is far smaller than the volume", 0 < len(raw) < len(raw_full) // 4, f"{len(raw)} B")

        # 2. idempotent replay spends nothing.
        before = jget(f"{base}/stone")
        st, raw, _ = http("POST", f"{base}/strike_aim", first_body)
        pl = json.loads(raw)
        after = jget(f"{base}/stone")
        check(
            "idempotent replay spends nothing",
            st == 200 and pl.get("idempotent_replay") is True and after["life_spent"] == before["life_spent"],
            f"replay={pl.get('idempotent_replay')}",
        )
        wall_after_replay = jget(f"{base}/wall")
        check(
            "idempotent replay does not double-count the Wall",
            wall_after_replay.get("contributor_count") == 1
            and int(wall_after_replay["entries"][0]["strike_count"]) == wall_strikes,
            json.dumps(wall_after_replay),
        )

        # 3. restart survival.
        v_before = after["state_version"]
        dens_before = hashlib.sha256(http("GET", f"{base}/density")[1]).hexdigest()
        stg.kill()
        stg.wait()
        procs.remove(stg)
        stg = start_staging()
        procs.append(stg)
        again = jget(f"{base}/stone")
        dens_after = hashlib.sha256(http("GET", f"{base}/density")[1]).hexdigest()
        check(
            "restart keeps state_version and life_spent",
            again["state_version"] == v_before and again["life_spent"] == after["life_spent"],
            f"v{v_before}->v{again['state_version']}",
        )
        check("restart keeps density bytes identical", dens_before == dens_after)
        st, _, _ = http("GET", f"{base}/delta?since={v_before}&epoch={epoch0}")
        check("delta after a staging restart asks the viewer to resync (410)", st == 410, str(st))
        # strike again after restart: continues the same ledger.
        st, raw, _ = http(
            "POST",
            f"{base}/strike_aim",
            {
                "u": 0.5,
                "v": 0.45,
                "w": 0.5,
                "tool_k": 1,
                "client_strike_uuid": str(uuid.uuid4()),
                "contributor_id": CONTRIBUTOR_ID,
            },
        )
        pl = json.loads(raw)
        cont = jget(f"{base}/stone")
        check(
            "strikes continue after restart",
            st == 200 and cont["life_spent"] == after["life_spent"] + (int(pl["k_eff"]) if pl.get("applied") else 0),
        )

        # 4. reset policy: remote-looking client refused, local allowed.
        st, _, _ = http("POST", f"{base}/reset", None, {"X-Forwarded-For": "198.51.100.9"})
        check("proxied (remote-looking) reset is refused", st == 403, str(st))
        guard = jget(f"{base}/stone")
        check("refused reset left the stone intact", guard["life_spent"] == cont["life_spent"])
        st, raw, _ = http("POST", f"{base}/reset", None)
        check("local reset restores genesis", st == 200 and json.loads(raw)["state"]["life_spent"] == 0, str(st))
        wall_after_reset = jget(f"{base}/wall")
        check(
            "local reset clears the throwaway Wall",
            wall_after_reset.get("ok") is True
            and wall_after_reset.get("contributor_count") == 0
            and wall_after_reset.get("entries") == [],
            json.dumps(wall_after_reset),
        )
    finally:
        for p in procs:
            p.kill()
        for p in procs:
            try:
                p.wait(timeout=10)
            except Exception:
                pass
        try:
            cleanup_stone()
            print(f"cleaned up throwaway stone {STONE_ID}")
        except Exception as exc:  # noqa: BLE001
            print(f"cleanup warning: {exc}")
    print("\nALL PASSED" if not failures else f"\nFAILED: {failures}")
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
