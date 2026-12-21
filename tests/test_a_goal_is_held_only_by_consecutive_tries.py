"""R6-3: the hold bound counts tries made one after another, and a retype starts over.

It counted from the first failed try ever and forgot nothing. After a hold,
`collab goal retype` bought exactly one attempt: a single «not now» – somebody
reading in copy mode – held the goal again, «not typed 41 time(s)». And one
«not now», a 20-minute gap in which nothing was tried, and a second one held a
goal after two tries, reported to the session as an absent agent.
"""
from __future__ import annotations

import sqlite3
from types import SimpleNamespace

import pytest

from collab import wake
from collab.client import goal_delivery
from test_a_goal_arrives_once_without_approval import (  # noqa: F401  (fixtures)
    _goal, _noted, _turn, agent, daemon, profile)

T0 = 1_000_000.0


@pytest.fixture
def box(tmp_path):
    box = goal_delivery.Deliveries(tmp_path)
    box.note(goal_id="g_1", revision=1, handle="th_ann", generation=1, seq=1, issuer="p_hal",
             intake={"id": "in_1", "revision": 1}, objective="ship", checks=[])
    return box


def _try(box, at, outcome="not_now", **kw):
    assert box.begin_typing("g_1", 1) == ""
    return box.not_typed("g_1", 1, outcome, now=at, **kw)


def _hold(box, at=T0):
    tries = 0
    while not _try(box, at + tries * 15):
        tries += 1
        assert tries < goal_delivery.HOLD_AFTER_TRIES, "never held"
    assert tries + 1 == goal_delivery.HOLD_AFTER_TRIES
    return at + tries * 15


def test_a_retype_begins_a_fresh_count(box):
    last = _hold(box)
    goal_delivery.retype(SimpleNamespace(dir=box.path.parent), "g_1")
    assert not _try(box, last + 20), "one «not now» after the retype held it again"
    assert "not sent" in box.get("g_1", 1)["reason"]
    # And the bound is whole again, not gone.
    assert sum(1 for n in range(1, goal_delivery.HOLD_AFTER_TRIES - 1)
               if _try(box, last + 20 + n * 15)) == 0
    assert _try(box, last + 20 + goal_delivery.HOLD_AFTER_TRIES * 15)


def test_time_in_which_nothing_was_tried_does_not_count(box):
    assert not _try(box, T0)
    assert not _try(box, T0 + 20 * 60), "held after two tries with a pause between them"
    after = T0 + 20 * 60 + 15
    assert not _try(box, after), "the time before the gap came back"


def test_a_long_count_does_not_survive_a_gap(box):
    for n in range(goal_delivery.HOLD_AFTER_TRIES - 1):
        assert not _try(box, T0 + n * 15)
    assert not _try(box, T0 + 24 * 3600), "yesterday's tries and one today"


def test_the_wakes_own_backoff_is_not_a_gap(box):
    """A pane that is gone fails the wake, which then waits 2, 4, 6… minutes, up
    to 30. Read as gaps, those waits would restart the count at every try and
    the goal would never be held – the fault the bound is there to end."""
    at, tries = T0, 1
    pause = wake.RETRY_PAUSE
    while not _try(box, at, "not_sent", pause=pause):
        at += pause + 18                       # the 15 s floor and a beat
        pause += wake.RETRY_PAUSE
        tries += 1
        assert tries < 10, "backed off for ever and never held"
    assert at - T0 >= goal_delivery.HOLD_AFTER_SECONDS

    longest = wake.RETRY_PAUSE * wake.BACKOFF_STEPS
    goal_delivery.retype(SimpleNamespace(dir=box.path.parent), "g_1")
    assert not _try(box, at, "not_sent", pause=longest)
    assert _try(box, at + longest + 18, "not_sent", pause=longest)


@pytest.mark.asyncio
async def test_the_daemon_says_how_long_its_wake_is_backing_off(daemon, monkeypatch):
    """The store cannot know it; the daemon reads it from its own waker."""
    import time
    daemon.waker.now = time.time

    async def pane_gone(batch, reminder):
        daemon.waker.failed(batch)
        daemon._wake_outcome = "not_sent"

    daemon._wake = pane_gone
    await _noted(daemon, _goal(daemon))
    assert await _turn(daemon)
    with goal_delivery.Deliveries(daemon.profile.dir)._db() as db:
        due = db.execute("SELECT next_by FROM tries").fetchone()[0] - time.time()
    allowed = wake.RETRY_PAUSE + goal_delivery.TRY_SLACK_SECONDS
    assert allowed - 10 < due <= allowed


def test_a_store_from_before_keeps_its_goals_and_begins_the_count_again(box):
    with sqlite3.connect(box.path) as db:
        db.execute("DROP TABLE tries")
        db.execute("CREATE TABLE tries (goal_id TEXT NOT NULL, revision INTEGER NOT NULL,"
                   " count INTEGER NOT NULL, first_at REAL NOT NULL, PRIMARY KEY (goal_id, revision))")
        db.execute("INSERT INTO tries VALUES ('g_1', 1, 39, ?)", (T0 - 900,))
    assert not _try(box, T0) and box.get("g_1", 1)["state"] == "pending"
