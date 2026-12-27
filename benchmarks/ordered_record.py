"""What the ordered record of a store's writes costs (H6.5, `server/ordered.py`), and that a store without one is as it was.

    env PYTHONPATH=$PWD/src python3 benchmarks/ordered_record.py [FOLDER]           the figures, on FOLDER's disk
    env PYTHONPATH=TREE/src python3 benchmarks/ordered_record.py --statements       every statement of one scripted store

THE SECOND IS FOR COMPARING TWO VERSIONS: run it with each tree and `diff` what they print. A time budget does not see a
statement that was added; this does, and the file's own tables and triggers stand at its end. Ids and times are the same in
both, since they are made here.

The first: a store as it is today, and one whose record two other voters of this machine keep, over function calls and
no line between them, so it is the disk's price and the record's own. Add a round trip for each write that waits.
"""
from __future__ import annotations

import contextlib
import itertools
import json
import os
import shutil
import statistics
import sys
import tempfile
import time
from pathlib import Path


def script(store) -> None:
    from collab.protocol import Envelope
    store.add_participant("alice", "h" * 40, is_host=True, meta={})
    ann = store.add_participant("ann", "a" * 40, meta={}).id
    store.add_room("general", "alice")
    store.add_room("side", "ann", private=True, creator_id=ann)
    store.add_room_member("side", ann, added_by="alice")
    store.set_policy("shared")
    for n in range(3):
        store.append(Envelope(kind="chat", sender="ann", sender_id=ann, room="general", text=f"m{n}", ts="2026-01-01T00:00:00+00:00"))
    store.upsert_task("T_1", title="t", state="TASK_STATE_SUBMITTED", owner=None, room="general", created_by="ann")
    store.put_capabilities(ann, {"clis": ["x"]})
    store.rename(ann, "anna")
    store.replace_invite("i" * 40, ttl_seconds=60, max_uses=3)
    store.consume_invite("i" * 40)
    store.private_rooms(), store.tasks(), store.participants(), store.max_seq(), store.authority()
    store.revoke(ann)


def statements() -> None:
    from collab.server import store as module
    clock, ids = itertools.count(1_700_000_000), itertools.count(1)
    module.time = type("Time", (), {"time": staticmethod(lambda: float(next(clock))), "monotonic": staticmethod(time.monotonic),
                                    "sleep": staticmethod(time.sleep)})
    module.new_participant_id = lambda: f"p_{next(ids):012x}"
    real, seen = module.sqlite3.connect, []

    def connect(*args, **more):
        db = real(*args, **more)
        db.set_trace_callback(seen.append)
        return db
    with tempfile.TemporaryDirectory() as folder:
        module.sqlite3 = type(sys)("sqlite3")
        import sqlite3
        module.sqlite3.__dict__.update(sqlite3.__dict__)
        module.sqlite3.connect = connect
        store = module.Store(Path(folder) / "s.db")
        script(store)
        for one in seen:
            print(json.dumps(" ".join(one.split())))
        for row in store._db.execute("SELECT type, name, sql FROM sqlite_master ORDER BY type, name").fetchall():
            print(json.dumps(list(row)))
        print(type(store._db).__module__, type(store._db).__name__,
              store._db.execute("SELECT count(*) FROM temp.sqlite_master").fetchone()[0], "in the connection's own")
        store.close()


def figures(where: str | None) -> None:
    from collab.protocol import Envelope
    from collab.server import ordered
    from collab.server.quorum import Voter
    from collab.server.store import Store

    def appends(store, count: int = 200) -> str:
        took = []
        for n in range(count):
            began = time.perf_counter()
            store.append(Envelope(kind="chat", sender="ann", sender_id="p_a", room="general", text="x" * 200))
            took.append((time.perf_counter() - began) * 1e3)
        return f"median {statistics.median(took):.2f} ms, p95 {sorted(took)[int(0.95 * count)]:.2f} ms (load {os.getloadavg()[0]:.1f})"

    with tempfile.TemporaryDirectory(dir=where) as name:
        folder, who, records = Path(name), ("a", "b", "c"), {}
        store = Store(folder / "alone.db")
        store.add_room("general", "alice")
        print("one append,", appends(store), "– no record")
        store.close()
        shutil.copy(folder / "alone.db", folder / "first.db")
        ordered.for_voters(folder / "first.db")
        stores = {}
        for me in who:
            shutil.copy(folder / "first.db", folder / f"{me}.db")
            Voter.enrol(folder / f"{me}-votes.db", me, who).close()
            records[me] = ordered.Record(folder / f"{me}-votes.db", me, lambda m, message: records[m].receive(message) if m in records else None)
            stores[me] = Store(folder / f"{me}.db", record=records[me])
        until = time.monotonic() + 30                   # each has to have heard the two others first
        while not (records["a"].stand() and records["a"].ready(10)):
            assert time.monotonic() < until, records["a"].why
            time.sleep(0.05)
        print("one append,", appends(stores["a"]), "– settled by two of three, no line between them")
        began, used = time.monotonic(), time.process_time()
        time.sleep(20)
        print(f"at rest, a sign of life every {ordered.BEAT:g} s: {(time.process_time() - used) / (time.monotonic() - began) * 100:.2f} % of"
              " a core for all three machines together")
        size = (folder / "a-votes.db").stat().st_size + sum(f.stat().st_size for f in folder.glob("a-votes.db-wal"))
        print(f"the record: {size / 200 / 1024:.1f} KiB on disk for each")
        for me in who:
            records[me].close()
            with contextlib.suppress(Exception):
                stores[me].close()


if __name__ == "__main__":
    statements() if "--statements" in sys.argv else figures(sys.argv[1] if len(sys.argv) > 1 else None)
