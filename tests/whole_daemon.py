"""A whole daemon against a real hub on loopback, started and stopped as a process is.

Not a test file. What is asked with it – does a goal survive a stop, a start, a
locked store – lives between the feed, the note, the stop and the next start,
and a daemon built with `__new__` has none of the four.
"""
from __future__ import annotations

import asyncio
import contextlib
import sqlite3
import threading
import time

from collab import orchestration_schema as schema
from collab.client import goal_delivery
from collab.client.daemon import Daemon
from collab.client.hub_client import HubClient
from collab.config import SessionProfile


class World:
    """hal settles and commits goals; cal's daemon is the one under test."""

    def __init__(self, live, home):
        self.live, self.store = live, live["store"]
        self.store.set_policy("shared", set_by="test")
        self.people = {n: self.store.add_participant(n, f"{n}-token", meta={"orchestration": 1})
                       for n in ("ann", "hal", "cal")}
        self.profile = SessionProfile(
            session_id="s_test", url=live["base"], name="cal", host_name="alice", token="cal-token",
            home=str(home), participant_id=self.people["cal"].id)
        self.profile.save(make_current=False)

    def op(self, who, kind, body, **extra):
        with HubClient(self.live["base"], f"{who}-token") as hub:
            return hub.submit_op({"op_id": schema.new_op_id(), "kind": kind, "session": "s_test",
                                  "body": body, **extra})["operation"]

    def goal(self, objective):
        made = self.op("ann", "intake.create", {"text": objective})
        ref = {"id": made["intake_id"], "revision": 1}
        brief = {"objective": objective, "acceptance": ["c"]}
        self.op("hal", "intake.claim", {"intake": ref})
        self.op("hal", "intake.ready", {"intake": ref, **brief})
        return self.op("hal", "goal.set", brief, intake=ref,
                       target={"participant": self.people["cal"].id})["goal_id"]

    def forget_outcomes(self):
        """What the hub does two hours on: the ledger row goes, the event stays."""
        with self.store._lock:
            self.store._db.execute("DELETE FROM operations")
            self.store._db.commit()

    def noted(self, goal_id, revision=1):
        box = goal_delivery.Deliveries(self.profile.dir)
        return box.get(goal_id, revision) if box.path.exists() else None

    @contextlib.contextmanager
    def store_locked(self):
        """Another writer holds the goal store."""
        box = goal_delivery.Deliveries(self.profile.dir)
        with box._db():
            pass
        db = sqlite3.connect(box.path, isolation_level=None, check_same_thread=False)
        db.execute("BEGIN IMMEDIATE")
        try:
            yield
        finally:
            db.execute("ROLLBACK")
            db.close()

    def member(self, name, home, **meta):
        """Another participant with a home of its own; its profile."""
        self.people[name] = self.store.add_participant(name, f"{name}-token",
                                                       meta={"orchestration": 1, **meta})
        return self.profile_of(name, home)

    def profile_of(self, name, home):
        profile = SessionProfile(
            session_id="s_test", url=self.live["base"], name=name, host_name="alice",
            token=f"{name}-token", home=str(home), participant_id=self.people[name].id)
        profile.save(make_current=False)
        return profile

    def run_all(self, profiles, meanwhile, seconds=60):
        """Several daemons in one loop. `meanwhile(daemons)` gets them by name,
        once every feed is open; `leave(daemon)` there is one's SIGTERM."""
        failed = []

        async def life():
            daemons = {p.name: Daemon(p) for p in profiles}
            loop = asyncio.get_running_loop()
            self.leave = lambda daemon: loop.call_soon_threadsafe(daemon._stop.set)
            # One that comes back, or later than the others: whoever starts it waits for its end.
            self.start = lambda daemon: asyncio.run_coroutine_threadsafe(daemon.run(), loop)

            def drive():
                try:
                    until(lambda: all(dm.state == "live" for dm in daemons.values()), "every feed", seconds)
                    meanwhile(daemons)
                except BaseException as exc:              # noqa: BLE001
                    failed.append(exc)
                finally:
                    for dm in daemons.values():
                        self.leave(dm)

            threading.Thread(target=drive, daemon=True).start()
            await asyncio.gather(*(dm.run() for dm in daemons.values()))

        with nothing_left_running():
            asyncio.run(life())
        if failed:
            raise failed[0]

    def run(self, meanwhile, seconds=60, *, ended=lambda: None):
        """One life of the daemon: `meanwhile(daemon)` runs on a thread once the
        feed is open, and its return is the SIGTERM. `asyncio.run`, as the
        process does it, so what is cut off at the end is cut off here. `ended()`
        is called once it has stopped and before what it left running is looked
        for: a test that held a thread of its lets it go there."""
        failed = []

        async def life():
            daemon = Daemon(self.profile)

            def drive():
                try:
                    until(lambda: daemon.state == "live", "the feed", seconds)
                    meanwhile(daemon)
                except BaseException as exc:              # noqa: BLE001
                    failed.append(exc)
                finally:
                    loop.call_soon_threadsafe(daemon._stop.set)

            loop = asyncio.get_running_loop()
            threading.Thread(target=drive, daemon=True).start()
            await daemon.run()

        with nothing_left_running():
            asyncio.run(life())
            ended()
        if failed:
            raise failed[0]


#: How long what a stopped daemon started may take to end. A real stop does not
#: wait for it – those are daemon threads, cut off with the process – and here
#: the process goes on: a thread left would go on reading files and asking a hub
#: of a test that is over. Each of them is one bounded piece of work.
ENDED_WITHIN = 5.0


@contextlib.contextmanager
def nothing_left_running():
    before = set(threading.enumerate())
    yield
    deadline = time.monotonic() + ENDED_WITHIN
    left = [t for t in threading.enumerate() if t not in before and _the_daemons(t)]
    for thread in left:
        thread.join(max(0.0, deadline - time.monotonic()))
    if left := sorted(t.name for t in left if t.is_alive()):
        raise AssertionError(f"still running {ENDED_WITHIN:.0f} s after the daemon stopped: {', '.join(left)}")


def _the_daemons(thread):
    """Not a hub's worker, which this process also runs, nor the writers of the
    log and the diagnostics, which are the process's and end with it."""
    target = getattr(thread, "_target", None)
    module = getattr(target, "__module__", "") or ""
    return module == __name__ or module.startswith("collab.client.")


def until(ready, what, seconds=30):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if ready():
            return
        time.sleep(0.02)
    raise AssertionError(f"no {what} within {seconds} s")
