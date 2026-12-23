"""Disk-only stand-in for the launch-slo WAL pattern (DIAGNOSTIC, Linux).

No PostgreSQL, no strike code. Same counts as the PR gate: 200/100/80 sequential
overwrites of a preallocated 16 MiB file, each followed by fdatasync, and one new
16 MiB zero-filled file plus fsync at drill index 71, where the gate workload
crosses into a new WAL segment. If this stalls too, the stall is storage.

  python research/launch_slo_tail_disk_only.py OUT_DIR
"""
import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))
from persistence.tests.launch_slo_helpers import summary  # noqa: E402

SEGMENT = 16 * 1024 * 1024
PLAN = (("chisel_k1", 200, 8192), ("hammer_k100", 100, 24576), ("drill_k1000", 80, 24576))


def zero_segment(path: Path) -> int:
    fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    for _ in range(SEGMENT // 8192):
        os.write(fd, b"\0" * 8192)
    os.fsync(fd)
    return fd


def main() -> None:
    out = Path(sys.argv[1])
    fd = zero_segment(out / "disk_only_1.bin")
    time.sleep(1.0)
    offset, tools, strikes = 0, {}, []
    for key, n, size in PLAN:
        ms = []
        for i in range(n):
            time.sleep(0.001)
            t0 = time.perf_counter()
            if key == "drill_k1000" and i == 71:
                fd, offset = zero_segment(out / "disk_only_2.bin"), 0
            os.pwrite(fd, b"\1" * size, offset)
            os.fdatasync(fd)
            ms.append((time.perf_counter() - t0) * 1000.0)
            offset += size
            strikes.append({"tool": key.split("_")[0], "index": i, "t0": t0, "e2e_ms": ms[-1],
                            "phases_ms": {"commit": ms[-1]}, "gc_overlap_ms": 0.0})
        tools[key] = {"e2e": summary(ms), "phases_ms": {}}
    empty = {"n": 0, "p50_ms": 0.0, "p95_ms": 0.0, "max_ms": 0.0}
    (out / "report.json").write_text(
        json.dumps({"tools": tools, "concurrent_strikes_documented_only": empty}))
    (out / "trace.json").write_text(json.dumps({"strikes": strikes, "gc": []}))
    for name in ("disk_only_1.bin", "disk_only_2.bin"):
        os.unlink(out / name)
    print(json.dumps({k: v["e2e"] for k, v in tools.items()}, indent=1))


if __name__ == "__main__":
    main()