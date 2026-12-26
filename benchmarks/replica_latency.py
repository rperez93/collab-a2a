"""What an acknowledged copy costs one hub write, per mode (plan X0.6).

The host-transfer design (docs/proxy-hosting.md, plan 4.11) offers four
configurations and says of the replicated ones only that they «add replication,
tunnel and write latency». This measures how much, before anything is built on
the answer: the hub's REAL write – ``Store.append``, one SQLite commit in WAL
mode – followed by whatever each mode waits for.

    single            nothing is copied; the commit is the whole write
    async-backup      the row is sent to one copy and the write returns at once
    ack-one           the write returns when the one copy has committed it
    majority-of-3     two copies; the write returns at the FIRST acknowledgement
                      (the hub and one copy are two of three)
    majority-1-slow   the same with the second copy ten times further away,
                      which a majority rule is meant to hide
    all-of-3          two copies; the write returns at the LAST acknowledgement

A copy is a separate process with its own database file, so its commit is a
real one and competes for the same disk. The link is a loopback TCP stream
with a delay added AT THE COPY, half before it applies a row and half before
its acknowledgement leaves. The delay is applied to each row by its own
arrival time, not by sleeping in the read loop, so rows in flight overlap as
they would on a wire; a sleep per row would have charged the asynchronous mode
a queue no network has.

What this does not say, on purpose:

- Writes are issued one at a time. A real stream can group several commits
  into one round trip; nothing here models that, so these are the figures of a
  single waiting writer and an upper bound on what batching would show.
- The delay is constant. A tunnel's jitter and loss are not simulated.
- There is no replication in collab yet (H6.2 is not built). The copy applies
  the row with the hub's own ``Store.append``; a real stream would also carry
  the sequence check, the manifest and the authority term.
- ``async-backup`` reports the rows NOT YET acknowledged when the last write
  returned. That is the tail a failure at that instant loses – a reading, as
  the plan says, and no upper bound.

Run with an ABSOLUTE PYTHONPATH (the copies are subprocesses and import collab
again; a relative one would give them the installed build):

    env PYTHONPATH=$PWD/src python3 benchmarks/replica_latency.py
    env PYTHONPATH=$PWD/src python3 benchmarks/replica_latency.py --json
"""
from __future__ import annotations

import argparse
import heapq
import json
import os
from pathlib import Path
import resource
import socket
import statistics
import subprocess
import sys
import tempfile
import threading
import time

#: One row on the wire. A chat line is capped far below this by the hub; the
#: cap is here so a peer that never sends a newline costs one buffer and not
#: the machine (the fault CLAUDE.md records for an uncapped ``readline``).
RECORD_MAX = 64 * 1024
#: How long a write waits for the acknowledgements its mode needs. Ten times
#: the largest simulated round trip plus a slow commit; a copy that is silent
#: for this long ends the run with an error instead of a figure.
ACK_DEADLINE = 10.0
#: The body of each row: about the size of an ordinary chat line.
TEXT = "the reviewer asked for the failing case before the fix; it is attached. " * 3


def _envelope(n: int):
    from collab.protocol import Envelope
    return Envelope(kind="chat", text=TEXT, sender="bench", sender_id="p_bench",
                    body={"n": n})


# --- the copy ---------------------------------------------------------------

def copy_main(db_path: str, delay_s: float) -> None:
    """Listen on loopback, print the port, apply each row and acknowledge it.

    Three threads so a delayed row never holds the next one back: the reader
    stamps arrivals, the applier commits each no sooner than half the delay
    after it arrived, the sender releases each acknowledgement half a delay
    after its commit.
    """
    from collab.server.store import Store
    store = Store(db_path)
    server = socket.socket()
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    server.bind(("127.0.0.1", 0))
    server.listen(1)
    print(server.getsockname()[1], flush=True)
    conn, _ = server.accept()
    conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    half = delay_s / 2
    arrived: list[tuple[float, int]] = []      # (apply no sooner than, n)
    acks: list[tuple[float, int]] = []         # (send no sooner than, n)
    wake_apply, wake_ack = threading.Condition(), threading.Condition()
    done = threading.Event()

    def applier() -> None:
        while True:
            with wake_apply:
                while not arrived:
                    if done.is_set():
                        with wake_ack:
                            heapq.heappush(acks, (float("inf"), -1))
                            wake_ack.notify()
                        return
                    wake_apply.wait(0.05)
                due, n = arrived[0]
                wait = due - time.monotonic()
                if wait > 0:
                    wake_apply.wait(wait)
                    continue
                heapq.heappop(arrived)
            store.append(_envelope(n))
            with wake_ack:
                heapq.heappush(acks, (time.monotonic() + half, n))
                wake_ack.notify()

    def sender() -> None:
        while True:
            with wake_ack:
                while not acks:
                    wake_ack.wait(0.05)
                due, n = acks[0]
                if n < 0:
                    return
                wait = due - time.monotonic()
                if wait > 0:
                    wake_ack.wait(wait)
                    continue
                heapq.heappop(acks)
            try:
                conn.sendall(b"%d\n" % n)
            except OSError:
                return

    threads = [threading.Thread(target=applier, daemon=True),
               threading.Thread(target=sender, daemon=True)]
    for thread in threads:
        thread.start()
    buffer = b""
    while True:
        try:
            chunk = conn.recv(65536)
        except OSError:
            break
        if not chunk:
            break
        buffer += chunk
        if len(buffer) > RECORD_MAX and b"\n" not in buffer:
            break                               # one record over the cap: stop
        *lines, buffer = buffer.split(b"\n")
        now = time.monotonic()
        with wake_apply:
            for line in lines:
                heapq.heappush(arrived, (now + half, json.loads(line)["n"]))
            wake_apply.notify()
    done.set()
    for thread in threads:
        thread.join(timeout=ACK_DEADLINE)
    store.close()


# --- the hub's side of one link ---------------------------------------------

class Link:
    """One copy: its process, its socket, and which rows it has acknowledged."""

    def __init__(self, root: Path, name: str, delay_s: float,
                 changed: threading.Condition) -> None:
        # Its own session, so ending the group can never reach anything but
        # the process started on this line.
        self.process = subprocess.Popen(
            [sys.executable, __file__, "--copy", str(root / f"{name}.db"),
             "--delay", repr(delay_s)],
            stdout=subprocess.PIPE, start_new_session=True)
        line = self.process.stdout.readline(32)
        if not line.strip().isdigit():
            raise RuntimeError(f"the copy {name} did not start")
        self.sock = socket.create_connection(("127.0.0.1", int(line)), timeout=ACK_DEADLINE)
        self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self.sock.settimeout(None)
        self.acked = 0
        # ONE condition for every link of a run, so «any of them» can be
        # waited for. A condition per link made the majority modes poll, and
        # the poll showed in their own CPU column (2.0 ms a write against 0.5).
        self.changed = changed
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        buffer = b""
        while True:
            try:
                chunk = self.sock.recv(4096)
            except OSError:
                return
            if not chunk:
                return
            buffer += chunk
            *lines, buffer = buffer.split(b"\n")
            if len(buffer) > 32:
                return                          # an acknowledgement is a number
            if lines:
                with self.changed:
                    self.acked = max(self.acked, *(int(line) for line in lines))
                    self.changed.notify_all()

    def send(self, n: int) -> None:
        self.sock.sendall(json.dumps({"n": n, "text": TEXT}).encode() + b"\n")

    def wait(self, n: int, deadline: float) -> None:
        with self.changed:
            while self.acked < n:
                left = deadline - time.monotonic()
                if left <= 0:
                    raise TimeoutError(f"no acknowledgement of row {n} in {ACK_DEADLINE:g} s")
                self.changed.wait(left)

    def close(self) -> None:
        try:
            self.sock.shutdown(socket.SHUT_WR)
        except OSError:
            pass
        try:
            self.process.wait(timeout=ACK_DEADLINE)
        except subprocess.TimeoutExpired:
            self.process.kill()                 # the handle held here, nothing else
            self.process.wait()
        self.sock.close()
        self.process.stdout.close()


def _first(links: list[Link], n: int, deadline: float) -> None:
    """Return when ANY link has acknowledged ``n``."""
    with links[0].changed:
        while not any(link.acked >= n for link in links):
            left = deadline - time.monotonic()
            if left <= 0:
                raise TimeoutError(f"no acknowledgement of row {n} in {ACK_DEADLINE:g} s")
            links[0].changed.wait(left)


MODES = {
    # name: (copies as multiples of the delay, what the write waits for)
    "single": ((), "nothing"),
    "async-backup": ((1,), "nothing"),
    "ack-one": ((1,), "all"),
    "majority-of-3": ((1, 1), "first"),
    "majority-1-slow": ((1, 10), "first"),
    "all-of-3": ((1, 1), "all"),
}


def measure(mode: str, delay_ms: float, writes: int) -> dict:
    from collab.server.store import Store
    factors, rule = MODES[mode]
    with tempfile.TemporaryDirectory(prefix="collab-replica-bench-") as temp:
        root = Path(temp)
        store = Store(root / "hub.db")
        changed = threading.Condition()
        links = [Link(root, f"copy{i}", delay_ms * factor / 1000, changed)
                 for i, factor in enumerate(factors)]
        try:
            for n in range(1, 6):               # warm the page cache and the WAL
                store.append(_envelope(-n))
            samples = []
            cpu, wall = time.process_time(), time.monotonic()
            for n in range(1, writes + 1):
                begun = time.monotonic()
                store.append(_envelope(n))
                for link in links:
                    link.send(n)
                deadline = begun + ACK_DEADLINE
                if rule == "all":
                    for link in links:
                        link.wait(n, deadline)
                elif rule == "first":
                    _first(links, n, deadline)
                samples.append(time.monotonic() - begun)
            wall = time.monotonic() - wall
            cpu = time.process_time() - cpu
            unacknowledged = writes - min((link.acked for link in links), default=writes)
            drained = time.monotonic()
            for link in links:
                link.wait(writes, time.monotonic() + ACK_DEADLINE + writes * delay_ms / 1000)
            drained = time.monotonic() - drained
        finally:
            for link in links:
                link.close()
            store.close()
    samples.sort()
    return {
        "mode": mode, "round_trip_ms": delay_ms, "writes": writes,
        "p50_ms": round(statistics.median(samples) * 1000, 3),
        "p95_ms": round(samples[int(len(samples) * 0.95) - 1] * 1000, 3),
        "max_ms": round(samples[-1] * 1000, 3),
        "writes_per_s": round(writes / wall, 1),
        "hub_cpu_ms_per_write": round(cpu / writes * 1000, 3),
        "unacknowledged_at_last_return": unacknowledged,
        "drain_ms": round(drained * 1000, 1),
        "hub_peak_rss_kib": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--copy", help=argparse.SUPPRESS)
    parser.add_argument("--delay", type=float, default=0.0, help=argparse.SUPPRESS)
    parser.add_argument("--round-trips", default="0,2,20,80,200",
                        help="simulated round-trip times in ms, comma separated")
    parser.add_argument("--writes", type=int, default=200,
                        help="writes per cell at a round trip of 20 ms or less; "
                             "fewer above it, so the run stays near a minute")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    if args.copy:
        copy_main(args.copy, args.delay)
        return
    if not os.path.isabs(os.environ.get("PYTHONPATH", "/")):
        parser.error("PYTHONPATH must be absolute: the copies import collab again")
    rows = [measure("single", 0.0, args.writes)]
    for delay in (float(item) for item in args.round_trips.split(",")):
        writes = args.writes if delay <= 20 else max(20, int(args.writes * 20 / delay))
        for mode in MODES:
            if mode != "single":
                rows.append(measure(mode, delay, writes))
    if args.json:
        print(json.dumps(rows, indent=2))
        return
    print(f"{'mode':<16}{'rtt ms':>7}{'n':>5}{'p50 ms':>9}{'p95 ms':>9}{'max ms':>9}"
          f"{'w/s':>8}{'cpu ms/w':>10}{'unacked':>9}{'drain ms':>10}")
    for row in rows:
        print(f"{row['mode']:<16}{row['round_trip_ms']:>7g}{row['writes']:>5}"
              f"{row['p50_ms']:>9.2f}{row['p95_ms']:>9.2f}{row['max_ms']:>9.2f}"
              f"{row['writes_per_s']:>8.1f}{row['hub_cpu_ms_per_write']:>10.3f}"
              f"{row['unacknowledged_at_last_return']:>9}{row['drain_ms']:>10.1f}")


if __name__ == "__main__":
    main()
