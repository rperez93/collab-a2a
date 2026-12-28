"""Z8.1: the durable queue of one participant holds a thousand. What that costs, and what it does not give.

The figures in here are measured, on 2026-12-27; the bounds beside them are wide, for a machine that is busy.
"""
from __future__ import annotations

import os
import time
from types import SimpleNamespace

import pytest

from collab import orchestration_schema as schema
from collab.client import operations
from collab.client.hub_client import HubClient, OpDeferred
from collab.server import store as hub_store
from older import Older
from majors import released, trees  # noqa: F401  (fixtures)
from whole_daemon import World


def _report(goal="g_12345678", **more):
    return {"op_id": schema.new_op_id(), "kind": "goal.progress", "session": "s_test", "body": {
        "goal_id": goal, "revision": 1, "stage": "working", "note": "x" * 200}, **more}


def _full(box):
    for _ in range(operations.MAX_QUEUED):
        box.enqueue(_report())
    return box


def test_a_thousand_are_held_and_the_next_is_said_to_have_no_room(tmp_path):
    """MEASURED on 2026-12-27 at a load of about 15 on 14 processors: a thousand reports of 0.4 KiB each are 568 KiB on disk. Each took 11 ms to put there, a transaction with its
    fsync, and 1 ms of processor. What `collab status` and each look of the listener ask of it: under 1 ms.

    ON A HUB AND TWO LISTENERS (2026-12-27, 19:05, a load of 4 to 6): the one that held a thousand stood at 36.3 MiB, the one that held none at 33.3; at the
    most 43.5 while they went, of the 57.2 that a listener may have, and 40.2 two minutes after the last. Forty seconds with the hub away took 0.23 s of
    processor beside 0.19, and `collab status` 0.14 s beside 0.11; the seven minutes from its return 7.0 s beside 4.1, so 1.7% of a processor beside 1.0. Of the
    thousand about 480 arrived in the five minutes that they live, the rest ran out. Twelve hours before, at a load of 7 to 8, the figures were the same within
    1.2 MiB and 0.03 s."""
    assert operations.MAX_QUEUED == 1_000 and operations.MAX_QUEUED_BYTES == 4 * 1024 * 1024
    box, began, cpu = operations.Outbox(tmp_path), time.monotonic(), time.process_time()
    _full(box)
    took, used = time.monotonic() - began, time.process_time() - cpu
    with pytest.raises(operations.Backpressure, match=r"1000 request\(s\).*Nothing was dropped"):
        box.enqueue(_report())
    began = time.monotonic()
    figures = box.figures()                             # what `collab status`, the dashboard and each beat of the listener ask
    asked = time.monotonic() - began
    began = time.monotonic()
    due = box.due()
    looked = time.monotonic() - began
    size = os.path.getsize(box.path)
    print(f"\nFIGURES filled in {took:.1f} s, {used:.2f} of processor; file {size / 1024:.0f} KiB; figures {asked * 1000:.1f} ms; due {looked * 1000:.1f} ms")
    assert figures["queued"] == 1_000 and figures["full"] and len(due) == 32
    assert size < 2 * 1024 * 1024 and asked < 1 and looked < 1 and used < 30


def test_what_waited_longer_than_it_lives_is_expired_and_said_and_not_sent(tmp_path):
    """After a cut of an hour none of a thousand ordinary requests reaches the hub: each lived for five minutes. NOT SILENTLY."""
    box, asked = operations.Outbox(tmp_path), []
    long_ago = time.time() - 3_000
    for _ in range(40):
        box.enqueue(_report(), now=long_ago)
    lives = _report(ttl_seconds=schema.TTL_MAX)
    box.enqueue(lives, now=long_ago)
    hub = SimpleNamespace(submit_op=lambda op: asked.append(op["op_id"]) or {"operation": {"op_id": op["op_id"]}, "replayed": False}, served_by=None)
    while due := box.due():
        for one in due:
            operations.send(box, one, hub, background=True)
    assert asked == [lives["op_id"]], "the one that asked for an hour"
    (untold,) = box.untold()
    line = operations.describe_untold(untold)
    assert "40 of your requests ran out" in line and "40 goal.progress" in line and "40 were not run" in line and "may or may not" not in line
    box.told(untold["op_id"])
    assert box.untold() == [] and box.figures()["not_run"] == []


@pytest.mark.parametrize("many, lines", [(3, 3), (4, 1), (operations.MAX_QUEUED, 1)])
def test_a_full_outbox_that_runs_out_is_one_line_and_not_a_thousand_turns(tmp_path, many, lines):
    """EACH LINE THAT THE WAKE TYPES IS A TURN of the agent's, one every fifteen seconds at the most: four hours of them after a cut. Those that
    may have run are named, since making one of them anew does it twice."""
    box, long_ago = operations.Outbox(tmp_path), time.time() - 400
    ids = [box.enqueue(_report(), now=long_ago)["op"]["op_id"] for _ in range(many)]
    box.unanswered(ids[-1], now=long_ago)
    for one in ids:
        operations.send(box, one, None, background=True)
    untold = box.untold()
    said = [operations.describe_untold(row) for row in untold]
    assert len(said) == lines and all(one.startswith("Collab request: ") and "\n" not in one and len(one) < 1_000 for one in said)
    assert sum("may or may not have run" in one and ids[-1] in one for one in said) == 1
    if lines == 1:
        assert f"{many} of your requests" in said[0] and f"{many - 1} were not run" in said[0]
    for row in untold:
        box.told(row["op_id"])
    assert box.untold() == []


def test_the_hubs_own_pace_decides_how_many_arrive(live_server, tmp_path):
    """24 requests and 96 reports a minute of one participant, by the hub's own counters: what is over it waits, is not lost,
    and does not count as an attempt."""
    world = World(live_server, tmp_path / "cal")
    goal, box = world.goal("one"), operations.Outbox(world.profile.dir)
    for _ in range(130):
        box.enqueue(_report(goal))
    states = []
    with HubClient(world.live["base"], "cal-token") as hub:
        for _ in range(8):
            for one in box.due():
                done = operations.send(box, one, hub, background=True)
                states.append(done["state"])
                if done.get("reason") == "deferred":
                    break
    assert states.count("recorded") == 96, states.count("recorded")
    figures = box.figures()
    assert figures["queued"] == 34 and figures["deferred_until"] and figures["not_run"] == []


def test_a_member_whose_hub_keeps_no_more_is_told_to_wait_and_loses_nothing(live_server, tmp_path, monkeypatch):
    """TWENTY FULL OUTBOXES FILL THE HUB'S LEDGER of 20,000 live requests. The twenty-first member's wait, and it says until when;
    the ledger lets the oldest go as they end, and they are taken then."""
    world = World(live_server, tmp_path / "cal")
    goal, box, op = world.goal("one"), operations.Outbox(world.profile.dir), None
    monkeypatch.setattr(hub_store, "MAX_OPERATIONS", 4)
    op = _report(goal)
    box.enqueue(op)
    with HubClient(world.live["base"], "cal-token") as hub:
        with pytest.raises(OpDeferred, match="as many live operations as it keeps"):
            hub.submit_op(op)
        said = operations.send(box, op["op_id"], hub)
        assert (said["state"], said["reason"]) == ("queued", "deferred") and said["retry_after"] == 60
        for _ in range(operations.MAX_QUEUED - 1):
            box.enqueue(_report(goal))
        with pytest.raises(operations.Backpressure, match="the hub asked to wait until"):
            box.enqueue(_report(goal))
        monkeypatch.setattr(hub_store, "MAX_OPERATIONS", 20_000)
        with box._db() as db:
            db.execute("UPDATE ops SET next_at=0, deferred_until=0")
        assert operations.send(box, op["op_id"], hub)["state"] == "recorded"


def test_collab_2_5_goes_on_with_a_thousand(tmp_path, released):  # noqa: F811
    """A person takes a session back to 2.5.0, whose own bound was 256. RUN BY THE RELEASED CODE: it reads them, sends them, says
    that it is full, and takes new ones as soon as it is under its own number."""
    box = _full(operations.Outbox(tmp_path))
    old = Older(released("v2.5.0"), tmp_path / "older")
    try:
        old("from collab.client import operations")
        old(f"box = operations.Outbox(Path({str(tmp_path)!r}))")
        assert old("operations.MAX_QUEUED") == 256
        assert old("(box.figures()['queued'], box.figures()['full'], len(box.due()))") == [1000, True, 32]
        new = _report()
        old(f"def add():\n    try:\n        box.enqueue({new!r}); return 'queued'\n    except operations.Backpressure as full:\n        return str(full)")
        assert "1000 request(s)" in old("add()") and "Nothing was dropped" in old("add()")
        old("class Hub:\n    served_by = None\n    def submit_op(self, op):\n        return {'operation': {'op_id': op['op_id']}, 'replayed': False}")
        old("def drain(n):\n    for one in box.due(limit=n):\n        operations.send(box, one, Hub(), background=True)\n    return box.figures()['queued']")
        assert old("drain(745)") == 255
        assert old("add()") == "queued"
    finally:
        old.close()
    assert box.figures()["queued"] == 256, "and this one goes on with what that one left"
