"""After every message the listener wrote its status file, and for that it counted everything unread, twice.

In a new member's first replay everything is unread, so each message cost more than the one before: 10,000 took 78 s, 20,000 took 224 s
and 158 s of processor, and the newcomer's listener judges nothing before it is through. The status after an event is written at most
each half second now, and the rows are counted once for it: 56 s and 19 s for the 20,000.

A whole listener against a real hub (`whole_daemon`).
"""
from __future__ import annotations

import json
import time

import pytest

from collab.client import daemon as D
from collab.client.hub_client import HubClient
from collab.client.inbox import Inbox
from collab.protocol import Envelope
from whole_daemon import World, until

WORDS = "words of a message " * 24


def _said(store, sender, count):
    """So many messages in the hub's own file, as a session has them that was there before."""
    store._db.execute("PRAGMA synchronous=OFF")
    for n in range(count):
        store.append(Envelope(kind="chat", text=f"{n} {WORDS}", sender=sender.name, sender_id=sender.id))
    return store.max_seq()


def _status(daemon):
    try:
        return json.loads(daemon.paths.status.read_text())
    except (OSError, ValueError):
        return {}


def _backlog(world, count):
    """The listener was here before, and so many messages wait unread for its agent."""
    box = Inbox(world.profile.dir)
    row = json.dumps(Envelope(kind="chat", text=WORDS, sender="ann", sender_id=world.people["ann"].id, seq=1).to_dict())
    at = world.store.max_seq()
    box._db.executemany("INSERT INTO inbox (seq, ts, kind, sender, sender_id, payload) VALUES (?, '2026-12-27T00:00:00Z', 'chat', 'ann', ?, ?)",
                        ((n, world.people["ann"].id, row) for n in range(1, at + count + 1)))
    box._db.execute("INSERT INTO meta (key, value) VALUES ('last_seq', ?)", (str(at + count),))
    box._db.commit()
    box.close()
    world.store._db.execute("UPDATE sqlite_sequence SET seq=? WHERE name='events'", (at + count,))
    world.store._db.commit()


def _processor(live_server, home, backlog, messages=1000):
    """What `messages` of them take of the processor, the start left out."""
    world, out = World(live_server, home), []
    _backlog(world, backlog)
    top = _said(world.store, world.people["ann"], messages + 50)

    def life(daemon):
        for left in (messages, 0):
            until(lambda: daemon.inbox.last_seq() >= top - left, "all of them", 60)
            out.append(time.process_time())
    world.run(life, 90)
    return out[1] - out[0]


@pytest.fixture
def lives(live_server, tmp_path):
    """One listener's life after another, each a member of its own."""
    made = []

    def live(backlog):
        made.append(backlog)
        store = live_server["store"]
        for one in store.participants():
            if one.name in ("ann", "hal", "cal"):
                store._db.execute("DELETE FROM participants WHERE id=?", (one.id,))
        store._db.commit()
        return _processor(live_server, tmp_path / str(len(made)), backlog)
    return live


def test_a_message_costs_the_same_however_many_wait_unread(lives):
    """THE GROWTH ITSELF, measured where it is largest and not by two replays of different length, whose ratio is little over 2 with and
    without it. 1,000 messages took 0.48 s of processor with none unread and 0.62 with 20,000; written after every one, 300 took 0.71 and
    2.37. The processor's time and not the clock's, so that a busy machine changes little."""
    few = lives(0)
    many = lives(20_000)
    few = min(few, lives(0))
    print(f"processor for 1,000 messages: {few:.2f} s with none unread, {many:.2f} s with 20,000")
    assert many < 2.0 * few, (few, many)


def test_a_message_that_comes_alone_is_in_the_status_at_once(live_server, tmp_path, monkeypatch):
    """Also where the heartbeat wrote the file a moment before."""
    monkeypatch.setattr(D, "STATUS_HEARTBEAT", 60.0)            # so that nothing but the message writes it
    world = World(live_server, tmp_path / "cal")

    def life(daemon):
        for n in range(2):
            time.sleep(D.STATUS_AFTER_EVENTS + 0.3)
            before = _status(daemon)["unread_messages"]
            daemon.write_status()
            with HubClient(live_server["base"], "ann-token") as hub:
                hub.send(Envelope(kind="chat", text=f"alone {n}"))
            until(lambda: _status(daemon).get("unread_messages") == before + 1, "message in the status", 5)
    world.run(life)


def test_a_burst_is_shown_right_within_a_beat_and_never_says_more_than_there_is(live_server, tmp_path, monkeypatch):
    world, writes = World(live_server, tmp_path / "cal"), []
    real = D.Daemon.write_status
    monkeypatch.setattr(D.Daemon, "write_status", lambda self: (writes.append(time.monotonic()), real(self))[1])
    top = _said(world.store, world.people["ann"], 400)

    def life(daemon):
        began, seen = time.monotonic(), 0
        while daemon.inbox.last_seq() < top:
            says = _status(daemon).get("unread_messages", 0)
            there = daemon.inbox.unread_count(kinds=("chat",))
            assert says <= there, (says, there)
            seen = max(seen, says)
            assert time.monotonic() - began < 60
        ended = time.monotonic()
        # A beat, and what the beat itself does before it writes.
        until(lambda: _status(daemon).get("unread_messages") == 400 and _status(daemon).get("last_seq") >= top, "last word", D.STATUS_HEARTBEAT + 2)
        took = ended - writes[0]
        assert len([at for at in writes if at <= ended]) <= 6 + 2 * took / D.STATUS_AFTER_EVENTS, (len(writes), took)
    world.run(life, 90)


def test_the_beat_has_the_last_word_of_a_burst(live_server, tmp_path, monkeypatch):
    """Said live: behind a replay the hub's «ready» has the file written as well. The first of them is shown, and nothing comes after the
    last that would write the file."""
    monkeypatch.setattr(D, "STATUS_AFTER_EVENTS", 600.0)
    world = World(live_server, tmp_path / "cal")

    def life(daemon):
        time.sleep(1.0)                                         # the feed is open, and «ready» is through
        with HubClient(live_server["base"], "ann-token") as hub:
            for n in range(20):
                hub.send(Envelope(kind="chat", text=f"{n}"))
        until(lambda: _status(daemon).get("unread_messages") == 20, "last word", D.STATUS_HEARTBEAT + 2)
    world.run(life)


def test_the_status_that_a_stop_leaves_has_the_last_message(live_server, tmp_path, monkeypatch):
    monkeypatch.setattr(D, "STATUS_HEARTBEAT", 60.0)
    world, left = World(live_server, tmp_path / "cal"), []
    top = _said(world.store, world.people["ann"], 60)

    def life(daemon):
        left.append(daemon)
        until(lambda: daemon.inbox.last_seq() >= top, "all of them")
    world.run(life)
    says = _status(left[0])
    assert (says["state"], says["last_seq"], says["unread_messages"]) == ("stopped", top, 60)


def test_the_two_figures_of_one_count_are_those_of_two(tmp_path):
    """Own words are left out by id, and by name where a row has no id; an arrival is unread and nobody's words."""
    box = Inbox(tmp_path)
    rows = [("chat", "ann", "p_ann"), ("chat", "cal", "p_cal"), ("chat", "cal", "p_other"), ("chat", "cal", ""), ("chat", "old", "p_cal"),
            ("hello", "ann", "p_ann"), ("task", "ann", ""), ("chat", "ann", "p_ann")]
    for n, (kind, sender, sender_id) in enumerate(rows, 1):
        box.record(Envelope(kind=kind, text="x", sender=sender, sender_id=sender_id, seq=n))
    box.mark_read([8])
    for who in ({}, {"exclude_sender": "cal"}, {"exclude_sender": "cal", "exclude_sender_id": "p_cal"}):
        assert box.unread_figures(**who) == (box.unread_count(**who), box.unread_count(**who, kinds=("chat",))), who
    assert box.unread_figures(exclude_sender="cal", exclude_sender_id="p_cal") == (4, 2)
    assert Inbox(tmp_path / "none").unread_figures() == (0, 0)
