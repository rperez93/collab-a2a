"""The cheap low findings of review round 2 (hub), each held by a test that
fails without its fix: L1 a bound on pause flips, L2 a pause read that one bad
old revision cannot break, the «open» pause case closed, L4 a goal-bearing
launch re-checked inside its commit, L5 a removed handler replaced, L6 only a
well-formed op id traced, L7 goal ids that look like goal ids, L9 a validated
summary scope, L10 a pause that does not make the pauser the mode's setter.
"""

from __future__ import annotations

import json

import pytest

from collab import orchestration_schema as schema
from collab.server import policy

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
    monkeypatch.setattr(policy, "INTAKE_REQUIRED_FOR_COMMITTED_GOALS", False)
    session["store"].set_policy("shared", set_by="the-human")
    for limiter in session["app"].state.operation_budgets.values():
        monkeypatch.setattr(limiter, "allow", lambda key: True)
    return {n: _join(client, session, n) for n in ("ann", "bob", "cal")} | {
        "store": session["store"], "session": session}


def _op(kind, body, **extra):
    return {"op_id": schema.new_op_id(), "kind": kind, "session": "s_test", "body": body, **extra}


def _send(client, who, op):
    return client.post(OPS, headers=_h(who["token"]), json=op)


def _code(r):
    return r.json()["detail"]["code"]


def test_l1_flipping_the_pause_is_bounded(client, team):
    answers = [_send(client, team["cal"], _op(kind, {"reason": "x"})).status_code
               for kind in ("assignments.pause", "assignments.resume") * 4]
    assert answers[:policy.PAUSE_FLIPS] == [200] * policy.PAUSE_FLIPS
    late = _send(client, team["cal"], _op("assignments.pause", {"reason": "again"}))
    assert late.status_code == 429 and _code(late) == "pause_flipping"


def test_l2_one_unreadable_old_revision_does_not_break_the_snapshot(client, team):
    store = team["store"]
    assert _send(client, team["cal"], _op("assignments.pause", {"reason": "x"})).status_code == 200
    paused = {"policy": {**policy.DEFAULT_SESSION_POLICY, "paused": True}}
    middle = store.set_policy("shared", set_by="the-human", body=paused).revision
    store.set_policy("shared", set_by="the-human", body=paused)
    with store._lock:      # the walk back to the pause record crosses this one
        store._db.execute("UPDATE session_policy SET body='{not json' WHERE revision=?", (middle,))
        store._db.commit()
    seen = client.get("/ext/collab/v1/snapshot", headers=_h(team["ann"]["token"]))
    assert seen.status_code == 200 and seen.json()["paused"] is not None


def test_the_open_pause_case_is_closed(client, team):
    store = team["store"]
    assert _send(client, team["cal"], _op("assignments.pause", {"reason": "x"})).status_code == 200
    store.set_policy("single", orchestrator_id=team["ann"]["id"], set_by="the-human")
    assert policy.session_layer(store).doc["paused"] is True, "a mode change keeps the pause"
    store.set_policy("shared", set_by="the-human", body={"policy": {}})
    assert policy.session_layer(store).doc["paused"] is True, "an empty envelope fails closed"


def test_l4_a_launch_for_a_goal_cancelled_meanwhile_is_refused_in_the_commit(client, team):
    from collab.server import operations
    goal = _send(client, team["ann"], _op("goal.set", {"objective": "x"},
                                          target={"participant": team["bob"]["id"]})).json()
    goal_id = goal["operation"]["goal_id"]
    _send(client, team["ann"], _op("goal.cancel", {"goal_id": goal_id}, expected_revision=1))
    with team["store"]._lock:
        with pytest.raises(operations.Refused):
            operations._goal_still_open(team["store"]._db, {
                "kind": "launch.request", "body": {"goal_id": goal_id}})


def test_l5_a_removed_handler_is_replaced_and_the_answers_kept(client, team):
    ann, bob, cal = team["ann"], team["bob"], team["cal"]
    made = _send(client, ann, _op("intake.create", {"text": "x"})).json()["operation"]
    ref = {"id": made["intake_id"], "revision": 1}
    _send(client, bob, _op("intake.claim", {"intake": ref}))
    _send(client, bob, _op("intake.clarify", {"intake": ref, "question_id": "q", "question": "?"}))
    _send(client, ann, _op("intake.respond", {"intake": ref, "question_id": "q", "answer": "a"}))
    team["store"].revoke(bob["id"])
    taken = _send(client, cal, _op("intake.claim", {"intake": ref}))
    assert taken.status_code == 200 and taken.json()["operation"]["result"] == "claimed"
    page = client.get(f"/ext/collab/v1/intakes/{ref['id']}", headers=_h(cal["token"])).json()["intake"]
    assert page["handler_id"] == cal["id"] and page["questions"][0]["answer"] == "a"
    assert page["state"] == "refining"


def test_l6_only_a_well_formed_op_id_is_traced(client, team, monkeypatch):
    from collab import diagnostics
    traced = []
    monkeypatch.setattr(diagnostics, "tracing_enabled", lambda: True)
    monkeypatch.setattr(diagnostics, "trace", lambda name, **kw: traced.append(kw))
    monkeypatch.setattr(diagnostics, "pseudonym", lambda pid: "p")
    import threading
    real = threading.Thread

    class Inline(real):
        def start(self):
            self.run()
    monkeypatch.setattr(threading, "Thread", Inline)
    bad = {"op_id": "../../etc\x1b[2J", "kind": "goal.set", "session": "s_test", "body": {}}
    assert _send(client, team["ann"], bad).status_code == 400
    assert traced == []
    good = _op("goal.set", {})
    _send(client, team["ann"], good)
    assert [t["op"] for t in traced] == [good["op_id"]]


def test_l7_a_goal_id_begins_g(client, team):
    for wrong in ("session", "op_" + "0" * 32, "T3"):
        r = _send(client, team["ann"], _op("goal.set", {"goal_id": wrong, "objective": "x"}))
        assert r.status_code == 400 and _code(r) == "bad_goal_id", wrong


def test_l9_a_summary_scope_is_a_goal_id(client, team):
    for scope in ("goal:session", "goal:../x", "everything", "goal:" + "g" * 90):
        r = client.get("/ext/collab/v1/memory/summary", params={"scope": scope},
                       headers=_h(team["ann"]["token"]))
        assert r.status_code == 400 and _code(r) == "invalid_scope", scope
    assert client.get("/ext/collab/v1/memory/summary", params={"scope": "goal:g_1234abcd"},
                      headers=_h(team["ann"]["token"])).status_code == 200


def test_l10_a_pause_keeps_the_modes_setter(client, team):
    assert _send(client, team["cal"], _op("assignments.pause", {"reason": "x"})).status_code == 200
    current = team["store"].policy()
    assert current.set_by == "the-human"
    assert current.extra["pause"]["by"] == team["cal"]["id"]
