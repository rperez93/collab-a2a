"""THE GATE of all that starts by itself: only in a session whose every member is of this machine's own side (`own_side.company`).

Four reads of that feature each found another way in which a guest met an agent that nobody was watching. The faults looked
for: a stranger that does not count, for being away, the host, or on this machine; a list that cannot be read and passes for
«nobody else»; a goal kept waiting, or a key offered, where nothing acts; an agent that goes on, or is typed to, once somebody
has joined; and its work lost with it.
"""
from __future__ import annotations

import asyncio
import json
import time

import pytest

from collab import peers
from collab.client import auto_start as A
from collab.client import goal_delivery, own_side
from collab.client import station as station_mod
from test_a_goal_arrives_once_without_approval import agent, daemon, profile  # noqa: F401 – fixtures
from test_an_agent_is_started_for_a_goal_only_where_its_owner_said_so import GUEST, SESSION, World, _beat, _by, _launch, _lines, _press
from test_the_station_launches_once import station  # noqa: F401 – a fixture

GUS = {"id": "p_gus", "name": "gus", "is_host": False, "connected": True, "machine_id": "m_far", "joined_at": 1.0}
COMPANY = own_side.company


@pytest.fixture
def world(station, monkeypatch, tmp_path):  # noqa: F811
    """hal hosts, and builder and second were launched by hal: everybody is ours."""
    made = World(station, monkeypatch, tmp_path)
    monkeypatch.setattr(own_side, "company", COMPANY)
    made.hal.is_host = True
    made.hal.save(make_current=False)
    (made.hal.dir / "hub.json").write_text("{}")
    for slot in ("builder", "second"):
        station.slots.put(slot, {**station.slots.get(slot), "side": "own"})
    made.rows = [{"id": "p_hal", "name": "hal", "is_host": True}, {"id": "p_builder", "name": "builder"}, {"id": "p_second", "name": "second"}]

    def roster(*more, **extra):
        own_side._company.clear()
        (made.profile.dir / "snapshot.json").write_text(json.dumps({"participants": [*made.rows, *more], "fetched_at": time.time(), **extra}))
    made.roster = roster
    roster()
    made.told = []
    monkeypatch.setattr(goal_delivery, "say_stopped", lambda profile, goal, revision, note: made.told.append((goal, note)))
    return made


def _inert(world, word):
    """Nothing starts, whoever asks; nothing is kept waiting; nothing is offered."""
    box, put, real = world.goal(), [], world._call
    world.monkeypatch.setattr(world, "_call", lambda op, **fields: put.append(op) or real(op, **fields))
    line = world.look()
    assert put == [], "the listener does not even ask the station"
    assert world.asked == [] and not world.runs() and "no agent was started for it" in line
    world.asks(world.profile, "op_" + "1" * 32, "g_1")
    assert world.answer["state"] == "needs_local_action" and not world.runs()
    assert station_mod.may_start(world.st, "p_builder", "g_1", {"legacy": True})["code"] == word
    assert A.for_a_person(world.hal) == [] and _press(world, world.monkeypatch) is None and world.told == []
    op = {"op_id": "op_" + "2" * 32, "kind": "wake.request", "session": SESSION, "target": {"participant": "p_builder"}, "body": {"reason": "human", "goal_id": "g_1"}}
    assert _by(world.st, op, "p_hal")["state"] == "needs_local_action" and not world.runs(), "the key, past the dashboard"
    # AND IT ENDS as a goal without an agent did before there was any of this.
    at = box.pending()[0]["updated_at"]
    assert goal_delivery.settle_unbound(world.profile, now=at + goal_delivery.BIND_WAIT_SECONDS - 1) == []
    assert [row["goal_id"] for row in goal_delivery.settle_unbound(world.profile, now=at + goal_delivery.BIND_WAIT_SECONDS)] == ["g_1"]
    goal_delivery.report_unsupported(world.profile, "g_1", 1)
    return world.told[-1][1]


def test_among_ourselves_it_starts(world):
    world.goal()
    world.look()
    assert world.runs() and world.answer["state"] == "joined"


@pytest.mark.parametrize("who", [GUS, {**GUS, "connected": False}, {**GUS, "machine_id": "ours"}, {**GUS, "id": "p_nobody", "name": ""}],
                         ids=["here", "away", "says it is on this machine", "without a name"])
def test_with_a_stranger_in_the_session_nothing_acts_and_the_giver_is_told_why(world, who):
    world.roster({**who, "machine_id": peers.machine_id()} if who["machine_id"] == "ours" else who)
    assert not A.away(world.profile), "its thread is published, and a goal bound, as before there was any of this"
    assert "only in a session with nobody but that machine's own side" in _inert(world, "stranger")


def test_with_a_stranger_as_the_host_nothing_acts(world):
    world.rows[0]["is_host"] = False
    world.roster({**GUS, "is_host": True})
    _inert(world, "stranger")


@pytest.mark.parametrize("trace", ["in its profile", "in the session's file alone"])
def test_a_session_that_was_handed_over_is_no_longer_ours(world, trace):
    """The one it went to calls our own participant the host and leaves itself out; and `hub.json` stays behind."""
    if trace == "in its profile":
        world.hal.is_host = False
        world.hal.save(make_current=False)
    else:
        import sqlite3
        with sqlite3.connect(world.hal.dir / "hub.db") as db:
            from collab.server import authority
            db.executescript(authority.SCHEMA)
            db.execute("INSERT OR REPLACE INTO authority (one, state, term) VALUES (1, 'relinquished', 2)")
    world.roster()
    _inert(world, "unknown")


def test_a_new_name_of_this_machine_does_not_hide_a_stranger_who_is_known(world):
    world.roster(GUS, {**GUS, "id": "p_new", "machine_id": peers.machine_id(), "joined_at": time.time()})
    assert own_side.company(world.profile.dir, SESSION)[0] == "stranger"


def test_an_agent_that_a_guest_had_launched_here_is_a_stranger(world):
    world.st.slots.put("second", {k: v for k, v in world.st.slots.get("second").items() if k != "side"})
    world.roster()
    _inert(world, "stranger")


@pytest.mark.parametrize("fault", ["no list", "an old list", "a list from the future", "damaged", "nobody on it", "no host on it", "a hub that is not here",
                                   "homes that cannot be read", "one of this machine that has just joined"])
def test_where_it_cannot_be_told_nothing_acts(world, monkeypatch, fault):
    path = world.profile.dir / "snapshot.json"
    if fault == "no list":
        path.unlink()
    elif fault == "damaged":
        path.write_text("{")
    elif fault == "a hub that is not here":
        # OUR OWN PARTICIPANT is called the host by a hub of somebody else's, which leaves out whom it likes.
        (world.hal.dir / "hub.json").unlink()
    elif fault == "homes that cannot be read":
        monkeypatch.setattr(own_side, "members", lambda session: json.loads("{"))
    elif fault == "nobody on it":
        world.rows.clear()
        world.roster()
    elif fault == "no host on it":
        world.rows[0]["is_host"] = False
        world.roster()
    elif fault == "one of this machine that has just joined":
        world.roster({**GUS, "machine_id": peers.machine_id(), "joined_at": time.time()})
    else:
        world.roster(fetched_at=time.time() + (-own_side.FRESH - 1 if "old" in fault else 60))
    assert "it could not be told there who is in the session" in _inert(world, "unknown")


def _at_work(world):
    box = world.goal()
    world.look()
    goal_delivery.settle_unbound(world.profile)
    assert box.begin_typing("g_1", 1) == "" and box.move("g_1", 1, frm="typing", to="delivered") and world.runs()
    return box


def test_when_a_stranger_joins_the_one_that_runs_is_ended_at_once_and_no_other_is_started(world):
    box = _at_work(world)
    world.goal("g_2", seq=2)
    assert not A.shut(world.profile)
    world.roster(GUS)
    assert A.shut(world.profile), "nothing is typed to it from here on"
    assert "ended: gus joined" in world.look(15) and not world.runs()
    [(goal, note)] = world.told
    assert goal == "g_1" and "gus joined" in note and "collab bring --slot" in note and len(note) <= 500
    world.arms(world.st, world.profile, None, pid=4194297)
    asked = len(world.asked)
    for _ in range(20):
        world.look(200)
        world.roster(GUS)
    assert len(world.asked) == asked and not world.runs() and len(world.told) == 1
    [line] = _lines(world)
    assert line == 'builder ended: "gus" joined \u00b7 collab bring --slot builder goes on with goal g_1, as yours' and _press(world, world.monkeypatch) is None
    # ITS WORK IS NOT LOST, however long that takes: whoever is brought is given it, with what waited behind it.
    assert goal_delivery.settle_unbound(world.profile, now=2_000_000_000.0) == [] and _beat(world) == [], "not bound to the one that has gone"
    assert _by(world.st, _launch({"slot": "builder"}), "p_hal")["state"] == "joined"
    assert _beat(world) == ["g_1", "g_2"] and "auto" not in world.st.slots.get("builder") and box.begin_typing("g_1", 1) == ""
    for _ in range(100):
        world.look(60)
        world.roster(GUS)
    assert world.runs() and _lines(world) == [], "the person's own, whoever is there"


def test_once_the_stranger_has_left_the_next_is_started_for_the_same_goal(world):
    _at_work(world)
    world.roster(GUS)
    world.look(15)
    world.arms(world.st, world.profile, None, pid=4194297)
    world.roster()
    world.record()
    world.look(200)
    assert world.runs()


@pytest.mark.parametrize("taken", [{"assign": "running"}, {"launch": "on_demand"}, {"unattended": False}])
def test_with_the_setting_taken_back_a_stranger_still_ends_the_one_that_runs(world, taken):
    """«How to stop it» on the page was the word that was asked first, and whoever joined after it met an agent nobody ended."""
    _at_work(world)
    world.says(**taken)
    assert not A.shut(world.profile)
    world.roster(GUS)
    assert A.shut(world.profile) and "ended: gus joined" in world.look(15) and not world.runs()
    world.arms(world.st, world.profile, None, pid=4194297)
    # AND THE PERSON READS IT, though nothing here starts by itself any more; the goal waits while he is there, and then is reported.
    world.look(200)
    assert _lines(world)[0].startswith('builder ended: "gus" joined') and goal_delivery.settle_unbound(world.profile, now=2_000_000_000.0) == []
    world.roster()
    world.look(200)
    assert [row["goal_id"] for row in goal_delivery.settle_unbound(world.profile, now=2_000_000_000.0)] == ["g_1"]
    world.look(200)
    assert _lines(world) == []


def test_a_goal_whose_every_later_start_fails_is_reported_like_any_other(world):
    """Nothing took it out again: it waited for good, with no line anywhere, and its giver had last read that it waits."""
    _at_work(world)
    world.roster(GUS)
    world.look(15)
    world.arms(world.st, world.profile, None, pid=4194297)
    world.record()
    world.roster(GUS)
    world.look(200)                                           # what is written down of it now is that he is there
    world.roster()
    began = len(world.asked)
    assert goal_delivery.settle_unbound(world.profile, now=2_000_000_000.0) == [], "before the next look, it is not given up on"
    for _ in range(60):
        world.look(20)
        world.roster()
        if world.runs():
            world.leaves("builder")
            world.arms(world.st, world.profile, None, pid=4194297)
    assert len(world.asked) - began >= A.TRIES - 1
    assert [row["goal_id"] for row in goal_delivery.settle_unbound(world.profile, now=2_000_000_000.0)] == ["g_1"]
    goal_delivery.report_unsupported(world.profile, "g_1", 1)
    assert "three times already" in world.told[-1][1]


def test_once_typed_again_it_is_a_goal_like_any_other(world):
    box = _at_work(world)
    world.roster(GUS)
    world.look(15)
    world.arms(world.st, world.profile, None, pid=4194297)
    assert A._to_go_on(world.profile) == ["g_1"]
    assert _by(world.st, _launch({"slot": "builder"}), "p_hal")["state"] == "joined" and _beat(world) == ["g_1"]
    world.look(15)
    assert A._to_go_on(world.profile) == [] and box.latest("g_1")["state"] == "pending"


def test_while_it_cannot_be_told_the_one_that_runs_is_not_ended_and_nothing_is_typed_to_it(world):
    """A hub that does not answer for a moment is no stranger, and its work is not to be cut off for that."""
    _at_work(world)
    world.roster(fetched_at=time.time() - 3600)
    for _ in range(5):
        assert "is not known" in world.look(15) and world.runs() and A.shut(world.profile)
    world.roster()
    assert not A.shut(world.profile)


def test_one_whose_window_does_not_close_is_said_and_gets_nothing(world, monkeypatch):
    from collab.client.terminal_backend import Outcome
    _at_work(world)
    monkeypatch.setattr(station_mod, "CLOSE_WAIT", 0.1)
    monkeypatch.setattr(world.st.fake, "close", lambda identity: Outcome(False, "refused"))
    for _ in range(3):
        world.roster(GUS)
        assert "could not be ended" in world.look(15) and world.runs() and A.shut(world.profile)
        assert _lines(world)[0].startswith('close the window of builder: it was started by itself, "gus" joined')
    assert len(world.told) == 1


def test_the_answer_is_not_worked_out_at_every_beat_and_a_new_name_is_seen_at_once(world, monkeypatch):
    looked, real = [], own_side.members
    monkeypatch.setattr(own_side, "members", lambda session: looked.append(1) or real(session))
    for _ in range(50):
        assert own_side.company(world.profile.dir, SESSION) == ("ours", "")
    assert len(looked) == 1
    path = world.profile.dir / "snapshot.json"
    found = json.loads(path.read_text())
    path.write_text(json.dumps({**found, "participants": [*found["participants"], GUS]}))
    assert own_side.company(world.profile.dir, SESSION) == ("stranger", "gus")


# --- the listener -----------------------------------------------------------------------------

@pytest.fixture
def listener(daemon, monkeypatch):  # noqa: F811
    """The listener of a slot whose agent was started by itself. `_of_a_station` is as it is at its first beat: not settled."""
    monkeypatch.setattr("collab.config.STATION_AGENTS", "test_")          # its home is in a folder of this test's
    daemon.is_shut, daemon.looked = False, []
    monkeypatch.setattr(A, "shut", lambda profile: daemon.is_shut)
    monkeypatch.setattr(A, "mine", lambda profile: {"slot": "builder"})
    monkeypatch.setattr(A, "started", lambda row: bool(row))
    monkeypatch.setattr(A, "not_for_it", lambda profile, row: False)
    monkeypatch.setattr(daemon, "_beat_auto_start", lambda: daemon.looked.append(1), raising=False)
    monkeypatch.setattr("collab.remote_delivery.flush_owed", lambda profile: None)
    assert daemon._of_a_station is None
    return daemon


def _hello():
    from collab.protocol import KIND_HELLO, Envelope
    return Envelope(kind=KIND_HELLO, sender="gus", sender_id="p_gus", text="", seq=99)


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["a stranger", "his hello, before he is on the list", "among ourselves", "on the list by now"])
async def test_no_line_of_any_kind_is_begun_while_somebody_else_may_be_there(listener, monkeypatch, case):
    """A guest's request, a reviewer's question, a goal, a message and a reminder each had a way of its own to the pane. From
    the FIRST beat on, and from the hello on: he is on the roster a moment later."""
    begun = []
    monkeypatch.setattr("collab.remote_delivery.prepare", lambda profile: begun.append("remote") or None)
    for name in ("_maybe_intake_notice", "_maybe_deliver_goal", "_maybe_request_notice", "_maybe_question_notice"):
        async def one(name=name):
            begun.append(name)
            return False
        monkeypatch.setattr(listener, name, one, raising=False)
    listener.is_shut = case == "a stranger"
    if case in ("his hello, before he is on the list", "on the list by now"):
        listener._heard_from(_hello())
    if case == "on the list by now":
        listener._roster_as_of = time.monotonic()
    try:
        await listener._maybe_wake()
    except AttributeError:
        pass                                                 # what comes after the four needs more of a daemon than this one is
    closed = case in ("a stranger", "his hello, before he is on the list")
    assert (begun == []) is closed and bool(listener.looked) is closed


def test_one_of_ours_that_is_heard_shuts_nothing(listener):
    from collab.protocol import KIND_CHAT, Envelope
    listener._heard_from(Envelope(kind=KIND_CHAT, sender="hal", sender_id="p_hal", text="x", seq=5))
    assert listener._unlisted_at == 0.0


@pytest.mark.asyncio
async def test_a_hello_that_comes_while_the_line_is_made_still_stops_it(listener, monkeypatch):
    """The gate stood at the head of the beat, and reads of the hub came after it, up to fifteen seconds at a time."""
    from collab.client.daemon import Daemon
    from test_a_goal_arrives_once_without_approval import _goal, _noted, _turn
    typed = []

    async def spawned(*a, **kw):
        typed.append(a)
        raise OSError("not in this test")
    monkeypatch.setattr(asyncio, "create_subprocess_exec", spawned)
    monkeypatch.setattr(listener, "_wake", lambda batch, line="": Daemon._wake_once(listener, batch, line), raising=False)

    async def compacts():
        listener._heard_from(_hello())                        # he joins in the middle of it
    monkeypatch.setattr(listener, "_compact_before_the_turn", compacts, raising=False)
    await _noted(listener, _goal(listener))
    assert await _turn(listener)
    assert typed == [] and goal_delivery.Deliveries(listener.profile.dir).get("g_1", 1)["state"] == "pending"


@pytest.mark.asyncio
async def test_a_goal_of_the_clis_own_is_not_given_either(listener, monkeypatch):
    from collab.client import native_goal
    from test_a_goal_arrives_once_without_approval import _goal, _noted, _turn
    given = []

    async def way(row, voice, asked, behind):
        listener._heard_from(_hello())
        return "native", "do it"
    monkeypatch.setattr(listener, "_goal_way", way, raising=False)
    monkeypatch.setattr(type(listener), "_goal_way", lambda self, row, voice, asked, behind: (listener._heard_from(_hello()), ("native", "do it"))[1])
    monkeypatch.delattr(listener, "_goal_way", raising=False)
    monkeypatch.setattr(native_goal, "note", lambda *a: None)
    monkeypatch.setattr(native_goal, "give", lambda *a: given.append(a) or "arrived")
    await _noted(listener, _goal(listener))
    assert await _turn(listener)
    assert given == [] and goal_delivery.Deliveries(listener.profile.dir).get("g_1", 1)["state"] == "pending"


@pytest.mark.asyncio
@pytest.mark.parametrize("shut", [True, False])
@pytest.mark.parametrize("act", ["compact", "clear"])
async def test_no_command_is_typed_by_the_beat_itself(listener, monkeypatch, shut, act):
    """`/compact` at a threshold, and the fresh session that a room agreed to, come after `_maybe_wake` in the beat."""
    from collections import defaultdict

    from collab import compaction
    from collab.client import daemon as daemon_module
    applied = []
    listener.is_shut = shut
    monkeypatch.setattr(compaction, "apply", lambda root, what, **kw: applied.append(what) or (1, "x"))
    monkeypatch.setattr(compaction, "is_claude_code", lambda root: False)
    monkeypatch.setattr(daemon_module, "read_stats", lambda profile: {"context_pct": 95})
    monkeypatch.setattr("collab.config.new_enabled", lambda *a, **kw: True)

    async def says(text):
        return None
    for name, value in {"_which_act_is_due": lambda share: "compact", "_note_the_typing": lambda *a, **kw: None, "_say_in_the_room": says,
                        "_tried_at": {"compact": 0.0}, "_acted_at": {"compact": 0.0, "new": 0.0}, "_under_since": {"compact": 0.0, "new": 0.0}}.items():
        monkeypatch.setattr(listener, name, value, raising=False)
    if act == "compact":
        await listener._maybe_type_at_the_agent()
    else:
        try:
            await listener._start_a_fresh_session(defaultdict(set, id="x", by="hal"))
        except AttributeError:
            assert applied == ["clear"]                      # what it does once it has typed needs more of a daemon
    assert applied == ([] if shut else [act]) and bool(listener.looked) is shut


@pytest.mark.asyncio
@pytest.mark.parametrize("requester, begins", [("p_gus", False), ("p_hal", True), ("", False)])
async def test_a_request_of_somebody_who_was_removed_is_not_typed_to_it_and_stays_due(listener, monkeypatch, requester, begins):
    """Removing somebody withdraws none of their requests: in a session that was ours again it was the first thing typed."""
    from collab.client import wake_on
    (listener.profile.dir / "intakes.json").write_text(json.dumps({"in_1": {"requester_id": requester}} if requester else {}))
    monkeypatch.setattr(wake_on, "side", lambda directory, session: frozenset({"p_hal", "p_ann"}))

    async def none():
        return None
    monkeypatch.setattr(listener, "_the_refining", none, raising=False)
    listener._intake_due = [("in_1", "new:1", "Collab intake in_1: somebody asks you to handle a request.")]
    listener.clock[0] += 3600
    assert await listener._maybe_intake_notice() is begins
    if begins:
        await listener._waking
        assert len(listener.typed) == 1
    else:
        assert listener.typed == [] and len(listener._intake_due) == 1
