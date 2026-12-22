"""Every participant has one reviewer — the hub half: which assignment it confirms (R3.2, plan 4.4).

HUB HALF ONLY. The rule itself (`collab.review_rule`) has its own cases in
test_who_reviews_whom_is_one_rule.py; here the hub builds the roster it is
asked about — who is a member, publishes `review: periodic` and is present —
and confirms only the reviewer the rule selects from it. Sending the
assignment when the roster changes, and «coverage restored within two
intervals after a reviewer stops», are the daemon's review loop.
"""

from __future__ import annotations

import json

import pytest

from collab import orchestration_schema as schema
from collab.rendezvous import lowest
from collab.server import review
from review_subjects import said

OPS = "/ext/collab/v1/ops"
HERE, THERE = "m_00000000000000aa", "m_00000000000000bb"


def _h(token):
    return {"Collab-Protocol-Major": "2", "Collab-Version": "2.0.0", "Authorization": f"Bearer {token}"}


def _join(client, session, name, machine=HERE):
    r = client.post("/ext/collab/v1/join", json={
        "protocol_major": 2, "version": "2.0.0", "invite": session["invite"], "name": name,
        "hello": {"machine_id": machine, "orchestration": 1}})
    assert r.status_code == 200, r.text
    return r.json()


def _op(kind, body, **extra):
    return {"op_id": schema.new_op_id(), "kind": kind, "session": "s_test", "body": said(kind, body),
            **extra}


class Team:
    """bob, who does not review; on its machine two who do, `first` the one the
    rule picks for bob and `second` the next; and `far`, a reviewer elsewhere."""

    def __init__(self, client, session):
        self.client, self.store = client, session["store"]
        self.people = {n: _join(client, session, n) for n in ("bob", "ann", "cal")}
        self.people["far"] = _join(client, session, "far", THERE)
        for name in ("ann", "cal", "far"):
            self.reviews(name)
        self.first = self.pick("bob", "ann", "cal")
        self.second = "cal" if self.first == "ann" else "ann"

    def pick(self, subject, *names):
        chosen = lowest([self.id(n) for n in names], self.id(subject))
        return next(n for n in names if self.id(n) == chosen)

    def reviews(self, name, review="periodic"):
        self.rev = getattr(self, "rev", 0) + 1
        r = self.client.put("/ext/collab/v1/capabilities", headers=_h(self.people[name]["token"]),
                            json={"rev": self.rev, "cli": "codex", "review": review})
        assert r.status_code == 200, r.text

    def id(self, name):
        return self.people[name]["id"]

    def send(self, who, op):
        return self.client.post(OPS, headers=_h(self.people[who]["token"]), json=op)

    def assign(self, who, named=None, subject=None, behind=0):
        roster = self.client.get("/ext/collab/v1/capabilities",
                                 headers=_h(self.people[who]["token"])).json()["roster_rev"]
        return self.send(who, _op("review.assign", {
            "subject": subject or self.id("bob"), "reviewer": self.id(named or who),
            "roster_generation": roster - behind}))

    def ask(self, who, subject=None, evidence=1):
        return self.send(who, _op("followup.sent", {
            "subject": subject or self.id("bob"), "condition": "no_progress", "evidence_revision": evidence,
            "question": "what is blocking you?"}, target={"participant": self.id("bob")}))

    def evidence(self, goal):
        return self.client.get(f"/ext/collab/v1/goals/{goal}",
                               headers=_h(self.people["ann"]["token"])).json()["goal"]["evidence_seq"]

    def last(self):
        with self.store._lock:
            return self.store._db.execute("SELECT MAX(seq) FROM events").fetchone()[0]

    def present(self, name, here):
        with self.store._lock:
            self.store._db.execute("UPDATE capabilities SET updated_at=" +
                                   ("strftime('%s','now')" if here else "0") +
                                   " WHERE participant_id=?", (self.id(name),))
            self.store._db.commit()


@pytest.fixture()
def team(client, session, monkeypatch):
    from collab.server import policy
    monkeypatch.setattr(policy, "INTAKE_REQUIRED_FOR_COMMITTED_GOALS", False)
    session["store"].set_policy("shared", set_by="test")
    for limiter in session["app"].state.operation_budgets.values():
        monkeypatch.setattr(limiter, "allow", lambda key: True)
    return Team(client, session)


def _made(response):
    assert response.status_code == 200, response.text
    outcome = response.json()["operation"]
    return outcome["result"], outcome["generation"], outcome["coverage"]


def _refused(response, status, code):
    assert (response.status_code, response.json()["detail"]["code"]) == (status, code), response.text
    return response.json()["detail"]


def test_only_the_reviewer_the_rule_selects_is_confirmed_whoever_sends_it(team):
    """Anybody could name anybody, itself included, and the subject's
    follow-ups were then that one's alone (6h)."""
    for named in (team.second, "far"):
        said = _refused(team.assign(named), 409, "presence_changed")
        assert said["selected"] == team.id(team.first)
    _refused(team.assign("bob"), 403, "not_selected")
    assert _made(team.assign("far", named=team.first)) == ("assigned", 1, "local")
    assert _made(team.assign(team.first)) == ("already_assigned", 1, "local")


def test_a_correct_daemon_overtaken_by_presence_is_told_who_is_selected_now(team):
    """Presence does not move the roster generation, so with an up-to-date
    `roster_rev` the refusal gave no reason and nothing to do about it."""
    team.present(team.first, False)
    said = _refused(team.assign(team.first), 409, "presence_changed")
    assert said["selected"] == team.id(team.second)
    assert _made(team.assign("bob", named=team.second)) == ("assigned", 1, "local")
    # One whose loop is off, or in single mode one that is not the
    # orchestrator, would be selected by no presence at all.
    team.reviews(team.first, "off")
    _refused(team.assign(team.first), 403, "not_selected")


def test_an_assignment_is_confirmed_against_the_roster_it_was_computed_from(team):
    _refused(team.assign(team.first, behind=1), 409, "stale_roster")


@pytest.mark.parametrize("gone", ["away", "off"])
def test_a_reviewer_that_stops_is_replaced_and_its_late_follow_up_refused(team, gone):
    team.assign(team.first)
    if gone == "away":
        team.present(team.first, False)
    else:
        team.reviews(team.first, "off")
    assert _made(team.assign(team.second)) == ("assigned", 2, "local")
    _refused(team.ask(team.first), 409, "not_reviewer")
    assert team.ask(team.second).status_code == 200


def test_another_machine_covers_only_when_nobody_local_reviews(team):
    for name in ("ann", "cal"):
        team.reviews(name, "off")
    assert _made(team.assign("far")) == ("assigned", 1, "cross-machine")
    team.reviews("ann")
    _refused(team.assign("far"), 409, "presence_changed")


def test_a_participant_reviews_itself_only_as_its_machines_one_reviewer(team):
    """`reviewer == subject` was confirmed for anybody who sent it (R6-13)."""
    _refused(team.assign("ann", subject=team.id("ann")), 403, "not_selected")
    assert _made(team.assign("far", subject=team.id("far"))) == ("assigned", 1, "self-review")
    # The same reviewer reached another way is said again: a dashboard draws it.
    team.reviews("cal", "off")
    assert _made(team.assign("ann", subject=team.id("cal"))) == ("assigned", 1, "local")
    assert _made(team.assign("ann", subject=team.id("ann"))) == ("assigned", 1, "self-review")


def test_a_session_of_one_is_covered_by_itself_or_by_nobody(team):
    for name in ("bob", "ann", "cal"):
        team.store.revoke(team.id(name))
    assert _made(team.assign("far", subject=team.id("far"))) == ("assigned", 1, "self-review")
    team.reviews("far", "off")
    _refused(team.assign("far", subject=team.id("far")), 409, "uncovered")


def test_nobody_is_confirmed_when_nobody_reviews(team):
    for name in ("ann", "cal", "far"):
        team.reviews(name, "off")
    _refused(team.assign("ann"), 409, "uncovered")
    assert team.ask("far").status_code == 200, "an uncovered subject is anybody's to ask about"


def test_in_single_mode_the_orchestrator_reviews_everybody(team):
    team.store.set_policy("single", orchestrator_id=team.id("far"), set_by="test")
    _refused(team.assign(team.first), 403, "not_selected")
    assert _made(team.assign("far")) == ("assigned", 1, "local")
    assert _made(team.assign("far", subject=team.id("far"))) == ("assigned", 1, "self-review")


def test_a_goals_follow_ups_are_for_its_holders_reviewer(team):
    """An issue is about a goal, a reviewer is a participant's. Looked up by
    the goal's own id, nobody was ever its reviewer."""
    team.send("bob", _op("goal.set", {"goal_id": "g_1", "objective": "x"},
                         target={"participant": team.id("bob")}))
    _refused(team.assign("far", subject="g_1"), 409, "presence_changed")
    assert _made(team.assign(team.first, subject="g_1")) == ("assigned", 1, "local")
    assert _made(team.assign(team.first)) == ("already_assigned", 1, "local")
    _refused(team.ask("far", subject="g_1"), 409, "not_reviewer")
    assert team.ask(team.first, subject="g_1", evidence=team.evidence("g_1")).status_code == 200
    # The goal passes to its reviewer, which is not its own holder's reviewer.
    team.send("bob", _op("goal.release", {"goal_id": "g_1", "revision": 1}))
    moved = team.send("bob", _op("goal.revise", {"goal_id": "g_1", "objective": "y"},
                                 expected_revision=1, target={"participant": team.id(team.first)}))
    assert moved.json()["operation"]["result"] == "committed"
    assert _made(team.assign(team.second, subject=team.id(team.first)))[0] == "assigned"
    _refused(team.ask(team.first, subject="g_1", evidence=team.evidence("g_1")), 409, "not_reviewer")
    assert team.ask(team.second, subject="g_1", evidence=team.evidence("g_1")).status_code == 200


def _task(team, who, **body):
    return team.client.post("/ext/collab/v1/tasks", headers=_h(team.people[who]["token"]), json=body)


def test_a_task_cannot_be_proposed_under_an_id_that_reads_as_somebodys_or_a_goals(team):
    for taken in (team.id("bob"), "p_nobody_yet", "g_1"):
        r = _task(team, "far", action="propose", id=taken, title="x")
        assert r.status_code == 400 and "another kind" in r.json()["detail"], (taken, r.text)
        r = team.client.post("/ext/collab/v1/projects", headers=_h(team.people["far"]["token"]),
                             json={"action": "propose", "id": taken, "title": "x"})
        assert r.status_code == 400, (taken, r.text)
    assert _task(team, "far", action="propose", id="pr_239", title="x").status_code == 200


@pytest.mark.parametrize("kind, subject", [("participant", None), ("machine", HERE),
                                           ("thread", "refunds-thread"), ("goal", "g_1")])
def test_a_task_speaks_for_nothing_else_that_has_its_id(team, kind, subject):
    """bob proposed a task under a machine's id, or a thread's label, claimed
    it, and everybody's follow-up on that subject was refused but his own
    reviewer's (R8H-1; R7H-2 for a participant's). Here the task is put there
    directly, so no list of forbidden ids has a part in it."""
    if kind == "goal":
        team.send("far", _op("goal.set", {"goal_id": "g_1", "objective": "x"},
                             target={"participant": team.id("far")}))
    subject = subject or team.id("ann")
    team.assign(team.first)                                  # bob has a reviewer
    team.store.upsert_task(subject, title="x", state="working", owner="bob", owner_id=team.id("bob"),
                           room="general", created_by="bob")
    body = {"subject": subject, "subject_kind": kind, "condition": "no_progress",
            "evidence_revision": team.evidence("g_1") if kind == "goal" else 1}
    asked = team.send("far", _op("followup.sent", {**body, "question": "well?"},
                                 target={"participant": team.id("bob")}))
    assert asked.status_code == 200, asked.text
    # The task itself is bob's, and an issue about it is another issue.
    _refused(team.send("far", _op("followup.sent", {**body, "subject_kind": "task", "evidence_revision": 1,
                                                    "question": "well?"},
                                  target={"participant": team.id("bob")})), 409, "not_reviewer")
    with team.store._lock:
        assert review.about(team.store._db, "task", subject) == team.id("bob")
        assert review.about(team.store._db, kind, subject) != team.id("bob")


@pytest.mark.parametrize("kind", ["participant", "goal", "task", "dispute"])
def test_a_subject_of_a_kind_that_has_no_such_thing_is_refused(team, kind):
    """The id is real, as something else."""
    team.send("far", _op("goal.set", {"goal_id": "g_1", "objective": "x"},
                         target={"participant": team.id("far")}))
    subject = "g_1" if kind != "goal" else team.id("bob")
    for op, extra in (("review.finding", {}), ("review.resolve", {}), ("recovery.attempt", {})):
        _refused(team.send("ann", _op(op, {"subject": subject, "subject_kind": kind, "condition": "x",
                                           "evidence_revision": 1, **extra})), 404, "unknown_subject")
    assert team.send("ann", _op("review.finding", {"subject": subject, "condition": "x",
                                                   "evidence_revision": 1, "subject_kind": "shoe"})
                     ).status_code == 400


def test_an_outsider_learns_nothing_of_a_private_rooms_task(team):
    """`presence_changed` named the task's owner to anybody who guessed its id
    (R7H-11). The answer is now the one for a task that does not exist."""
    made = team.client.post("/ext/collab/v1/rooms", headers=_h(team.people["bob"]["token"]),
                            json={"name": "secret", "private": True, "members": [team.first]})
    assert made.status_code == 200, made.text
    assert _task(team, "bob", action="propose", id="T-1", title="x", room="secret").status_code == 200
    assert _task(team, "bob", action="claim", id="T-1").status_code == 200
    for named in ("far", team.first, "bob"):
        hidden, none = (team.assign("far", named=named, subject=s) for s in ("T-1", "T-2"))
        assert hidden.status_code == none.status_code == 404
        assert hidden.text.replace("T-1", "T-2") == none.text and team.id("bob") not in hidden.text
    # Nor by anything else that can be said about it.
    for op in ("review.finding", "review.resolve", "recovery.attempt", "followup.sent"):
        hidden, none = (team.send("far", _op(op, {"subject": s, "condition": "x", "evidence_revision": 1},
                                             **({"target": {"participant": team.id("bob")}}
                                                if op == "followup.sent" else {}))) for s in ("T-1", "T-2"))
        assert hidden.status_code == 404 and hidden.text.replace("T-1", "T-2") == none.text
    # Nor by a member who reviews it: the operation would be told to the whole session (R10H-7).
    _refused(team.assign(team.first, subject="T-1"), 409, "room_private")
    # Bob himself is reviewed as anybody is.
    assert _made(team.assign(team.first)) == ("assigned", 1, "local")


def test_a_tasks_follow_ups_are_for_its_owners_reviewer(team):
    assert _task(team, "bob", action="propose", id="T-1", title="x").status_code == 200
    assert _task(team, "bob", action="claim", id="T-1").status_code == 200
    team.assign(team.first)
    _refused(team.ask("far", subject="T-1"), 409, "not_reviewer")
    assert team.ask(team.first, subject="T-1").status_code == 200


def test_a_self_review_keeps_nobody_from_asking(team):
    """The harm of R6-13: confirmed as its own reviewer, a participant made
    everybody else's follow-ups about it `not_reviewer`."""
    far = team.id("far")
    assert _made(team.assign("far", subject=far)) == ("assigned", 1, "self-review")
    assert team.ask("far", subject=far).json()["operation"]["result"] == "asked"
    # It asked itself first; that is neither a claim on the issue nor an answer.
    taken = team.ask("bob", subject=far).json()["operation"]
    assert (taken["result"], taken["handler"], taken["generation"]) == ("asked", team.id("bob"), 2)
    _refused(team.ask("ann", subject=far), 409, "already_asked")


def test_the_one_an_issue_is_about_ends_it_only_as_a_confirmed_self_review(team):
    far = team.id("far")
    team.send("bob", _op("goal.set", {"goal_id": "g_1", "objective": "x"},
                         target={"participant": team.id("bob")}))

    def body(subject):
        return {"subject": subject, "condition": "no_progress",
                "evidence_revision": team.evidence("g_1") if subject == "g_1" else 1}
    for who, subject in (("bob", "g_1"), ("far", far)):
        team.send(who, _op("review.finding", body(subject)))
        _refused(team.send(who, _op("review.resolve", body(subject))), 403, "not_reviewer")
    # Raised by whom it is about, it is anybody else's to end.
    ended = team.send("ann", _op("review.resolve", body("g_1"))).json()["operation"]
    assert ended["result"] == "resolved"
    team.assign("far", subject=far)
    assert team.send("far", _op("review.resolve", body(far))).json()["operation"]["result"] == "resolved"
    # …and even then its own word closes nothing to the others.
    again = team.send("ann", _op("review.finding", body(far))).json()["operation"]
    assert (again["result"], again["generation"], again["handler"]) == ("recorded", 2, team.id("ann"))
    team.send("ann", _op("review.resolve", body(far)))
    _refused(team.send("bob", _op("review.finding", body(far))), 409, "issue_resolved")


def test_recording_a_finding_makes_nobody_its_judge(team):
    """far recorded one at the goal's true evidence and, as its handler, ended
    it; the reviewer was then refused until new evidence, which a stalled goal
    never brings (R7H-3)."""
    team.assign(team.first)
    body = {"subject": team.id("bob"), "condition": "no_progress", "evidence_revision": 1}
    assert team.send("far", _op("review.finding", body)).status_code == 200
    _refused(team.send("far", _op("review.resolve", body)), 403, "not_reviewer")
    assert team.send(team.first, _op("review.finding", body)).json()["operation"]["result"] == "coalesced"
    assert team.ask(team.first).status_code == 200
    assert team.send(team.first, _op("review.resolve", body)).json()["operation"]["result"] == "resolved"
    _refused(team.send("far", _op("review.finding", body)), 409, "issue_resolved")


@pytest.mark.parametrize("who", ["bob", "far"])
def test_nobody_gets_ahead_of_the_reviewer_of_a_stalled_goal(team, who):
    """The stalled holder, or anybody, recorded a finding at the log's end; the
    reviewer, keyed by the goal's own evidence, was stale for as long as the
    stall lasted (R7H-4)."""
    team.send("bob", _op("goal.set", {"goal_id": "g_1", "objective": "x"},
                         target={"participant": team.id("bob")}))
    team.assign(team.first)
    true = team.evidence("g_1")

    def finding(sender, evidence):
        return team.send(sender, _op("review.finding", {
            "subject": "g_1", "condition": "no_progress", "evidence_revision": evidence}))
    assert team.last() > true
    _refused(finding(who, team.last()), 409, "unknown_evidence")
    _refused(finding(who, true - 1), 409, "stale_evidence")
    assert finding(team.first, true).json()["operation"]["result"] == "recorded"
    assert team.ask(team.first, subject="g_1", evidence=true).status_code == 200
    assert team.send(team.first, _op("review.resolve", {
        "subject": "g_1", "condition": "no_progress", "evidence_revision": true})).status_code == 200


def test_nobody_gets_ahead_of_the_reviewer_of_a_participant(team):
    """The hub knows no evidence number for a participant, so there the
    reviewer's word goes before anybody else's number."""
    team.assign(team.first)

    def finding(sender, evidence):
        return team.send(sender, _op("review.finding", {
            "subject": team.id("bob"), "condition": "no_progress", "evidence_revision": evidence}))
    far = finding("far", team.last()).json()["operation"]
    assert far["result"] == "recorded"
    mine = finding(team.first, 2).json()["operation"]
    assert (mine["result"], mine["handler"], mine["generation"]) == ("recorded", team.id(team.first), 2)
    assert team.ask(team.first, evidence=2).status_code == 200
    # Nor afterwards, which would reopen the question it has just asked.
    late = finding("far", team.last()).json()["operation"]
    assert (late["result"], late["generation"]) == ("coalesced", 2)
    _refused(team.ask(team.first, evidence=2), 409, "already_asked")
    assert finding(team.first, team.last()).json()["operation"]["generation"] == 3, "its own new evidence"


def test_an_end_from_before_there_was_a_reviewer_does_not_bind_one(team):
    """The same silence, bought a moment earlier."""
    body = {"subject": team.id("bob"), "condition": "no_progress", "evidence_revision": 1}
    team.send("far", _op("review.finding", body))
    assert team.send("far", _op("review.resolve", body)).json()["operation"]["result"] == "resolved"
    team.assign(team.first)
    _refused(team.send("far", _op("review.finding", body)), 409, "issue_resolved")
    again = team.send(team.first, _op("review.finding", body)).json()["operation"]
    assert (again["result"], again["generation"]) == ("recorded", 2)
    # What the reviewer itself ended stays ended, for it as for everybody.
    team.send(team.first, _op("review.resolve", body))
    _refused(team.send(team.first, _op("review.finding", body)), 409, "issue_resolved")


def test_setting_an_issue_aside_does_not_buy_its_question_a_second_time(team):
    """The reviewer asked, its loop was off for a moment, somebody set the
    issue aside, and back again it could ask the same once more (R8H-6)."""
    for name in (team.second, "far"):
        team.reviews(name, "off")
    team.assign(team.first)
    body = {"subject": team.id("bob"), "condition": "no_progress", "evidence_revision": 1}
    assert team.ask(team.first).status_code == 200
    team.reviews(team.first, "off")
    assert team.send("far", _op("review.resolve", body)).status_code == 200
    team.reviews(team.first)
    _refused(team.ask(team.first), 409, "already_asked")
    # It may still find it open again, which does not unask the question…
    assert team.send(team.first, _op("review.finding", body)).json()["operation"]["result"] == "recorded"
    _refused(team.ask(team.first), 409, "already_asked")
    # …and new evidence is a new question.
    assert team.ask(team.first, evidence=2).status_code == 200


def test_the_confirmed_reviewer_takes_a_finding_another_made(team):
    team.send("far", _op("review.finding", {"subject": team.id("bob"), "condition": "no_progress",
                                            "evidence_revision": 1}))
    team.assign(team.first)
    taken = team.ask(team.first).json()["operation"]
    assert (taken["result"], taken["handler"], taken["generation"]) == ("asked", team.id(team.first), 2)


@pytest.mark.parametrize("gone", ["off", "away"])
def test_a_reviewer_that_stops_with_nobody_to_replace_it_holds_nobody_back(team, gone):
    """Everybody's follow-ups were `not_reviewer` and a new assignment
    `uncovered`, until somebody removed it (R7H-5)."""
    for name in (team.second, "far"):
        team.reviews(name, "off")
    team.assign(team.first)
    _refused(team.ask("far"), 409, "not_reviewer")
    if gone == "off":
        team.reviews(team.first, "off")
    else:
        team.present(team.first, False)
    _refused(team.assign("far"), 409, "uncovered")
    assert team.ask("far").status_code == 200
    # Back, it is the reviewer again, with nothing to confirm.
    team.reviews(team.first)
    _refused(team.ask("far", evidence=2), 409, "not_reviewer")
    assert team.ask(team.first, evidence=2).status_code == 200


def test_a_removed_reviewer_reviews_nobody(team):
    team.assign(team.first)
    team.store.revoke(team.id(team.first))
    assert team.ask("far").status_code == 200, "nobody holds the subject now"
    assert _made(team.assign(team.second)) == ("assigned", 2, "local")


def test_a_repeated_assignment_writes_no_event_and_the_first_says_its_coverage(team):
    for _ in range(3):
        team.assign(team.first)
    with team.store._lock:
        rows = team.store._db.execute("SELECT payload FROM events WHERE kind='op'").fetchall()
    said = [json.loads(p)["body"]["outcome"] for (p,) in rows
            if json.loads(p)["body"]["op"]["kind"] == "review.assign"]
    assert [o["coverage"] for o in said] == ["local"]


def test_the_oldest_assignment_is_forgotten_past_the_cap(team, monkeypatch):
    monkeypatch.setattr(review, "MAX_ASSIGNMENTS", 1)
    team.assign("far", subject=team.id("far"))
    team.assign(team.first)
    with team.store._lock:
        kept = [r[0] for r in team.store._db.execute("SELECT subject FROM review_assignments")]
    assert kept == [team.id("bob")]


def test_an_assignment_table_from_before_coverage_was_kept_still_opens(tmp_path):
    from collab.server.store import Store
    path = tmp_path / "hub.db"
    store = Store(path)
    store._db.execute("ALTER TABLE review_assignments DROP COLUMN coverage")
    store._db.execute("INSERT INTO review_assignments VALUES ('p_1','p_2',1,1,0)")
    store._db.commit()
    store.close()
    again = Store(path)
    assert again._db.execute("SELECT coverage FROM review_assignments").fetchone()[0] == ""
    again.close()
