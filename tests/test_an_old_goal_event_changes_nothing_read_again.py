"""R8C-2: a goal's old events, handed over again, change nothing.

The pass over the hub's operation feed gave every goal event past the STATION'S
cursor to the goal store. That cursor waits for requests of this participant's
own and lags by whole histories; the goal cursor, which keeps the live notes in
turn, was not asked. And the events are not idempotent: an old release lets go
of the goal as it is now. A goal released, held by somebody else and given back
was cancelled here while the hub had it active; one delivered was typed again.
"""
from __future__ import annotations

import json
import random

import pytest

from collab.client import goal_delivery, station_forward
from collab.client.hub_client import HubClient
from collab.client.inbox import Inbox
from collab.client.operations import Outbox
from collab.protocol import Envelope
from test_a_goal_arrives_once_without_approval import (  # noqa: F401  (fixtures)
    _goal, _noted, _turn, agent, daemon, profile)
from test_a_goal_given_to_somebody_new_is_typed_to_them import _given, _row, record  # noqa: F401
from test_a_thread_is_never_given_the_same_goal_twice import _released
from whole_daemon import World, until


@pytest.fixture
def world(live_server, tmp_path):
    return World(live_server, tmp_path / "cal")


def _back_and_forth(world):
    """cal's, released, ann's, released, and given back to cal: revision 3."""
    goal = world.goal("one")
    until(lambda: world.noted(goal), "the goal noted")
    to = {name: {"participant": world.people[name].id} for name in ("ann", "cal")}
    world.op("cal", "goal.release", {"goal_id": goal, "revision": 1})
    world.op("hal", "goal.revise", {"goal_id": goal}, target=to["ann"], expected_revision=1)
    world.op("ann", "goal.release", {"goal_id": goal, "revision": 2})
    with world.store._lock:
        kept = json.loads(world.store._db.execute("SELECT record FROM goals WHERE goal_id=?",
                                                  (goal,)).fetchone()[0])["intake"]
    made = world.op("ann", "intake.create", {"text": "again", "supersedes": kept})
    ref = {"id": made["intake_id"], "revision": made.get("revision", kept["revision"] + 1)}
    brief = {"objective": "two", "acceptance": ["c"]}
    world.op("hal", "intake.claim", {"intake": ref})
    world.op("hal", "intake.ready", {"intake": ref, **brief})
    assert world.op("hal", "goal.revise", {"goal_id": goal, **brief}, intake=ref, target=to["cal"],
                    expected_revision=2)["result"] == "committed"
    until(lambda: world.noted(goal, 3), "it noted again")
    return goal


def _pass_from_the_start(world):
    """The station's cursor behind all of it, as it is for seconds or for good."""
    Outbox(world.profile.dir).set_meta(station_forward.FEED_CURSOR, "0")
    with HubClient(world.live["base"], "cal-token", session="s_test") as hub:
        return station_forward.catch_up_from_feed(world.profile, hub)


@pytest.mark.parametrize("state", ["pending", "delivered"])
def test_a_goal_given_back_is_still_ours_after_its_history_is_read_again(world, state):
    goals = []
    world.run(lambda daemon: goals.append(_back_and_forth(world)))
    box = goal_delivery.Deliveries(world.profile.dir)
    with box._db() as db:
        db.execute("UPDATE goals SET state=? WHERE goal_id=? AND revision=3", (state, goals[0]))
    assert _pass_from_the_start(world)["operations"] > 5
    assert world.noted(goals[0], 3)["state"] == state
    assert box.holding(goals[0]), "the next revise that names nobody would not be ours"


def test_a_restart_and_a_pass_type_a_delivered_goal_no_second_time_after_damage(world):
    """The fresh store has no row to say that the goal was delivered."""
    goals = []

    def meanwhile(daemon):
        goals.append(world.goal("one"))
        until(lambda: world.noted(goals[0]), "the goal noted")

    world.run(meanwhile)
    box = goal_delivery.Deliveries(world.profile.dir)
    assert box.move(goals[0], 1, frm="pending", to="delivered")
    goal_delivery.set_aside(world.profile.dir)
    Outbox(world.profile.dir).set_meta(station_forward.FEED_CURSOR, "0")
    world.run(lambda daemon: until(lambda: station_forward.cursor(world.profile) > 0, "the pass"))
    _pass_from_the_start(world)
    assert not world.noted(goals[0]), "noted again: it would be typed again"


# -- through the daemon's own typing, the feed's events handed over as a pass does ------

class _Feed:
    """A hub that serves these events once, from any cursor."""

    def __init__(self, *envs):
        self.envs = envs

    def ops_feed(self, after=0, *, limit=100):
        served, self.envs = self.envs, ()
        return {"operations": [{"event": e.to_dict(), "outcome": e.body["outcome"]} for e in served],
                "cursor": max((e.seq for e in served), default=after), "committed_seq": 99}


async def _live(daemon, env):
    """As the feed brings it: into the inbox, then noted."""
    inbox = Inbox(daemon.profile.dir)
    inbox.record(env)
    inbox.close()
    await _noted(daemon, env)


def _passed_over(daemon, *envs):
    station_forward._reset_cursor(daemon.profile)
    station_forward.catch_up_from_feed(daemon.profile, _Feed(*envs))


@pytest.mark.asyncio
async def test_a_release_read_again_does_not_buy_another_copy(daemon, record):
    """It let go of the goal; the next revise to the same thread then read as a
    goal given back, and was typed: three copies where two were due."""
    first, gone, back = _goal(daemon), _released(seq=15), _given(daemon, revision=2, seq=20)
    await _live(daemon, first)
    assert await _turn(daemon)
    await _live(daemon, gone)
    await _live(daemon, back)
    assert await _turn(daemon) and len(daemon.typed) == 2
    _passed_over(daemon, first, gone, back)
    record.update(revision=3)
    await _live(daemon, _given(daemon, revision=3, seq=30))
    assert not await _turn(daemon) and len(daemon.typed) == 2


@pytest.mark.asyncio
async def test_what_the_live_feed_did_pass_over_is_still_found(daemon):
    """The reason the pass looks at goals at all. One the feed has yet to bring
    is not missed: it comes in its turn."""
    goal = _goal(daemon)
    inbox = Inbox(daemon.profile.dir)
    inbox.record(Envelope(kind="chat", sender="x", text="later", seq=goal.seq - 1))
    _passed_over(daemon, goal)
    assert _row(daemon, 1) is None, "taken out of turn"
    inbox.record(Envelope(kind="chat", sender="x", text="later", seq=goal.seq + 1))
    inbox.close()
    _passed_over(daemon, goal)
    assert _row(daemon, 1)["state"] == "pending"


@pytest.mark.asyncio
@pytest.mark.parametrize("seed", range(10))
async def test_a_history_with_any_of_it_read_again_ends_as_it_does_once(daemon, record, seed):
    """The guard under every path: after each new event, any earlier ones once
    more, in any order, straight into the store."""
    rng = random.Random(seed)
    history, revision, held = [_goal(daemon, seq=10)], 1, True
    for seq in range(11, 24):
        if held and rng.random() < 0.5:
            history.append(_released(revision, seq))
            held = False
        else:
            revision += 1
            history.append(_given(daemon, revision=revision, seq=seq,
                                  to="p_ann" if (held := rng.random() < 0.6) else "p_bob"))
    box = goal_delivery.Deliveries(daemon.profile.dir)

    def state():
        with box._db() as db:
            rows = [tuple(r) for r in db.execute("SELECT revision, state FROM goals ORDER BY revision")]
        return rows, box.holding("g_1")

    for n, env in enumerate(history):
        goal_delivery.from_event(daemon.profile, env)
        before = state()
        for old in rng.sample(history[:n + 1], rng.randint(0, n + 1)):
            goal_delivery.from_event(daemon.profile, old)
        assert state() == before, f"seed {seed}: event {n} undone"
    assert state()[1] is held
