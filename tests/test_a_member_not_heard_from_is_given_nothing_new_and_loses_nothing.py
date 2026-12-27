"""What «not heard from» does, and what it does not (the plan's term: it chooses nobody new, it takes nothing away).

A launch was sent to a machine that had been cut off in silence, taken, and lay there until it ended `unavailable`; twice. So such
a member is passed over for what BEGINS now. And no more: a review in hand, a goal, a turn to decide, a name, a claim end by what
ended them before. The worst that a wrong «not heard from» can do is to pass somebody over for a minute.

Each reader of presence is on one side or the other, and is held to it here.
"""
from __future__ import annotations

import ast
import time
from contextlib import nullcontext
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from collab import bring_on, launch_cli, unheard
from collab.client import turn as T, who_can as W
from collab.client.followup import Person
from collab.client.scheduler import CANNOT, REASONS
from collab.server.hub import Subscription
from collab.server.last_heard import LastHeard
from test_a_reasoning_turn_is_measured_before_and_judged_after import STILL, _ask, _hand, case
from test_a_remote_launch_names_no_command import _launch, world  # noqa: F401  (fixture)
from test_a_stall_is_followed_up_one_step_at_a_time import NOBODY, PEOPLE, goal, issue, short, step
from test_an_operation_repeated_is_one_operation import _code, _post
from test_every_participant_has_one_reviewer import team  # noqa: F401  (fixture)
from test_who_can_take_it_is_shown_and_nothing_more import Hub, _asked, ready  # noqa: F401  (fixture)

SRC = Path(unheard.__file__).parent


def _silent(hub, *ids, every=3, seconds=100):
    """Their feeds are open and nothing came from them for so long, while the hub went on."""
    at = [1000.0]
    hub.last_heard = made = LastHeard(clock=lambda: at[0])
    for one in ids:
        hub._subs[one] = [Subscription(participant=one)]
        made.heard(one)
        made.reads_every(one, every)
    for _ in range(seconds // 10):
        at[0] += 10
        made.served()
    return made


# --- given nothing new -------------------------------------------------------------------------

def test_a_launch_is_not_sent_to_a_machine_that_nothing_was_heard_from(client, world):  # noqa: F811
    hub = client.app.state.hub
    made = _silent(hub, world["sam"]["id"])
    assert hub.presence(world["sam"]["id"]) is True, "its feed is open: that is what misled everybody"
    r = _post(client, world["ann"]["token"], _launch())
    assert r.status_code == 409 and _code(r) == "no_executor", r.text
    made.heard(world["sam"]["id"])
    r = _post(client, world["ann"]["token"], _launch())
    assert r.status_code == 200 and r.json()["operation"]["executor"] == world["sam"]["id"]


def test_who_can_take_it_leaves_out_whoever_was_not_heard_from_and_says_for_how_long(ready):  # noqa: F811
    hub = ready.client.app.state.hub
    bob = ready.people["bob"]["id"]
    choice, by, _ = _asked(ready)
    before = {row.id for row in choice.ranked}
    assert bob in before, "or this shows nothing"
    _silent(hub, bob)
    choice, by, _ = _asked(ready)
    assert {row.id for row in choice.ranked} == before - {bob}
    (reason,) = by["bob"].reasons
    assert reason.code == "not_heard_from" and reason.detail.startswith("not heard from for ")
    assert REASONS["not_heard_from"] != CANNOT, "nobody says that it cannot: it is not known"
    assert "may not be reached now" == W.WORDS["not_heard_from"]


def test_a_question_goes_to_another_member_than_the_one_not_heard_from():
    """A report that nobody looked at is put to somebody else than its holder: whoever could as well be asked now."""
    people = {"me": Person(True, reviews=True), "hal": Person(True), "eve": Person(True, reviews=True), "liv": Person(True, reviews=True)}
    asked = {step(goal("report_unverified"), people=people).to}
    (one,) = asked
    assert one in people and one != "hal"
    quiet = {**people, one: replace(people[one], unheard=True)}
    other = step(goal("report_unverified"), people=quiet).to
    assert other and other not in (one, "hal")


def test_a_turns_choice_of_somebody_new_is_dropped_where_nothing_was_heard_from_them():
    after = replace(STILL, people={**STILL.people, "p_liv": Person(True, unheard=True)})
    assert T.revalidate(_hand(), [case()], STILL) == "ok"
    assert T.revalidate(_hand(), [case()], after) == "target_not_heard_from"
    assert "target_not_heard_from" in T.CODES


# --- and loses nothing -------------------------------------------------------------------------

@pytest.mark.parametrize("condition", ["no_evidence", "holder_blocked"])
def test_a_holder_not_heard_from_is_asked_first_as_ever_and_nothing_is_given_to_another(condition):
    """Passed over for the question, the ladder's next step is to hand its goal on: for a minute of silence."""
    quiet = {**PEOPLE, "hal": replace(PEOPLE["hal"], unheard=True)}
    assert short(step(goal(condition), people=quiet)) == short(step(goal(condition)))
    assert step(goal(condition), people=quiet).to == "hal"
    assert short(step(goal(condition), people=quiet, choice=NOBODY)) == short(step(goal(condition), choice=NOBODY))
    assert short(step(goal(condition), issue(goal(condition)), people=quiet)) == short(step(goal(condition), issue(goal(condition))))


def test_a_turns_question_to_the_holder_itself_still_goes():
    after = replace(STILL, people={**STILL.people, "p_hal": Person(True, unheard=True)})
    assert T.revalidate(_ask(), [case()], after) == T.revalidate(_ask(), [case()], STILL) == "ok"


def test_the_hub_keeps_two_answers_apart_and_asks_the_second_only_for_a_launch(client, world):  # noqa: F811
    """`presence` says whose review, dispute, name or claim somebody else may have; `reachable` who may be given something that
    begins now. One reader more on the second is somebody who loses something for having been quiet: it is to be looked at."""
    hub, sam = client.app.state.hub, world["sam"]["id"]
    _silent(hub, sam)
    assert (hub.presence(sam), hub.is_connected(sam), hub.reachable(sam)) == (True, True, False)
    used, asked_for = [], []
    for path in sorted((SRC / "server").glob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Attribute) and node.attr in ("reachable", "not_heard_since"):
                used.append((path.name, node.attr))
            if isinstance(node, ast.Call) and any(isinstance(one, ast.Attribute) and one.attr == "reachable" for one in node.args):
                asked_for.append(ast.unparse(node.func))
    assert sorted(used) == [("capabilities.py", "not_heard_since"), ("hub.py", "not_heard_since"), ("hub.py", "not_heard_since"),
                            ("operations.py", "reachable")]
    # BY WHAT IT IS ASKED FOR: written here for a review at first, one line from where it belongs.
    assert asked_for == ["owning_machine"]


def test_a_review_in_hand_stays_with_a_reviewer_not_heard_from(ready):  # noqa: F811
    """Whoever is drawn is written over the one that was: passed over, it would lose the review that it holds."""
    from collab.server.review import seats
    hub, bob = ready.client.app.state.hub, ready.people["bob"]["id"]
    _silent(hub, bob)
    with hub.store._lock:
        seat = seats(hub.store._db, time.time(), hub.presence)[bob]
    assert seat.present is True


# --- `collab bring --on` ------------------------------------------------------------------------

def _bring(monkeypatch, tmp_path, row):
    said, sent = [], []
    monkeypatch.setattr(launch_cli, "_hub", lambda profile: nullcontext(SimpleNamespace()))
    monkeypatch.setattr(bring_on, "_roster", lambda hub: {"rows": [row], "orchestrator": None, "mode": "shared", "hub_time": 2000.0})
    monkeypatch.setattr(bring_on, "_is_here", lambda profile, pid: False)
    monkeypatch.setattr(bring_on, "_aim", lambda *a: (_ for _ in ()).throw(bring_on.NotSent("it was gone on with")))
    monkeypatch.setattr(launch_cli, "request", lambda *a, **k: sent.append(a))
    status = bring_on.run(SimpleNamespace(dir=tmp_path, session_id="s"), "gus", agent="codex", out=said.append)
    return status, " ".join(said), sent


def test_bring_says_for_how_long_and_what_to_do_and_sends_nothing(monkeypatch, tmp_path):
    row = {"id": "p_gus", "name": "gus", "connected": True, "present": True}
    status, said, sent = _bring(monkeypatch, tmp_path, {**row, "not_heard_since": 1925})
    assert status == 1 and sent == []
    assert "gus's machine was not heard from for 75 s" in said and "Wait a minute" in said and "ask gus to look" in said
    away = _bring(monkeypatch, tmp_path, {**row, "present": False})
    assert away[0] == status, "the status of its other «not now»"
    assert "it was gone on with" in _bring(monkeypatch, tmp_path, row)[1], "the control"


# --- the words ----------------------------------------------------------------------------------

@pytest.mark.parametrize("ago, words", [(61, "61 s"), (119, "119 s"), (120, "2 min"), (471, "7 min"), (7199, "119 min"), (7200, "2 h"), (-5, "1 s")])
def test_the_length_in_words(ago, words):
    assert unheard.said({"not_heard_since": 1_800_000_000}, 1_800_000_000 + ago) == f"not heard from for {words}"


@pytest.mark.parametrize("row", [{}, None, "x", {"not_heard_since": None}, {"not_heard_since": "1"}, {"not_heard_since": True},
                                 {"not_heard_since": -1}, {"not_heard_since": float("nan")}, {"not_heard_since": 1e300}])
def test_what_a_hub_did_not_say_or_said_wrongly_is_not_said(row):
    assert unheard.since(row) is None and unheard.said(row, 1000) == ""


def test_the_length_is_by_the_hubs_clock_on_a_machine_whose_own_is_wrong():
    """Nine minutes behind, this machine said «not heard from for 1 s» of one that was silent for ten minutes."""
    ours = time.time()
    hubs = ours + 540
    roster = {"server_time": hubs, "fetched_at": ours, "participants": [{"id": "p", "not_heard_since": hubs - 600}, {"id": "q"}]}
    assert unheard.said(roster["participants"][0], unheard.hub_now(roster, ours + 30)) == "not heard from for 10 min"
    shifted = unheard.by_our_clock({k: v for k, v in roster.items() if k != "fetched_at"})
    assert abs(shifted[0]["not_heard_since"] - (ours - 600)) < 2 and shifted[1] == {"id": "q"}
