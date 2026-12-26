"""6d: a goal that arrives before its agent has bound its thread waits for the binding.

Seen in the repeat-resume acceptance run: a goal arrived at 22:32:03, the
builder's thread was bound at 22:32:14, and the goal had already been recorded
`unsupported` – never tried again – and reported to the session as one that
could not be delivered. Any goal issued in an agent's first seconds went that
way. Now it is held as pending, takes the thread that is bound, and is called
undeliverable only when it is: a wake no goal can be typed through, an agent
that follows by `collab listen` with nothing armed, or no thread at all within
`BIND_WAIT_SECONDS`.

Driven through the daemon's own path, as
`test_a_goal_arrives_once_without_approval` does, whose fixtures these are.
"""
from __future__ import annotations

import subprocess
import sys
import time

import pytest

from collab import wake
from collab.client import goal_delivery, thread_binding
from collab.client.daemon_files import DaemonPaths
from collab.protocol import KIND_OP, Envelope
from test_a_goal_arrives_once_without_approval import (  # noqa: F401  (fixtures)
    _goal, _noted, _turn, agent, daemon, profile)


@pytest.fixture
def early(daemon, monkeypatch):
    """The same daemon in its agent's first seconds: nothing armed, no thread
    ever bound. `armed` is the wake it will have."""
    root = DaemonPaths(daemon.profile.dir).root
    daemon.armed = wake.read_config(root)
    wake.write_config(root, wake.WakeConfig())
    thread_binding._path(daemon.profile).unlink()
    daemon.unsupported = []
    monkeypatch.setattr(goal_delivery, "report_unsupported",
                        lambda p, goal_id, revision: daemon.unsupported.append((goal_id, revision)))
    return daemon


def _arm(daemon, config=None):
    wake.write_config(DaemonPaths(daemon.profile.dir).root, config or daemon.armed)


def _to_the_participant(daemon, **kw):
    """`collab goal set --to NAME` for a holder that publishes no binding yet."""
    env = _goal(daemon, **kw)
    del env.body["op"]["target"]["thread"], env.body["op"]["target"]["generation"]
    return env


def _row(daemon, goal_id="g_1", revision=1):
    return goal_delivery.Deliveries(daemon.profile.dir).get(goal_id, revision)


def _age(daemon, seconds):
    """The goals held here arrived `seconds` ago."""
    with goal_delivery.Deliveries(daemon.profile.dir)._db() as db:
        db.execute("UPDATE goals SET updated_at=?", (time.time() - seconds,))


@pytest.mark.asyncio
async def test_a_goal_that_came_first_is_typed_once_the_thread_is_bound(early):
    env = _to_the_participant(early)
    await _noted(early, env)
    assert early.stored == [("g_1", 1)], "held here for the thread, and acknowledged as that"
    assert not await _turn(early)
    assert early.typed == [] and early.unsupported == [], "nowhere to type it YET is not «cannot»"
    assert goal_delivery.figures(early.profile)["pending"] == 1
    _arm(early)
    assert await _turn(early)
    assert len(early.typed) == 1 and early.acked == [("g_1", 1)]
    await _noted(early, env)                                   # the feed replays it
    assert not await _turn(early)
    assert len(early.typed) == 1 and early.unsupported == []


@pytest.mark.asyncio
async def test_an_armed_wake_whose_binding_was_not_written_yet_is_bound_by_the_goal(early):
    """`collab wake set` arms; binding.json is written by the daemon's next
    capability round. A goal between the two was called undeliverable with the
    thread standing there."""
    _arm(early)
    await _noted(early, _to_the_participant(early))
    row, bound = _row(early), thread_binding.load(early.profile)
    assert (row["handle"], row["generation"]) == (bound["handle"], bound["generation"])
    assert await _turn(early) and len(early.typed) == 1


@pytest.mark.asyncio
async def test_a_thread_that_never_comes_is_reported_once_and_only_after_the_bound(early):
    await _noted(early, _to_the_participant(early))
    _age(early, goal_delivery.BIND_WAIT_SECONDS - 20)
    assert not await _turn(early) and early.unsupported == []
    _age(early, goal_delivery.BIND_WAIT_SECONDS + 1)
    assert not await _turn(early) and not await _turn(early)
    assert early.unsupported == [("g_1", 1)]
    assert _row(early)["state"] == "unsupported" and _row(early)["reason"] == goal_delivery.UNSUPPORTED
    # Told that it cannot be delivered, the session is not then surprised by it.
    _arm(early)
    assert not await _turn(early) and early.typed == []


@pytest.mark.asyncio
async def test_a_thread_bound_after_a_long_sleep_still_takes_its_goal(early):
    """The binding is looked for BEFORE the clock: a machine that slept past the
    bound with the thread bound meanwhile types the goal."""
    await _noted(early, _to_the_participant(early))
    _age(early, goal_delivery.BIND_WAIT_SECONDS * 10)
    _arm(early)
    assert await _turn(early) and len(early.typed) == 1 and early.unsupported == []


@pytest.mark.asyncio
async def test_a_listener_with_nothing_armed_is_told_without_the_long_wait(early, monkeypatch):
    """Claude Code follows by `collab listen` and arms nothing. Its goal is read
    with `collab goal show`, and the line saying so must not take the whole
    bound – but an agent that opens its stream first and arms its wake a moment
    later is not written off either."""
    from collab.client import daemon_files
    monkeypatch.setattr(daemon_files, "watchers", lambda p: [1])
    await _noted(early, _to_the_participant(early))
    assert not await _turn(early) and early.unsupported == []
    _age(early, goal_delivery.LISTENER_WAIT_SECONDS + 1)
    assert not await _turn(early) and early.unsupported == [("g_1", 1)]


@pytest.mark.asyncio
async def test_a_wake_no_goal_can_be_typed_through_ends_the_wait_at_once(early):
    await _noted(early, _to_the_participant(early))
    _arm(early, wake.WakeConfig(command=["/usr/bin/collab", "wake", "deliver", "--to", "listen",
                                         "--target", wake.LISTEN_TARGET]))
    assert not await _turn(early)
    assert early.unsupported == [("g_1", 1)] and early.typed == []


@pytest.mark.asyncio
async def test_a_goal_that_named_a_thread_is_never_handed_to_the_one_bound_later(early):
    """The binding file was lost and a new handle is minted: a goal addressed to
    the old thread waits like any other, and is then refused, not adopted."""
    await _noted(early, _goal(early))
    _arm(early)
    assert not await _turn(early) and early.typed == []
    assert early.reported == [("g_1", "stale_target")]
    assert _row(early)["handle"] == early.binding["handle"]


@pytest.mark.asyncio
async def test_a_goal_cancelled_while_it_waited_for_a_thread_is_not_typed(early):
    await _noted(early, _to_the_participant(early))
    await _noted(early, Envelope(kind=KIND_OP, sender="hal", sender_id="p_hal", seq=11, body={
        "op": {"op_id": "op_00000001", "kind": "goal.cancel", "body": {"goal_id": "g_1"}},
        "issuer": "p_hal", "outcome": {"result": "cancelled", "goal_id": "g_1", "revision": 2}}))
    _arm(early)
    assert not await _turn(early) and early.typed == [] and early.unsupported == []


@pytest.mark.asyncio
async def test_a_revise_that_names_nobody_is_still_confirmed_when_its_thread_comes_late(
        early, monkeypatch):
    """F3 holds through the wait: the hub is asked who holds the goal before a
    target-less revise is typed or acknowledged."""
    await _noted(early, _to_the_participant(early))
    revise = _to_the_participant(early, revision=2, seq=12)
    revise.body["op"]["kind"] = "goal.revise"
    revise.body["op"]["body"]["goal_id"] = "g_1"
    del revise.body["op"]["target"]
    await _noted(early, revise)
    assert early.stored == [("g_1", 1)], "a revise to confirm was acknowledged unconfirmed"
    asked = []

    def elsewhere(prof, row):
        asked.append((row["goal_id"], row["revision"], bool(row["handle"])))
        goal_delivery.Deliveries(prof.dir).let_go(row["goal_id"], "not held here")

    monkeypatch.setattr(goal_delivery, "resolve_brief", elsewhere)
    _arm(early)
    assert not await _turn(early) and early.typed == []
    assert asked == [("g_1", 2, True)]


@pytest.mark.asyncio
async def test_a_damaged_wake_config_makes_a_goal_wait_and_does_not_lose_it(early):
    """A config that is JSON and not an object raises where it is read; the
    event is handed over once, so a goal dropped there is gone."""
    wake.config_path(DaemonPaths(early.profile.dir).root).write_text("null")
    await _noted(early, _to_the_participant(early))
    assert early.stored == [("g_1", 1)]
    _arm(early)
    assert await _turn(early) and len(early.typed) == 1


@pytest.mark.asyncio
async def test_one_goal_still_without_a_thread_costs_the_beat_almost_nothing(early):
    """Asked on every 3 s beat. Measured on the development machine: 0.63 ms of
    CPU a beat while a goal waits, 0.22 ms when none does and only the store is
    read; the ceiling is some 20 times the first."""
    await _noted(early, _to_the_participant(early))
    began = time.process_time()
    for _ in range(100):
        assert goal_delivery.settle_unbound(early.profile) == []
    assert (time.process_time() - began) / 100 < 0.012
