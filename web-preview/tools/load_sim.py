#!/usr/bin/env python3
"""Local load simulation for the shared rock (many viewers polling + a few people striking).

Starts its own throwaway staging (memory mode) and preview proxy on spare ports, so a running dev
server is never touched, then drives N simulated viewers that behave like viewer.js:
  * one full density download, then delta polls every poll_ms with the same jitter and backoff;
  * on 410 (resync) a full density download again.
A few strikers hit the proxy at a fixed rate. Reports server CPU and memory, request latency,
how long a strike takes to reach viewers, and bytes per viewer (with a GB/day extrapolation).

    python tools/load_sim.py --viewers 200 --duration 60 --strikes-per-sec 2
    python tools/load_sim.py --viewers 300 --stampede        # everyone connects at once

Caveats: the load generator shares this machine with the servers, and the staging API here is the
pure-Python physics unless the Cython fast core is built. Read the numbers as a floor for what the
design costs, not as a production forecast. Needs: httpx, psutil.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import random
import statistics
import subprocess
import sys
import time
from pathlib import Path

import httpx
import psutil

ROOT = Path(__file__).resolve().parents[2]
PROXY_PORT = 8082
STAGING_PORT = 8092


def pct(values: list[float], q: float) -> float:
    if not values:
        return float("nan")
    s = sorted(values)
    return s[min(len(s) - 1, int(q * len(s)))]


class Stats:
    def __init__(self) -> None:
        self.t0 = time.perf_counter()
        self.warmup = 0.0  # seconds ignored by the latency / byte / CPU figures (initial downloads)
        self.bytes = 0  # polling only, after warm-up
        self.full_bytes = 0  # full density downloads (first load, resync)
        self.requests = 0
        self.errors = 0
        self.full_downloads = 0
        self.delta_ms: list[float] = []
        self.strike_ms: list[float] = []
        self.propagation_s: list[float] = []
        self.strike_time: dict[int, float] = {}
        self.strikes_ok = 0

    def measuring(self) -> bool:
        return time.perf_counter() - self.t0 >= self.warmup


async def viewer(client: httpx.AsyncClient, base: str, stats: Stats, poll_ms: float, stop: asyncio.Event, start_after: float):
    await asyncio.sleep(start_after)
    version, epoch = None, None

    async def full():
        nonlocal version, epoch
        r = await client.get(f"{base}/api/staging/density")
        stats.requests += 1
        stats.full_bytes += r.num_bytes_downloaded
        stats.full_downloads += 1
        if r.status_code != 200:
            stats.errors += 1
            return
        version = int(r.headers["x-dent-state-version"])
        epoch = r.headers["x-dent-epoch"]

    try:
        await full()
    except Exception:
        stats.errors += 1
    quiet = 0
    while not stop.is_set():
        wait = poll_ms / 1000 * min(1 + 0.5 * quiet, 4) * (0.8 + random.random() * 0.4)
        try:
            await asyncio.wait_for(stop.wait(), timeout=wait)
            break
        except asyncio.TimeoutError:
            pass
        if version is None:
            try:
                await full()
            except Exception:
                stats.errors += 1
            continue
        t0 = time.perf_counter()
        try:
            r = await client.get(f"{base}/api/staging/delta", params={"since": version, "epoch": epoch})
        except Exception:
            stats.errors += 1
            continue
        now = time.perf_counter()
        stats.requests += 1
        if stats.measuring():
            stats.bytes += r.num_bytes_downloaded
            stats.delta_ms.append((now - t0) * 1000)
        if r.status_code == 204:
            quiet = min(quiet + 1, 6)
        elif r.status_code == 200:
            new_v = int(r.headers["x-dent-state-version"])
            for v in range(version + 1, new_v + 1):
                if v in stats.strike_time:
                    if stats.measuring():
                        stats.propagation_s.append(max(0.0, now - stats.strike_time[v]))
            version = new_v
            quiet = 0
        elif r.status_code == 410:
            try:
                await full()
            except Exception:
                stats.errors += 1
            quiet = 0
        else:
            stats.errors += 1


async def striker(client: httpx.AsyncClient, base: str, stats: Stats, rate: float, stop: asyncio.Event):
    if rate <= 0:
        return
    interval = 1.0 / rate
    while not stop.is_set():
        body = {
            "u": random.uniform(0.3, 0.7),
            "v": 0.45,
            "w": random.uniform(0.4, 0.6),
            "tool_k": 1,
            "contributor_id": "11111111-1111-4111-8111-111111111111",
        }
        t0 = time.perf_counter()
        try:
            r = await client.post(f"{base}/api/staging/strike_aim", json=body)
            if stats.measuring():
                stats.strike_ms.append((time.perf_counter() - t0) * 1000)
            stats.requests += 1
            if r.status_code == 200:
                v = (r.json().get("after") or {}).get("state_version")
                if isinstance(v, int):
                    stats.strike_time[v] = time.perf_counter()
                    stats.strikes_ok += 1
            else:
                stats.errors += 1
        except Exception:
            stats.errors += 1
        try:
            await asyncio.wait_for(stop.wait(), timeout=interval)
        except asyncio.TimeoutError:
            pass


def start_servers() -> list[subprocess.Popen]:
    env = {
        **os.environ,
        # one client address stands in for many viewers, so the per-client limits would hide the load
        "DENT_PREVIEW_STRIKE_BURST": "0",
        "DENT_PREVIEW_DENSITY_BURST": "0",
        "DENT_PREVIEW_READ_BURST": "0",
        "DENT_STAGING_URL": f"http://127.0.0.1:{STAGING_PORT}",
        "PORT": str(PROXY_PORT),
        "HOST": "127.0.0.1",
    }
    env.pop("DENT_STAGING_DSN", None)
    env.pop("DENT_STAGE21_DSN", None)
    staging = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "staging_api:app", "--host", "127.0.0.1", "--port", str(STAGING_PORT), "--no-access-log"],
        cwd=ROOT / "backend", env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    proxy = subprocess.Popen(
        [sys.executable, "-c",
         "import uvicorn, server; uvicorn.run(server.app, host='127.0.0.1', port=%d, access_log=False)" % PROXY_PORT],
        cwd=ROOT / "web-preview", env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    return [staging, proxy]


def wait_ready(base: str) -> None:
    for _ in range(120):
        try:
            if httpx.get(f"{base}/api/preview-meta", timeout=2).status_code == 200:
                return
        except Exception:
            pass
        time.sleep(0.5)
    raise SystemExit("servers did not become ready")


async def sample_servers(procs: list[psutil.Process], stop: asyncio.Event, out: dict, warmup: float = 0.0):
    """CPU (percent of one core, summed over the server processes) and memory, once a second."""
    for p in procs:
        p.cpu_percent(None)
    cpu_samples: list[float] = []
    by_proc: list[list[float]] = []
    rss_peak = 0
    seen = 0
    while not stop.is_set():
        try:
            await asyncio.wait_for(stop.wait(), timeout=1.0)
        except asyncio.TimeoutError:
            pass
        total = 0.0
        rss = 0
        each = []
        for p in procs:
            try:
                c = p.cpu_percent(None)
                each.append(c)
                total += c
                rss += p.memory_info().rss
            except psutil.Error:
                each.append(0.0)
        seen += 1
        if seen > warmup:
            cpu_samples.append(total)
            by_proc.append(each)
        rss_peak = max(rss_peak, rss)
    out["cpu"] = cpu_samples
    out["by_proc"] = [round(statistics.mean(col), 1) for col in zip(*by_proc)] if by_proc else []
    out["rss_peak"] = rss_peak


async def _gen_cpu(stop: asyncio.Event, out: list, warmup: float):
    """CPU of this load-generator process, so a saturated generator is never mistaken for a slow server."""
    me = psutil.Process()
    me.cpu_percent(None)
    seen = 0
    while not stop.is_set():
        try:
            await asyncio.wait_for(stop.wait(), timeout=1.0)
        except asyncio.TimeoutError:
            pass
        seen += 1
        if seen > warmup:
            out.append(me.cpu_percent(None))


async def drive(base: str, poll_ms: float, viewers: int, strike_rate: float, duration: float, warmup: float, stampede: bool) -> dict:
    """One generator process: `viewers` simulated viewers plus its share of the strikes."""
    stats = Stats()
    stats.warmup = warmup
    stop = asyncio.Event()
    gen_cpu: list[float] = []
    limits = httpx.Limits(max_connections=viewers + 20, max_keepalive_connections=viewers + 20)
    async with httpx.AsyncClient(limits=limits, timeout=30, headers={"Accept-Encoding": "gzip"}) as client:
        spread = 1.0 if stampede else poll_ms / 1000
        tasks = [
            asyncio.create_task(viewer(client, base, stats, poll_ms, stop, random.random() * spread))
            for _ in range(viewers)
        ]
        tasks.append(asyncio.create_task(striker(client, base, stats, strike_rate, stop)))
        tasks.append(asyncio.create_task(_gen_cpu(stop, gen_cpu, warmup)))
        stats.t0 = time.perf_counter()
        await asyncio.sleep(duration)
        stop.set()
        await asyncio.gather(*tasks, return_exceptions=True)
    return {
        "requests": stats.requests, "errors": stats.errors, "full_downloads": stats.full_downloads,
        "full_bytes": stats.full_bytes, "bytes": stats.bytes, "strikes_ok": stats.strikes_ok,
        "delta_ms": stats.delta_ms, "strike_ms": stats.strike_ms, "propagation_s": stats.propagation_s,
        "gen_cpu": gen_cpu,
    }


def drive_process(*a) -> dict:  # top-level so it can be sent to a worker process on Windows
    return asyncio.run(drive(*a))


async def run(args) -> int:
    from concurrent.futures import ProcessPoolExecutor

    base = f"http://127.0.0.1:{PROXY_PORT}"
    servers = start_servers()
    try:
        wait_ready(base)
        meta = httpx.get(f"{base}/api/preview-meta").json()
        poll_ms = float(args.poll_ms or meta.get("poll_ms") or 4000)
        procs = max(1, min(args.procs, args.viewers))
        share = [args.viewers // procs + (1 if i < args.viewers % procs else 0) for i in range(procs)]
        res: dict = {}
        stop = asyncio.Event()
        sampler = asyncio.create_task(sample_servers([psutil.Process(s.pid) for s in servers], stop, res, args.warmup))
        loop = asyncio.get_running_loop()
        started = time.perf_counter()
        with ProcessPoolExecutor(max_workers=procs) as pool:
            parts = await asyncio.gather(*[
                loop.run_in_executor(
                    pool, drive_process, base, poll_ms, n, args.strikes_per_sec / procs,
                    args.duration, args.warmup, args.stampede,
                )
                for n in share
            ])
        elapsed = time.perf_counter() - started
        stop.set()
        await sampler

        def cat(key: str) -> list[float]:
            return [x for p in parts for x in p[key]]

        def total(key: str) -> int:
            return sum(p[key] for p in parts)

        cpu = res.get("cpu") or [0.0]
        gen = [statistics.mean(p["gen_cpu"]) if p["gen_cpu"] else 0.0 for p in parts]
        window_min = max(1.0, args.duration - args.warmup) / 60
        per_viewer_min = total("bytes") / max(1, args.viewers) / window_min
        d, s, pr = cat("delta_ms"), cat("strike_ms"), cat("propagation_s")
        report = {
            "viewers": args.viewers,
            "generator_processes": procs,
            "duration_s": round(elapsed, 1),
            "poll_ms": poll_ms,
            "strikes_per_sec": args.strikes_per_sec,
            "stampede": args.stampede,
            "requests_per_sec": round(total("requests") / args.duration, 1),
            "errors": total("errors"),
            "full_density_downloads": total("full_downloads"),
            "strikes_accepted": total("strikes_ok"),
            "delta_latency_ms": {"p50": round(pct(d, .5), 1), "p95": round(pct(d, .95), 1), "p99": round(pct(d, .99), 1)},
            "strike_latency_ms": {"p50": round(pct(s, .5), 1), "p95": round(pct(s, .95), 1)},
            "strike_to_viewer_s": {"p50": round(pct(pr, .5), 2), "p95": round(pct(pr, .95), 2), "samples": len(pr)},
            "server_cpu_pct_of_one_core": {"avg": round(statistics.mean(cpu), 1), "peak": round(max(cpu), 1)},
            "server_cpu_avg_staging_then_proxy": res.get("by_proc"),
            "busiest_generator_cpu_pct_of_one_core": round(max(gen), 1),
            "server_rss_peak_mb": round(res.get("rss_peak", 0) / 1e6, 1),
            "full_density_mb_total": round(total("full_bytes") / 1e6, 1),
            "polling_bytes_per_viewer_per_min": round(per_viewer_min),
            "polling_gb_per_day_if_all_viewers_stay_24h": round(per_viewer_min * 60 * 24 * args.viewers / 1e9, 2),
        }
        print(json.dumps(report, indent=2))
        return 0 if report["errors"] == 0 else 1
    finally:
        for sv in servers:
            sv.terminate()
        for sv in servers:
            try:
                sv.wait(10)
            except subprocess.TimeoutExpired:
                sv.kill()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--viewers", type=int, default=100)
    ap.add_argument("--duration", type=float, default=60)
    ap.add_argument("--strikes-per-sec", type=float, default=1.0)
    ap.add_argument("--poll-ms", type=float, default=0, help="override the server poll_ms")
    ap.add_argument("--warmup", type=float, default=15, help="seconds ignored by latency, byte and CPU figures")
    ap.add_argument("--procs", type=int, default=4, help="load-generator processes (one is easily saturated)")
    ap.add_argument("--stampede", action="store_true", help="every viewer connects within one second")
    return asyncio.run(run(ap.parse_args()))


if __name__ == "__main__":
    raise SystemExit(main())
