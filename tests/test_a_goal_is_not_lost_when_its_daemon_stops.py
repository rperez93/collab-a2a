"""6a (r4 C1): a goal event recorded and not yet noted survives the daemon stopping.

The feed records an event and moves its cursor; the goal is noted afterwards, on
a thread, one after another. A daemon stopped between the two resumed past the
event. The hub's own operation feed covers that for the two hours it keeps an
operation's outcome; after a longer stop the goal was gone – not typed, not
refused, its issuer told nothing. Whole daemons here, against a real hub.
"""
from __future__ import annotations

import threading
import time

import pytest

from collab.client.operations import Outbox
from collab.protocol import KIND_OP, Envelope
from whole_daemon import World, until


@pytest.fixture
def world(live_server, tmp_path):
    return World(live_server, tmp_path / "cal")


def _last_seq(world):
    with world.store._lock:
        return world.store._db.execute("SELECT MAX(seq) FROM events").fetchone()[0]


def _stopped_with_notes_waiting(world):
    """Three goals recorded while another writer holds the store, the daemon
    stopped, and the store let go once the stop has given the notes up: the first,
    already waiting for it, finishes. The pass over the hub's operation feed is
    kept out of it: it notes goals too, all in one thread that a stop waits for,
    and when it happened to be waiting on the same lock all three were noted."""
    goals, lock = [], world.store_locked()
    lock.__enter__()

    def meanwhile(daemon):
        def no_feed():
            raise OSError("not this time")

        daemon._feed_pass = no_feed
        goals.extend(world.goal(text) for text in ("one", "two", "three"))
        until(lambda: daemon.inbox.last_seq() >= _last_seq(world), "the goals in the inbox")
        drain = daemon._finish_goal_notes

        async def given_up():
            await drain()
            threading.Timer(1.0, lock.__exit__, (None, None, None)).start()

        daemon._finish_goal_notes = given_up

    world.run(meanwhile)
    return goals


def test_a_goal_recorded_and_not_noted_is_noted_by_the_next_start(world):
    goals = _stopped_with_notes_waiting(world)
    assert not world.noted(goals[2]), "the stop did not cut the notes off: this proves nothing"
    world.forget_outcomes()                       # the daemon was down past the hub's two hours
    world.run(lambda daemon: until(lambda: all(world.noted(g) for g in goals), "the goals noted"))
    assert [world.noted(g)["state"] for g in goals] == ["pending"] * 3


def test_a_stop_finishes_the_note_in_hand(world):
    """Not left to the next start when it takes a moment. (What takes longer
    than the drain is cut off: the case above depends on it.)"""
    goals = []

    def meanwhile(daemon):
        slow = daemon._note_goal_in_store
        daemon._note_goal_in_store = lambda *a: (time.sleep(0.3), slow(*a))[1]
        goals.append(world.goal("one"))
        until(lambda: daemon.inbox.last_seq() >= _last_seq(world), "the goal in the inbox")

    world.run(meanwhile)
    assert world.noted(goals[0]), "stopped without finishing what was in hand"


def test_a_start_does_not_note_what_was_noted(world, monkeypatch):
    from collab.client import daemon as d
    goals = []

    def meanwhile(daemon):
        goals.append(world.goal("one"))
        until(lambda: world.noted(goals[0]), "the goal noted")

    world.run(meanwhile)
    again, seq = [], world.noted(goals[0])["seq"]
    real = d.Daemon._note_goal_in_store
    monkeypatch.setattr(d.Daemon, "_note_goal_in_store",
                        lambda self, env, outcome=None: again.append(env.seq) or real(self, env, outcome))
    world.run(lambda daemon: daemon._goal_tail and until(daemon._goal_tail.done, "the replay"))
    assert seq not in again, "read again, though it was noted"


def test_a_profile_from_before_the_cursor_begins_at_the_end_of_its_inbox(world):
    """Its old goals were noted by a daemon that kept no cursor; read again they
    could be typed again, long after somebody dealt with them."""
    from collab.client.inbox import Inbox
    inbox = Inbox(world.profile.dir)
    old = {"op": {"op_id": "op_0000aaaa", "kind": "goal.set", "body": {"objective": "x"},
                  "target": {"participant": world.profile.participant_id},
                  "intake": {"id": "in_1", "revision": 1}},
           "outcome": {"result": "committed", "goal_id": "g_old", "revision": 1}}
    inbox.record(Envelope(kind=KIND_OP, sender="hal", seq=1, body=old))
    inbox.close()
    world.run(lambda daemon: until(daemon._goal_tail.done, "the replay"))
    assert not world.noted("g_old")
    assert int(Outbox(world.profile.dir).meta("goal_cursor")) >= 1


def test_a_long_chat_is_not_decoded_to_find_the_goals(tmp_path):
    """One start after 100,000 chat lines. Measured: 0.01 s of CPU."""
    from collab.client.inbox import Inbox
    inbox = Inbox(tmp_path)
    line = Envelope(kind="chat", sender="a", text="hello " * 20, seq=1).to_dict()
    import json
    with inbox._lock:
        inbox._db.executemany(
            "INSERT INTO inbox (seq, ts, kind, sender, payload) VALUES (?,?,?,?,?)",
            ((n, "", "chat", "a", json.dumps({**line, "seq": n}))
             for n in range(1, 100_001)))
        inbox._db.commit()
    inbox.record(Envelope(kind=KIND_OP, sender="h", seq=100_001, body={"op": {}}))
    began = time.process_time()
    assert [e.seq for e in inbox.after(0, 200, only=KIND_OP)] == [100_001]
    spent = time.process_time() - began
    print(f"cpu {spent:.3f} s")
    assert spent < 0.3
    inbox.close()
