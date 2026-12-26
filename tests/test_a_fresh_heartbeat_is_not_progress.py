"""R3.3, the client half: whether a goal is moving is read off promises and evidence, never off activity.

`client/checkpoints.classify` takes one goal as the hub serves it and says one
of seven things. The two the plan names: «a stalled task with a live process
is detected; a long test is not». The record is the hub's real one here, made
through the real routes, so the classifier is held to what is actually served
and not to a dict this file imagined.
"""
from __future__ import annotations

import time

import pytest

from collab import orchestration_schema as schema
from collab.client import checkpoints as cp

OPS = "/ext/collab/v1/ops"


def _h(token):
    return {"Collab-Protocol-Major": "2", "Collab-Version": "2.0.0", "Authorization": f"Bearer {token}"}


def _join(client, session, name):
    r = client.post("/ext/collab/v1/join", json={
        "protocol_major": 2, "version": "2.0.0", "invite": session["invite"], "name": name,
        "hello": {"machine_id": "m_00000000000000aa", "orchestration": 1}})
    assert r.status_code == 200, r.text
    return r.json()


@pytest.fixture()
def team(client, session, monkeypatch):
    from collab.server import policy
    monkeypatch.setattr(policy, "INTAKE_REQUIRED_FOR_COMMITTED_GOALS", False)
    session["store"].set_policy("shared", set_by="test")
    for limiter in session["app"].state.operation_budgets.values():
        monkeypatch.setattr(limiter, "allow", lambda key: True)
    return {n: _join(client, session, n) for n in ("ann", "bob", "cal")} | {"store": session["store"]}


def _op(kind, body, **extra):
    return {"op_id": schema.new_op_id(), "kind": kind, "session": "s_test", "body": body, **extra}


def _send(client, who, op):
    answer = client.post(OPS, headers=_h(who["token"]), json=op)
    assert answer.status_code == 200, answer.text
    return answer.json()["operation"]


def _goal(client, team):
    return _send(client, team["ann"], _op("goal.set", {"objective": "ship"},
                                          target={"participant": team["bob"]["id"]}))["goal_id"]


def _seen(client, team, goal):
    return client.get(f"/ext/collab/v1/goals/{goal}", headers=_h(team["cal"]["token"])).json()["goal"]


def _age(team, seconds, *tables):
    """Time passes on the hub's record: every time in the named tables moves back.
    A goal's own times are in three: a stall is counted from when its revision
    was committed and when evidence arrived, not from `updated_at`."""
    columns = {"goals": ("updated_at",), "goal_promises": ("due_at", "at"), "goal_reports": ("at",),
               "goal_revisions": ("created_at",), "goal_evidence_arrivals": ("at",)}
    if "goals" in tables:
        tables += ("goal_revisions", "goal_evidence_arrivals")
    with team["store"]._lock:
        for table in tables:
            for column in columns[table]:
                team["store"]._db.execute(f"UPDATE {table} SET {column} = {column} - ?", (seconds,))
        team["store"]._db.commit()


def test_a_stalled_goal_with_a_live_holder_is_detected(client, team):
    """THE case. The holder is connected, its heartbeat is fresh, its process
    is alive – and nothing has been reported for half an hour. A reviewer that
    read activity called this «working». `reachable=True` is all the
    classifier is told about the holder, and it does not make the goal move."""
    goal = _goal(client, team)
    fresh = cp.classify(_seen(client, team, goal), now=time.time(), reachable=True)
    assert fresh.kind == cp.PROGRESSING          # just set: inside the window
    _age(team, 30 * 60, "goals")
    stalled = cp.classify(_seen(client, team, goal), now=time.time(), reachable=True)
    assert (stalled.kind, stalled.condition) == (cp.STALLED, "no_evidence")
    assert stalled.kind in cp.NEEDS_A_LOOK
    schema.text(64)(stalled.condition, "condition")           # fits a finding's field
    assert schema._ID.match(stalled.condition)


def test_a_long_test_under_a_promise_is_left_alone_until_it_is_due(client, team):
    """The other half: the same half-hour of silence, but the holder said
    «tests, within the hour». Left alone – and the next look is AT the due
    time, so a long test costs no pass until then."""
    goal = _goal(client, team)
    _send(client, team["bob"], _op("checkpoint.promise", {
        "goal_id": goal, "revision": 1, "evidence_kind": "test", "due_in_seconds": 3600}))
    _age(team, 30 * 60, "goals", "goal_promises")
    now = time.time()
    got = cp.classify(_seen(client, team, goal), now=now, reachable=True)
    assert got.kind == cp.PROMISED and got.kind not in cp.NEEDS_A_LOOK
    assert 29 * 60 < got.until - now < 31 * 60
    assert cp.next_look(got, now=now, interval=60) == got.until
    # …and a holder that cannot even be reached is STILL left alone while the
    # promise runs: silence, with a promise pending, is what was promised.
    assert cp.classify(_seen(client, team, goal), now=now, reachable=False).kind == cp.PROMISED


def test_a_promise_past_its_time_starts_the_investigation_and_a_report_ends_it(client, team):
    goal = _goal(client, team)
    _send(client, team["bob"], _op("checkpoint.promise", {
        "goal_id": goal, "revision": 1, "evidence_kind": "test", "due_in_seconds": 30}))
    _age(team, 120, "goal_promises")
    late = cp.classify(_seen(client, team, goal), now=time.time(), reachable=True)
    assert (late.kind, late.condition) == (cp.OVERDUE, "promise_overdue.test")
    assert schema._ID.match(late.condition)
    _send(client, team["bob"], _op("goal.complete", {"goal_id": goal, "revision": 1,
                                                     "evidence": [{"id": "e1", "kind": "test"}]}))
    kept = cp.classify(_seen(client, team, goal), now=time.time(), reachable=True)
    assert kept.kind == cp.REPORTED


def test_saying_working_with_nothing_attached_does_not_reset_the_clock():
    """The fresh heartbeat in another field: a holder that posts «working»
    every few minutes moves `updated_at` and proves nothing. Where the hub
    says when EVIDENCE last arrived, only that and the revision's own start
    are counted."""
    chatty = {"state": "active", "holder": "p_b", "stage": "working",
              "updated_at": 9_990.0,            # it said «working» ten seconds ago
              "revision_at": 1_000.0, "evidence_at": None}
    assert cp.classify(chatty, now=10_000.0, reachable=True).kind == cp.STALLED
    assert cp.classify({**chatty, "evidence_at": 9_500.0}, now=10_000.0,
                       reachable=True).kind == cp.PROGRESSING
    # A revision committed a minute ago has not stalled for want of evidence.
    assert cp.classify({**chatty, "revision_at": 9_940.0}, now=10_000.0,
                       reachable=True).kind == cp.PROGRESSING
    # An older hub serves neither field and is read by what it does serve.
    older = {k: v for k, v in chatty.items() if k not in ("evidence_at", "revision_at")}
    assert cp.classify(older, now=10_000.0, reachable=True).kind == cp.PROGRESSING


@pytest.mark.parametrize("stage", ["blocked", "stopped"])
def test_a_holder_that_says_it_is_blocked_is_heard_at_once_whatever_it_promised(client, team, stage):
    """It said so, in the one field made for saying so. No promise shields
    that and no stall window has to run out first – and the two words are two
    conditions, so «blocked» turning into «stopped» is asked about again."""
    goal = _goal(client, team)
    _send(client, team["bob"], _op("checkpoint.promise", {
        "goal_id": goal, "revision": 1, "evidence_kind": "test", "due_in_seconds": 3600}))
    _send(client, team["bob"], _op("goal.progress", {"goal_id": goal, "revision": 1, "stage": stage}))
    got = cp.classify(_seen(client, team, goal), now=time.time(), reachable=True)
    assert (got.kind, got.condition) == (cp.BLOCKED, f"holder_{stage}")
    assert got.kind in cp.NEEDS_A_LOOK and schema._ID.match(got.condition)


def test_a_holder_that_cannot_be_reached_is_a_different_finding(client, team):
    """«Its work becomes unknown, one recovery.attempt finding is raised, and
    nothing is reassigned on silence alone.» A different condition, so the
    hub's issue key keeps it apart from «there, and not moving»."""
    goal = _goal(client, team)
    _age(team, 30 * 60, "goals")
    seen = _seen(client, team, goal)
    gone = cp.classify(seen, now=time.time(), reachable=False)
    assert (gone.kind, gone.condition) == (cp.UNREACHABLE, "holder_unreachable")
    # Not knowing is not «fine»: it is asked about, which is how one finds out.
    assert cp.classify(seen, now=time.time(), reachable=None).kind == cp.STALLED


def test_a_report_waiting_for_its_verifier_is_not_the_holders_stall(client, team):
    """The holder said «done»; somebody else has to look (S2.2: report, then
    verify). Called `stalled` it would put a question to the one participant
    who owes nothing – and a report nobody has looked at in half an hour is
    still raised, as what it is."""
    goal = _goal(client, team)
    _send(client, team["bob"], _op("goal.complete", {"goal_id": goal, "revision": 1,
                                                     "evidence": [{"id": "e1", "kind": "test"}]}))
    assert _seen(client, team, goal)["state"] == "reported"
    assert cp.classify(_seen(client, team, goal), now=time.time(), reachable=True).kind == cp.REPORTED
    _age(team, 30 * 60, "goals", "goal_reports")
    waiting = cp.classify(_seen(client, team, goal), now=time.time(), reachable=True)
    assert (waiting.kind, waiting.condition) == (cp.UNVERIFIED, "report_unverified")


def test_a_closed_goal_is_not_watched(client, team):
    goal = _goal(client, team)
    _send(client, team["ann"], _op("goal.cancel", {"goal_id": goal}, expected_revision=1))
    _age(team, 30 * 60, "goals")
    assert cp.classify(_seen(client, team, goal), now=time.time(), reachable=True).kind == cp.CLOSED


@pytest.mark.parametrize("record, missing", [
    (None, "state"), ("a string", "state"), ({}, "state"), ({"state": "bogus"}, "state"),
    ({"state": "open"}, "state"),        # the record schema's word, which the hub does not serve
    ({"state": "active"}, "holder"),
    ({"state": "active", "holder": "p_b"}, "time"),
    ({"state": "active", "holder": "p_b", "updated_at": "yesterday", "report": {"at": None}}, "time"),
    ({"state": "active", "holder": "p_b", "updated_at": float("nan"), "report": "x"}, "time"),
    ({"state": "active", "holder": "p_b", "updated_at": True}, "time"),
    ({"state": "reported", "holder": "p_b"}, "time"),
])
def test_a_record_that_cannot_say_is_unknown_and_never_fine(record, missing):
    """«Mark anything missing or stale as unknown, never as fine.» The record
    came from a hub that may be older, newer or wrong; a classifier that
    raised would stop the whole review pass in silence."""
    got = cp.classify(record, now=1_000_000.0, reachable=True)
    assert (got.kind, got.missing) == (cp.UNKNOWN, missing)
    assert got.kind in cp.NEEDS_A_LOOK and got.condition == "record_incomplete"


def test_a_promise_only_shields_while_the_hub_and_the_clock_agree_it_is_pending():
    """The hub's word decides `overdue`. A promise it calls neither kept nor
    overdue, whose due time has passed by this reader's clock, shields
    nothing: a goal is not left alone on a promise nobody can vouch for. And
    unreadable promise rows are skipped, not trusted."""
    base = {"state": "active", "holder": "p_b", "updated_at": 1000.0}
    odd = {**base, "promises": [{"evidence_kind": "test", "due_at": 1500.0, "kept": False,
                                 "overdue": False}, "junk", {"due_at": "soon"}, {"kept": True,
                                                                                  "due_at": 9e9}]}
    assert cp.classify(odd, now=1400.0, reachable=True).kind == cp.PROMISED
    assert cp.classify(odd, now=5000.0, reachable=True).kind == cp.STALLED
    two = {**base, "promises": [
        {"evidence_kind": "pr", "due_at": 900.0, "kept": False, "overdue": True},
        {"evidence_kind": "test", "due_at": 800.0, "kept": False, "overdue": True},
        {"evidence_kind": "commit", "due_at": 9e9, "kept": False, "overdue": False}]}
    earliest = cp.classify(two, now=1400.0, reachable=True)
    assert (earliest.kind, earliest.condition, earliest.since) == (cp.OVERDUE, "promise_overdue.test", 800.0)
    strange = {**base, "promises": [{"evidence_kind": "../etc", "due_at": 1.0, "overdue": True}]}
    assert cp.classify(strange, now=1400.0, reachable=True).condition == "promise_overdue"


def test_the_condition_names_are_a_closed_set_the_hub_can_coalesce_on():
    assert set(cp.CONDITIONS) == cp.NEEDS_A_LOOK == set(cp.KINDS) - {
        cp.CLOSED, cp.REPORTED, cp.PROMISED, cp.PROGRESSING, cp.WAITING}
    assert all(schema._ID.match(name) for name in cp.CONDITIONS.values())
    assert len(set(cp.CONDITIONS.values())) == len(cp.CONDITIONS)


def test_classifying_a_whole_session_is_far_inside_a_review_pass():
    """Plan 4.4: a pass targets under 20 ms of CPU. Measured 2026-12-21 while a
    full test run had the machine: 1,000 goals with four promises each,
    3.2–3.9 ms (under 4 µs a goal). The bound is the pass's whole budget for a
    thousand goals; the plan's sessions hold a handful."""
    goals = [{"state": "active", "holder": "p_b", "updated_at": 1000.0 + n,
              "report": {"at": 1500.0 + n},
              "promises": [{"evidence_kind": k, "due_at": 2000.0 + n, "kept": n % 2 == 0,
                            "overdue": False} for k in ("commit", "test", "pr", "review")]}
             for n in range(1000)]
    began = time.process_time()
    kinds = {cp.classify(goal, now=9000.0, reachable=True).kind for goal in goals}
    spent = time.process_time() - began
    assert kinds == {cp.STALLED}
    assert spent < 0.020, f"{spent * 1000:.1f} ms for 1,000 goals"


def test_a_goal_its_holder_released_is_nobodys_and_not_that_holders_stall(client, team):
    """Review R7C-7, against the real record: after `goal.release` the hub still
    names the releaser in `holder`. The assignment is what says nobody has it."""
    goal = _goal(client, team)
    _send(client, team["bob"], _op("goal.release", {"goal_id": goal, "revision": 1}))
    seen = _seen(client, team, goal)
    assert seen["holder"] == team["bob"]["id"] and seen["assignment"]["state"] == "released"
    got = cp.classify(seen, now=time.time(), reachable=True)
    assert (got.kind, got.condition) == (cp.UNHELD, "goal_unheld")
    assert not cp.held(seen) and cp.held(_seen(client, team, _goal(client, team)))
