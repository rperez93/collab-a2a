"""The first pass over a request is switched off while a step is at work on it (`Refining.holds`).

THE SAME WORK TWICE: the agent's line went out at once, and the step went on to its end. It was told to claim the request, and had the goal of it as well, or the
person was asked the pass's question. Of the moves by chance that fell into a step this was the commonest way there. The line waits for the step now, and the
step ends the wait by itself. THE FAULT TO LOOK FOR IS THE OTHER ONE: a request that nobody is told of.

The listener is its own code (`Daemon._maybe_intake_notice`), with its list of lines made BEFORE the step, as in life: a look comes once a minute.
"""
from __future__ import annotations

import asyncio
import threading
from types import SimpleNamespace

import pytest

from collab.client import daemon as d, intake, refine as F
from collab.client.hub_client import HubClient
from collab.client.paid_turn import Settings
from test_a_request_is_settled_by_a_first_pass_or_goes_to_the_agent import (  # noqa: F401 – `world` is a fixture
    Died, Scripted, _changes, clarify, ready, world)

WHERE = ["before the claim", "in the turn", "in the turn of a changed one", "in the turn on an answer"]


class Listener:
    """What hal's listener types to its agent. `looks`: a new list, as each minute and after a step. `types`: what of the list it has may go."""

    def __init__(self, world, refining):
        self.world, self.typed = world, []
        self.daemon = daemon = d.Daemon.__new__(d.Daemon)
        daemon.profile, daemon._waking, daemon._refining, daemon._intake_due = world.profiles["hal"], None, refining, []
        daemon.waker = SimpleNamespace(last_attempt=0.0, failed_at=0.0, last_delivery=0.0, config=lambda: SimpleNamespace(enabled=True))

        async def wake(_batch, line):
            self.typed.append(line)
            daemon.waker.last_delivery += 1
        daemon._wake = wake

    def looks(self):
        self.daemon._intake_due = self.world.lines()

    def types(self):
        async def beats():
            while await self.daemon._maybe_intake_notice():
                await self.daemon._waking
        asyncio.run(beats())
        return self.said()

    def said(self):
        """What it was told of, in a word each."""
        return ["new" if "asks you to handle a request. Take it" in line else "yours" if "claimed for you" in line else "changed" if "changed the request" in line
                else "answered" if "answered" in line else line for line in self.typed]


def _off(world):
    world.on = Settings(on=False)


def _in_the_step(world, monkeypatch, where, model, happens):
    """A request whose next step comes to `where`, and there `happens`. (its id, the pass, the listener that looked before it, its questions so far)"""
    made, refining = world.request(), world.refining(model)
    if where.endswith("answer"):
        model.steps.insert(0, clarify())
        assert refining.tick().status == "intake.clarify"
        world.op("ann", "intake.respond", {"intake": {"id": made, "revision": 1},
                                           "question_id": world.row(made)["questions"][0]["question_id"], "answer": "the API"})
        intake.remember(world.profiles["hal"], made, state="refining")
    elif where.endswith("changed one"):
        refining._put(made)
        intake.claim(world.profiles["hal"], made)
        refining._put(made, claimed=True)
        _changes(world, made)
    if where == "before the claim":
        read = HubClient.bounded_snapshot

        def reads(self, *a, **k):
            monkeypatch.setattr(HubClient, "bounded_snapshot", read)
            happens()
            return read(self, *a, **k)
        monkeypatch.setattr(HubClient, "bounded_snapshot", reads)
    else:
        model.meanwhile = lambda: (setattr(model, "meanwhile", lambda: None), happens())
    listener = Listener(world, refining)
    listener.looks()
    return made, refining, listener, len(world.row(made)["questions"])


@pytest.mark.parametrize("where,does", [*((where, "makes the goal") for where in WHERE), *((where, "asks its question") for where in WHERE[:3])])
def test_the_step_ends_its_work_and_the_agent_is_told_of_no_request(world, monkeypatch, where, does):  # noqa: F811
    during = []

    def happens():
        _off(world)
        during.append(list(listener.types()))               # from the list of before the step
        listener.looks()
        during.append(list(listener.types()))
    made, refining, listener, asked = _in_the_step(world, monkeypatch, where, Scripted(ready() if does.startswith("makes") else clarify()), happens)
    before = list(listener.daemon._intake_due)
    assert refining.tick().status == ("goal.set" if does.startswith("makes") else "intake.clarify") and during == [[], []]
    listener.daemon._intake_due = before                    # a look that had begun before the step may end behind it
    assert listener.types() == []
    for _ in range(4):
        refining.tick()
        listener.looks()
        assert listener.types() == []
        world.now += 3600
    row = world.row(made)
    assert (row["state"], len(world.goals()), len(row["questions"]) - asked) == (
        ("committed", 1, 0) if does.startswith("makes") else ("awaiting_clarification", 0, 1))


@pytest.mark.parametrize("where", WHERE)
def test_a_step_that_gives_the_request_up_leaves_it_to_the_agent_once(world, monkeypatch, where):  # noqa: F811
    made, refining, listener, _ = _in_the_step(world, monkeypatch, where, Scripted([]), lambda: (_off(world), listener.types()))
    assert refining.tick().did == "handed"
    for _ in range(4):
        listener.looks()
        listener.types()
        refining.tick()
        world.now += 3600
    assert listener.said() == ["yours"] and world.goals() == []


@pytest.mark.parametrize("where", ["before the claim", "in the turn of a changed one", "in the turn on an answer"])
def test_a_step_that_hangs_has_its_six_minutes_and_then_the_agent_is_told(world, monkeypatch, where):  # noqa: F811
    """LATER THAN BEFORE, known and kept: whoever switched the pass off because of it had the line at once. After the six minutes the agent is told and the step
    may wake up all the same: that is the way to doubled work which stays."""
    told = []

    def hangs():
        _off(world)
        for seconds in (0, F.HOLD, F.HOLD - 5, 10):
            world.now += seconds
            listener.looks()
            told.append(list(listener.types()))
    _, refining, listener, _ = _in_the_step(world, monkeypatch, where, Scripted([]), hangs)
    refining.tick()
    assert told[:3] == [[], [], []] and told[3] == [{"before the claim": "new", "in the turn of a changed one": "changed"}.get(where, "answered")]


def test_another_request_waits_for_no_step_once_it_is_switched_off(world, monkeypatch):  # noqa: F811
    told = []

    def happens():
        world.request("another")
        _off(world)
        listener.looks()
        told.extend(listener.types())
    _, refining, listener, _ = _in_the_step(world, monkeypatch, "in the turn", Scripted(), happens)
    assert refining.tick().status == "goal.set" and told == ["new"] == listener.types()


def test_a_step_that_begins_while_the_setting_is_read_is_seen(world):  # noqa: F811
    """It had read «on» a moment before. By one look, before the setting is read, its request was nobody's."""
    made, refining = world.request(), world.refining(Scripted())
    read = refining._read

    def reads():
        refining._began, refining._at = refining._steady(), made
        return read()
    refining._read = reads
    _off(world)
    assert refining.holds(made)
    refining._read, refining._at = read, ""
    assert not refining.holds(made)


def test_switched_off_and_on_again_in_one_step_is_as_if_it_had_not_been(world, monkeypatch):  # noqa: F811
    def happens():
        _off(world)
        listener.types()
        world.on = Settings(on=True)
        listener.types()
    _, refining, listener, _ = _in_the_step(world, monkeypatch, "before the claim", Scripted(), happens)
    assert refining.tick().status == "goal.set"
    listener.looks()
    assert listener.types() == [] and len(world.goals()) == 1


@pytest.mark.parametrize("where", WHERE)
def test_a_listener_killed_in_that_step_holds_nothing_back(world, monkeypatch, where):  # noqa: F811
    """What a step is at work on is in its process alone."""
    def happens():
        _off(world)
        raise Died
    made, refining, _, _ = _in_the_step(world, monkeypatch, where, Scripted(), happens)
    with pytest.raises(Died):
        refining.tick()
    refining = world.refining(Scripted())
    listener = Listener(world, refining)
    heard = []
    for _ in range(3):
        refining.tick()
        listener.looks()
        heard = listener.types()
    assert heard and heard.count("yours") + heard.count("new") == 1 and world.goals() == []


def test_its_question_was_asked_and_then_it_was_switched_off_the_answer_is_the_agents(world):  # noqa: F811
    """What the question marks as said keeps nothing from the agent: it has a line of its own for a request that the pass gives up."""
    made, refining = world.request(), world.refining(Scripted(clarify()))
    listener = Listener(world, refining)
    listener.looks()
    assert refining.tick().status == "intake.clarify"
    _off(world)
    assert refining.tick().did == "off" and listener.types() == []
    world.op("ann", "intake.respond", {"intake": {"id": made, "revision": 1}, "question_id": world.row(made)["questions"][0]["question_id"], "answer": "the API"})
    listener.looks()
    assert listener.types() == ["yours", "answered"]


def test_switched_off_at_any_moment_the_work_is_done_once(world):  # noqa: F811
    """A thread that types without a pause from a list made before the step, and one that switches the pass off somewhere in it."""
    both = none = 0
    for n in range(24):
        world.on = Settings(on=True)
        made = world.request(f"r{n}")
        refining = world.refining(Scripted(clarify() if n % 2 else ready()))
        listener, over = Listener(world, refining), threading.Event()
        listener.looks()
        listener.daemon._intake_due = [one for one in listener.daemon._intake_due if one[0] == made]

        def types():
            while not over.is_set():
                listener.types()
        lock, delay = refining._lock, 0.004 * n
        refining._lock = lambda: (threading.Timer(delay, _off, (world,)).start(), lock())[1]
        typist = threading.Thread(target=types)
        typist.start()
        refining.tick()
        over.set()
        typist.join()
        for _ in range(2):
            refining.tick()
            listener.daemon._intake_due = [one for one in world.lines() if one[0] == made]
            listener.types()
        did = world.row(made)["state"] in ("committed", "awaiting_clarification")
        both += did and bool(listener.typed)
        none += not did and not listener.typed
    assert (both, none) == (0, 0)
