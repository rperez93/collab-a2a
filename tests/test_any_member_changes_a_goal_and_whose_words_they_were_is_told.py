"""Any member changes a goal, from a request of its own; changing hands needs none (the plan's 4.3, review r3).

THE RULE WAS THE OTHER WAY ROUND from review round 3 (F16) to 2026-12-24: a goal was revised only from a new
revision of the request that set it, or any member could rewrite any goal by refining a request of its own and
naming it. The owner kept the plan: any member may. Held here is what bounds it: the words are settled first and
stand under their author's name, the goal stays with its holder, whoever's words they were is named for its daemon
to tell, words put back without new evidence are a dispute, and the change gives nobody a right over the goal.
F17: a request whose goal was cancelled, revised and readied, was a ready
brief nothing could commit. It may now set a new goal.
F15: with the gate on, a goal could not change hands without a whole new
request, so a goal whose holder released it or was removed — or a session
goal whose setter was removed — could never be reported by anybody. A revise
that changes ONLY the target needs no request, under the same permission
and release rules as any revise.
"""

from __future__ import annotations

import json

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


def _revise(client, team, who, goal, brief, ref, expected=1, **extra):
    evidence = {"evidence": extra.pop("evidence")} if "evidence" in extra else {}
    return _send(client, team[who], _op("goal.revise", {"goal_id": goal, **brief, **evidence}, intake=ref, expected_revision=expected, **extra))


def _row(team, goal):
    row = team["store"]._db.execute("SELECT * FROM goals WHERE goal_id=?", (goal,)).fetchone()
    return {**dict(row), "record": json.loads(row["record"])}


def test_a_guest_changes_a_goal_it_did_not_set_and_it_stays_with_its_holder(client, team):
    goal, ref = _goal(client, team)
    own = _ready(client, team, B, requester="eve", handler="eve")
    done = _ok(_revise(client, team, "eve", goal, B, own))
    assert (done["result"], done["revision"]) == ("committed", 2)
    assert done["changed_for"] == [team["hal"]["id"]], "whose words they were, and not who asked for them"
    row = _row(team, goal)
    assert (row["record"]["objective"], row["record"]["intake"], row["author_id"]) == (B["objective"], own, team["eve"]["id"])
    assert row["record"]["issuer"] == team["hal"]["id"]
    _ok(_send(client, team["dave"], _op("goal.progress", {"goal_id": goal, "revision": 2, "stage": "working"})))
    # THE HANDLER CHANGES IT AGAIN, by the request that set it: nothing was taken from it, and eve is told now.
    again = _ready(client, team, {**A, "objective": "fix q3 and q4"}, supersedes=ref)
    assert _ok(_revise(client, team, "hal", goal, {**A, "objective": "fix q3 and q4"}, again, 2))["changed_for"] == [team["eve"]["id"]]


def test_a_change_takes_the_goal_from_nobody(client, team):
    """The one half of F16 that stands: whoever holds it lets it go first."""
    goal, _ = _goal(client, team)
    own = _ready(client, team, B, requester="eve", handler="eve")
    to_eve = {"target": {"participant": team["eve"]["id"]}}
    assert _code(_revise(client, team, "eve", goal, B, own, **to_eve), 409) == "not_released"
    _ok(_send(client, team["dave"], _op("goal.release", {"goal_id": goal, "revision": 1})))
    # REFUSED, IT USED NOTHING UP: the same request serves once the goal is free.
    assert _ok(_revise(client, team, "eve", goal, B, own, **to_eve))["result"] == "committed"


def test_a_request_is_about_one_goal_and_one_revision_of_it_changes_it_once(client, team):
    first, _ = _goal(client, team)
    second, _ = _goal(client, team)
    own = _ready(client, team, B, requester="eve", handler="eve")
    _ok(_revise(client, team, "eve", first, B, own))
    assert _code(_revise(client, team, "eve", second, B, own), 409) == "intake_not_ready"
    anew = _ready(client, team, {**B, "objective": "fix q5"}, requester="eve", handler="eve", supersedes=own)
    assert _code(_revise(client, team, "eve", second, {**B, "objective": "fix q5"}, anew), 409) == "intake_not_this_goals"
    assert _ok(_revise(client, team, "eve", first, {**B, "objective": "fix q5"}, anew, 2))["result"] == "committed"


def test_only_words_settled_in_a_request_of_its_own_and_one_answer_for_every_other(client, team):
    """The same answer for a request that is not there, for somebody else's and for the goal's own: it is no way to
    learn which there are. And a change without any is refused before that."""
    goal, ref = _goal(client, team)
    others = _ready(client, team, B, requester="ann", handler="hal")
    said = [_revise(client, team, "eve", goal, B, named) for named in (ref, others, {"id": "in_0123456789ab", "revision": 1})]
    assert [_code(r, 404) for r in said] == ["unknown_intake"] * 3
    assert len({r.json()["detail"]["detail"].replace(n["id"], "ID") for r, n in zip(said, (ref, others, {"id": "in_0123456789ab"}))}) == 1
    bare = _send(client, team["eve"], _op("goal.revise", {"goal_id": goal, **B}, expected_revision=1))
    assert _code(bare, 403) == "no_ready_intake"
    own = _ready(client, team, B, requester="eve", handler="eve")
    assert _code(_revise(client, team, "eve", goal, {**B, "objective": "something else"}, own), 409) == "intake_mismatch"


def test_words_put_back_without_new_evidence_are_a_dispute_whoever_puts_them_back(client, team):
    goal, ref = _goal(client, team)
    _ok(_revise(client, team, "eve", goal, B, _ready(client, team, B, requester="eve", handler="eve")))
    back = _ready(client, team, A, supersedes=ref)
    assert _ok(_revise(client, team, "hal", goal, A, back, 2))["result"] == "dispute" and _row(team, goal)["revision"] == 2
    seen = _ok(_revise(client, team, "hal", goal, A, back, 2, evidence=[{"id": "e9", "kind": "test"}]))
    assert (seen["result"], seen["changed_for"]) == ("committed", [team["eve"]["id"]])


def test_whoever_changed_a_goal_does_not_cut_it_into_parts_and_whoever_set_it_still_does(client, team):
    """By the request on its record, the last to change it was «whoever handled its request»."""
    goal, _ = _goal(client, team)
    _ok(_revise(client, team, "eve", goal, B, _ready(client, team, B, requester="eve", handler="eve")))
    parts = [{"part": p, "objective": p, "acceptance": ["c"]} for p in ("a", "b")]
    cut = [_send(client, team[who], _op("goal.split", {"goal_id": goal, "parts": parts}, expected_revision=2)) for who in ("eve", "hal")]
    assert _code(cut[0], 403) == "not_yours_to_split"
    part = _ok(cut[1])["parts"][0]["goal_id"]

    def of(goal_id):
        return client.get(f"/ext/collab/v1/goals/{goal_id}", headers=_h(team["ann"]["token"])).json()["goal"]["part_of"]
    # A PART, changed so: its words are no longer the cutter's, and its holder is not told that they are.
    assert "settled" not in of(part)
    _ok(_revise(client, team, "eve", part, A, _ready(client, team, A, requester="eve", handler="eve")))
    assert of(part)["settled"] is True


def test_in_single_mode_and_while_paused_nobody_but_whom_the_policy_names_changes_a_goal(client, team):
    """«In policy scope» at the hub."""
    goal, _ = _goal(client, team)
    own = _ready(client, team, B, requester="eve", handler="eve")
    _ok(_send(client, team["ann"], _op("assignments.pause", {"reason": "outage"})))
    assert _code(_revise(client, team, "eve", goal, B, own), 409) == "paused"
    _ok(_send(client, team["ann"], _op("assignments.resume", {})))
    team["store"].set_policy("single", set_by="test", orchestrator_id=team["hal"]["id"])
    assert _code(_revise(client, team, "eve", goal, B, own), 403) == "not_orchestrator"


def test_the_holder_or_the_reviser_is_not_named_among_whom_to_tell(client, team):
    """The holder is handed the goal anew, which says it."""
    goal, ref = _goal(client, team, to="hal")
    done = _ok(_revise(client, team, "eve", goal, B, _ready(client, team, B, requester="eve", handler="eve")))
    assert "changed_for" not in done
    # Given on with its words as they are, nobody's words changed.
    _ok(_send(client, team["hal"], _op("goal.release", {"goal_id": goal, "revision": 2})))
    assert "changed_for" not in _ok(_reassign(client, team, "ann", goal, "dave", 2))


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


def _read(client, team, goal, who="ann"):
    return client.get(f"/ext/collab/v1/goals/{goal}", headers=_h(team[who]["token"])).json()["goal"]


def _own(client, team, who, brief, **how):
    return _ready(client, team, brief, requester=who, handler=who, **how)


C, D = {"objective": "fix q5", "acceptance": ["q5"]}, {"objective": "fix q6", "acceptance": ["q6"]}


def _given_on(client, team, frm, to, by, goal, revision):
    _ok(_send(client, team[frm], _op("goal.release", {"goal_id": goal, "revision": revision})))
    _ok(_reassign(client, team, by, goal, to, revision))


def test_whoever_gave_a_goal_on_did_not_write_its_words(client, team):
    """hal's words, then eve's; ann gives the goal to hal as it is; dave changes it. It was ann who was told that her words
    were changed, and eve heard nothing."""
    goal, _ = _goal(client, team)
    _ok(_revise(client, team, "eve", goal, B, _own(client, team, "eve", B)))
    _given_on(client, team, "dave", "ann", "ann", goal, 2)
    assert _read(client, team, goal)["words_by"] == {"by": team["eve"]["id"], "revision": 2}
    done = _ok(_revise(client, team, "dave", goal, C, _own(client, team, "dave", C), 3))
    assert done["changed_for"] == [team["hal"]["id"], team["eve"]["id"]]
    assert _read(client, team, goal)["words_by"] == {"by": team["dave"]["id"], "revision": 4}


def test_whoever_wrote_the_words_is_a_party_to_the_dispute_over_them(client, team):
    """Outside it, eve could be the one drawn to decide on her own words; and ann, who had only given it on, was inside."""
    goal, ref = _goal(client, team)
    _ok(_revise(client, team, "eve", goal, B, _own(client, team, "eve", B)))
    _given_on(client, team, "dave", "ann", "ann", goal, 2)
    kept = _ok(_revise(client, team, "hal", goal, A, _ready(client, team, A, supersedes=ref), 3))
    assert kept["result"] == "dispute"
    from collab.server import decisions
    with team["store"]._lock:
        found = decisions.find(team["store"]._db, kept["proposal_id"])
    assert set(found["parties"]) == {team["hal"]["id"], team["eve"]["id"]}


def test_what_a_change_takes_away_by_saying_nothing_of_it_is_said(client, team):
    """The goal waited for another; the request that corrected one word did not say so, and the goal was begun at once."""
    first, _ = _goal(client, team)
    waits = {**A, "depends_on": [first]}
    goal = _ok(_send(client, team["hal"], _op("goal.set", waits, intake=_ready(client, team, waits),
                                              target={"participant": team["dave"]["id"]})))["goal_id"]
    shown = _read(client, team, goal, "eve")
    assert shown["depends_on"] == [first] and shown["waits_for"] and shown["scope"] is None, "to be seen by whoever would change it"
    keeps = {**B, "depends_on": [first]}
    assert "dropped" not in _ok(_revise(client, team, "eve", goal, keeps, _own(client, team, "eve", keeps)))
    done = _ok(_revise(client, team, "eve", goal, C, _own(client, team, "eve", C), 2))
    assert done["dropped"] == ["depends_on"] and not _read(client, team, goal)["waits_for"]
    event = json.loads(team["store"]._db.execute("SELECT payload FROM events WHERE kind='op' ORDER BY seq DESC LIMIT 1").fetchone()[0])
    assert event["body"]["outcome"]["dropped"] == ["depends_on"], "and in the event, for those who are told"


def test_a_goal_that_no_request_set_was_set_by_none(client, team):
    """A part: the first member to change it was taken for whoever had handled the request it came from."""
    from collab.server.intake import set_by
    goal, _ = _goal(client, team)
    parts = [{"part": p, "objective": p, "acceptance": ["c"]} for p in ("a", "b")]
    part = _ok(_send(client, team["hal"], _op("goal.split", {"goal_id": goal, "parts": parts}, expected_revision=1)))["parts"][0]["goal_id"]
    _ok(_revise(client, team, "eve", part, B, _own(client, team, "eve", B)))
    assert (set_by(team["store"]._db, goal), set_by(team["store"]._db, part)) == (team["hal"]["id"], "")
    _ok(_revise(client, team, "dave", part, C, _own(client, team, "dave", C), 2))
    assert _ok(_revise(client, team, "ann", part, D, _own(client, team, "ann", D), 3))["changed_for"] == [team["dave"]["id"]]
    # CUT AGAIN, its words are the cutter's once more.
    _ok(_revise(client, team, "eve", goal, B, _own(client, team, "eve", B)))
    _ok(_send(client, team["hal"], _op("goal.split", {"goal_id": goal, "parts": parts}, expected_revision=2)))
    assert "settled" not in _read(client, team, part)["part_of"]


def test_the_sessions_own_goal_was_given_to_nobody_and_may_be_given_with_the_change(client, team):
    """The other half of F16, as it is meant now: there is no holder to take it from. A mere hand-over could do it already."""
    goal = _ok(_send(client, team["hal"], _op("goal.set", A, intake=_ready(client, team, A))))["goal_id"]
    _ok(_revise(client, team, "eve", goal, B, _own(client, team, "eve", B), target={"participant": team["eve"]["id"]}))
    assert _read(client, team, goal)["holder"] == team["eve"]["id"]


def test_the_policy_bounds_a_change_by_its_kinds_and_by_its_own_revision(client, team):
    from collab.server.policy import DEFAULT_SESSION_POLICY
    from collab.orchestration_schema import KINDS
    goal, _ = _goal(client, team)
    own, before = _own(client, team, "eve", B), team["store"].policy().revision
    team["store"].set_policy("shared", set_by="test", body={"policy": {**DEFAULT_SESSION_POLICY, "kinds": [k for k in KINDS if k != "goal.revise"]}})
    assert _code(_revise(client, team, "eve", goal, B, own), 403) == "kind_not_permitted"
    team["store"].set_policy("shared", set_by="test", body={"policy": DEFAULT_SESSION_POLICY})
    assert _code(_revise(client, team, "eve", goal, B, own, policy_revision=before), 409) == "stale_policy"
    assert _ok(_revise(client, team, "eve", goal, B, own))["result"] == "committed"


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
