"""A flood of reports goes quiet, says so, and never swallows an ending (M5.1).

Every operation event is kept for the life of the session, at about 870 bytes
with its index, and the status budget lets one participant send 96 reports a
minute. So each goal revision (for `goal.progress`) and each request (for
`launch.status` / `wake.status`) writes a bounded number of report events;
past it, a report is still applied and answered `noted_quietly`, with no event.
These tests hold the two rules that make that safe: the last ordinary event
says the log is going quiet, and a report that ENDS something is always
written, however many came before it.
"""

from __future__ import annotations

import pytest

from collab import orchestration_schema as schema
from collab.server import report_budget

from test_an_operation_repeated_is_one_operation import _join, _post, _wake

BUDGET = 3


@pytest.fixture(autouse=True)
def _small_budget_and_goals_in_a_line(monkeypatch, session):
    monkeypatch.setattr(report_budget, "EVENTS_PER_SUBJECT", BUDGET)
    from collab.server import policy
    monkeypatch.setattr(policy, "INTAKE_REQUIRED_FOR_COMMITTED_GOALS", False)
    session["store"].set_policy("shared", set_by="test")
    for limiter in session["app"].state.operation_budgets.values():
        monkeypatch.setattr(limiter, "allow", lambda key: True)


def _events(client, who, kind):
    page = client.get("/ext/collab/v1/history?limit=500", headers={
        "Collab-Protocol-Major": "2", "Collab-Version": "2.0.0",
        "Authorization": f"Bearer {who['token']}"}).json()["events"]
    return [e for e in page if ((e.get("body") or {}).get("op") or {}).get("kind") == kind]


def _progress(goal_id, stage, revision=1):
    return {"op_id": schema.new_op_id(), "kind": "goal.progress", "session": "s_test",
            "body": {"goal_id": goal_id, "revision": revision, "stage": stage}}


@pytest.fixture()
def goal(client, session):
    ann, bob = _join(client, session, "ann"), _join(client, session, "bob")
    made = _post(client, ann["token"], {
        "op_id": schema.new_op_id(), "kind": "goal.set", "session": "s_test",
        "target": {"participant": bob["id"]}, "body": {"objective": "ship"}})
    assert made.status_code == 200, made.text
    return ann, bob, made.json()["operation"]["goal_id"]


def test_past_the_budget_progress_is_applied_without_an_event_and_the_last_one_says_so(
        client, session, goal):
    ann, bob, goal_id = goal
    answers = [_post(client, bob["token"], _progress(goal_id, stage)).json()["operation"]
               for stage in ("started", "working", "working", "working", "started")]
    assert [a["result"] for a in answers] == ["noted"] * BUDGET + ["noted_quietly"] * 2
    written = _events(client, ann, "goal.progress")
    assert len(written) == BUDGET
    assert written[-1]["body"]["outcome"]["notice"] == report_budget.NOTICE
    assert "notice" not in written[0]["body"]["outcome"]
    with session["store"]._lock:
        stage = session["store"]._db.execute("SELECT stage FROM goals WHERE goal_id=?",
                                             (goal_id,)).fetchone()[0]
    assert stage == "started", "a quiet report is still applied"
    # A retry of a quiet report is the same quiet answer, and writes nothing.
    again = _post(client, bob["token"], {**_progress(goal_id, "started"),
                                         "op_id": answers[-1]["op_id"]})
    assert again.json()["operation"]["result"] == "noted_quietly"
    assert len(_events(client, ann, "goal.progress")) == BUDGET


def test_an_ending_is_written_however_many_reports_came_before(client, session, goal):
    """A flood of «working» must never swallow «stopped»."""
    ann, bob, goal_id = goal
    for _ in range(BUDGET + 4):
        _post(client, bob["token"], _progress(goal_id, "working"))
    ended = _post(client, bob["token"], _progress(goal_id, "stopped")).json()["operation"]
    assert ended["result"] == "noted"
    assert _events(client, ann, "goal.progress")[-1]["body"]["op"]["body"]["stage"] == "stopped"


def test_a_new_revision_starts_a_new_budget(client, session, goal):
    ann, bob, goal_id = goal
    for _ in range(BUDGET + 1):
        _post(client, bob["token"], _progress(goal_id, "working"))
    _post(client, ann["token"], {"op_id": schema.new_op_id(), "kind": "goal.revise",
                                 "session": "s_test", "expected_revision": 1,
                                 "body": {"goal_id": goal_id, "objective": "ship v2"}})
    fresh = _post(client, bob["token"], _progress(goal_id, "working", revision=2))
    assert fresh.json()["operation"]["result"] == "noted"


def test_a_status_flood_on_one_request_goes_quiet_and_its_ending_is_kept(client, session):
    a, b = _join(client, session, "bob"), _join(client, session, "carol")
    wake = _post(client, a["token"], _wake(b["id"])).json()["operation"]
    status = lambda state: {"op_id": schema.new_op_id(), "kind": "wake.status",  # noqa: E731
                            "session": "s_test", "body": {"of": wake["op_id"], "state": state}}
    for _ in range(BUDGET + 3):
        assert _post(client, b["token"], status("started")).status_code == 200
    assert _post(client, b["token"], status("joined")).status_code == 200
    states = [e["body"]["op"]["body"]["state"] for e in _events(client, a, "wake.status")]
    assert states == ["started"] * BUDGET + ["joined"]
    live = {e["seq"] for e in client.get("/ext/collab/v1/history?limit=500", headers={
        "Collab-Protocol-Major": "2", "Collab-Version": "2.0.0",
        "Authorization": f"Bearer {a['token']}"}).json()["events"]}
    assert 0 not in live


def test_blocked_is_written_at_event_257_and_after(client, session, goal, monkeypatch):
    """At the REAL budget: a holder that blocks after 256 reports must not
    block in silence — `blocked` waits on a human."""
    monkeypatch.setattr(report_budget, "EVENTS_PER_SUBJECT", 256)
    ann, bob, goal_id = goal
    for n in range(256):
        _post(client, bob["token"], _progress(goal_id, "started" if n == 0 else "working"))
    assert len(_events(client, ann, "goal.progress")) == 256
    quiet = _post(client, bob["token"], _progress(goal_id, "working")).json()["operation"]
    assert quiet["result"] == "noted_quietly"
    blocked = _post(client, bob["token"], _progress(goal_id, "blocked")).json()["operation"]
    assert blocked["result"] == "noted", "event 257 and the stage that needs a human"
    stages = [e["body"]["op"]["body"]["stage"] for e in _events(client, ann, "goal.progress")]
    assert len(stages) == 257 and stages[-1] == "blocked"
