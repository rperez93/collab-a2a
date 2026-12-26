"""What the daemon says of a goal reaches its issuer though the outbox was full.

«It cannot be typed here», «refused, the thread was replaced», «held here», «typed»:
each is said once, by the daemon, at the moment it is so. With the outbox full
that once was lost, and nobody was there to say it again (R8C-4 closed this for
a damaged store's goals alone).
"""
from __future__ import annotations

import pytest

from collab import wake
from collab.client import goal_delivery, operations
from collab.client.daemon_files import DaemonPaths
from whole_daemon import World, until
from test_a_goal_arrives_once_without_approval import profile  # noqa: F401  (fixture)
from test_a_goal_store_that_stays_shut_is_not_silent import _said, _stage


@pytest.fixture
def outbox(profile, monkeypatch):
    """`outbox.full(True)`: no room. Nothing is sent; what is queued stays."""
    monkeypatch.setattr(operations, "_first_attempt", lambda *a: {"state": "queued"})
    box, room = operations.Outbox(profile.dir), operations.MAX_QUEUED
    box.full = lambda yes: monkeypatch.setattr(operations, "MAX_QUEUED", 0 if yes else room)

    def queued():
        with box._db() as db:
            import json
            ops = [json.loads(r[0]) for r in db.execute("SELECT op FROM ops ORDER BY rowid")]
        return [(op["body"]["goal_id"], op["body"]["stage"]) for op in ops]

    box.queued = queued
    return box


@pytest.mark.parametrize("say, stage", [
    (lambda p: goal_delivery.report_unsupported(p, "g_1", 1), "stopped"),
    (lambda p: goal_delivery.report_other_thread(p, "g_1", 1), "stopped"),
    (lambda p: goal_delivery.ack_stored(p, "g_1", 1), "stored"),
    (lambda p: goal_delivery.acknowledge(p, {"goal_id": "g_1", "revision": 1}), "submitted")])
def test_a_report_with_no_room_is_made_when_there_is_some(profile, outbox, say, stage):
    outbox.full(True)
    say(profile)
    assert goal_delivery.pay_owed(profile) == 0 and outbox.queued() == []
    outbox.full(False)
    assert goal_delivery.pay_owed(profile) == 1 and outbox.queued() == [("g_1", stage)]
    assert goal_delivery.pay_owed(profile) == 0, "made twice"


def test_only_the_last_thing_said_of_a_goal_is_owed(profile, outbox):
    """Its reports are its state: «stored» after «typed» would take it back."""
    outbox.full(True)
    goal_delivery.ack_stored(profile, "g_1", 1)
    goal_delivery.acknowledge(profile, {"goal_id": "g_1", "revision": 1})
    goal_delivery.ack_stored(profile, "g_2", 1)
    outbox.full(False)
    goal_delivery.report_unsupported(profile, "g_2", 1)            # taken: «stored» is history
    goal_delivery.pay_owed(profile)
    assert outbox.queued() == [("g_2", "stopped"), ("g_1", "submitted")]


def test_what_is_owed_is_bounded_and_the_oldest_goes(profile, outbox, monkeypatch):
    monkeypatch.setattr(operations, "MAX_OWED", 3)
    outbox.full(True)
    for n in range(6):
        goal_delivery.report_unsupported(profile, f"g_{n}", 1)
    assert [subject for subject, *_ in outbox.owed()] == ["g_3", "g_4", "g_5"]


def test_the_issuer_hears_of_it_once_the_outbox_has_room(live_server, tmp_path, monkeypatch):
    """A whole daemon: its agent only listens, so the goal cannot be typed."""
    world, room = World(live_server, tmp_path / "cal"), operations.MAX_QUEUED
    wake.write_config(DaemonPaths(world.profile.dir).root, wake.WakeConfig(command=[
        "/usr/bin/collab", "wake", "deliver", "--to", "listen", "--target", wake.LISTEN_TARGET]))

    def meanwhile(daemon):
        monkeypatch.setattr(operations, "MAX_QUEUED", 0)
        goal = world.goal("one")
        until(lambda: operations.Outbox(world.profile.dir).owed(), "the report owed")
        assert _said(world, goal) == []
        monkeypatch.setattr(operations, "MAX_QUEUED", room)
        until(lambda: _stage(world, goal) == "stopped", "the issuer told", 20)
        assert _said(world, goal) == [goal_delivery.UNSUPPORTED]

    world.run(meanwhile)
