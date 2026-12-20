"""A retry of a recorded operation is answered from the ledger, whatever changed (review H9).

A client that lost the hub's answer sends the SAME operation again to ask
«did it land». Every check a new operation meets — the session's pause, the
launch budget, the mode's permissions, the goal-bearing rules — used to run
BEFORE the ledger was asked, so a retry after a pause was refused 409
`paused`, and the 16th launch of the hour, resent unchanged, was refused
`limit_reached` because the count included the very operation being retried.
The client then recorded a refusal for something the hub held. Now the
ledger answers first; only the rate limit (429, «not now») comes before it.
"""

from __future__ import annotations

import pytest

from collab import orchestration_schema as schema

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
def team(client, session):
    session["store"].set_policy("shared", set_by="test")
    for limiter in session["app"].state.operation_budgets.values():
        limiter.limit = 10**6
    return {n: _join(client, session, n) for n in ("ann", "hal", "dave")} | {"store": session["store"]}


def _op(kind, body, **extra):
    return {"op_id": schema.new_op_id(), "kind": kind, "session": "s_test", "body": body, **extra}


def _send(client, who, op):
    return client.post(OPS, headers=_h(who["token"]), json=op)


def _ready(client, team):
    ann, hal = team["ann"], team["hal"]
    made = _send(client, ann, _op("intake.create", {"text": "x"})).json()["operation"]
    ref = {"id": made["intake_id"], "revision": 1}
    assert _send(client, hal, _op("intake.claim", {"intake": ref})).status_code == 200
    assert _send(client, hal, _op("intake.ready", {"intake": ref, "objective": "o",
                                                   "acceptance": ["a"]})).status_code == 200
    return ref


def test_a_goal_set_retried_after_a_pause_is_its_recorded_answer(client, team):
    goal = _op("goal.set", {"objective": "o", "acceptance": ["a"]}, intake=_ready(client, team))
    first = _send(client, team["hal"], goal).json()
    assert _send(client, team["dave"], _op("assignments.pause", {"reason": "stop"})).status_code == 200
    again = _send(client, team["hal"], goal)
    assert again.status_code == 200, again.text
    assert again.json() == {"operation": first["operation"], "replayed": True}
    # A NEW operation still meets the pause.
    fresh = _send(client, team["hal"], {**goal, "op_id": schema.new_op_id()})
    assert fresh.status_code == 409 and fresh.json()["detail"]["code"] == "paused"


def test_a_retry_after_the_mode_moved_is_its_recorded_answer(client, team):
    goal = _op("goal.set", {"objective": "o", "acceptance": ["a"]}, intake=_ready(client, team))
    first = _send(client, team["hal"], goal).json()
    team["store"].set_policy("single", orchestrator_id=team["ann"]["id"], set_by="test")
    again = _send(client, team["hal"], goal)
    assert again.status_code == 200 and again.json()["operation"] == first["operation"]


def test_the_last_launch_of_the_hour_retried_is_not_counted_against_itself(client, team):
    from collab.server.policy import DEFAULT_SESSION_POLICY
    allowed = DEFAULT_SESSION_POLICY["limits"]["launches_per_hour"]
    last = None
    for _ in range(allowed):
        last = _op("launch.request", {"agent_kind": "codex"})
        assert _send(client, team["dave"], last).status_code == 200
    again = _send(client, team["dave"], last)
    assert again.status_code == 200 and again.json()["replayed"] is True, again.text


def test_a_reused_id_with_other_content_is_still_refused_before_the_checks(client, team):
    goal = _op("goal.set", {"objective": "o", "acceptance": ["a"]}, intake=_ready(client, team))
    _send(client, team["hal"], goal)
    other = _send(client, team["hal"], {**goal, "body": {"objective": "p", "acceptance": ["a"]}})
    assert other.status_code == 409 and other.json()["detail"]["code"] == "op_id_reused"
