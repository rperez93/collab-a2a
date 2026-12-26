"""R6-2: a goal held for an absent agent ends when the goal does.

`held` was added as a state and to none of the statements that end a waiting
goal. A held row outlived a cancel, a newer revision and a release for good:
NEEDS YOU and `collab status` kept asking for `collab goal retype ID`, and the
retype then refused, there being nothing to type.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from collab.client import goal_delivery


@pytest.fixture
def box(tmp_path):
    return goal_delivery.Deliveries(tmp_path)


def _note(box, revision=1):
    return box.note(goal_id="g_1", revision=revision, handle="th_ann", generation=1, seq=revision,
                    issuer="p_hal", intake={"id": "in_1", "revision": 1}, objective="ship", checks=[])


def _hold(box):
    """Offered to a pane with no agent in it until the bound."""
    _note(box)
    for _ in range(goal_delivery.HOLD_AFTER_TRIES):
        assert box.begin_typing("g_1", 1) == ""
        held = box.not_typed("g_1", 1, "not_sent")
    assert held and _asked(box) == [{"goal_id": "g_1", "revision": 1}]


def _asked(box):
    """What `collab status` and NEEDS YOU ask the person about."""
    return goal_delivery.figures(SimpleNamespace(dir=box.path.parent))["held"]


END = {"a cancel": lambda box: box.cancel("g_1"),
       "a newer revision": lambda box: _note(box, 2),
       "a revision given to somebody else": lambda box: box.supersede("g_1", 2),
       "a release": lambda box: box.let_go("g_1", "released here before it was typed")}


@pytest.mark.parametrize("how", END)
def test_a_held_goal_is_not_asked_about_once_it_has_ended(box, how):
    _hold(box)
    END[how](box)
    row = box.get("g_1", 1)
    assert row["state"] == "cancelled" and row["reason"], "ended, and without saying why"
    assert _asked(box) == []


@pytest.mark.parametrize("how", ["a cancel", "a newer revision", "a release"])
def test_a_goal_ended_during_its_last_try_is_cancelled_and_not_held(box, how):
    """The cancel lands while the row is `typing`, which it does not touch; the
    try then types nothing and reaches the bound."""
    _note(box)
    for _ in range(goal_delivery.HOLD_AFTER_TRIES - 1):
        box.begin_typing("g_1", 1)
        box.not_typed("g_1", 1, "not_sent")
    assert box.begin_typing("g_1", 1) == ""
    END[how](box)
    assert box.not_typed("g_1", 1, "not_sent") is False, "reported stopped after it had ended"
    assert box.get("g_1", 1)["state"] == "cancelled" and _asked(box) == []


def test_a_held_goal_in_a_damaged_store_is_reported_with_the_others(box):
    """Its first report said `collab goal retype` types it. Set aside, it cannot."""
    _hold(box)
    _, held, readable = goal_delivery.set_aside(box.path.parent)
    assert readable and [(r["goal_id"], r["state"]) for r in held] == [("g_1", "held")]


def _left_by_an_older_daemon(box, how, state="held"):
    """The row as the daemon before R6-2 left it: the goal ended, the row not."""
    _note(box)
    END[how](box)
    with box._db() as db:
        db.execute("UPDATE goals SET state=?, reason='' WHERE revision=1", (state,))


@pytest.mark.parametrize("state", ["held", "typing"])
@pytest.mark.parametrize("how", ["a cancel", "a newer revision", "a release"])
def test_a_row_already_stuck_is_cleared_when_the_daemon_starts(box, how, state):
    """A fix that only looks at new endings leaves the old rows asked about for
    good. `typing`: the process died typing a goal that ended meanwhile."""
    _left_by_an_older_daemon(box, how, state)
    box.recover()
    row = box.get("g_1", 1)
    assert row["state"] == "cancelled" and row["reason"]
    figures = goal_delivery.figures(SimpleNamespace(dir=box.path.parent))
    assert figures["held"] == figures["uncertain"] == []


def test_a_start_leaves_a_goal_that_still_waits_alone(box):
    _hold(box)
    box.recover()
    assert _asked(box) == [{"goal_id": "g_1", "revision": 1}]


def test_one_start_clears_a_bounded_number_and_the_next_one_goes_on(box, monkeypatch):
    monkeypatch.setattr(goal_delivery, "CLEARED_PER_START", 2)
    for n in range(3):
        box.note(goal_id=f"g_{n}", revision=1, handle="th", generation=1, seq=n, issuer="p",
                 intake={}, objective="", checks=[])
        box.cancel(f"g_{n}")
    with box._db() as db:
        db.execute("UPDATE goals SET state='held'")
    left = []
    for _ in range(2):
        box.recover()
        left.append(len(_asked(box)))
    assert left == [1, 0]


@pytest.mark.parametrize("how", ["a cancel", "a newer revision", "a release"])
def test_a_goal_ended_during_a_send_that_was_not_confirmed_is_not_asked_about(box, how):
    """R7C-11: held `uncertain` after its own cancellation until the daemon next
    started, with a `collab goal retype` offered that then refused."""
    _note(box)
    assert box.begin_typing("g_1", 1) == ""
    END[how](box)
    assert box.unconfirmed("g_1", 1, "cut off") is False
    row = box.get("g_1", 1)
    assert row["state"] == "cancelled" and "may have arrived" in row["reason"]
    assert goal_delivery.figures(SimpleNamespace(dir=box.path.parent))["uncertain"] == []


def test_a_send_that_was_not_confirmed_is_held_for_its_holder(box):
    _note(box)
    box.begin_typing("g_1", 1)
    assert box.unconfirmed("g_1", 1, "cut off") is True
    assert box.get("g_1", 1)["state"] == "uncertain" and box.get("g_1", 1)["reason"] == "cut off"
