"""Summarise launch-slo tail diagnostic artifacts.

  python research/launch_slo_tail_analyze.py ARTIFACT_DIR OUT_JSON

ARTIFACT_DIR holds one directory per replicate, as downloaded by
``gh run download``. Every replicate is listed, including ones with no report.
"""
from __future__ import annotations

import json
import math
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

GATE_MS = 15.0
STALL_MS = 60.0
TOOLS = (("chisel", "chisel_k1"), ("hammer", "hammer_k100"), ("drill", "drill_k1000"))
WAL_SEGMENT = 16 * 1024 * 1024


def _binom_cdf(k: int, n: int, p: float) -> float:
    return sum(math.comb(n, i) * p**i * (1 - p) ** (n - i) for i in range(k + 1))


def clopper_pearson(k: int, n: int) -> list[float] | None:
    if n == 0:
        return None

    def solve(f) -> float:
        lo, hi = 0.0, 1.0
        for _ in range(60):
            mid = (lo + hi) / 2
            lo, hi = (mid, hi) if f(mid) else (lo, mid)
        return lo

    low = 0.0 if k == 0 else solve(lambda p: 1 - _binom_cdf(k - 1, n, p) < 0.025)
    high = 1.0 if k == n else solve(lambda p: _binom_cdf(k, n, p) > 0.025)
    return [low, high]


def fisher_two_sided(a: int, n1: int, b: int, n2: int) -> float:
    k, n = a + b, n1 + n2

    def prob(x: int) -> float:
        return math.comb(n1, x) * math.comb(n2, k - x) / math.comb(n, k)

    ref = prob(a) * (1 + 1e-9)
    return sum(prob(x) for x in range(max(0, k - n2), min(n1, k) + 1) if prob(x) <= ref)


def jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(ln) for ln in path.read_text(encoding="utf-8").splitlines() if ln]


def psi_total(text: str) -> int | None:
    m = re.search(r"some .*total=(\d+)", text)
    return int(m.group(1)) if m else None


def host_window(host: list[dict], a: float, b: float) -> dict:
    """Host counters over the smallest sampled interval covering [a, b]."""
    before = [h for h in host if h["t"] <= a]
    after = [h for h in host if h["t"] >= b]
    if not before or not after:
        return {}
    h0, h1 = before[-1], after[0]
    cpu0, cpu1 = ([int(x) for x in h["stat"].split()[1:]] for h in (h0, h1))
    delta = [y - x for x, y in zip(cpu0, cpu1)]
    total = sum(delta[:8]) or 1
    out = {
        "window_ms": (h1["t"] - h0["t"]) * 1000.0,
        "iowait_pct": 100.0 * delta[4] / total,
        "steal_pct": 100.0 * delta[7] / total,
        "idle_pct": 100.0 * delta[3] / total,
    }
    for key in ("psi_io", "psi_cpu"):
        p0, p1 = psi_total(h0[key]), psi_total(h1[key])
        if p0 is not None and p1 is not None:
            out[f"{key}_some_ms"] = (p1 - p0) / 1000.0

    def disks(h: dict) -> dict[str, list[int]]:
        rows = (ln.split() for ln in h["disk"].splitlines())
        return {r[2]: [int(x) for x in r[3:]] for r in rows if len(r) > 13}

    d0, d1 = disks(h0), disks(h1)
    busiest = max(d1, key=lambda d: d1[d][6] - d0.get(d, d1[d])[6], default=None)
    if busiest and busiest in d0:
        x, y = d0[busiest], d1[busiest]
        out["disk"] = {
            "name": busiest,
            "write_ios": y[4] - x[4],
            "write_mb": (y[6] - x[6]) * 512 / 1e6,
            "write_time_ms": y[7] - x[7],
            "in_flight_at_end": y[8],
            "flush_ios": y[15] - x[15] if len(y) > 16 else None,
            "flush_time_ms": y[16] - x[16] if len(y) > 16 else None,
        }
    for key in ("Dirty", "Writeback"):
        m = re.search(rf"{key}:\s+(\d+)", h0["mem"])
        if m:
            out[f"{key.lower()}_mb_before"] = int(m.group(1)) / 1024
    return out


def slow_strikes(d: Path) -> tuple[list[dict], dict]:
    if not (d / "trace.json").exists():
        return [], {}
    trace = json.loads((d / "trace.json").read_text(encoding="utf-8"))
    host, activity = jsonl(d / "host.jsonl"), jsonl(d / "pg_activity.jsonl")
    counters, jit = jsonl(d / "pg_counters.jsonl"), jsonl(d / "jitter.jsonl")
    probe = jsonl(d / "fsync.jsonl")
    rows = []
    for s in trace["strikes"]:
        if s["e2e_ms"] < GATE_MS:
            continue
        a, b = s["t0"], s["t0"] + s["e2e_ms"] / 1000.0
        phases = {
            k: v
            for k, v in s["phases_ms"].items()
            if k not in ("critical_section", "coalesce_wait") and not k.startswith("__")
        }
        waits: Counter = Counter()
        lsns = []
        for smp in activity:
            if a <= smp["t0"] <= b:
                for kind, _pid, wtype, wevent, _query, lsn in smp["rows"]:
                    waits[f"{kind}:{wtype}/{wevent}"] += 1
                    lsns.append(int(float(lsn)))
        near = [c for c in counters if a - 0.15 <= c["t0"] <= b + 0.15]
        files = [c["rows"][0][2] for c in near]
        rows.append(
            {
                "tool": s["tool"],
                "index": s["index"],
                "t0": a,
                "e2e_ms": s["e2e_ms"],
                "top_phase": max(phases, key=phases.get) if phases else None,
                "phases_ms": phases,
                "gc_overlap_ms": s["gc_overlap_ms"],
                "unattributed_ms": s.get("unattributed_ms"),
                "wait_samples": dict(waits.most_common(6)),
                "wal_segment": sorted({x // WAL_SEGMENT for x in lsns}),
                "wal_files_grew": bool(files) and max(files) > min(files),
                "jitter_max_ms": max(
                    (j["late_ms"] for j in jit if j["t0"] < b and j["t0"] + j["late_ms"] / 1000 > a),
                    default=0.0,
                ),
                "fsync_probe_max_ms": max(
                    (f["ms"] for f in probe if f["t0"] < b and f["t0"] + f["ms"] / 1000 > a),
                    default=None,
                ),
                "host": host_window(host, a, b),
            }
        )
    gc_by_gen: dict = defaultdict(list)
    for g in trace["gc"]:
        gc_by_gen[g["generation"]].append(g["ms"])
    info = {
        "gc": {str(k): {"n": len(v), "max_ms": max(v)} for k, v in sorted(gc_by_gen.items())},
        "jitter_max_ms": max((j["late_ms"] for j in jit), default=0.0),
        "fsync_probe": {
            "n": len(probe),
            "max_ms": max(f["ms"] for f in probe),
            "over_15ms": sum(f["ms"] >= GATE_MS for f in probe),
        }
        if probe
        else None,
    }
    return rows, info


def one(d: Path) -> dict:
    meta = json.loads((d / "meta.json").read_text()) if (d / "meta.json").exists() else {}
    row: dict = {"artifact": d.name, **meta}
    report = d / "report.json"
    if not report.exists():
        return {**row, "status": "no report (infrastructure or harness error)"}
    rep = json.loads(report.read_text(encoding="utf-8"))
    row["tools"] = {
        t: {k: rep["tools"][key]["e2e"][k] for k in ("n", "p50_ms", "p95_ms", "p99_ms", "max_ms")}
        for t, key in TOOLS
    }
    row["phase_max_ms"] = {
        t: {k: v["max_ms"] for k, v in rep["tools"][key]["phases_ms"].items() if v}
        for t, key in TOOLS
    }
    conc = rep["concurrent_strikes_documented_only"]
    row["concurrent_open"] = {k: conc[k] for k in ("n", "p50_ms", "p95_ms", "max_ms")}
    row["stall"] = any(t["max_ms"] >= STALL_MS for t in row["tools"].values())
    row["gate_pass"] = all(t["p95_ms"] < GATE_MS for t in row["tools"].values())
    row["status"] = "measured"
    log = d / "postgres.log"
    if log.exists():
        lines = log.read_text(encoding="utf-8", errors="replace").splitlines()
        ready = max(
            (i for i, ln in enumerate(lines) if "ready to accept connections" in ln), default=0
        )
        after = lines[ready:]
        row["pg_log_after_start"] = {
            "checkpoints": sum("checkpoint starting" in ln for ln in after),
            "autovacuum": sum("automatic vacuum" in ln or "automatic analyze" in ln for ln in after),
        }
    runner = d / "runner.txt"
    if runner.exists():
        text = runner.read_text(encoding="utf-8", errors="replace")
        cpu = re.search(r"Model name:\s+(.+)", text)
        root_dev = re.search(r"^(/dev/\S+) on / ", text, re.M)
        row["runner"] = {
            "cpu": cpu.group(1).strip() if cpu else None,
            "root_device": root_dev.group(1) if root_dev else None,
        }
    row["slow_strikes"], row["trace_info"] = slow_strikes(d)
    return row


def _median(xs: list[float]) -> float | None:
    return sorted(xs)[len(xs) // 2] if xs else None


def commit_wait(s: dict) -> str:
    """Dominant client-backend wait during a slow strike."""
    waits = {
        k.split(":", 1)[1]: v
        for k, v in s["wait_samples"].items()
        if k.startswith("client backend:") and "None/None" not in k
    }
    return max(waits, key=waits.get) if waits else "no sample"


def main() -> None:
    root, out = Path(sys.argv[1]), Path(sys.argv[2])
    runs = [one(d) for d in sorted(root.iterdir()) if d.is_dir()]
    runs.sort(key=lambda r: (r.get("rep", 0), r.get("arm", "")))
    arms: dict[str, list[dict]] = defaultdict(list)
    for r in runs:
        arms[r.get("arm", "unknown")].append(r)
    summary = {}
    for arm, rs in arms.items():
        ok = [r for r in rs if r["status"] == "measured"]
        solo = [s for r in ok for s in r["slow_strikes"] if s["tool"] != "concurrent"]
        stalls, fails = sum(r["stall"] for r in ok), sum(not r["gate_pass"] for r in ok)
        summary[arm] = {
            "replicates": len(rs),
            "measured": len(ok),
            "stalls": stalls,
            "stall_rate_ci95": clopper_pearson(stalls, len(ok)),
            "gate_failures": fails,
            "gate_failure_rate_ci95": clopper_pearson(fails, len(ok)),
            "median_p50_ms": {t: _median([r["tools"][t]["p50_ms"] for r in ok]) for t, _ in TOOLS},
            "slow_strikes": len(solo),
            "slow_strike_top_phase": dict(Counter(s["top_phase"] for s in solo)),
            "slow_strike_wait": dict(Counter(commit_wait(s) for s in solo)),
            "slow_strikes_with_gc_over_1ms": sum(s["gc_overlap_ms"] > 1.0 for s in solo),
            "slow_strikes_with_jitter_over_5ms": sum(s["jitter_max_ms"] > 5.0 for s in solo),
            "slow_strikes_with_steal": sum(s["host"].get("steal_pct", 0) > 0 for s in solo),
            "checkpoints": sum(r["pg_log_after_start"]["checkpoints"] for r in ok),
            "autovacuum": sum(r["pg_log_after_start"]["autovacuum"] for r in ok),
            "concurrent_open_runs_max_ge_60": sum(r["concurrent_open"]["max_ms"] >= STALL_MS for r in ok),
            "by_cpu": {
                cpu: {
                    "measured": len(sub),
                    "stalls": sum(r["stall"] for r in sub),
                    "gate_failures": sum(not r["gate_pass"] for r in sub),
                }
                for cpu in {r["runner"]["cpu"] for r in ok}
                for sub in [[r for r in ok if r["runner"]["cpu"] == cpu]]
            },
        }
    base = summary.get("observe")
    if base:
        for arm, s in summary.items():
            if arm != "observe" and s["measured"] and base["measured"]:
                s["stall_fisher_p_vs_observe"] = fisher_two_sided(
                    s["stalls"], s["measured"], base["stalls"], base["measured"]
                )
    out.write_text(json.dumps({"arms": summary, "runs": runs}, indent=1), encoding="utf-8")
    print(json.dumps(summary, indent=1))
    for r in runs:
        if r["status"] != "measured":
            print(r["artifact"], r["status"])
            continue
        cells = " | ".join(f"{t['p95_ms']:.2f}/{t['max_ms']:.1f}" for t in r["tools"].values())
        print(
            f"| {r['arm']} | {r['rep']} | {cells} | "
            f"{'STALL' if r['stall'] else '-'} | {'pass' if r['gate_pass'] else 'FAIL'} |"
        )


if __name__ == "__main__":
    main()
