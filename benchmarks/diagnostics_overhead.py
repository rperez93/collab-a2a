"""What the diagnostic record costs its caller: off, on, saturated, on a full disk (G7.6).

Run with an ABSOLUTE PYTHONPATH:
  env PYTHONPATH="$PWD/src" python benchmarks/diagnostics_overhead.py
Every path is a temporary directory; no session, network or account is used.
Prints one JSON object: calls a second with tracing off, calling-thread CPU
per 10,000 records on (v1 `log` and v2 `trace`), the caller's slowest call
and the queue's drops while the writer is stalled, and the same on a day file
that is `/dev/full`.
"""
from __future__ import annotations

import json
import os
import resource
import sys
import tempfile
import threading
import time
from pathlib import Path


def cpu() -> float:
    who = getattr(resource, "RUSAGE_THREAD", resource.RUSAGE_SELF)
    used = resource.getrusage(who)
    return used.ru_utime + used.ru_stime


def main() -> int:
    work = Path(tempfile.mkdtemp(prefix="collab-diag-bench-"))
    os.environ["COLLAB_CONFIG"] = str(work / "config.json")
    from collab import config, diagnostics as diag
    config.set_diagnostics(True)
    diag.begin(work / "state", "daemon")
    time.sleep(3)                       # past the config's just-written window
    out: dict = {"python": sys.version.split()[0]}

    diag._trace_read = (False, time.monotonic())
    began = time.perf_counter()
    for _ in range(200_000):
        diag.trace("op.received", op="op_1", stage="op")
    out["off_calls_per_second"] = int(200_000 / (time.perf_counter() - began))

    diag.tracing_enabled = lambda: True
    before = cpu()
    for n in range(10_000):
        diag.trace("launch.failed", op=f"op_{n}", stage="launch", outcome="failed", dur_ms=n)
    out["trace_on_cpu_s_per_10k"] = round(cpu() - before, 3)
    before = cpu()
    for n in range(10_000):
        diag.log("wake_attempt", n=n)
    out["log_cpu_s_per_10k"] = round(cpu() - before, 3)
    out["log_note"] = ("v1 log() reads the diagnostics setting live on every record, so "
                       "`diagnostics off` applies at once; that config read is most of this figure, "
                       "and it is kept that way deliberately")
    diag.flush()

    held = threading.Event()
    real = diag._write
    diag._write = lambda batch, dropped=0: (held.wait(30), real(batch, dropped))
    slowest, before = 0.0, cpu()
    for n in range(20_000):
        t = time.perf_counter()
        diag.log("wake_attempt", n=n)
        slowest = max(slowest, time.perf_counter() - t)
    out["saturated_cpu_s_per_20k"] = round(cpu() - before, 3)
    out["saturated_slowest_call_ms"] = round(slowest * 1000, 2)
    out["saturated_queue_dropped"] = diag.status()["queue_dropped"]
    held.set()
    diag._write = real
    diag.flush()

    day = diag.path_for(work / "state")
    day.unlink()
    day.symlink_to("/dev/full")
    slowest, before = 0.0, cpu()
    for n in range(10_000):
        t = time.perf_counter()
        diag.log("wake_attempt", n=n)
        slowest = max(slowest, time.perf_counter() - t)
    diag.flush()
    out["full_disk_cpu_s_per_10k"] = round(cpu() - before, 3)
    out["full_disk_slowest_call_ms"] = round(slowest * 1000, 2)
    out["full_disk_lost"] = diag.status()["lost"]
    print(json.dumps(out, indent=2))
    diag.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
