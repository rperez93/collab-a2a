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
    answers = [_post(client, b["token"], status("started")) for _ in range(BUDGET + 3)]
    assert all(r.status_code == 200 for r in answers)
    # Forward-only (S2.6): the same state again is a REPLAY of what stands —
    # answered, silent — so a status flood writes one event per state.
    assert {r.json()["operation"]["result"] for r in answers[1:]} == {"replay"}
    assert _post(client, b["token"], status("joined")).status_code == 200
    states = [e["body"]["op"]["body"]["state"] for e in _events(client, a, "wake.status")]
    assert states == ["started", "joined"]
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


# --- three budgets, at the real figures (2026-12-19) --------------------------

@pytest.fixture()
def real_budgets(monkeypatch):
    monkeypatch.setattr(report_budget, "EVENTS_PER_SUBJECT", 256)
    assert report_budget.BLOCKED_PER_SUBJECT == 64


def _say(client, who, goal_id, stage):
    return _post(client, who["token"], _progress(goal_id, stage)).json()["operation"]


def test_blocked_has_its_own_64_and_the_65th_says_it_was_not_written(
        client, session, goal, real_budgets):
    ann, bob, goal_id = goal
    answers = [_say(client, bob, goal_id, "blocked") for _ in range(65)]
    assert [a["result"] for a in answers[:64]] == ["noted"] * 64
    assert answers[64]["result"] == "noted_quietly"
    assert answers[64]["quiet"] == ("applied, not written to the log: 64 blocked reports "
                                    "already recorded for this revision")
    written = _events(client, ann, "goal.progress")
    assert len(written) == 64
    assert written[-1]["body"]["outcome"]["notice"] == report_budget.BLOCKED_NOTICE
    seen = client.get(f"/ext/collab/v1/goals/{goal_id}", headers={
        "Collab-Protocol-Major": "2", "Collab-Version": "2.0.0",
        "Authorization": f"Bearer {ann['token']}"}).json()["goal"]
    assert seen["quiet"] == [answers[64]["quiet"]], "`collab goal show` says it too"


def test_a_repeated_ending_is_quiet_and_a_different_one_is_written(client, session, goal, real_budgets):
    ann, bob, goal_id = goal
    assert _say(client, bob, goal_id, "stopped")["result"] == "noted"
    again = _say(client, bob, goal_id, "stopped")
    assert again["result"] == "noted_quietly"
    assert again["quiet"] == "applied, not written to the log: «stopped» was already recorded for this revision"
    assert _say(client, bob, goal_id, "finished_anyway")["result"] == "noted"
    stages = [e["body"]["op"]["body"]["stage"] for e in _events(client, ann, "goal.progress")]
    assert stages == ["stopped", "finished_anyway"]


def test_a_working_flood_cannot_spend_the_first_blocked_or_the_first_ending(
        client, session, goal, real_budgets):
    ann, bob, goal_id = goal
    for _ in range(300):
        _say(client, bob, goal_id, "working")
    assert _say(client, bob, goal_id, "working")["quiet"] == (
        "applied, not written to the log: 256 reports already recorded for this revision")
    assert _say(client, bob, goal_id, "blocked")["result"] == "noted"
    assert _say(client, bob, goal_id, "stopped")["result"] == "noted"
    stages = [e["body"]["op"]["body"]["stage"] for e in _events(client, ann, "goal.progress")]
    assert len(stages) == 258 and stages[-2:] == ["blocked", "stopped"]


def _log_bytes(store) -> int:
    with store._lock:
        return int(store._db.execute(
            "SELECT COALESCE(SUM(pgsize), 0) FROM dbstat WHERE name = 'events'"
            " OR name LIKE 'idx_events%'").fetchone()[0])


def test_an_alternating_flood_writes_a_bounded_log_for_one_revision(
        client, session, goal, real_budgets):
    """Measured 2026-12-19: 1,000 reports alternating «working» and «blocked»,
    then every ending twice, wrote 323 events (256 + 64 + 3) and grew the
    event table and its indexes by 240 KB (three runs, the same each time;
    the estimate was about 280 KB) — against a blocked event every second
    report, without limit, before the budgets."""
    ann, bob, goal_id = goal
    before = _log_bytes(session["store"])
    for n in range(1000):
        _say(client, bob, goal_id, "working" if n % 2 else "blocked")
    for ending in ("stopped", "finished_anyway", "uncertain") * 2:
        _say(client, bob, goal_id, ending)
    grown = _log_bytes(session["store"]) - before
    events = _events(client, ann, "goal.progress")
    assert len(events) == 256 + 64 + 3
    assert grown < 450 * 1024, f"one revision grew the log by {grown // 1024} KB"
    print(f"\nalternating flood: {len(events)} events, {grown // 1024} KB")


def test_a_holder_can_revise_its_own_goal_in_a_shared_session(client, session, goal):
    """So a holder CAN start a fresh budget by revising (see report_budget's
    docstring for what bounds it). Held here so the docstring stays true."""
    ann, bob, goal_id = goal
    revised = _post(client, bob["token"], {
        "op_id": schema.new_op_id(), "kind": "goal.revise", "session": "s_test",
        "expected_revision": 1, "body": {"goal_id": goal_id, "objective": "ship, again"}})
    assert revised.status_code == 200 and revised.json()["operation"]["result"] == "committed"


def test_alternating_endings_write_one_event_and_one_row_each(client, session, goal, real_budgets):
    """Review H14: 300 reports alternating «stopped» and «uncertain» on an
    ACTIVE goal wrote 300 events and 300 timeline rows — at that rate one
    participant fills the timeline's 50,000 rows for good in 8.7 hours. With
    the always-written budget each ending is written once per revision."""
    ann, bob, goal_id = goal
    for n in range(300):
        _say(client, bob, goal_id, "stopped" if n % 2 else "uncertain")
    assert len(_events(client, ann, "goal.progress")) == 2
    rows = client.get("/ext/collab/v1/memory/timeline?limit=1000", headers={
        "Collab-Protocol-Major": "2", "Collab-Version": "2.0.0",
        "Authorization": f"Bearer {ann['token']}"}).json()["rows"]
    assert [r["detail"]["stage"] for r in rows if r["kind"] == "goal.progress"] == ["uncertain", "stopped"]


def test_alternating_status_endings_write_one_event_each(client, session, real_budgets):
    a, b = _join(client, session, "bob"), _join(client, session, "carol")
    wake = _post(client, a["token"], _wake(b["id"])).json()["operation"]
    for n in range(100):
        r = _post(client, b["token"], {"op_id": schema.new_op_id(), "kind": "wake.status",
                                       "session": "s_test",
                                       "body": {"of": wake["op_id"], "state": "failed" if n % 2 else "uncertain"}})
        assert r.status_code == 200, r.text
    states = [e["body"]["op"]["body"]["state"] for e in _events(client, a, "wake.status")]
    assert states == ["uncertain", "failed"]
