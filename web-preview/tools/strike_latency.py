#!/usr/bin/env python3
"""Strike latency probe. Standard library only, so it runs inside the container as well as locally.

    # inside the deployed container (no network in the numbers):
    # historical Railway: railway ssh --service dent-rock --environment rock-preview -- python web-preview/tools/strike_latency.py
    # from anywhere, against a public URL (includes the network):
    python web-preview/tools/strike_latency.py --base https://dent-rock.onrender.com --no-direct
    # generic example host (not live): https://example.up.railway.app

Measures, with the public rate limits untouched (it paces itself under them):
  - strike through the proxy        POST {base}/api/staging/strike_aim
  - strike straight to staging      POST {staging}/staging/strike_aim   (only if reachable: in the container)
  - cheap unchanged-delta poll      GET  {base}/api/staging/delta        (the 204 every viewer sends)
Each strike spends 1 life (Chisel) on whatever stone the service holds; reset afterwards if that matters.
"""
from __future__ import annotations

import argparse
import http.client
import json
import os
import random
import statistics
import threading
import time
import urllib.parse
import uuid


def pct(v: list[float], q: float) -> float:
    if not v:
        return 0.0
    v = sorted(v)
    return v[min(len(v) - 1, int(q * len(v)))]


def summary(v: list[float]) -> dict:
    return {
        "n": len(v),
        "p50_ms": round(pct(v, 0.5), 1),
        "p95_ms": round(pct(v, 0.95), 1),
        "max_ms": round(max(v), 1) if v else 0.0,
        "mean_ms": round(statistics.mean(v), 1) if v else 0.0,
    }


class Conn:
    """One keep-alive connection (what a browser holds), reconnecting if the peer drops it."""

    def __init__(self, base: str, headers: dict[str, str] | None = None):
        u = urllib.parse.urlparse(base)
        self.https = u.scheme == "https"
        self.host = u.hostname
        self.port = u.port or (443 if self.https else 80)
        self.prefix = u.path.rstrip("/")
        self.headers = headers or {}
        self.c: http.client.HTTPConnection | None = None
        self.last_headers: dict[str, str] = {}

    def _open(self):
        cls = http.client.HTTPSConnection if self.https else http.client.HTTPConnection
        self.c = cls(self.host, self.port, timeout=30)

    def request(self, method: str, path: str, body: dict | None = None) -> tuple[int, bytes, float]:
        data = json.dumps(body).encode() if body is not None else None
        hdr = {"Accept-Encoding": "gzip", **self.headers}
        if data is not None:
            hdr["Content-Type"] = "application/json"
        for attempt in (0, 1):
            if self.c is None:
                self._open()
            try:
                t0 = time.perf_counter()
                self.c.request(method, self.prefix + path, body=data, headers=hdr)
                r = self.c.getresponse()
                payload = r.read()
                self.last_headers = {k.lower(): v for k, v in r.getheaders()}
                return r.status, payload, (time.perf_counter() - t0) * 1000
            except (http.client.HTTPException, OSError):
                self.c = None
                if attempt:
                    raise
        raise RuntimeError("unreachable")


def strike_body() -> dict:
    # durable staging requires a fresh client_strike_uuid per strike (idempotency key)
    return {
        "u": random.uniform(0.3, 0.7), "v": 0.45, "w": random.uniform(0.4, 0.6), "tool_k": 1,
        "client_strike_uuid": str(uuid.uuid4()),
        "contributor_id": "11111111-1111-4111-8111-111111111111",
    }


def run_strikes(conn: Conn, path: str, n: int, gap: float, out: list[float], statuses: dict[int, int]) -> None:
    for _ in range(n):
        status, _, ms = conn.request("POST", path, strike_body())
        statuses[status] = statuses.get(status, 0) + 1
        if status == 200:
            out.append(ms)
        time.sleep(gap)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--base", default=f"http://127.0.0.1:{os.environ.get('PORT', '8080')}", help="public proxy URL")
    ap.add_argument("--staging", default="http://127.0.0.1:8090", help="staging API (only reachable inside the container)")
    ap.add_argument("--strikes", type=int, default=60, help="strikes per measurement")
    ap.add_argument("--rate", type=float, default=4.0, help="strikes per second (public limit is 8/s sustained)")
    ap.add_argument("--clients", type=int, default=1, help="parallel clients for the contended run (shared rate budget)")
    ap.add_argument("--polls", type=int, default=200)
    ap.add_argument("--no-direct", action="store_true", help="skip the straight-to-staging measurement")
    args = ap.parse_args()

    report: dict = {"base": args.base, "strikes_per_measurement": args.strikes, "rate_per_s": args.rate}
    gap = 1.0 / args.rate

    # 1) unchanged-delta poll: the request every viewer repeats every few seconds
    c = Conn(args.base)
    status, _, _ = c.request("GET", "/api/staging/density")  # one full download, only to learn version + epoch
    version = c.last_headers.get("x-dent-state-version")
    epoch = c.last_headers.get("x-dent-epoch")
    polls: list[float] = []
    codes: dict[int, int] = {}
    if status == 200 and version is not None and epoch:
        for _ in range(args.polls):
            st, _, ms = c.request("GET", f"/api/staging/delta?since={version}&epoch={epoch}")
            codes[st] = codes.get(st, 0) + 1
            if st == 204:
                polls.append(ms)
            time.sleep(0.12)
    report["unchanged_poll"] = {**summary(polls), "status_counts": codes}

    # 2) strikes through the proxy, one client
    lat: list[float] = []
    st: dict[int, int] = {}
    run_strikes(Conn(args.base), "/api/staging/strike_aim", args.strikes, gap, lat, st)
    report["strike_via_proxy"] = {**summary(lat), "status_counts": st}

    # 3) strikes through the proxy, several clients at once (queueing under contention, same total rate)
    if args.clients > 1:
        lats: list[list[float]] = [[] for _ in range(args.clients)]
        sts: list[dict[int, int]] = [{} for _ in range(args.clients)]
        threads = [
            threading.Thread(
                target=run_strikes,
                args=(Conn(args.base), "/api/staging/strike_aim", max(1, args.strikes // args.clients),
                      gap * args.clients, lats[i], sts[i]),
            )
            for i in range(args.clients)
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        merged = [x for part in lats for x in part]
        counts: dict[int, int] = {}
        for d in sts:
            for k, v in d.items():
                counts[k] = counts.get(k, 0) + v
        report[f"strike_via_proxy_{args.clients}_clients"] = {**summary(merged), "status_counts": counts}

    # 4) strikes straight to the staging API (isolates the engine from the proxy hop)
    if not args.no_direct:
        token = os.environ.get("DENT_STAGING_TOKEN", "").strip()
        direct = Conn(args.staging, {"X-Dent-Staging-Token": token} if token else None)
        dl: list[float] = []
        dst: dict[int, int] = {}
        try:
            run_strikes(direct, "/staging/strike_aim", args.strikes, gap, dl, dst)
            report["strike_direct_to_staging"] = {**summary(dl), "status_counts": dst}
        except OSError as exc:
            report["strike_direct_to_staging"] = {"skipped": f"staging not reachable here ({exc.__class__.__name__})"}

    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
