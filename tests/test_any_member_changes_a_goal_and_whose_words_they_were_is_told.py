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


# --- three consequences, decided for the owner on 2026-12-24 (the plan's 4.3): the queue, the checks, a report


def _to(client, team, by, to, brief):
    return _ok(_send(client, team[by], _op("goal.set", brief, intake=_own(client, team, by, brief),
                                           target={"participant": team[to]["id"]})))["goal_id"]


def _held(client, team, goal):
    return [w["why"] for w in _read(client, team, goal)["waits_for"]]


def _n(n):
    return {"objective": f"do {n}", "acceptance": [f"{n} passes"]}


@pytest.fixture()
def busy(client, team):
    """dave has as many goals of a stranger's as the policy lets one agent have."""
    for n in range(3):
        _to(client, team, "hal", "dave", _n(n))
    return team


def test_a_strangers_word_sends_no_goal_of_the_holders_own_behind_strangers(client, busy):
    own = _to(client, busy, "dave", "dave", _n("mine"))
    assert _held(client, busy, own) == [], "past the number, by one"
    _ok(_revise(client, busy, "eve", own, _n("mine, reworded"), _own(client, busy, "eve", _n("mine, reworded"))))
    assert _held(client, busy, own) == []


def test_a_strangers_word_lets_no_second_goal_of_the_holders_own_past_the_number(client, busy):
    """ONE of them may be past it. Counted by who changed it last, the one that was there was a stranger's, and the next went by too."""
    first = _to(client, busy, "dave", "dave", _n("mine"))
    _ok(_revise(client, busy, "eve", first, _n("mine, reworded"), _own(client, busy, "eve", _n("mine, reworded"))))
    second = _to(client, busy, "dave", "dave", _n("mine too"))
    assert (_held(client, busy, first), _held(client, busy, second)) == ([], ["holder_busy"])


def test_a_word_of_the_holders_puts_no_strangers_goal_ahead(client, busy):
    theirs = _to(client, busy, "hal", "dave", _n("theirs"))
    assert set(_held(client, busy, theirs)) == {"holder_busy"}
    _ok(_revise(client, busy, "dave", theirs, _n("theirs, reworded"), _own(client, busy, "dave", _n("theirs, reworded"))))
    assert set(_held(client, busy, theirs)) == {"holder_busy"}


def test_the_order_follows_whoever_gave_the_goal_and_not_whoever_changed_it_before(client, busy):
    """REVISE, RELEASE, GIVE. Giving is a revision of its own, and it is that one the assignment names."""
    goal = _to(client, busy, "hal", "dave", _n("x"))
    _ok(_revise(client, busy, "eve", goal, _n("y"), _own(client, busy, "eve", _n("y"))))
    _given_on(client, busy, "dave", "dave", "dave", goal, 2)
    assert _held(client, busy, goal) == [], "given by dave to dave: his own side's"
    _given_on(client, busy, "dave", "dave", "hal", goal, 3)
    assert set(_held(client, busy, goal)) == {"holder_busy"}
    _ok(_revise(client, busy, "dave", goal, _n("z"), _own(client, busy, "dave", _n("z")), 4))
    assert set(_held(client, busy, goal)) == {"holder_busy"}


def test_a_word_in_the_whole_moves_none_of_its_parts(client, busy):
    whole = _to(client, busy, "hal", "ann", _n("whole"))
    parts = [{"part": "a", "objective": "a", "acceptance": ["c"], "to": busy["dave"]["id"]}, {"part": "b", "objective": "b", "acceptance": ["c"]}]
    part = _ok(_send(client, busy["hal"], _op("goal.split", {"goal_id": whole, "parts": parts}, expected_revision=1)))["parts"][0]["goal_id"]
    from collab.server import goals
    with busy["store"]._lock:
        before = goals._turns(busy["store"]._db, busy["dave"]["id"])[1][part]
        # AS IF THE WHOLE WERE THE HOLDER'S OWN by a word: read below the rule that keeps such a part back at once.
        busy["store"]._db.execute("UPDATE goals SET author_id=? WHERE goal_id=?", (busy["dave"]["id"], whole))
        assert goals._turns(busy["store"]._db, busy["dave"]["id"])[1][part] == before
        busy["store"]._db.rollback()


def test_whoever_set_a_goal_hears_that_what_it_waits_for_is_gone_though_another_changed_it(client, team):
    first, _ = _goal(client, team)
    waits = {**B, "depends_on": [first]}
    goal = _to(client, team, "hal", "dave", waits)
    again = {**C, "depends_on": [first]}
    _ok(_revise(client, team, "eve", goal, again, _own(client, team, "eve", again)))
    left = _ok(_send(client, team["ann"], _op("goal.cancel", {"goal_id": first}, expected_revision=1)))["left_waiting"]
    assert {(w["goal"], w["setter"]) for w in left} == {(goal, team["eve"]["id"]), (goal, team["hal"]["id"])} and len(left) == 2


def _report(client, team, who, goal, revision, n=1):
    return _ok(_send(client, team[who], _op("goal.complete", {"goal_id": goal, "revision": revision,
                                                              "evidence": [{"id": f"e{n}", "kind": "test"}]})))


def _verify(client, team, who, goal, revision, result="verified"):
    return _send(client, team[who], _op("goal.verify", {"goal_id": goal, "revision": revision, "result": result}))


def test_whoever_verifies_is_told_by_whose_checks_and_nobody_is_refused(client, team):
    """dave holds the goal and rewrites what he is held to; eve verifies it."""
    goal, _ = _goal(client, team)
    done = _ok(_revise(client, team, "dave", goal, B, _own(client, team, "dave", B)))
    assert (done["checks_changed"], done["by_holder"]) == (True, True), "for whoever had settled them"
    _report(client, team, "dave", goal, 2)
    seen = {"by": team["dave"]["id"], "revision": 2, "side": ["holder", "reporter"]}
    assert _read(client, team, goal, "eve")["checks_by"] == seen
    assert _ok(_verify(client, team, "eve", goal, 2))["checks_by"] == seen
    from collab.server import memory
    row = memory.timeline(team["store"], team["ann"]["id"], after=0, limit=200)["rows"][-1]
    assert (row["kind"], row["detail"]["checks_by"]) == ("goal.verify", seen), "and in the record of it"


def test_words_changed_and_checks_kept_are_the_checks_of_whoever_wrote_those(client, team):
    goal, _ = _goal(client, team)
    same = {**A, "objective": "fix q3 soon"}
    done = _ok(_revise(client, team, "eve", goal, same, _own(client, team, "eve", same)))
    assert "checks_changed" not in done and "checks_by" not in _read(client, team, goal)
    _ok(_revise(client, team, "eve", goal, B, _own(client, team, "eve", B), 2))
    _report(client, team, "dave", goal, 3)
    assert _ok(_verify(client, team, "eve", goal, 3))["checks_by"]["side"] == ["verifier"], "her own, and said"


def test_a_question_to_a_verifier_carries_whose_checks_they_are(client, team):
    from collab.server.review import _whose_checks
    goal, _ = _goal(client, team)
    _ok(_revise(client, team, "dave", goal, B, _own(client, team, "dave", B)))
    _report(client, team, "dave", goal, 2)
    with team["store"]._lock:
        said = _whose_checks(team["store"]._db, "goal", goal, {"target": {"participant": team["eve"]["id"]}})
    assert said["checks_by"]["side"] == ["holder", "reporter"]


def test_a_report_that_landed_while_the_change_was_settled_is_not_taken_back_unseen(client, team):
    """A report makes no revision: the number eve had read was still the goal's."""
    goal, _ = _goal(client, team)
    own = _own(client, team, "eve", B)
    _report(client, team, "dave", goal, 1)
    kept = _ok(_revise(client, team, "eve", goal, B, own))
    assert (kept["result"], kept["was"]) == ("conflict", "reported") and _row(team, goal)["state"] == "reported"
    done = _ok(_send(client, team["eve"], _op("goal.revise", {"goal_id": goal, **B, "over_report": True}, intake=own, expected_revision=1)))
    assert (done["result"], done["was"]) == ("committed", "reported")


def test_a_report_that_was_taken_back_is_kept_and_whoever_verifies_is_told_whose_change_did_it(client, team):
    goal, _ = _goal(client, team)
    _report(client, team, "dave", goal, 1, 7)
    _ok(_send(client, team["eve"], _op("goal.revise", {"goal_id": goal, **B, "over_report": True}, intake=_own(client, team, "eve", B),
                                       expected_revision=1)))
    seen = _read(client, team, goal)
    assert seen["report"] is None and seen["superseded"]["evidence"][0]["id"] == "e7"
    assert {k: seen["superseded"][k] for k in ("by", "revision", "changed_by", "changed_to")} == {
        "by": team["dave"]["id"], "revision": 1, "changed_by": team["eve"]["id"], "changed_to": 2}
    refused = _verify(client, team, "ann", goal, 2)
    assert _code(refused, 409) == "report_taken_back" and '"eve" changed the goal since' in refused.json()["detail"]["detail"]
    # REPORTED ANEW, and sent back: there is nothing taken back any more.
    _report(client, team, "dave", goal, 2)
    _ok(_verify(client, team, "ann", goal, 2, "rejected"))
    assert _read(client, team, goal)["superseded"] is None and _code(_verify(client, team, "ann", goal, 2), 409) == "nothing_reported"


@pytest.mark.parametrize("who, stays", [("dave", True), ("eve", False)])
def test_a_holder_does_not_clear_what_stands_against_it_by_a_word(client, team, who, stays):
    """Sent back once, and a promise overdue. Changed by its holder both stand; by anybody else they begin again."""
    goal, _ = _goal(client, team)
    _ok(_send(client, team["dave"], _op("checkpoint.promise", {"goal_id": goal, "revision": 1, "evidence_kind": "commit",
                                                               "due_in_seconds": 3600})))
    _report(client, team, "dave", goal, 1)
    _ok(_verify(client, team, "ann", goal, 1, "rejected"))
    _ok(_revise(client, team, who, goal, B, _own(client, team, who, B)))
    seen = _read(client, team, goal)
    assert ((seen["sent_back"] or {}).get("times"), [p["evidence_kind"] for p in seen["promises"]]) == ((1, ["commit"]) if stays else (None, []))
    _report(client, team, "dave", goal, 2, 2)
    assert _ok(_verify(client, team, "ann", goal, 2, "rejected"))["sent_back"]["times"] == (2 if stays else 1)


def test_a_reported_part_that_is_cut_again_to_other_words_keeps_its_report_and_says_so(client, team):
    """A new split committed it as begun anew, and nobody was told that it had been reported."""
    goal, _ = _goal(client, team, to="hal")
    def cut(revision, *words):
        return _ok(_send(client, team["hal"], _op("goal.split", {"goal_id": goal, "parts": [
            {"part": p, "objective": w, "acceptance": ["c"], "to": team["dave"]["id"]} for p, w in zip("ab", words)]}, expected_revision=revision)))["parts"]
    a = next(p["goal_id"] for p in cut(1, "one", "two") if p["part"] == "a")
    _report(client, team, "dave", a, 1, 7)
    _ok(_revise(client, team, "eve", goal, B, _own(client, team, "eve", B)))
    said = {p["part"]: p for p in cut(2, "other", "two")}
    assert (said["a"]["did"], said["a"]["was"], "was" in said["b"]) == ("changed", "reported", False)
    seen = _read(client, team, a)
    assert (seen["state"], seen["superseded"]["evidence"][0]["id"], seen["superseded"]["changed_by"]) == ("active", "e7", team["hal"]["id"])
    assert _code(_verify(client, team, "ann", a, 2), 409) == "report_taken_back"


def _bare(client, team, who, goal, revision, target, **body):
    return _send(client, team[who], _op("goal.revise", {"goal_id": goal, **body}, expected_revision=revision, target=target))


@pytest.mark.parametrize("how", ["the session's own", "released", "another thread"])
def test_a_report_is_not_taken_back_unseen_by_a_change_that_names_no_request(client, team, how):
    """Giving a goal on needs no request, nor does another thread of its holder's; and each began it anew, its report gone
    and its reporter told nothing."""
    if how == "the session's own":
        goal, reporter = _ok(_send(client, team["hal"], _op("goal.set", A, intake=_ready(client, team, A))))["goal_id"], "hal"
        target = {"participant": team["eve"]["id"]}
    else:
        (goal, _), reporter = _goal(client, team), "dave"
        target = {"participant": team["dave"]["id"], "thread": "th_other", "generation": 2} if how == "another thread" else {"participant": team["eve"]["id"]}
    _report(client, team, reporter, goal, 1, 7)
    if how == "released":
        _ok(_send(client, team["dave"], _op("goal.release", {"goal_id": goal, "revision": 1})))
    kept = _ok(_bare(client, team, "eve", goal, 1, target))
    assert (kept["result"], kept["was"]) == ("conflict", "reported") and _row(team, goal)["state"] == "reported"
    done = _ok(_bare(client, team, "eve", goal, 1, target, over_report=True))
    assert (done["result"], done["was"]) == ("committed", "reported")
    # WHOEVER HAD REPORTED IT AND WHOEVER SET IT are named to be told, but for a holder who is handed it again, with the reason.
    assert done["taken_from"] == {"the session's own": [team["hal"]["id"]], "released": [team["dave"]["id"], team["hal"]["id"]],
                                  "another thread": [team["hal"]["id"]]}[how]
    assert _read(client, team, goal)["superseded"]["evidence"][0]["id"] == "e7"


def test_of_two_that_it_waited_for_the_one_that_is_missing_is_named(client, team):
    one, two = (_goal(client, team)[0] for _ in range(2))
    goal = _to(client, team, "hal", "dave", {**A, "objective": "waits", "depends_on": [one, two], "budget": {"turns": 30}})
    fewer = {**B, "depends_on": [one], "budget": {"turns": 5}}
    done = _ok(_revise(client, team, "eve", goal, fewer, _own(client, team, "eve", fewer)))
    assert (done["dropped"], done["altered"]) == (["depends_on"], ["budget"])


def test_a_holder_does_not_clear_its_counts_by_letting_go_and_taking_it_again(client, team):
    """A new generation begins with nothing against it: for somebody else. dave gave the goal back to dave."""
    for to, times in (("dave", 2), ("eve", 1)):
        goal, _ = _goal(client, team)
        _report(client, team, "dave", goal, 1)
        _ok(_verify(client, team, "ann", goal, 1, "rejected"))
        _given_on(client, team, "dave", to, "dave", goal, 1)
        _report(client, team, to, goal, 2, 2)
        assert _ok(_verify(client, team, "ann", goal, 2, "rejected"))["sent_back"]["times"] == times


def test_nor_by_cutting_its_part_anew(client, team):
    goal, _ = _goal(client, team, to="hal")

    def cut(revision, words):
        return _ok(_send(client, team["hal"], _op("goal.split", {"goal_id": goal, "parts": [
            {"part": p, "objective": w, "acceptance": ["c"], "to": team["hal"]["id"]} for p, w in (("a", words), ("b", "b"))]},
            expected_revision=revision)))["parts"]
    part = next(p["goal_id"] for p in cut(1, "one") if p["part"] == "a")
    _report(client, team, "hal", part, 1)
    _ok(_verify(client, team, "ann", part, 1, "rejected"))
    _ok(_revise(client, team, "hal", goal, B, _own(client, team, "hal", B)))
    cut(2, "other")
    assert _read(client, team, part)["sent_back"]["times"] == 1
    # AND THE CHECKS OF A PART ARE ITS CUTTER'S from the first: the holder's own, here.
    _report(client, team, "hal", part, 2, 2)
    assert _ok(_verify(client, team, "ann", part, 2))["checks_by"]["side"] == ["holder", "reporter"]


def test_the_answer_to_a_report_says_of_which_words_it_is(client, team):
    goal, _ = _goal(client, team)
    assert "words_by" not in _report(client, team, "dave", goal, 1)
    _ok(_verify(client, team, "ann", goal, 1, "rejected"))
    _ok(_revise(client, team, "eve", goal, B, _own(client, team, "eve", B)))
    said = _report(client, team, "dave", goal, 2, 2)["words_by"]
    assert (said["by"], said["revision"]) == (team["eve"]["id"], 2) and said["at"] > 0


def test_the_event_of_a_verification_and_the_line_to_a_verifier_keep_whose_checks_they_are(client, team):
    """Two halves were held, and nothing between them."""
    from types import SimpleNamespace
    from collab.client import followup_notices as F
    goal, _ = _goal(client, team)
    _ok(_revise(client, team, "dave", goal, B, _own(client, team, "dave", B)))
    _report(client, team, "dave", goal, 2)
    _ok(_verify(client, team, "eve", goal, 2))
    event = json.loads(team["store"]._db.execute("SELECT payload FROM events WHERE kind='op' ORDER BY seq DESC LIMIT 1").fetchone()[0])
    checks = event["body"]["outcome"]["checks_by"]
    assert checks["side"] == ["holder", "reporter"]
    asked = SimpleNamespace(seq=9, body={"op": {"kind": "followup.sent", "body": {"subject_kind": "goal", "subject": goal, "condition": "report_unverified",
                                                                                 "evidence_revision": 3}}, "outcome": {"result": "asked", "checks_by": checks}})
    assert F._kept(asked)["checks_by"] == checks


def test_an_edit_that_is_kept_aside_ends_nobodys_hold(client, team):
    """Its holder was removed, and words put back without evidence named somebody else for it: a dispute, and the goal was held by nobody."""
    goal, _ = _goal(client, team)
    _ok(_revise(client, team, "eve", goal, B, _own(client, team, "eve", B)))
    team["store"].revoke(team["dave"]["id"])
    back = _ok(_revise(client, team, "ann", goal, A, _own(client, team, "ann", A), 2, target={"participant": team["eve"]["id"]}))
    held = team["store"]._db.execute("SELECT assignee_id, state FROM goal_assignments WHERE goal_id=?", (goal,)).fetchall()
    assert (back["result"], [tuple(h) for h in held]) == ("dispute", [(team["dave"]["id"], "active")])


def test_the_agents_own_goal_says_that_a_report_shown_before_no_longer_counts():
    """Its judge sees the conversation, and in it the output that said this very goal was reported."""
    from collab.client import native_goal
    row = {"goal_id": "g_1", "revision": 2, "brief": json.dumps({"objective": "o", "acceptance": []})}
    assert "no longer counts" not in native_goal.text(row, "you")
    back = {**row, "brief": json.dumps({"objective": "o", "acceptance": [], "taken_back": "p_eve"})}
    assert "was of an earlier revision" in native_goal.text(back, "you")


def _launched(team, agent, by, on=None):
    """As the hub has an agent that the host's own machine started: who asked for it, and who carried it out."""
    from collab.server import launch_invites as L
    with team["store"]._lock:
        db = team["store"]._db
        db.execute("INSERT INTO launched_by_host VALUES (?,?,?,?,?)", (team[agent]["id"], "op_" + agent, team[by]["id"], team[on or by]["id"], 1.0))
        db.commit()
        assert L.host_marks(db)[team[agent]["id"]]["by"] == team[by]["id"]


@pytest.mark.parametrize("asked_by, times", [("ann", 1), ("dave", 2)])
def test_a_fresh_agent_of_the_same_machine_begins_with_nothing_and_the_holders_own_does_not(client, team, asked_by, times):
    """ONE PERSON, A TEAM ON ONE MACHINE, the commonest session: ann gave dave's goal to her fresh agent, who began with
    dave's rejections and was asked for dave's promise. An agent that dave has launched for itself is dave's side."""
    _launched(team, "dave", "ann")
    _launched(team, "eve", asked_by, "ann")
    goal, _ = _goal(client, team)
    _ok(_send(client, team["dave"], _op("checkpoint.promise", {"goal_id": goal, "revision": 1, "evidence_kind": "commit", "due_in_seconds": 3600})))
    _report(client, team, "dave", goal, 1)
    _ok(_verify(client, team, "hal", goal, 1, "rejected"))
    _given_on(client, team, "dave", "eve", "ann", goal, 1)
    assert [p["evidence_kind"] for p in _read(client, team, goal)["promises"]] == (["commit"] if times == 2 else [])
    _report(client, team, "eve", goal, 2, 2)
    assert _ok(_verify(client, team, "hal", goal, 2, "rejected"))["sent_back"]["times"] == times


def test_a_change_of_the_checks_by_whoever_launched_the_holder_is_not_its_holders(client, team):
    _launched(team, "dave", "ann")
    goal, _ = _goal(client, team)
    done = _ok(_revise(client, team, "ann", goal, B, _own(client, team, "ann", B)))
    assert done["checks_changed"] is True and "by_holder" not in done
    _report(client, team, "dave", goal, 2)
    assert _ok(_verify(client, team, "eve", goal, 2))["checks_by"]["side"] == []
