"""An answer that changed nothing writes no event; acks share the report budget (review H5).

Every event is kept for the life of the session. The review probed 300
`goal.ack` → 300 events and 100 identical `goal.complete` → 100 events, and
found the idempotent answers — a second claim, a question answered again, a
cancel of a cancelled goal, a pause of a paused session — each writing an
event that announced nothing. Now an ack is on its goal revision's report
budget, a repeated report is `already_reported`, and every repeat is
answered, kept in the ledger, and silent.
"""

from __future__ import annotations

import pytest

from collab import orchestration_schema as schema
from collab.server import report_budget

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
    r = client.post(OPS, headers=_h(who["token"]), json=op)
    assert r.status_code == 200, r.text
    return r.json()["operation"]


def _events(team, kind) -> int:
    import json
    with team["store"]._lock:
        rows = team["store"]._db.execute("SELECT payload FROM events WHERE kind='op'").fetchall()
    return sum(1 for (p,) in rows if json.loads(p)["body"]["op"]["kind"] == kind)


def _goal(client, team):
    return _send(client, team["ann"], _op("goal.set", {"objective": "ship"},
                                          target={"participant": team["bob"]["id"]}))["goal_id"]


def test_a_repeated_ack_is_silent_and_the_first_of_each_stage_is_written(client, team, monkeypatch):
    """An ack is delivery evidence (review r3 F7 replaced H5's «acks share the
    ordinary budget», which let a long «working» loop swallow it): the first
    of each stage is always written, each repeat is answered and silent."""
    monkeypatch.setattr(report_budget, "EVENTS_PER_SUBJECT", 5)
    goal = _goal(client, team)
    answers = [_send(client, team["bob"], _op("goal.ack", {"goal_id": goal, "revision": 1,
                                                           "stage": "stored"}))
               for _ in range(12)]
    assert _events(team, "goal.ack") == 1
    assert answers[-1]["result"] == "noted_quietly" and "already recorded" in answers[-1]["quiet"]


def test_the_same_report_again_is_answered_and_silent(client, team):
    goal = _goal(client, team)
    report = {"goal_id": goal, "revision": 1, "evidence": [{"id": "e1", "kind": "test", "result": "passed"}]}
    first = _send(client, team["bob"], _op("goal.complete", report))
    again = [_send(client, team["bob"], _op("goal.complete", report)) for _ in range(20)]
    assert first["result"] == "reported" and {a["result"] for a in again} == {"already_reported"}
    assert _events(team, "goal.complete") == 1


def test_every_idempotent_repeat_is_silent(client, team):
    ann, bob, cal = team["ann"], team["bob"], team["cal"]
    made = _send(client, ann, _op("intake.create", {"text": "x"}))
    ref = {"id": made["intake_id"], "revision": 1}
    _send(client, bob, _op("intake.claim", {"intake": ref}))
    assert _send(client, bob, _op("intake.claim", {"intake": ref}))["result"] == "already_claimed"
    _send(client, bob, _op("intake.clarify", {"intake": ref, "question_id": "q", "question": "?"}))
    _send(client, ann, _op("intake.respond", {"intake": ref, "question_id": "q", "answer": "a"}))
    assert _send(client, ann, _op("intake.respond", {"intake": ref, "question_id": "q",
                                                     "answer": "b"}))["result"] == "already_answered"
    goal = _goal(client, team)
    _send(client, ann, _op("goal.cancel", {"goal_id": goal}, expected_revision=1))
    assert _send(client, cal, _op("goal.cancel", {"goal_id": goal},
                                  expected_revision=2))["result"] == "already_cancelled"
    _send(client, cal, _op("assignments.pause", {"reason": "x"}))
    assert _send(client, ann, _op("assignments.pause", {"reason": "y"}))["result"] == "already_paused"
    assert (_events(team, "intake.claim"), _events(team, "intake.respond"),
            _events(team, "goal.cancel"), _events(team, "assignments.pause")) == (1, 1, 1, 1)
