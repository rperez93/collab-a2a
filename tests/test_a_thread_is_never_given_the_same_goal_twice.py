"""R7C-5: a goal is typed at most once into a thread and generation, whatever was bound as it came.

A reassignment to the holder who has the goal already was recognised as the
event arrived, and only if a thread was bound at that instant. With the wake off
for a moment, `binding.json` not writable or any fault in `bind`, it was stored
to wait for a thread, and then typed a second time into the same one. It is now
asked of the delivery record, in the transaction that begins the typing.
"""
from __future__ import annotations

import random

import pytest

from collab import wake
from collab.client import goal_delivery, thread_binding
from collab.client.daemon_files import DaemonPaths
from collab.protocol import KIND_OP, Envelope
from test_a_goal_arrives_once_without_approval import (  # noqa: F401  (fixtures)
    _goal, _noted, _turn, agent, daemon, profile)
from test_a_goal_given_to_somebody_new_is_typed_to_them import _given, _row, record  # noqa: F401


@pytest.fixture
def unbound(daemon, monkeypatch):
    """`with unbound():` – no thread can be bound for as long as it lasts."""
    import contextlib
    real = thread_binding.bind

    @contextlib.contextmanager
    def for_a_while():
        def fails(*a):
            raise OSError("disk full")
        monkeypatch.setattr(thread_binding, "bind", fails)
        try:
            yield
        finally:
            monkeypatch.setattr(thread_binding, "bind", real)

    return for_a_while


def _released(revision=1, seq=15):
    return Envelope(kind=KIND_OP, sender="ann", sender_id="p_ann", seq=seq, body={
        "op": {"op_id": "op_0000dddd", "kind": "goal.release",
               "body": {"goal_id": "g_1", "revision": revision}},
        "issuer": "p_ann",
        "outcome": {"result": "released", "goal_id": "g_1", "revision": revision}})


async def _delivered(daemon):
    await _noted(daemon, _goal(daemon))
    assert await _turn(daemon) and len(daemon.typed) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("thread", [True, False], ids=["its thread", "the participant"])
async def test_given_again_while_no_thread_was_bound_it_is_not_typed_again(
        daemon, record, unbound, thread):
    await _delivered(daemon)
    with unbound():
        await _noted(daemon, _given(daemon, thread=thread))
    for _ in range(3):
        await _turn(daemon)
    assert len(daemon.typed) == 1, "the same goal twice in one thread"
    assert _row(daemon)["state"] == "delivered"
    assert daemon.acked == [("g_1", 1), ("g_1", 2)], "its issuer still reads «stored»"


@pytest.mark.asyncio
async def test_the_wake_taken_off_and_put_back_is_the_same_thread(daemon, record):
    root = DaemonPaths(daemon.profile.dir).root
    armed = wake.read_config(root)
    await _delivered(daemon)
    wake.write_config(root, wake.WakeConfig())
    await _noted(daemon, _given(daemon, thread=False))
    wake.write_config(root, armed)
    await _turn(daemon), await _turn(daemon)
    assert len(daemon.typed) == 1 and _row(daemon)["state"] == "delivered"


@pytest.mark.asyncio
async def test_what_may_be_there_is_asked_of_its_holder_and_not_typed(daemon, record, unbound):
    """The first copy's row is `cancelled` by then, superseded: its state no
    longer says it was ever tried."""
    async def cut_off(batch, line):
        daemon.typed.append(line)
        daemon._wake_outcome = "uncertain"

    arrives, daemon._wake = daemon._wake, cut_off
    await _noted(daemon, _goal(daemon))
    await _turn(daemon)
    with unbound():
        await _noted(daemon, _given(daemon))
    daemon._wake = arrives
    await _turn(daemon), await _turn(daemon)
    assert _row(daemon, 1)["state"] == "cancelled"
    assert len(daemon.typed) == 1 and _row(daemon)["state"] == "uncertain"
    goal_delivery.retype(daemon.profile, "g_1")              # «it never arrived»
    assert await _turn(daemon) and len(daemon.typed) == 2


@pytest.mark.asyncio
async def test_a_try_that_typed_nothing_is_no_copy(daemon, record):
    """R7C-10: given again DURING that try, it was held as «may already have it»
    for good, and nobody but its holder was asked."""
    await _noted(daemon, _goal(daemon))
    box = goal_delivery.Deliveries(daemon.profile.dir)
    assert box.begin_typing("g_1", 1) == ""
    await _noted(daemon, _given(daemon))
    box.not_typed("g_1", 1, "not_now")
    assert await _turn(daemon) and len(daemon.typed) == 1
    assert _row(daemon)["state"] == "delivered" and daemon.acked == [("g_1", 2)]


@pytest.mark.asyncio
async def test_another_thread_a_changed_goal_and_a_return_are_each_typed(
        daemon, record, unbound, agent):
    await _delivered(daemon)
    record.update(revision=2, objective="fix the q4 report")          # changed meanwhile
    with unbound():
        await _noted(daemon, _given(daemon))
    assert await _turn(daemon) and '"fix the q4 report"' in daemon.typed[1]
    await _noted(daemon, _released(revision=2, seq=30))
    record.update(revision=3)
    with unbound():
        await _noted(daemon, _given(daemon, revision=3, seq=31))      # let go of, and given back
    assert await _turn(daemon) and len(daemon.typed) == 3
    root = DaemonPaths(daemon.profile.dir).root
    armed = wake.read_config(root)
    record.update(revision=4)
    wake.write_config(root, wake.WakeConfig())
    await _noted(daemon, _given(daemon, revision=4, seq=32, thread=False))
    wake.write_config(root, wake.WakeConfig(**{**armed.to_dict(), "command": [
        "%9" if a == "%3" else a for a in armed.command]}))          # an agent in another pane
    assert await _turn(daemon) and len(daemon.typed) == 4


@pytest.mark.asyncio
async def test_a_goal_delivered_by_the_build_before_is_known_too(daemon, record, unbound):
    """That build kept no list of tries; its row says `delivered`."""
    await _delivered(daemon)
    with goal_delivery.Deliveries(daemon.profile.dir)._db() as db:
        db.execute("DROP TABLE typed")
    with unbound():
        await _noted(daemon, _given(daemon))
    await _turn(daemon)
    assert len(daemon.typed) == 1


@pytest.mark.asyncio
async def test_the_record_of_a_copy_is_not_pruned_from_under_a_goal_that_waits(
        daemon, record, unbound):
    await _delivered(daemon)
    with unbound():
        await _noted(daemon, _given(daemon))
    box = goal_delivery.Deliveries(daemon.profile.dir)
    with box._db() as db:
        db.execute("UPDATE goals SET updated_at=0 WHERE revision=1")
    assert box.prune() == 0
    await _turn(daemon)
    assert len(daemon.typed) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("seed", range(12))
async def test_no_order_of_events_types_it_twice(daemon, record, unbound, seed):
    """Any run of: given again, with a thread or without one; a try that arrives,
    types nothing, or is cut off; a restart; a release and a return. Between two
    releases the thread gets at most one copy, one that may have arrived counting."""
    rng = random.Random(seed)
    copies, revision, seq = 0, 1, 10

    async def tried(batch, line):
        nonlocal copies
        outcome = rng.choice(["arrived", "not_now", "uncertain"])
        copies += outcome != "not_now"
        daemon._wake_outcome = outcome

    daemon._wake = tried
    record.update(revision=1)
    await _noted(daemon, _goal(daemon))
    for _ in range(40):
        seq += 1
        step = rng.choice(["give", "give", "turn", "turn", "turn", "restart", "return"])
        if step == "turn":
            await _turn(daemon)
        elif step == "restart":
            goal_delivery.Deliveries(daemon.profile.dir).recover()
        else:
            if step == "return":
                await _noted(daemon, _released(revision, seq))
                copies, seq = 0, seq + 1
            revision += 1
            record.update(revision=revision)
            env = _given(daemon, revision=revision, seq=seq, thread=rng.random() < 0.5)
            if rng.random() < 0.5:
                with unbound():
                    await _noted(daemon, env)
            else:
                await _noted(daemon, env)
        assert copies <= 1, f"seed {seed}: typed again at {step}"
