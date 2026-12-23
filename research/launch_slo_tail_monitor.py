"""Host and PostgreSQL sampler for launch-slo latency-tail diagnosis (Linux only).

Runs beside the qualification test in its own processes and writes one JSONL file
per sampler. Timestamps are CLOCK_MONOTONIC seconds, the same clock as
``launch_slo_trace``. Not part of the gate; never run it inside the gate job.

  python research/launch_slo_tail_monitor.py OUT_DIR [--fsync-probe]

Reads ``DENT_TEST_DSN`` only, which must name a local ``*_test`` database.
Stops when OUT_DIR/stop exists. ``--fsync-probe`` adds a small synchronous write
every 20 ms on the host filesystem, so it is separate and off by default.
"""
from __future__ import annotations

import json
import multiprocessing as mp
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from persistence.tests.db_guard import require_test_dsn  # noqa: E402

ACTIVITY_SQL = """
SELECT backend_type, pid, wait_event_type, wait_event, left(query, 24),
       pg_current_wal_insert_lsn() - '0/0'::pg_lsn
FROM pg_stat_activity
WHERE pid <> pg_backend_pid()
  AND ((backend_type = 'client backend' AND state <> 'idle')
       OR (backend_type <> 'client backend'
           AND coalesce(wait_event_type, '') <> 'Activity'))
"""

COUNTERS_SQL = """
SELECT row_to_json(w) AS wal, row_to_json(b) AS bgwriter,
       (SELECT count(*) FROM pg_ls_waldir()) AS wal_files
FROM pg_stat_wal w, pg_stat_bgwriter b
"""


def _run(out: Path, name: str, period_s: float, sample) -> None:
    stop = out / "stop"
    rows: list = []
    with open(out / f"{name}.jsonl", "w", encoding="utf-8") as fh:
        last_flush = time.monotonic()
        while True:
            row = sample()
            if row is not None:
                rows.append(row)
            now = time.monotonic()
            if now - last_flush > 1.0:
                # Buffered page-cache write; no fsync is issued here.
                fh.writelines(json.dumps(r, default=str) + "\n" for r in rows)
                rows.clear()
                last_flush = now
                if stop.exists():
                    return
            time.sleep(period_s)


def jitter(out: Path) -> None:
    """Record only sleeps that overshoot by more than 2 ms."""
    prev = [time.monotonic()]

    def sample():
        now = time.monotonic()
        late_ms = (now - prev[0] - 0.001) * 1000.0
        started, prev[0] = prev[0], now
        return {"t0": started, "late_ms": late_ms} if late_ms > 2.0 else None

    _run(out, "jitter", 0.001, sample)


def host(out: Path) -> None:
    paths = {
        "stat": "/proc/stat",
        "psi_cpu": "/proc/pressure/cpu",
        "psi_io": "/proc/pressure/io",
        "disk": "/proc/diskstats",
        "mem": "/proc/meminfo",
    }

    def read(key: str) -> str:
        try:
            text = Path(paths[key]).read_text()
        except OSError as exc:
            return f"unavailable: {exc}"
        if key == "stat":
            return text.split("\n", 1)[0]
        if key == "disk":
            return "\n".join(
                ln for ln in text.splitlines() if " loop" not in ln and " ram" not in ln
            )
        if key == "mem":
            return "\n".join(
                ln for ln in text.splitlines() if ln.startswith(("Dirty:", "Writeback:"))
            )
        return text.strip()

    _run(out, "host", 0.02, lambda: {"t": time.monotonic(), **{k: read(k) for k in paths}})


def _pg_sampler(out: Path, name: str, period_s: float, sql: str) -> None:
    import psycopg

    with psycopg.connect(require_test_dsn(), autocommit=True) as conn:

        def sample():
            t0 = time.monotonic()
            rows = conn.execute(sql, prepare=True).fetchall()
            return {"t0": t0, "t1": time.monotonic(), "rows": rows} if rows else None

        _run(out, name, period_s, sample)


def pg_activity(out: Path) -> None:
    _pg_sampler(out, "pg_activity", 0.002, ACTIVITY_SQL)


def pg_counters(out: Path) -> None:
    _pg_sampler(out, "pg_counters", 0.1, COUNTERS_SQL)


def fsync_probe(out: Path) -> None:
    fd = os.open(out / "fsync_probe.bin", os.O_CREAT | os.O_WRONLY, 0o600)
    os.write(fd, b"\0" * 8192)
    os.fsync(fd)

    def sample():
        t0 = time.monotonic()
        os.pwrite(fd, b"\1" * 8192, 0)
        os.fdatasync(fd)
        return {"t0": t0, "ms": (time.monotonic() - t0) * 1000.0}

    _run(out, "fsync", 0.02, sample)


def main() -> None:
    require_test_dsn()  # refuse before any sampler process starts
    out = Path(sys.argv[1])
    out.mkdir(parents=True, exist_ok=True)
    samplers = [jitter, host, pg_activity, pg_counters]
    if "--fsync-probe" in sys.argv[2:]:
        samplers.append(fsync_probe)
    procs = [mp.Process(target=f, args=(out,), name=f.__name__) for f in samplers]
    for p in procs:
        p.start()
    for p in procs:
        p.join()
    failed = [p.name for p in procs if p.exitcode != 0]
    if failed:
        raise SystemExit(f"samplers failed: {failed}")


if __name__ == "__main__":
    main()
