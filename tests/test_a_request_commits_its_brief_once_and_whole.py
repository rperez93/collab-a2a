"""A request commits its brief once, whole, by its handler — and tells outsiders nothing.

Review round 2 (hub) found the intake gate could be walked around. Each test
here is one of those findings, driven through the real /ops route with the
gate ON, as production runs it:

* H1 – a ready brief is settled: `ready` again with a different brief is
  refused; the same brief again is the same ready.
* H2 – a committed request, superseded, can only REVISE the goal it produced,
  never set a second one, and its goal id is kept.
* H3 – the goal carries EVERY field the brief settled, unchanged, and is
  committed by the request's HANDLER.
* H4 – a requester may handle its own request (a session of one agent must
  still make goals), and the ready event says `self_refined`.
* H10 – a revise answered «dispute» does not use up its request: the
  evidence the dispute asks for can still be sent with it.
* H11 – each revision names the request it came from.
* H15 – a refusal tells an outsider nothing of a request's state, revision or
  claim: the same 404 as no such request.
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
    monkeypatch.setattr(policy, "INTAKE_REQUIRED_FOR_COMMITTED_GOALS", True)
    session["store"].set_policy("shared", set_by="test")
    for limiter in session["app"].state.operation_budgets.values():
        limiter.limit = 10**6
    return {n: _join(client, session, n) for n in ("ann", "hal", "dave")} | {"store": session["store"]}


def _op(kind, body, **extra):
    return {"op_id": schema.new_op_id(), "kind": kind, "session": "s_test", "body": body, **extra}


def _send(client, who, op):
    return client.post(OPS, headers=_h(who["token"]), json=op)


def _ok(r):
    assert r.status_code == 200, r.text
    return r.json()["operation"]


def _code(r, status):
    assert r.status_code == status, r.text
    return r.json()["detail"]["code"]


def _ready(client, team, brief, *, requester="ann", handler="hal", supersedes=None):
    who, by = team[requester], team[handler]
    body = {"text": "x"} | ({"supersedes": supersedes} if supersedes else {})
    made = _ok(_send(client, who, _op("intake.create", body)))
    ref = {"id": made["intake_id"], "revision": made["revision"]}
    if not supersedes:
        _ok(_send(client, by, _op("intake.claim", {"intake": ref})))
    _ok(_send(client, by, _op("intake.ready", {"intake": ref, **brief})))
    return ref


A = {"objective": "fix q3", "acceptance": ["q3 totals unchanged"]}
B = {"objective": "fix q3 and q4", "acceptance": ["q3 and q4 unchanged"]}


def test_h1_a_ready_brief_is_settled(client, team):
    ref = _ready(client, team, A)
    assert _code(_send(client, team["hal"], _op("intake.ready", {"intake": ref, **B})), 409) == "brief_settled"
    assert _ok(_send(client, team["hal"], _op("intake.ready", {"intake": ref, **A})))["result"] == "already_ready"
    assert _ok(_send(client, team["hal"], _op("goal.set", A, intake=ref)))["result"] == "committed"


def test_h2_a_superseded_committed_request_only_revises_its_own_goal(client, team):
    ref = _ready(client, team, A)
    goal = _ok(_send(client, team["hal"], _op("goal.set", A, intake=ref)))["goal_id"]
    ref2 = _ready(client, team, B, supersedes=ref)
    second = _send(client, team["hal"], _op("goal.set", B, intake=ref2,
                                            target={"participant": team["dave"]["id"]}))
    assert _code(second, 409) == "intake_used"
    revised = _ok(_send(client, team["hal"], _op("goal.revise", {"goal_id": goal, **B},
                                                 intake=ref2, expected_revision=1)))
    assert revised["result"] == "committed"
    page = client.get(f"/ext/collab/v1/intakes/{ref['id']}", headers=_h(team["ann"]["token"])).json()
    assert page["intake"]["goal_id"] == goal and page["intake"]["state"] == "committed"


@pytest.mark.parametrize("widened", [{"scope": {"paths": ["**"]}}, {"budget": {"turns": 10000}},
                                     {"ownership": {"worktree": "wt-x"}},
                                     {"depends_on": ["g_other"]}])
def test_h3_a_goal_carries_every_settled_field_unchanged(client, team, widened):
    ref = _ready(client, team, A | {"budget": {"turns": 5}})
    mismatch = _send(client, team["hal"], _op("goal.set", A | {"budget": {"turns": 5}} | widened,
                                              intake=ref))
    assert _code(mismatch, 409) == "intake_mismatch"


def test_h3_only_the_handler_commits(client, team):
    ref = _ready(client, team, A)
    assert _code(_send(client, team["ann"], _op("goal.set", A, intake=ref)), 403) == "not_handler"
    assert _code(_send(client, team["dave"], _op("goal.set", A, intake=ref)), 404) == "unknown_intake"


def test_h4_a_request_one_agent_refined_alone_says_so(client, team):
    ref = _ready(client, team, A, requester="ann", handler="ann")
    events = client.get("/ext/collab/v1/history?limit=500", headers=_h(team["ann"]["token"])).json()["events"]
    ready = [e for e in events if (e.get("body") or {}).get("op", {}).get("kind") == "intake.ready"]
    assert ready[-1]["body"]["outcome"]["self_refined"] is True
    assert _ok(_send(client, team["ann"], _op("goal.set", A, intake=ref)))["result"] == "committed"
    other = _ready(client, team, B)
    events = client.get("/ext/collab/v1/history?limit=500", headers=_h(team["hal"]["token"])).json()["events"]
    ready = [e for e in events if (e.get("body") or {}).get("op", {}).get("kind") == "intake.ready"
             and e["body"]["op"]["body"]["intake"]["id"] == other["id"]]
    assert "self_refined" not in ready[-1]["body"]["outcome"]


def test_h10_a_disputed_revise_does_not_use_up_its_request(client, team):
    first = _ready(client, team, A)
    goal = _ok(_send(client, team["hal"], _op("goal.set", A, intake=first)))["goal_id"]
    # Each change comes from a new revision of the SAME request (r3 F16).
    second = _ready(client, team, B, supersedes=first)
    _ok(_send(client, team["hal"], _op("goal.revise", {"goal_id": goal, **B},
                                       intake=second, expected_revision=1)))
    back = _ready(client, team, A, supersedes=second)
    disputed = _ok(_send(client, team["hal"], _op("goal.revise", {"goal_id": goal, **A},
                                                  intake=back, expected_revision=2)))
    assert disputed["result"] == "dispute"
    page = client.get(f"/ext/collab/v1/intakes/{back['id']}", headers=_h(team["ann"]["token"])).json()
    assert page["intake"]["state"] == "ready", "nothing was committed from it"
    decided = _ok(_send(client, team["hal"], _op(
        "goal.revise", {"goal_id": goal, **A,
                        "evidence": [{"id": "tr_93", "kind": "test", "result": "failed"}]},
        intake=back, expected_revision=2)))
    assert decided["result"] == "committed"


def test_h11_each_revision_names_its_own_request(client, team):
    first = _ready(client, team, A)
    goal = _ok(_send(client, team["hal"], _op("goal.set", A, intake=first)))["goal_id"]
    second = _ready(client, team, B, supersedes=first)
    _ok(_send(client, team["hal"], _op("goal.revise", {"goal_id": goal, **B}, intake=second,
                                       expected_revision=1)))
    import json
    with team["store"]._lock:
        record = json.loads(team["store"]._db.execute(
            "SELECT record FROM goals WHERE goal_id=?", (goal,)).fetchone()[0])
    assert record["intake"] == second and record["objective"] == B["objective"]


def test_h15_an_outsider_learns_nothing_from_a_refusal(client, team):
    ref = _ready(client, team, A)
    dave = team["dave"]
    for op in (_op("intake.clarify", {"intake": ref, "question_id": "q", "question": "?"}),
               _op("intake.clarify", {"intake": {"id": ref["id"], "revision": 7},
                                      "question_id": "q", "question": "?"}),
               _op("intake.claim", {"intake": ref}),
               _op("intake.cancel", {"intake": ref})):
        assert _code(_send(client, dave, op), 404) == "unknown_intake"
    _ok(_send(client, team["hal"], _op("goal.set", A, intake=ref)))
    assert _code(_send(client, dave, _op("intake.claim", {"intake": ref})), 404) == "unknown_intake"
    taken = _send(client, dave, _op("intake.create", {"id": ref["id"], "text": "x"}))
    assert _code(taken, 409) == "id_unavailable"
    assert "committed" not in taken.text and "revision" not in taken.text
