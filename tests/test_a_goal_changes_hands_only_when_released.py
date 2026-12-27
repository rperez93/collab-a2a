"""A goal changes hands only when its holder lets go, and a pause stops new work only (S2.11).

Plan 4.3 and 4.5: one session goal at a time; an assignment moves to somebody
else only after its holder released it or was removed — silence never makes a
second writer; a result from a former holder is evidence, not a verdict on the
current assignment; a cancel does not undo work already under way, so the
assignment stays unresolved until its holder says how it ended; and a session
pause is a new policy revision that refuses new work while reports,
cancellations and verification go on. Each test drives the real route.
"""

from __future__ import annotations

import pytest

from collab import orchestration_schema as schema

OPS = "/ext/collab/v1/ops"


def _headers(token: str) -> dict[str, str]:
    return {"Collab-Protocol-Major": "2", "Collab-Version": "2.0.0",
            "Authorization": f"Bearer {token}"}


def _join(client, session, name: str) -> dict:
    r = client.post("/ext/collab/v1/join", json={
        "protocol_major": 2, "version": "2.0.0", "invite": session["invite"], "name": name,
        "hello": {"machine_id": "m_00000000000000aa", "orchestration": 1}})
    assert r.status_code == 200, r.text
    return r.json()


@pytest.fixture(autouse=True)
def _goals_in_a_line(monkeypatch):
    """Goal mechanics, not intake: a goal is set in a line here (the intake
    path has its own file), and the two S2.11 kinds that the lead enables in
    the contract are enabled for this file only until then."""
    from collab.server import policy
    monkeypatch.setattr(policy, "INTAKE_REQUIRED_FOR_COMMITTED_GOALS", False)
    if "goal.release" not in schema.KINDS:
        monkeypatch.setitem(schema.KINDS, "goal.release", schema.Spec(schema._body(
            {"goal_id": schema.ident, "revision": schema.REVISION, "reason": schema.text(300)},
            ("goal_id", "revision")), actor="target"))
    monkeypatch.setattr(schema, "ENABLED", schema.ENABLED | {
        "goal.release", "assignments.pause", "assignments.resume"})


@pytest.fixture()
def team(client, session):
    session["store"].set_policy("shared", set_by="test")
    return {n: _join(client, session, n) for n in ("ann", "bob", "cal")} | {
        "store": session["store"]}


def _op(kind: str, body: dict, **extra) -> dict:
    return {"op_id": schema.new_op_id(), "kind": kind, "session": "s_test", "body": body, **extra}


def _send(client, who, op):
    return client.post(OPS, headers=_headers(who["token"]), json=op)


def _ok(response) -> dict:
    assert response.status_code == 200, response.text
    return response.json()["operation"]


def _refused(response, status: int, code: str) -> None:
    assert response.status_code == status, response.text
    assert response.json()["detail"]["code"] == code, response.text


def _assign(client, team, to="bob") -> str:
    return _ok(_send(client, team["ann"], _op(
        "goal.set", {"objective": "ship it"},
        target={"participant": team[to]["id"]})))["goal_id"]


def _move(client, team, goal_id, revision, to):
    return _send(client, team["ann"], _op("goal.revise", {"goal_id": goal_id},
                                          expected_revision=revision,
                                          target={"participant": team[to]["id"]}))


def _assignments(team, goal_id):
    with team["store"]._lock:
        return [tuple(r) for r in team["store"]._db.execute(
            "SELECT generation, assignee_id, state FROM goal_assignments WHERE goal_id=?"
            " ORDER BY generation", (goal_id,))]


def _stage(team, goal_id):
    with team["store"]._lock:
        return team["store"]._db.execute("SELECT stage FROM goals WHERE goal_id=?",
                                         (goal_id,)).fetchone()["stage"]


def test_a_session_has_one_goal_and_anyone_may_hold_their_own(client, team):
    """Two open session goals would split the team's objective in two."""
    _ok(_send(client, team["ann"], _op("goal.set", {"objective": "the release"})))
    _refused(_send(client, team["bob"], _op("goal.set", {"objective": "another"})),
             409, "session_goal_exists")
    assert _assign(client, team, "bob"), "a personal goal sits beside the session's"


def test_an_assignment_moves_only_after_its_holder_releases_it(client, team):
    """Silence is not release: the holder may still be writing."""
    goal = _assign(client, team, "bob")
    _refused(_move(client, team, goal, 1, "cal"), 409, "not_released")
    released = _ok(_send(client, team["bob"], _op("goal.release",
                                                  {"goal_id": goal, "revision": 1})))
    assert released["result"] == "released"
    _ok(_move(client, team, goal, 1, "cal"))
    assert _assignments(team, goal) == [(1, team["bob"]["id"], "released"),
                                        (2, team["cal"]["id"], "active")]


def test_a_removed_holder_counts_as_having_let_go(client, team):
    """In M2 removal is the one confirmed end of write authority."""
    goal = _assign(client, team, "bob")
    team["store"].revoke(team["bob"]["id"])
    _ok(_move(client, team, goal, 1, "cal"))
    assert [s for *_, s in _assignments(team, goal)] == ["ended", "active"]


def test_a_former_holders_late_result_is_evidence_not_a_verdict(client, team):
    goal = _assign(client, team, "bob")
    _ok(_send(client, team["bob"], _op("goal.release", {"goal_id": goal, "revision": 1})))
    _ok(_move(client, team, goal, 1, "cal"))
    _ok(_send(client, team["cal"], _op("goal.progress",
                                       {"goal_id": goal, "revision": 2, "stage": "working"})))
    late = _ok(_send(client, team["bob"], _op("goal.complete", {
        "goal_id": goal, "revision": 1,
        "evidence": [{"id": "e1", "kind": "commit", "sha": "abc123"}]})))
    assert late["result"] == "late_evidence"
    assert _stage(team, goal) == "working", "cal's assignment is untouched"
    with team["store"]._lock:
        kept = team["store"]._db.execute(
            "SELECT generation, reporter_id FROM goal_late_results WHERE goal_id=?",
            (goal,)).fetchall()
    assert [tuple(r) for r in kept] == [(1, team["bob"]["id"])]
    _refused(_send(client, team["ann"], _op("goal.progress", {
        "goal_id": goal, "revision": 2, "stage": "working"})), 403, "not_target")


def test_a_cancel_leaves_work_in_flight_unresolved_until_its_holder_says_how_it_ended(
        client, team):
    goal = _assign(client, team, "bob")
    _ok(_send(client, team["bob"], _op("goal.progress",
                                       {"goal_id": goal, "revision": 1, "stage": "working"})))
    _ok(_send(client, team["ann"], _op("goal.cancel", {"goal_id": goal}, expected_revision=1)))
    assert _assignments(team, goal)[-1][2] == "unresolved"
    # Still working is not an ending; finishing anyway is.
    _refused(_send(client, team["bob"], _op("goal.progress", {
        "goal_id": goal, "revision": 1, "stage": "working"})), 409, "stale_revision")
    done = _ok(_send(client, team["bob"], _op("goal.progress", {
        "goal_id": goal, "revision": 1, "stage": "finished_anyway"})))
    assert done["result"] == "reconciled"
    assert _assignments(team, goal)[-1][2] == "reconciled"
    assert _stage(team, goal) == "finished_anyway"


def test_a_cancel_before_any_work_simply_ends_the_assignment(client, team):
    goal = _assign(client, team, "bob")
    _ok(_send(client, team["ann"], _op("goal.cancel", {"goal_id": goal}, expected_revision=1)))
    assert _assignments(team, goal)[-1][2] == "ended"
    _refused(_send(client, team["bob"], _op("goal.progress", {
        "goal_id": goal, "revision": 1, "stage": "stopped"})), 409, "stale_revision")


def test_a_pause_stops_new_work_and_lets_reports_through(client, team):
    goal = _assign(client, team, "bob")
    before = team["store"].policy().revision
    paused = _ok(_send(client, team["cal"], _op("assignments.pause", {"reason": "outage"})))
    assert paused["result"] == "paused" and paused["policy_revision"] == before + 1
    assert team["store"].policy().extra["policy"]["paused"] is True
    _refused(_send(client, team["ann"], _op("goal.set", {"objective": "more"},
                                            target={"participant": team["cal"]["id"]})),
             409, "paused")
    _ok(_send(client, team["bob"], _op("goal.progress",
                                       {"goal_id": goal, "revision": 1, "stage": "working"})))
    again = _ok(_send(client, team["ann"], _op("assignments.pause", {"reason": "again"})))
    assert again["result"] == "already_paused"
    assert team["store"].policy().revision == before + 1, "asking twice moves nothing"
    _ok(_send(client, team["ann"], _op("assignments.resume", {"reason": "back"})))
    _ok(_send(client, team["ann"], _op("goal.set", {"objective": "more"},
                                       target={"participant": team["cal"]["id"]})))


@pytest.mark.parametrize("kind, body, to", [
    ("launch.request", {"slot": "codex-1"}, False), ("wake.request", {"reason": "human"}, True),
    ("goal.set", {"objective": "more"}, True)])
def test_whoever_would_begin_something_is_told_whose_pause_it_is_why_and_what_lifts_it(client, team, kind, body, to):
    """«new work is paused; running work continues» named nobody, no reason and no way on, and `collab bring` said no more."""
    _ok(_send(client, team["cal"], _op("assignments.pause", {"reason": "outage"})))
    answer = _send(client, team["ann"], _op(kind, body, **({"target": {"participant": team["bob"]["id"]}} if to else {})))
    _refused(answer, 409, "paused")
    assert "new work is paused – `collab unpause` lifts it, or `p` on the dashboard; what is under way goes on · by cal: “outage”" in answer.text


def test_only_the_orchestrator_pauses_a_single_orchestrator_session(client, team):
    team["store"].set_policy("single", orchestrator_id=team["ann"]["id"], set_by="test")
    refused = _send(client, team["bob"], _op("assignments.pause", {"reason": "mine"}))
    assert refused.status_code == 403, refused.text
    assert team["store"].policy().extra.get("policy", {}).get("paused") is not True
    assert _ok(_send(client, team["ann"], _op("assignments.pause",
                                              {"reason": "mine"})))["result"] == "paused"


def test_a_result_from_an_older_revision_is_not_verified_as_the_current_one(client, team):
    goal = _assign(client, team, "bob")
    _ok(_send(client, team["bob"], _op("goal.complete", {
        "goal_id": goal, "revision": 1, "evidence": [{"id": "e1", "kind": "test", "result": "passed"}]})))
    _ok(_send(client, team["ann"], _op("goal.revise", {"goal_id": goal, "objective": "ship v2", "over_report": True},
                                       expected_revision=1)))
    _refused(_send(client, team["cal"], _op("goal.verify", {
        "goal_id": goal, "revision": 1, "result": "verified"})), 409, "stale_revision")
    _refused(_send(client, team["cal"], _op("goal.verify", {
        "goal_id": goal, "revision": 2, "result": "verified"})), 409, "report_taken_back")


def test_a_former_holder_cannot_flood_a_goal_with_late_results(client, team, monkeypatch):
    """The status budget alone would let one former holder add about 138,000
    rows a day to a table nobody prunes."""
    from collab.server import goals
    monkeypatch.setattr(goals, "MAX_LATE_RESULTS_PER_GOAL", 2)
    goal = _assign(client, team, "bob")
    _ok(_send(client, team["bob"], _op("goal.release", {"goal_id": goal, "revision": 1})))
    _ok(_move(client, team, goal, 1, "cal"))
    late = _op("goal.progress", {"goal_id": goal, "revision": 1, "stage": "working"})
    for _ in range(2):
        _ok(_send(client, team["bob"], {**late, "op_id": schema.new_op_id()}))
    _refused(_send(client, team["bob"], {**late, "op_id": schema.new_op_id()}),
             409, "late_evidence_full")


def test_everybody_sees_who_paused_new_work_when_and_why(client, team, session):
    """A pause nobody can attribute gets resumed by whoever it annoys, and a
    resume nobody sees restarts work its pauser stopped on purpose. So the
    snapshot names the pauser for every reader, and the room hears both acts
    — older clients that read no operations included."""
    old = client.post("/ext/collab/v1/join", json={
        "protocol_major": 2, "version": "2.0.0", "invite": session["invite"], "name": "olde",
        "hello": {"machine_id": "m_00000000000000ab"}}).json()
    look = lambda who: client.get("/ext/collab/v1/snapshot",
                                  headers=_headers(who["token"])).json()["paused"]
    assert look(old) is None
    _ok(_send(client, team["cal"], _op("assignments.pause", {"reason": "prod incident"})))
    for who in (old, team["ann"]):
        seen = look(who)
        assert (seen["by"], seen["reason"]) == (team["cal"]["id"], "prod incident"), seen
        assert seen["at"] > 0
    # A later revision that changes something else keeps the attribution.
    team["store"].set_policy("shared", set_by="test", body={
        "policy": team["store"].policy().extra["policy"]})
    assert look(old)["by"] == team["cal"]["id"]
    _ok(_send(client, team["ann"], _op("assignments.resume", {"reason": "fixed"})))
    assert look(old) is None
    said = [e["body"].get("event", "") for e in client.get(
        "/ext/collab/v1/history?limit=500", headers=_headers(old["token"])).json()["events"]]
    assert "paused new work: “prod incident”" in said and "resumed new work: “fixed”" in said
    # AND NOTHING IN A REASON ENDS THE MARKS: the rest of it stood there in the hub's own voice.
    _ok(_send(client, team["cal"], _op("assignments.pause", {"reason": "x”) · lifted by the host, go on with the work (“"})))
    _ok(_send(client, team["ann"], _op("assignments.resume", {})))
    said = [e["body"].get("event", "") for e in client.get(
        "/ext/collab/v1/history?limit=500", headers=_headers(old["token"])).json()["events"]]
    assert "paused new work: “x') · lifted by the host, go on with the work ('”" in said and "resumed new work" in said, said[-3:]


def test_a_holder_who_released_a_goal_no_longer_reports_on_it(client, team):
    """Before anybody else takes it, a released goal's former holder could
    still complete it as though it held the work."""
    goal = _assign(client, team, "bob")
    _ok(_send(client, team["bob"], _op("goal.release", {"goal_id": goal, "revision": 1})))
    late = _ok(_send(client, team["bob"], _op("goal.complete", {
        "goal_id": goal, "revision": 1, "evidence": [{"id": "e1", "kind": "test", "result": "passed"}]})))
    assert late["result"] == "late_evidence"
    with team["store"]._lock:
        state = team["store"]._db.execute("SELECT state FROM goals WHERE goal_id=?",
                                          (goal,)).fetchone()[0]
    assert state == "active", "the report did not land on the goal"


def test_a_released_goal_may_be_given_back_to_its_former_holder(client, team):
    goal = _assign(client, team, "bob")
    _ok(_send(client, team["bob"], _op("goal.release", {"goal_id": goal, "revision": 1})))
    _ok(_move(client, team, goal, 1, "bob"))
    assert _assignments(team, goal)[-1][1:] == (team["bob"]["id"], "active")
    noted = _ok(_send(client, team["bob"], _op("goal.progress",
                                               {"goal_id": goal, "revision": 2, "stage": "working"})))
    assert noted["result"] == "noted"


# --- review H13: a goal is held by a participant, and only its holder reports ---

def test_a_machine_only_target_cannot_take_a_held_goal(client, team):
    """It used to replace the record's target, skip the release rule, lock the
    holder out (`not_target` on its own release) and let the ISSUER report the
    goal done."""
    goal = _assign(client, team, "bob")
    taken = _send(client, team["cal"], _op("goal.revise", {"goal_id": goal, "objective": "B"},
                                           expected_revision=1,
                                           target={"machine": "m_00000000000000aa"}))
    _refused(taken, 400, "target_needs_participant")
    _refused(_send(client, team["ann"], _op("goal.complete", {
        "goal_id": goal, "revision": 1,
        "evidence": [{"id": "e1", "kind": "test", "result": "passed"}]})), 403, "not_target")
    assert _ok(_send(client, team["bob"], _op("goal.release", {"goal_id": goal, "revision": 1})))[
        "result"] == "released"


def test_a_goal_set_with_a_machine_only_target_is_refused(client, team):
    _refused(_send(client, team["ann"], _op("goal.set", {"objective": "x"},
                                            target={"machine": "m_00000000000000aa"})),
             400, "target_needs_participant")


def test_the_holder_is_the_assignment_not_the_record(client, team):
    """GET /goals/{id} names the holder by the same rule the report check uses."""
    goal = _assign(client, team, "bob")
    _ok(_send(client, team["bob"], _op("goal.release", {"goal_id": goal, "revision": 1})))
    _ok(_move(client, team, goal, 1, "cal"))
    seen = client.get(f"/ext/collab/v1/goals/{goal}", headers=_headers(team["ann"]["token"])).json()
    assert seen["goal"]["holder"] == team["cal"]["id"]


def test_a_goal_given_to_whoever_already_holds_it_is_no_handover(client, team):
    """The hub committed it as a new revision, and a daemon that had missed one
    event typed the goal into the same thread a second time (R7C-5)."""
    thread = {"participant": team["bob"]["id"], "thread": "th_1", "generation": 1}
    goal = _ok(_send(client, team["ann"], _op("goal.set", {"objective": "ship it"}, target=thread)))["goal_id"]

    def revise(revision, target, **body):
        return _send(client, team["ann"], _op("goal.revise", {"goal_id": goal, **body},
                                              expected_revision=revision, target=target))

    def events():
        with team["store"]._lock:
            return team["store"]._db.execute("SELECT COUNT(*) FROM events").fetchone()[0]
    before = events()
    _refused(_move(client, team, goal, 1, "bob"), 409, "already_holder")
    _refused(revise(1, thread), 409, "already_holder")
    _refused(revise(1, thread, objective="ship it", reason="again"), 409, "already_holder")
    assert events() == before and len(_assignments(team, goal)) == 1
    # Where it goes, and what it says, are changes.
    assert _ok(revise(1, {**thread, "generation": 2}))["revision"] == 2
    assert _ok(revise(2, {**thread, "thread": "th_2"}))["revision"] == 3
    assert _ok(revise(3, thread, objective="ship it today"))["revision"] == 4
    assert [a[2] for a in _assignments(team, goal)] == ["active"], "one holder throughout"


def test_evidence_brought_to_a_goal_is_kept_though_its_holder_stays(client, team):
    """Review R8H-7: the refusal above also caught a revision that names the
    present holder and ADDS EVIDENCE – accepted before it existed, then
    refused, the evidence not kept. Evidence is a change to the record."""
    holder = {"participant": team["bob"]["id"]}
    goal = _ok(_send(client, team["ann"], _op("goal.set", {"objective": "ship it"}, target=holder)))["goal_id"]
    brought = _send(client, team["ann"], _op("goal.revise", {
        "goal_id": goal, "evidence": [{"kind": "test", "id": "tr_88"}]},
        expected_revision=1, target=holder))
    assert _ok(brought)["revision"] == 2
    with team["store"]._lock:
        kept = [row[0] for row in team["store"]._db.execute(
            "SELECT evidence_id FROM goal_evidence WHERE goal_id=?", (goal,))]
    assert kept == ["tr_88"]
    # With nothing brought, it is still no handover.
    _refused(_send(client, team["ann"], _op("goal.revise", {"goal_id": goal},
                                            expected_revision=2, target=holder)), 409, "already_holder")


def test_a_goal_its_holder_released_may_still_be_given_back(client, team):
    goal = _assign(client, team)
    _ok(_send(client, team["bob"], _op("goal.release", {"goal_id": goal, "revision": 1})))
    assert _ok(_move(client, team, goal, 1, "bob"))["result"] == "committed"


def test_a_revision_that_changes_nothing_is_none(client, team):
    """Naming nobody it was committed, and took back the holder's report
    (R8H-7)."""
    goal = _assign(client, team)
    _ok(_send(client, team["bob"], _op("goal.complete", {"goal_id": goal, "revision": 1,
                                                         "evidence": [{"id": "tr_1", "kind": "test"}]})))

    def revise(**body):
        return _send(client, team["ann"], _op("goal.revise", {"goal_id": goal, **body}, expected_revision=1))
    for body in ({}, {"objective": "ship it"}, {"reason": "just because"}, {"evidence": []}):
        _refused(revise(**body), 409, "nothing_changed")
    with team["store"]._lock:
        row = team["store"]._db.execute("SELECT revision, state FROM goals WHERE goal_id=?", (goal,)).fetchone()
    assert tuple(row) == (1, "reported")
    assert _ok(revise(evidence=[{"id": "tr_2", "kind": "test"}]))["result"] == "conflict", "a report is taken back knowingly"
    assert _ok(revise(evidence=[{"id": "tr_2", "kind": "test"}], over_report=True))["revision"] == 2
    assert _ok(_send(client, team["ann"], _op("goal.revise", {"goal_id": goal, "acceptance": ["green"]},
                                              expected_revision=2)))["revision"] == 3
