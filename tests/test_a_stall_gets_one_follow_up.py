"""A stall gets one follow-up — the hub half: the issue key (R3.4, plan 4.2).

HUB HALF ONLY: what is kept here is the KEY — one finding per (audience,
subject, condition, evidence revision) however many reviewers report it, one
question per key until the evidence moves, one current handler with a
versioned claim. The review loop that finds stalls, the ladder's other steps
and the wording of the question (an owner decision: a template or a model)
are the daemon lane's and are not covered here; nor is who counts as a
reviewer (HR2).
"""

from __future__ import annotations

import json
import time

import pytest

from collab import orchestration_schema as schema
from collab.server import goals, review
from review_subjects import said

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
    session["store"].set_policy("shared", set_by="test")
    for limiter in session["app"].state.operation_budgets.values():
        monkeypatch.setattr(limiter, "allow", lambda key: True)
    return {n: _join(client, session, n) for n in ("rev1", "rev2", "bob")} | {"store": session["store"]}


def _op(kind, body, **extra):
    return {"op_id": schema.new_op_id(), "kind": kind, "session": "s_test", "body": said(kind, body),
            **extra}


def _send(client, who, op):
    return client.post(OPS, headers=_h(who["token"]), json=op)


def _finding(evidence=1, note="no commit in 40 min", condition="no_progress", subject="th_1"):
    return _op("review.finding", {"subject": subject, "condition": condition,
                                  "evidence_revision": evidence, "note": note})


def _ask(team, evidence=1):
    return _op("followup.sent", {"subject": "th_1", "condition": "no_progress",
                                 "evidence_revision": evidence, "question": "what is blocking it?"},
               target={"participant": team["bob"]["id"]})


def _events(team, kind):
    with team["store"]._lock:
        rows = team["store"]._db.execute("SELECT payload FROM events WHERE kind='op'").fetchall()
    return [json.loads(p)["body"] for (p,) in rows if json.loads(p)["body"]["op"]["kind"] == kind]


def test_two_reviewers_seeing_one_stall_make_one_finding(client, team):
    first = _send(client, team["rev1"], _finding()).json()["operation"]
    second = _send(client, team["rev2"], _finding(note="other words, same stall")).json()["operation"]
    assert (first["result"], second["result"]) == ("recorded", "coalesced")
    assert second["generation"] == first["generation"] == 1 and second["handler"] == team["rev1"]["id"]
    assert len(_events(team, "review.finding")) == 1, "a coalesced finding writes no event"


def test_one_question_per_condition_until_the_evidence_moves(client, team):
    _send(client, team["rev1"], _finding())
    asked = _send(client, team["rev1"], _ask(team))
    assert asked.status_code == 200 and asked.json()["operation"]["result"] == "asked"
    again = _send(client, team["rev1"], _ask(team))
    assert again.status_code == 409 and again.json()["detail"]["code"] == "already_asked"
    moved = _send(client, team["rev2"], _finding(evidence=2)).json()["operation"]
    assert moved["result"] == "recorded" and moved["generation"] == 2
    assert _send(client, team["rev2"], _ask(team, evidence=2)).status_code == 200
    stale = _send(client, team["rev1"], _finding(evidence=1))
    assert stale.status_code == 409 and stale.json()["detail"]["code"] == "stale_evidence"


def test_a_teammate_is_asked_to_help_once_beside_the_question_to_its_holder(client, team):
    """The third step of the ladder has a key of its own: under the stall's the hub had been asked already."""
    def helps(who, evidence=1):
        op = _ask(team, evidence)
        op["body"]["condition"], op["target"] = "help.no_progress", {"participant": team["rev2"]["id"]}
        return _send(client, team[who], op)
    _send(client, team["rev1"], _finding())
    assert _send(client, team["rev1"], _ask(team)).status_code == 200
    assert helps("rev1").json()["operation"]["result"] == "asked"
    assert helps("rev1").json()["detail"]["code"] == "already_asked"
    assert _send(client, team["rev1"], _ask(team)).json()["detail"]["code"] == "already_asked", "it opened the first again"
    _send(client, team["rev1"], _finding(evidence=2))
    assert helps("rev1", 2).status_code == 200, "new evidence, and it stands still again"


def test_only_the_handler_asks_and_a_removed_handlers_claim_passes_on(client, team):
    _send(client, team["rev1"], _finding())
    held = _send(client, team["rev2"], _ask(team))
    assert held.status_code == 409 and held.json()["detail"]["code"] == "issue_held"
    team["store"].revoke(team["rev1"]["id"])
    taken = _send(client, team["rev2"], _ask(team)).json()["operation"]
    assert (taken["result"], taken["generation"], taken["handler"]) == ("asked", 2, team["rev2"]["id"])


@pytest.mark.parametrize("here, code", [(False, None), (True, "issue_held")])
def test_a_handler_that_is_not_here_holds_nothing_back(client, team, monkeypatch, here, code):
    """It told the hub and its machine went to sleep: the question was refused to everybody else for as long as that lasted. AND ONE QUESTION STAYS
    ONE: whoever comes back a minute later is told that it was asked, whether it asks at once or its question had waited."""
    from collab.server.hub import Hub
    _send(client, team["rev1"], _finding())
    real = Hub.presence
    monkeypatch.setattr(Hub, "presence", lambda self, who: here if who == team["rev1"]["id"] else real(self, who))
    answer = _send(client, team["rev2"], _ask(team))
    if code:
        assert answer.status_code == 409 and answer.json()["detail"]["code"] == code
        return
    taken = answer.json()["operation"]
    assert (taken["result"], taken["generation"], taken["handler"]) == ("asked", 2, team["rev2"]["id"])
    monkeypatch.undo()
    assert _send(client, team["rev1"], _ask(team)).json()["detail"]["code"] == "already_asked"
    again = _send(client, team["rev1"], _finding()).json()["operation"]
    assert (again["result"], again["handler"], again["generation"]) == ("coalesced", team["rev2"]["id"], 2), "one handler, and it is the one who asked"


def test_a_handler_that_no_feed_was_seen_of_holds_it_while_its_capabilities_are_fresh(client, team, monkeypatch):
    """A hub that was just started again has seen nobody's feed close: nobody loses anything by that."""
    from collab.server import capabilities
    from collab.server.hub import Hub
    _send(client, team["rev1"], _finding())
    monkeypatch.setattr(Hub, "presence", lambda self, who: None)
    monkeypatch.setattr(capabilities, "FRESH_SECONDS", 10.0 ** 12)
    assert _send(client, team["rev2"], _ask(team)).json()["detail"]["code"] == "issue_held"


def test_a_vanished_machine_raises_one_recovery(client, team):
    body = {"subject": "m_gone", "condition": "machine_silent", "evidence_revision": 1}
    answers = [_send(client, team[w], _op("recovery.attempt", body)).json()["operation"]["result"]
               for w in ("rev1", "rev2", "rev1")]
    assert answers == ["recorded", "coalesced", "coalesced"]


def test_the_key_stays_one_indexed_lookup_on_a_large_table(team):
    """Measured 2026-12-19, three runs: 100,000 issues (5,000 open). One
    finding — the key lookup, the open count and the insert — 0.37–0.67 ms;
    the table's two indexes make each a seek, not a scan."""
    store = team["store"]
    policy = store.policy()
    with store._lock:
        store._db.executemany(
            "INSERT INTO review_issues (audience, family, subject_kind, subject, condition, evidence_revision, generation,"
            " state, handler_id, asked, at) VALUES ('session','finding','thread',?,?,1,1,?, 'p',0,0)",
            [(f"g_{n}", f"c_{n % 7}", "open" if n % 20 == 0 else "superseded") for n in range(100_000)])
        store._db.commit()
        began = time.perf_counter()
        store._db.execute("BEGIN IMMEDIATE")
        out = review.apply(store._db, {"kind": "review.finding", "body": {
            "subject": "th_new", "subject_kind": "thread", "condition": "no_progress", "evidence_revision": 1}}, "p", 0.0, policy=policy)
        store._db.rollback()
        took = time.perf_counter() - began
    assert out["result"] == "recorded"
    assert took < 0.05, f"one finding took {took * 1000:.1f} ms"
    print(f"\nissue key on 100,000 rows: {took * 1000:.2f} ms")


def test_open_issues_are_capped_per_session(client, team, monkeypatch):
    monkeypatch.setattr(review, "MAX_OPEN_ISSUES", 1)
    assert _send(client, team["rev1"], _finding()).status_code == 200
    full = _send(client, team["rev1"], _finding(condition="other"))
    assert full.status_code == 429 and full.json()["detail"]["code"] == "issues_full"


def _resolve(evidence=1, subject="th_1", **extra):
    return _op("review.resolve", {"subject": subject, "condition": "no_progress",
                                  "evidence_revision": evidence, **extra})


def _code(response):
    return response.status_code, response.json()["detail"]["code"]


def _result(response):
    assert response.status_code == 200, response.text
    return response.json()["operation"]["result"]


def test_new_evidence_on_an_open_issue_is_taken_when_the_table_is_full(client, team, monkeypatch):
    """The cap was asked before the older issue was replaced, so a full table
    refused news of a stall it already held, which adds no issue (R6-11)."""
    monkeypatch.setattr(review, "MAX_OPEN_ISSUES", 1)
    _send(client, team["rev1"], _finding())
    moved = _send(client, team["rev2"], _finding(evidence=2)).json()["operation"]
    assert (moved["result"], moved["generation"]) == ("recorded", 2)
    assert _code(_send(client, team["rev1"], _finding(condition="other"))) == (429, "issues_full")


def test_a_resolved_issue_makes_room_and_recurs_only_on_newer_evidence(client, team, monkeypatch):
    """No operation ended an issue, so a table once full stayed full (R6-11)."""
    monkeypatch.setattr(review, "MAX_OPEN_ISSUES", 1)
    _send(client, team["rev1"], _finding())
    assert _result(_send(client, team["rev1"], _resolve(reason="a commit landed"))) == "resolved"
    assert _result(_send(client, team["rev1"], _resolve())) == "already_resolved"
    assert len(_events(team, "review.resolve")) == 1, "a repeat writes no event"
    assert _code(_send(client, team["rev2"], _finding())) == (409, "issue_resolved")
    assert _code(_send(client, team["rev1"], _ask(team))) == (409, "issue_resolved")
    again = _send(client, team["rev2"], _finding(evidence=2)).json()["operation"]
    assert (again["result"], again["generation"], again["handler"]) == \
        ("recorded", 2, team["rev2"]["id"])
    assert _code(_send(client, team["rev1"], _resolve())) == (409, "stale_evidence")


def test_with_no_reviewer_anybody_but_the_one_it_is_about_ends_an_issue(client, team):
    _send(client, team["rev1"], _finding())
    assert _result(_send(client, team["rev2"], _resolve())) == "resolved"
    assert _code(_send(client, team["rev1"], _finding())) == (409, "issue_resolved")
    assert _code(_send(client, team["rev2"], _resolve(subject="th_none"))) == (404, "unknown_issue")


def test_nobody_resolves_the_issue_about_itself(client, team):
    """Reporting one's own stall first makes one its handler; ending it too
    would keep every reviewer quiet until the next evidence."""
    bob = team["bob"]["id"]
    own = _op("review.finding", {"subject": bob, "condition": "no_progress", "evidence_revision": 1})
    assert _result(_send(client, team["bob"], own)) == "recorded"
    assert _code(_send(client, team["bob"], _resolve(subject=bob))) == (403, "not_reviewer")


def test_a_recovery_is_resolved_as_one(client, team):
    body = {"subject": "m_gone", "condition": "no_progress", "evidence_revision": 1}
    _send(client, team["rev1"], _op("recovery.attempt", body))
    assert _code(_send(client, team["rev1"], _resolve(subject="m_gone"))) == (404, "unknown_issue")
    assert _result(_send(client, team["rev1"], _resolve(subject="m_gone", issue="recovery"))) == "resolved"


@pytest.mark.parametrize("ending", ["goal.cancel", "goal.verify"])
def test_a_goal_that_is_over_ends_its_issues(client, team, monkeypatch, ending):
    from collab.server import policy
    monkeypatch.setattr(policy, "INTAKE_REQUIRED_FOR_COMMITTED_GOALS", False)
    _send(client, team["bob"], _op("goal.set", {"goal_id": "g_1", "objective": "x"}))

    def now():
        with team["store"]._lock:
            return goals.evidence_seq(team["store"]._db, "g_1")
    _result(_send(client, team["rev1"], _finding(evidence=now(), subject="g_1")))
    if ending == "goal.cancel":
        _result(_send(client, team["rev2"], _op(ending, {"goal_id": "g_1"}, expected_revision=1)))
    else:
        _result(_send(client, team["bob"], _op("goal.complete", {
            "goal_id": "g_1", "revision": 1, "evidence": [{"id": "tr_1", "kind": "test"}]})))
        rejected = {"goal_id": "g_1", "revision": 1, "result": "rejected"}
        assert _result(_send(client, team["rev2"], _op(ending, rejected))) == "rejected"
        # The report brought new evidence, and the rejection leaves work to follow.
        assert _result(_send(client, team["rev2"], _finding(evidence=now(), subject="g_1"))) == "recorded"
        _send(client, team["bob"], _op("goal.complete", {
            "goal_id": "g_1", "revision": 1, "evidence": [{"id": "tr_2", "kind": "test"}]}))
        assert _result(_send(client, team["rev2"], _finding(evidence=now(), subject="g_1"))) == "recorded"
        assert _result(_send(client, team["rev2"], _op(ending, {**rejected, "result": "verified"}))) \
            == "verified"
    with team["store"]._lock:
        states = {r[0] for r in team["store"]._db.execute("SELECT state FROM review_issues WHERE subject='g_1'")}
    assert states == {"resolved"}, "nothing is left open about it"


@pytest.mark.parametrize("kind", ["review.finding", "recovery.attempt", "followup.sent"])
def test_evidence_from_past_the_end_of_the_log_is_refused(client, team, kind):
    """One finding at 2**31-1 made every real one after it stale for good (R6-12)."""
    far = _ask(team) if kind == "followup.sent" else _op(kind, {"subject": "th_1", "condition": "no_progress"})
    far["body"]["evidence_revision"] = 2**31 - 1
    assert _code(_send(client, team["rev1"], far)) == (409, "unknown_evidence")
    assert _result(_send(client, team["rev2"], _finding())) == "recorded"


def test_the_oldest_ended_issues_are_forgotten_first(client, team, monkeypatch):
    monkeypatch.setattr(review, "MAX_RESOLVED_ISSUES", 2)
    for n in range(3):
        _send(client, team["rev1"], _op("review.finding", {
            "subject": f"th_{n}", "condition": "no_progress", "evidence_revision": 1}))
        assert _result(_send(client, team["rev1"], _resolve(subject=f"th_{n}"))) == "resolved"
    with team["store"]._lock:
        kept = [r[0] for r in team["store"]._db.execute("SELECT subject FROM review_issues ORDER BY subject")]
    assert kept == ["th_1", "th_2"]


def test_the_issue_table_costs_what_its_caps_were_set_against(tmp_path):
    from collab.server.store import Store
    store = Store(tmp_path / "hub.db")
    before = store._db.execute("PRAGMA page_count").fetchone()[0]
    rows = review.MAX_OPEN_ISSUES + review.MAX_RESOLVED_ISSUES
    store._db.executemany(
        "INSERT INTO review_issues (audience, family, subject_kind, subject, condition, evidence_revision, generation,"
        " state, handler_id, asked, at) VALUES ('session','finding','goal',?,'no_progress',?,1,?,?,1,?)",
        [(f"g_{n:08x}", n, "open" if n % 2 else "resolved", f"p_{n % 9:012x}", 1.7e9 + n)
         for n in range(rows)])
    store._db.commit()
    grown = store._db.execute("PRAGMA page_count").fetchone()[0] - before
    size = grown * store._db.execute("PRAGMA page_size").fetchone()[0]
    store.close()
    print(f"\n{rows} issues: {size / 1e6:.1f} MB")
    assert size < 4.5e6
