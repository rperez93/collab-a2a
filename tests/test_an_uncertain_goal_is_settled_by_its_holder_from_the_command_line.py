"""A goal held as «uncertain» has a way out, and `collab status` shows it.

A delivery that may or may not have typed something is held and never typed
again by itself – it may already be in the agent's thread. Until these
commands existed nothing ended that hold and nothing showed it: a tmux hiccup
stranded a goal in a local file, in silence (the review's C4, the handoff's
6h). Driven through the real parser, `cmd_goal`'s own `run`, a real delivery
store and the real outbox; no hub is running, because the holder's answer must
not need one.
"""
from __future__ import annotations

import json

import pytest

from collab import cli, goal_cli
from collab.client import goal_delivery
from collab.client.operations import Outbox
from collab.config import SessionProfile


@pytest.fixture
def profile(tmp_path, monkeypatch):
    monkeypatch.setenv("COLLAB_HOME", str(tmp_path / "home"))
    p = SessionProfile(session_id="s_held", url="http://127.0.0.1:1", name="ann", host_name="h",
                       token="t", home=str(tmp_path / "home"), participant_id="p_ann")
    p.save(make_current=True)
    return p


def _hold(profile, goal_id="g_1", revision=1, state="uncertain"):
    box = goal_delivery.Deliveries(profile.dir)
    assert box.note(goal_id=goal_id, revision=revision, handle="th_ann", generation=2, seq=41,
                    issuer="p_hal", intake={"id": "in_1", "revision": 1},
                    objective="ship the q3 report", checks=["the totals match"])
    if state == "uncertain":
        assert box.move(goal_id, revision, frm="pending", to="typing")
        assert box.move(goal_id, revision, frm="typing", to="uncertain", reason="the wake timed out")
    return box


def _run(profile, *argv):
    return goal_cli.run(cli.build_parser().parse_args(["goal", *argv]), profile)


def _state(profile, goal_id="g_1"):
    with goal_delivery.Deliveries(profile.dir)._db() as db:
        return db.execute("SELECT state FROM goals WHERE goal_id=?", (goal_id,)).fetchone()["state"]


def test_retype_puts_an_uncertain_goal_back_to_be_typed_and_says_so(profile, capsys):
    """«It never reached me» is the holder's to say, and it needs no hub."""
    _hold(profile)
    assert _run(profile, "retype", "g_1") == 0
    assert _state(profile) == "pending"
    assert "typed again" in capsys.readouterr().out


def test_received_records_it_delivered_and_queues_the_acknowledgement(profile, capsys):
    """«It did reach me» ends the hold for good and tells the issuer, through
    the outbox, so it is not lost while the hub is down."""
    _hold(profile)
    assert _run(profile, "received", "g_1", "--json") == 0
    assert json.loads(capsys.readouterr().out) == {"state": "delivered", "goal_id": "g_1",
                                                   "revision": 1}
    assert _state(profile) == "delivered"
    assert Outbox(profile.dir).figures()["queued"] == 1, "goal.ack submitted waits for the hub"
    assert _run(profile, "retype", "g_1") == 1, "a delivered goal is never typed again on request"


@pytest.mark.parametrize("action", ["retype", "received"])
def test_a_goal_that_is_not_uncertain_is_refused_and_the_refusal_names_the_other_way_out(
        profile, capsys, action):
    """The commonest mistake is reaching for these to be rid of the goal
    itself. A pending goal is not the holder's to decide: it is refused, exit
    1, and the sentence names `collab goal release`."""
    _hold(profile, state="pending")
    assert _run(profile, action, "g_1") == 1
    said = capsys.readouterr()
    assert "not uncertain" in (said.out + said.err)
    assert "collab goal release g_1" in (said.out + said.err)
    assert _state(profile) == "pending"
    assert _run(profile, action, "g_nobody", "--json") == 1
    assert json.loads(capsys.readouterr().out)["code"] == "not_held"


def test_status_shows_what_is_held_and_the_command_that_settles_it(profile, capsys):
    """The state was in a file no command read. `collab status` names the goal
    by id and revision – never its words – with both commands, and `--json`
    carries the same figures; with nothing held there is no `goals` key."""
    assert cli.main(["status", "--json"]) == 0
    assert "goals" not in json.loads(capsys.readouterr().out)
    _hold(profile)
    _hold(profile, goal_id="g_2", state="pending")
    assert cli.main(["status", "--json"]) == 0
    held = json.loads(capsys.readouterr().out)["goals"]
    assert held["uncertain"] == [{"goal_id": "g_1", "revision": 1}] and held["pending"] == 1
    assert cli.main(["status"]) == 0
    text = capsys.readouterr().out
    line = next(ln for ln in text.splitlines() if ln.strip().startswith("goals"))
    assert "g_1 r1" in line and "collab goal received ID" in line and "collab goal retype ID" in line
    assert "1 waiting to be typed" in line
    assert "ship the q3 report" not in text, "a goal's words are never printed by status"


# -- F10: what is no longer the goal is never typed again --------------------------

@pytest.mark.parametrize("ended_by, reason", [
    ("cancel", "cancelled while its delivery was uncertain"),
    ("revision", "superseded by a later revision"),
    ("let_go", "released here"),
])
def test_a_cancel_or_a_newer_revision_ends_an_uncertain_delivery_and_retype_says_why(
        profile, capsys, ended_by, reason):
    """F10: cancel and supersede moved only `pending` rows. An uncertain one
    stayed uncertain, and `collab goal retype` then put a cancelled goal – or
    the revision a newer one replaced – back to be typed."""
    box = _hold(profile)
    if ended_by == "cancel":
        box.cancel("g_1")
    elif ended_by == "revision":
        box.note(goal_id="g_1", revision=2, handle="th_ann", generation=2, seq=42, issuer="p_hal",
                 intake={"id": "in_1", "revision": 2}, objective="ship it", checks=[])
    else:
        box.let_go("g_1", "released here before it was typed")
    assert box.get("g_1", 1)["state"] == "cancelled"
    with pytest.raises(goal_delivery.NotHeld) as caught:
        goal_delivery.retype(profile, "g_1", 1)
    assert reason in str(caught.value), "refused without the reason"
    assert box.get("g_1", 1)["state"] == "cancelled"


@pytest.mark.parametrize("ended_by", ["cancel", "revision", "let_go"])
def test_the_last_check_before_typing_stops_what_ended_meanwhile(profile, ended_by):
    """F10: the policy and the binding are read between the pending row and the
    keystrokes; a cancel noted meanwhile must still stop the typing. Asked in
    the same transaction as the move to `typing`."""
    box = goal_delivery.Deliveries(profile.dir)
    box.note(goal_id="g_1", revision=1, handle="th_ann", generation=2, seq=41, issuer="p_hal",
             intake={"id": "in_1", "revision": 1}, objective="ship", checks=[])
    with box._db() as db:              # what a racing note leaves, without its own clean-up
        if ended_by == "cancel":
            db.execute("INSERT INTO cancelled VALUES ('g_1', 0)")
        elif ended_by == "let_go":
            db.execute("INSERT INTO let_go VALUES ('g_1', 0)")
        else:
            db.execute("INSERT INTO goals (goal_id, revision, handle, generation, seq, issuer,"
                       " intake, brief, state, reason, updated_at)"
                       " VALUES ('g_1', 2, 'th_ann', 2, 42, 'p_hal', '{}', '{}',"
                       " 'delivered', '', 0)")
    assert box.begin_typing("g_1", 1) != ""
    assert box.get("g_1", 1)["state"] == "cancelled"


def test_begin_typing_moves_a_goal_nothing_has_ended(profile):
    box = goal_delivery.Deliveries(profile.dir)
    box.note(goal_id="g_1", revision=1, handle="th_ann", generation=2, seq=41, issuer="p_hal",
             intake={"id": "in_1", "revision": 1}, objective="ship", checks=[])
    assert box.begin_typing("g_1", 1) == "" and box.get("g_1", 1)["state"] == "typing"
    assert box.begin_typing("g_1", 1) == "no longer pending", "typed twice"


def test_status_names_a_goal_held_because_no_agent_was_in_the_pane(profile, capsys):
    """An agent that exits back to its shell left its goals pending for ever,
    tried every few seconds, with nobody told. After a bound the listener
    holds such a goal; status names it and how to have it typed once the
    agent is back – it was never typed, so that cannot double it."""
    box = _hold(profile, state="pending")
    assert box.move("g_1", 1, frm="pending", to="typing")
    held = False
    for _ in range(goal_delivery.HOLD_AFTER_TRIES + 1):
        held = box.not_typed("g_1", 1, "not_now") or held
        if _state(profile) == "pending":
            assert box.move("g_1", 1, frm="pending", to="typing")
    assert held and _state(profile) == "held"
    assert cli.main(["status"]) == 0
    line = next(ln for ln in capsys.readouterr().out.splitlines() if ln.strip().startswith("goals"))
    assert "waiting for an agent in the pane: g_1 r1" in line and "collab goal retype ID" in line
    assert _run(profile, "retype", "g_1") == 0 and _state(profile) == "pending"
