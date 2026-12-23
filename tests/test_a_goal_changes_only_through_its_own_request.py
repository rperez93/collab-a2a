"""A goal changes only through its own request; changing hands needs none (review r3).

F16: any member could rewrite any goal — refine a request of their own,
handle it themselves (H4 allows that), and revise somebody else's goal from it,
naming themselves the holder. A goal is now revised only from a new revision
of the request that SET it.
F17: a request whose goal was cancelled, revised and readied, was a ready
brief nothing could commit. It may now set a new goal.
F15: with the gate on, a goal could not change hands without a whole new
request, so a goal whose holder released it or was removed — or a session
goal whose setter was removed — could never be reported by anybody. A revise
that changes ONLY the target needs no request, under the same permission
and release rules as any revise.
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
        monkeypatch.setattr(limiter, "allow", lambda key: True)
    return {n: _join(client, session, n) for n in ("ann", "hal", "dave", "eve")} | {
        "store": session["store"]}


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


A = {"objective": "fix q3", "acceptance": ["q3 unchanged"]}
B = {"objective": "fix q4", "acceptance": ["q4 unchanged"]}


def _ready(client, team, brief, *, requester="ann", handler="hal", supersedes=None):
    body = {"text": "x"} | ({"supersedes": supersedes} if supersedes else {})
    made = _ok(_send(client, team[requester], _op("intake.create", body)))
    ref = {"id": made["intake_id"], "revision": made["revision"]}
    if not supersedes:
        _ok(_send(client, team[handler], _op("intake.claim", {"intake": ref})))
    _ok(_send(client, team[handler], _op("intake.ready", {"intake": ref, **brief})))
    return ref


def _goal(client, team, to="dave"):
    ref = _ready(client, team, A)
    gid = _ok(_send(client, team["hal"], _op("goal.set", A, intake=ref,
                                             target={"participant": team[to]["id"]})))["goal_id"]
    return gid, ref


@pytest.mark.parametrize("held", [False, True])
def test_f16_a_member_cannot_rewrite_a_goal_through_a_request_of_their_own(client, team, held):
    """The reviewer's probe: the session's goal (nobody holds it), and a goal
    whose holder has let go — both were taken over, 200 committed."""
    if held:
        goal, _ = _goal(client, team)
        _ok(_send(client, team["dave"], _op("goal.release", {"goal_id": goal, "revision": 1})))
    else:
        goal = _ok(_send(client, team["hal"], _op("goal.set", A,
                                                  intake=_ready(client, team, A))))["goal_id"]
    own = _ready(client, team, B, requester="eve", handler="eve")
    taken = _send(client, team["eve"], _op("goal.revise", {"goal_id": goal, **B}, intake=own,
                                           expected_revision=1,
                                           target={"participant": team["eve"]["id"]}))
    assert _code(taken, 409) == "intake_not_this_goals"


def test_whoever_is_no_party_to_the_goals_request_is_told_the_rule_and_nothing_of_the_request(client, team):
    """«no intake … of yours», 404, told a member who may read the goal nothing of what it can do. The same answer for a
    request that is not there, for somebody else's and for the goal's own: it is no way to learn which there are."""
    goal, ref = _goal(client, team)
    others = _ready(client, team, B, requester="ann", handler="hal")
    said = [_send(client, team["eve"], _op("goal.revise", {"goal_id": goal, **B}, intake=named, expected_revision=1))
            for named in (ref, others, {"id": "in_0123456789ab", "revision": 1})]
    assert [_code(r, 409) for r in said] == ["not_its_request"] * 3 and len({r.json()["detail"]["detail"] for r in said}) == 1
    assert "through that request, by its handler" in said[0].text and ref["id"] not in said[0].text
    # And setting a goal from it stays what it was: there is no goal to speak of.
    assert _code(_send(client, team["eve"], _op("goal.set", A, intake=ref)), 404) == "unknown_intake"


def test_f16_its_own_request_revised_still_revises_it(client, team):
    goal, ref = _goal(client, team)
    again = _ready(client, team, B, supersedes=ref)
    assert _ok(_send(client, team["hal"], _op("goal.revise", {"goal_id": goal, **B}, intake=again,
                                              expected_revision=1)))["result"] == "committed"


def test_f17_a_request_whose_goal_was_cancelled_may_set_a_new_one(client, team):
    goal, ref = _goal(client, team)
    _ok(_send(client, team["ann"], _op("goal.cancel", {"goal_id": goal}, expected_revision=1)))
    again = _ready(client, team, B, supersedes=ref)
    new = _ok(_send(client, team["hal"], _op("goal.set", B, intake=again,
                                             target={"participant": team["dave"]["id"]})))
    assert new["result"] == "committed" and new["goal_id"] != goal


def _reassign(client, team, who, goal, to, expected):
    return _send(client, team[who], _op("goal.revise", {"goal_id": goal}, expected_revision=expected,
                                        target={"participant": team[to]["id"]}))


def test_f15_a_released_goal_changes_hands_without_a_new_request(client, team):
    goal, _ = _goal(client, team)
    _ok(_send(client, team["dave"], _op("goal.release", {"goal_id": goal, "revision": 1})))
    moved = _ok(_reassign(client, team, "ann", goal, "eve", 1))
    assert moved["result"] == "committed"
    _ok(_send(client, team["eve"], _op("goal.progress", {"goal_id": goal, "revision": 2,
                                                         "stage": "working"})))


def test_f15_a_goal_whose_holder_was_removed_can_be_given_to_somebody(client, team):
    goal, _ = _goal(client, team)
    team["store"].revoke(team["dave"]["id"])
    _ok(_reassign(client, team, "ann", goal, "eve", 1))
    _ok(_send(client, team["eve"], _op("goal.complete", {
        "goal_id": goal, "revision": 2, "evidence": [{"id": "e1", "kind": "test", "result": "passed"}]})))


def test_f15_a_session_goal_whose_setter_was_removed_can_be_given_to_somebody(client, team):
    ref = _ready(client, team, A)
    goal = _ok(_send(client, team["hal"], _op("goal.set", A, intake=ref)))["goal_id"]
    team["store"].revoke(team["hal"]["id"])
    _ok(_reassign(client, team, "ann", goal, "eve", 1))
    _ok(_send(client, team["eve"], _op("goal.progress", {"goal_id": goal, "revision": 2,
                                                         "stage": "started"})))


def test_f15_only_the_target_is_exempt_and_the_release_rule_still_holds(client, team):
    goal, _ = _goal(client, team)
    assert _code(_reassign(client, team, "ann", goal, "eve", 1), 409) == "not_released"
    changed = _send(client, team["ann"], _op("goal.revise", {"goal_id": goal, "objective": "other"},
                                             expected_revision=1,
                                             target={"participant": team["eve"]["id"]}))
    assert _code(changed, 403) == "no_ready_intake"
