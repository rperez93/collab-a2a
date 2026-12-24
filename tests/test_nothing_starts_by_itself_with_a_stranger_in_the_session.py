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
    box = world.goal()
    line = world.look()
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
    assert "only in a session with nobody but that machine's own side" in _inert(world, "stranger")


def test_with_a_stranger_as_the_host_nothing_acts(world):
    world.rows[0]["is_host"] = False
    world.roster({**GUS, "is_host": True})
    _inert(world, "stranger")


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

@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["a stranger", "heard of and not on the list yet", "among ourselves", "a person's agent"])
async def test_no_line_of_any_kind_is_begun_while_somebody_else_may_be_there(daemon, monkeypatch, case):  # noqa: F811
    """A guest's request, a reviewer's question, a goal, a message and a reminder each had a way of its own to the pane."""
    begun = []
    monkeypatch.setattr("collab.remote_delivery.flush_owed", lambda profile: None)
    monkeypatch.setattr("collab.remote_delivery.prepare", lambda profile: begun.append("remote") or None)
    for name in ("_maybe_intake_notice", "_maybe_deliver_goal", "_maybe_request_notice", "_maybe_question_notice"):
        async def one(name=name):
            begun.append(name)
            return False
        monkeypatch.setattr(daemon, name, one, raising=False)
    looked = []
    monkeypatch.setattr(daemon, "_beat_auto_start", lambda: looked.append(1), raising=False)
    daemon._of_a_station = True
    monkeypatch.setattr(A, "shut", lambda profile: case == "a stranger")
    monkeypatch.setattr(A, "mine", lambda profile: {"slot": "builder"})
    monkeypatch.setattr(A, "started", lambda row: case != "a person's agent")
    if case in ("heard of and not on the list yet", "a person's agent"):
        daemon._unlisted_at, daemon._roster_as_of = 10.0, 5.0
    try:
        await daemon._maybe_wake()
    except AttributeError:
        pass                                                 # what comes after the four needs more of a daemon than this one is
    closed = case in ("a stranger", "heard of and not on the list yet")
    assert (begun == []) is closed and bool(looked) is closed
    await asyncio.sleep(0)
