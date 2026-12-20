"""A holder's promise says when a goal is overdue — from the record, not from silence.

HUB HALF ONLY of the plan's R3.3: the `checkpoint.promise` operation, its rules
and its reading on `GET /goals/{id}`. The PROGRESS CLASSIFICATION — «a fresh
heartbeat is not progress», a stalled task with a live process detected and a
long test left alone (`test_a_fresh_heartbeat_is_not_progress.py`) — is the
daemon's review loop's, built on this, and is not covered here.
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
    return client.post(OPS, headers=_h(who["token"]), json=op)


def _goal(client, team):
    r = _send(client, team["ann"], _op("goal.set", {"objective": "ship"},
                                       target={"participant": team["bob"]["id"]}))
    return r.json()["operation"]["goal_id"]


def _promise(goal, revision=1, kind="test", due=600, **extra):
    return _op("checkpoint.promise", {"goal_id": goal, "revision": revision, "evidence_kind": kind,
                                      "due_in_seconds": due, **extra})


def _seen(client, team, goal):
    return client.get(f"/ext/collab/v1/goals/{goal}", headers=_h(team["cal"]["token"])).json()["goal"]


def test_only_the_holder_promises_on_its_current_revision(client, team):
    goal = _goal(client, team)
    for who, want in (("cal", 403), ("ann", 403)):
        assert _send(client, team[who], _promise(goal)).status_code == want
    assert _send(client, team["bob"], _promise(goal, revision=2)).status_code == 409
    made = _send(client, team["bob"], _promise(goal, note="the q3 suite"))
    assert made.status_code == 200 and made.json()["operation"]["result"] == "promised"
    again = _send(client, team["bob"], _promise(goal, note="the q3 suite"))
    assert again.json()["operation"]["result"] in ("already_promised", "renewed")


def test_overdue_is_read_off_the_record_and_a_report_keeps_the_promise(client, team):
    goal = _goal(client, team)
    _send(client, team["bob"], _promise(goal, due=30))
    with team["store"]._lock:          # thirty seconds pass
        team["store"]._db.execute("UPDATE goal_promises SET due_at = due_at - 60")
        team["store"]._db.commit()
    seen = _seen(client, team, goal)["promises"]
    assert [(p["evidence_kind"], p["overdue"], p["kept"]) for p in seen] == [("test", True, False)]
    _send(client, team["bob"], _op("goal.complete", {"goal_id": goal, "revision": 1,
                                                     "evidence": [{"id": "e1", "kind": "test"}]}))
    seen = _seen(client, team, goal)["promises"]
    assert (seen[0]["overdue"], seen[0]["kept"]) == (False, True)


def test_a_released_holder_promises_nothing(client, team):
    goal = _goal(client, team)
    _send(client, team["bob"], _op("goal.release", {"goal_id": goal, "revision": 1}))
    r = _send(client, team["bob"], _promise(goal))
    assert r.status_code == 403 and r.json()["detail"]["code"] == "not_target"


def test_moving_a_promise_again_and_again_is_bounded(client, team):
    from collab.server import goals
    goal = _goal(client, team)
    _send(client, team["bob"], _promise(goal, due=60))
    answers = [_send(client, team["bob"], _promise(goal, due=61 + n)).status_code
               for n in range(goals.MAX_PROMISE_RENEWALS + 1)]
    assert answers[:-1] == [200] * goals.MAX_PROMISE_RENEWALS and answers[-1] == 409


def test_the_promise_table_stays_one_row_per_kind(client, team):
    goal = _goal(client, team)
    for kind in ("commit", "test", "pr", "review", "test"):
        _send(client, team["bob"], _promise(goal, kind=kind, due=300))
    with team["store"]._lock:
        n = team["store"]._db.execute("SELECT COUNT(*) FROM goal_promises").fetchone()[0]
    assert n == 4
