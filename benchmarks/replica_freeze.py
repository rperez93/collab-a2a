"""How long a planned handoff would keep a session from writing (H6.2, for H6.3).

A handoff freezes the host and then moves whatever its standby still lacks.
Nobody's message is stored in between, so this is the pause a team would feel.
It is measured here on the real code – ``server/replica.py`` and
``client/standby.py`` – by the size of the session's file and by how many
messages arrived since the standby's last round:

    snapshot   SQLite's backup of the frozen file, its hashes and its list
    receive    the blocks that changed, the whole copy read back and hashed,
               SQLite's integrity check, the mark and the rename

What this does not say, on purpose:

- BOTH ENDS ARE ONE MACHINE and one disk, with no network. ``over the wire``
  is the size of what a real link would carry in that pause; divide by the
  link's speed and add it.
- A handoff has more steps than these: it asks, it relinquishes, a new hub
  starts, its clients find it. None is in these figures. The whole of it, for
  a session of a few messages on loopback, took 3.2 s
  (``tests/test_a_planned_handoff_loses_nothing.py``).
- The messages are of one size and arrive at the end of the log. Goals, tasks
  and approvals change blocks elsewhere in the file; more of them, for as many
  events.

Measured 2026-12-21, five runs a cell, on a machine running other test suites
(load average 25), so the disk was shared:

| Session's file | Messages since the last round | Over the wire | Frozen for | Slowest run |
|---|---|---|---|---|
| 11 MB  | 0 or 100 | up to 1.1 MB | 0.08 s | 0.10 s |
| 20 MB  | 10,000   | 9.9 MB       | 0.14 s | 0.16 s |
| 109 MB | 0 or 100 | up to 1.1 MB | 0.6 s  | 0.74 s |
| 118 MB | 10,000   | 10.6 MB      | 0.8 s  | 1.0 s  |
| 543 MB | 0        | 0.6 MB       | 3.7 s  | 12 s   |
| 543 MB | 100      | 1.4 MB       | 7.2 s  | 11 s   |
| 552 MB | 10,000   | 10.9 MB      | 5.5 s  | 8.0 s  |

It grows with the file and hardly with what changed: most of it is the standby
reading its whole copy back and checking it. The spread at 543 MB is the shared
disk. An earlier set of three runs had one cell of 10 s at 109 MB, which these
five did not repeat and nobody has explained.

    env PYTHONPATH=$PWD/src python3 benchmarks/replica_freeze.py
    env PYTHONPATH=$PWD/src python3 benchmarks/replica_freeze.py --megabytes 50 --messages 0 1000
"""
from __future__ import annotations

import argparse
import json
import os
import statistics
import tempfile
import time
from pathlib import Path

from collab.client.standby import Replica
from collab.server import authority, replica
from collab.server.store import Store


class Here:
    """The wire, without one: counts what would have crossed it."""

    def __init__(self, snapshot) -> None:
        self.snapshot, self.bytes = snapshot, 0

    def manifest(self):
        said = self.snapshot.sealed_manifest()
        self.bytes += len(said["manifest"])
        return said

    def blocks(self, snapshot, wanted):
        got = self.snapshot.blocks(wanted)
        self.bytes += sum(map(len, got))
        return got

    def file_part(self, snapshot, file_id, part):
        return self.snapshot.file_part(file_id, part)


def write(store: Store, messages: int) -> None:
    payload = json.dumps({"kind": "chat", "text": "y" * 700})
    with store._lock:
        store._db.executemany(
            "INSERT INTO events (kind, room, sender, sender_id, ts, payload) VALUES"
            " ('chat','general','ann','p_a','',?)", ((payload,) for _ in range(messages)))
        store._db.commit()


def once(directory: Path, megabytes: int, messages: int) -> dict[str, float]:
    home = directory / "host"
    (home / "files").mkdir(parents=True)
    store = Store(home / "hub.db")
    host_key, standby_key = replica.new_key(), replica.new_key()
    host = replica.Host(home / "replica", home / "hub.db", home / "files", "s_1")
    copy = Replica(directory / "standby", "s_1")

    def round_():
        began = time.perf_counter()
        wire = Here(host.take(host_key[0], standby_key[1]))
        taken = time.perf_counter()
        done = copy.round(wire, private=standby_key[0], host_public=host_key[1],
                          live=directory / "none.db",
                          deadline=time.monotonic() + 600)
        return taken - began, time.perf_counter() - taken, done, wire
    write(store, megabytes * 1200)
    round_()
    write(store, messages)
    with store._lock:
        began = time.perf_counter()
        store._db.execute("BEGIN IMMEDIATE")
        authority.freeze(store._db, "handoff")
        store._db.commit()
    snapshot, receive, done, wire = round_()
    frozen = time.perf_counter() - began
    size = (home / "hub.db").stat().st_size
    store.close()
    return {"mb": size / 1e6, "messages": messages, "frozen": frozen, "snapshot": snapshot,
            "receive": receive, "blocks": done.fetched, "wire_mb": wire.bytes / 1e6}


def main() -> None:
    ask = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ask.add_argument("--megabytes", type=int, nargs="+", default=[10, 100, 500])
    ask.add_argument("--messages", type=int, nargs="+", default=[0, 100, 10_000])
    ask.add_argument("--runs", type=int, default=3)
    ask.add_argument("--json", action="store_true")
    args = ask.parse_args()
    rows = []
    for megabytes in args.megabytes:
        for messages in args.messages:
            runs = []
            for _ in range(args.runs):
                with tempfile.TemporaryDirectory(prefix="replica-freeze-") as made:
                    runs.append(once(Path(made), megabytes, messages))
            rows.append({k: statistics.median(r[k] for r in runs) for k in runs[0]}
                        | {"slowest": max(r["frozen"] for r in runs)})
    if args.json:
        print(json.dumps({"load": os.getloadavg(), "runs": args.runs, "rows": rows}, indent=2))
        return
    print(f"median of {args.runs}; load average {os.getloadavg()[0]:.1f}\n")
    print("| Session's file | Messages since the last round | Blocks moved | Over the wire | Frozen for |"
          " …of it the snapshot | …the receiving | Slowest run |")
    print("|---|---|---|---|---|---|---|---|")
    for r in rows:
        print(f"| {r['mb']:.0f} MB | {r['messages']:,.0f} | {r['blocks']:.0f} | {r['wire_mb']:.1f} MB |"
              f" {r['frozen']:.2f} s | {r['snapshot']:.2f} s | {r['receive']:.2f} s | {r['slowest']:.2f} s |")


if __name__ == "__main__":
    main()
