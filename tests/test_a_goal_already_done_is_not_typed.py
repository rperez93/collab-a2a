"""R7C-13: a goal reported complete while its delivery waited is not typed after it.

A delivery can wait for long – a paused session, a pane with no agent in it –
and its holder can read the goal with `collab goal show`, do it and report it.
Typed then, it is an order to do the work again. The hub's record was read for
the revision and the holder, and never for the goal's state; and a goal that
came whole, with no record to read, was typed whatever had been said since.
"""
from __future__ import annotations

import pytest

from collab import orchestration_schema as schema
from collab.client import goal_delivery
from collab.protocol import KIND_OP, Envelope
from test_a_goal_arrives_once_without_approval import (  # noqa: F401  (fixtures)
    _goal, _noted, _turn, agent, daemon, profile)
from test_a_goal_given_to_somebody_new_is_typed_to_them import _given, _row, record  # noqa: F401
from whole_daemon import World, until


def _says(kind, result, *, by="p_ann", revision=1, **body):
    return Envelope(kind=KIND_OP, sender="x", sender_id=by, seq=40, body={
        "op": {"op_id": schema.new_op_id(), "kind": kind,
               "body": {"goal_id": "g_1", "revision": revision, **body}},
        "issuer": by, "outcome": {"result": result, "goal_id": "g_1", "revision": revision}})


@pytest.mark.asyncio
@pytest.mark.parametrize("state", ["reported", "verified", "cancelled"])
async def test_the_hubs_record_says_there_is_nothing_left_to_do(daemon, record, state):
    record.update(state=state)
    await _noted(daemon, _given(daemon))
    assert not await _turn(daemon) and daemon.typed == []
    row = _row(daemon)
    assert row["state"] == "cancelled" and "not typed" in row["reason"]
    assert daemon.reported == [], "a goal that is done was reported stopped"


@pytest.mark.asyncio
@pytest.mark.parametrize("done", [
    _says("goal.complete", "reported"), _says("goal.complete", "report_corrected"),
    _says("goal.verify", "verified", by="p_hal")], ids=["reported", "corrected", "verified"])
@pytest.mark.parametrize("waits", ["pending", "held", "uncertain"])
async def test_a_goal_that_came_whole_ends_with_its_report(daemon, done, waits):
    """Held or uncertain, its holder is not asked about it again either."""
    await _noted(daemon, _goal(daemon))
    box = goal_delivery.Deliveries(daemon.profile.dir)
    if waits != "pending":
        assert box.move("g_1", 1, frm="pending", to=waits)
    await _noted(daemon, done)
    assert not await _turn(daemon) and daemon.typed == []
    assert _row(daemon, 1)["state"] == "cancelled"
    figures = goal_delivery.figures(daemon.profile)
    assert figures["held"] == figures["uncertain"] == []


@pytest.mark.asyncio
@pytest.mark.parametrize("other", [
    _says("goal.complete", "late_evidence"),                  # a former holder's, not applied
    _says("goal.complete", "reported", by="p_bob"),
    _says("goal.verify", "rejected", by="p_hal"),
    _says("goal.progress", "noted", stage="working")],
    ids=["late evidence", "somebody else's", "a rejection", "progress"])
async def test_nothing_less_ends_it(daemon, other):
    await _noted(daemon, _goal(daemon))
    await _noted(daemon, other)
    assert await _turn(daemon) and len(daemon.typed) == 1


@pytest.mark.asyncio
async def test_a_later_revision_is_new_work(daemon, record):
    await _noted(daemon, _goal(daemon))
    await _noted(daemon, _given(daemon))
    await _noted(daemon, _says("goal.complete", "reported", revision=1))
    assert await _turn(daemon) and _row(daemon)["state"] == "delivered"


def test_a_real_report_reaches_the_daemon_that_is_waiting_to_type(live_server, tmp_path):
    """The operation as the hub records and sends it, not this file's idea of it."""
    world = World(live_server, tmp_path / "cal")

    def meanwhile(daemon):
        goal = world.goal("one")
        until(lambda: world.noted(goal), "the goal held")
        world.op("cal", "goal.complete", {"goal_id": goal, "revision": 1, "evidence": [
            {"id": "e1", "kind": "commit", "sha": "abc1234"}]})
        until(lambda: world.noted(goal)["state"] == "cancelled", "the delivery ended", 10)
        assert world.noted(goal)["reason"] == goal_delivery.ALREADY_DONE

    world.run(meanwhile)


# -- and when the report is sent back (R8C-3) -----------------------------------------

REPORT, REJECTION = _says("goal.complete", "reported"), _says("goal.verify", "rejected", by="p_hal")


def _then(env, seq):
    """The same event, later in the log."""
    from dataclasses import replace
    return replace(env, seq=seq)


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["came whole", "read from the hub"])
async def test_a_goal_whose_report_was_rejected_is_typed_after_all(daemon, record, how):
    """The hub makes it active again AT THE SAME REVISION: no other event says so,
    and its thread was never given the work that was sent back."""
    if how == "came whole":
        await _noted(daemon, _goal(daemon))
        await _noted(daemon, _then(REPORT, 40))
        revision = 1
    else:
        record.update(state="reported")
        await _noted(daemon, _given(daemon))
        revision = 2
    assert not await _turn(daemon) and daemon.typed == []
    record.update(state="active")
    await _noted(daemon, _then(_says("goal.verify", "rejected", by="p_hal", revision=revision), 41))
    assert await _turn(daemon) and len(daemon.typed) == 1
    assert _row(daemon, revision)["state"] == "delivered"
    await _noted(daemon, _then(REPORT, 42))
    await _noted(daemon, _then(REJECTION, 43))                 # sent back once more: it has it
    assert not await _turn(daemon) and len(daemon.typed) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("was", ["held", "uncertain"])
async def test_what_waited_for_its_holder_waits_for_them_again(daemon, was):
    """An uncertain one may be in the thread: rejected work is no licence to type
    a second copy of it."""
    await _noted(daemon, _goal(daemon))
    assert goal_delivery.Deliveries(daemon.profile.dir).move("g_1", 1, frm="pending", to=was)
    await _noted(daemon, _then(REPORT, 40))
    await _noted(daemon, _then(REJECTION, 41))
    assert goal_delivery.figures(daemon.profile)[was] == [{"goal_id": "g_1", "revision": 1}]
    assert not await _turn(daemon) and daemon.typed == []


@pytest.mark.asyncio
@pytest.mark.parametrize("end", ["a cancel", "a release", "a later revision", "no report"])
async def test_a_rejection_brings_back_nothing_that_ended_otherwise(daemon, record, end):
    await _noted(daemon, _goal(daemon))
    if end != "no report":
        await _noted(daemon, _then(REPORT, 40))
    if end == "a later revision":
        await _noted(daemon, _given(daemon, revision=2, seq=41))
    else:
        kind, result = ("goal.release", "released") if end == "a release" else ("goal.cancel", "cancelled")
        await _noted(daemon, _then(_says(kind, result), 41))
    await _noted(daemon, _then(REJECTION, 42))
    assert _row(daemon, 1)["state"] == "cancelled"


def test_a_real_rejection_reaches_the_daemon(live_server, tmp_path):
    world = World(live_server, tmp_path / "cal")

    def meanwhile(daemon):
        goal = world.goal("one")
        until(lambda: world.noted(goal), "the goal held")
        world.op("cal", "goal.complete", {"goal_id": goal, "revision": 1, "evidence": [
            {"id": "e1", "kind": "commit", "sha": "abc1234"}]})
        until(lambda: world.noted(goal)["state"] == "cancelled", "the delivery ended", 10)
        world.op("ann", "goal.verify", {"goal_id": goal, "revision": 1, "result": "rejected",
                                        "note": "the totals moved"})
        until(lambda: world.noted(goal)["state"] == "pending", "open again", 10)

    world.run(meanwhile)
