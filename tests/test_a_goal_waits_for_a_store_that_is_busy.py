"""6b (r4 C2): a goal event that arrives while the goal store cannot be written is noted later.

The note waits ten seconds for the store and gave up: «noting a goal failed» in
a log, and nothing tried again. The hub's operation feed does not save it: its
pass meets the same lock, and moves its own cursor past the goal. A whole
daemon against a real hub first, then the same path piece by piece.
"""
from __future__ import annotations

import logging
import sqlite3
import time

import pytest

from collab.client import daemon as d
from collab.client import goal_delivery
from collab.client.inbox import Inbox
from collab.protocol import KIND_OP, Envelope
from whole_daemon import World, until


def test_a_goal_that_met_a_locked_store_is_noted_once_it_is_let_go(live_server, tmp_path):
    world = World(live_server, tmp_path / "cal")

    def meanwhile(daemon):
        with world.store_locked():
            goal = world.goal("one")
            # Past the note's own ten seconds AND a pass of the operation feed.
            time.sleep(11 + d.OP_FORWARD_EVERY)
            assert not world.store._db.execute(
                "SELECT stage FROM goals WHERE goal_id=?", (goal,)).fetchone()[0]
        until(lambda: world.noted(goal), "the goal noted", 25)
        until(lambda: world.store._db.execute("SELECT stage FROM goals WHERE goal_id=?",
                                              (goal,)).fetchone()[0] == "stored",
              "the hub told that it is held", 15)

    world.run(meanwhile)


@pytest.fixture
def daemon(tmp_path, monkeypatch):
    """The noting half of a daemon: an inbox, a cursor, and a store whose answer
    each case chooses. `noted` is what reached it, in order."""
    from collab.config import SessionProfile
    dm = d.Daemon.__new__(d.Daemon)
    dm.profile = SessionProfile(session_id="s_6b", url="http://127.0.0.1:1", name="ann", host_name="h",
                                token="t", home=str(tmp_path / "ann"), participant_id="p_ann")
    dm.profile.save(make_current=False)
    dm._inbox = Inbox(dm.profile.dir)
    dm._goal_seen, dm.noted, dm.fault = 0, [], None

    def from_event(profile, env, outcome=None):
        if dm.fault is not None and env.seq in dm.fault[0]:
            raise dm.fault[1]
        dm.noted.append(env.seq)
        return False

    monkeypatch.setattr(goal_delivery, "from_event", from_event)
    yield dm
    dm._inbox.close()


async def _arrives(daemon, *seqs):
    for seq in seqs:
        env = Envelope(kind=KIND_OP, sender="hal", seq=seq, body={"op": {"kind": "goal.set"}})
        assert daemon.inbox.record(env)
        daemon._note_goal(env)
    await daemon._goal_notes_drained()


async def _beat(daemon):
    daemon._retry_goal_notes()
    await daemon._goal_notes_drained()


LOCKED = sqlite3.OperationalError("database is locked")


@pytest.mark.parametrize("fault", [LOCKED, sqlite3.OperationalError("database or disk is full"),
                                   sqlite3.OperationalError("unable to open database file"),
                                   PermissionError("no")], ids=str)
async def test_what_came_after_it_waits_its_turn(daemon, fault):
    """A cancel noted before the goal it cancels would leave the goal standing."""
    daemon.fault = ({2}, fault)
    await _arrives(daemon, 1, 2, 3)
    await _beat(daemon)
    assert daemon.noted == [1] and daemon._goal_seen == 1
    daemon.fault = None
    await _arrives(daemon, 4)                       # still waiting its turn behind 2 and 3
    await _beat(daemon)
    assert daemon.noted == [1, 2, 3, 4] and daemon._goal_seen == 4
    await _arrives(daemon, 5)
    assert daemon.noted == [1, 2, 3, 4, 5]


async def test_an_inbox_too_busy_to_read_back_loses_nothing_either(daemon, monkeypatch):
    """The goals waiting are read from the inbox, and that read can fail too."""
    daemon.fault = ({1}, LOCKED)
    await _arrives(daemon, 1)
    daemon.fault = None
    with monkeypatch.context() as busy:
        def after(self, *a, **k):
            raise LOCKED
        busy.setattr(Inbox, "after", after)
        await _beat(daemon)
        await _arrives(daemon, 2)
    assert daemon.noted == []
    await _beat(daemon)
    assert daemon.noted == [1, 2]


@pytest.mark.parametrize("fault", [ValueError("bad"), OverflowError("int too large"),
                                   sqlite3.IntegrityError("NOT NULL"),
                                   sqlite3.InterfaceError("binding")], ids=str)
async def test_an_event_that_can_never_be_noted_does_not_hold_the_rest(daemon, fault):
    daemon.fault = ({2}, fault)
    await _arrives(daemon, 1, 2, 3)
    assert daemon.noted == [1, 3] and not daemon._goals_behind


async def test_a_goal_that_met_a_damaged_store_is_noted_in_the_fresh_one(daemon, monkeypatch):
    """The damaged one is set aside; the event that found it was dropped with it."""
    box = goal_delivery.Deliveries(daemon.profile.dir)
    box.path.write_bytes(b"this is not a database" * 100)
    monkeypatch.undo()
    env = Envelope(kind=KIND_OP, sender="hal", seq=1, body={
        "op": {"op_id": "op_0000aaaa", "kind": "goal.set", "body": {"objective": "x"},
               "target": {"participant": "p_ann"}, "intake": {"id": "in_1", "revision": 1}},
        "issuer": "p_hal", "outcome": {"result": "committed", "goal_id": "g_1", "revision": 1}})
    monkeypatch.setattr(goal_delivery, "ack_stored", lambda *a: None)
    assert daemon.inbox.record(env)
    daemon._note_goal(env)
    await daemon._goal_notes_drained()
    await _beat(daemon)
    assert box.get("g_1", 1)["state"] == "pending"


async def test_a_store_that_stays_shut_is_said_once_and_costs_little(daemon, caplog):
    """Tried on every beat for as long as it lasts. Measured: 0.5 ms of CPU a
    try, and one line in the log for the whole spell, not one a beat."""
    daemon.fault = (set(range(1, 10)), LOCKED)
    with caplog.at_level(logging.WARNING, logger="collab"):
        await _arrives(daemon, 1)
        began = time.process_time()
        for _ in range(100):
            await _beat(daemon)
        spent = time.process_time() - began
    print(f"cpu {spent / 100 * 1000:.2f} ms a try")
    assert len([r for r in caplog.records if "a goal waits to be noted" in r.getMessage()]) == 1
    assert spent / 100 < 0.02
    daemon.fault = None
    await _beat(daemon)
    assert daemon.noted == [1]
    assert "goal-notes" not in daemon._said_once, "a second spell would not be said"
