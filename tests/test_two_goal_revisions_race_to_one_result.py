"""Two revisions of one goal race to ONE result, and the loser is kept (S2.3).

4.2's conflict table, held through the real operations route: the first edit
against revision n commits as n+1; the second, still against n, is not applied
over it and not lost either — it becomes a proposal both authors can see. Two
cancellations cancel once. A revision that only puts back what an earlier one
replaced, with no new evidence, opens a dispute instead of flipping the goal.

And the state, the operation and its event are one: a refused goal change is
not in the ledger, and a committed one is in all three.
"""

from __future__ import annotations

import threading

import pytest

from collab import orchestration_schema as schema
from collab.protocol import KIND_OP

OPS = "/ext/collab/v1/ops"


def _headers(token: str) -> dict[str, str]:
    return {"Collab-Protocol-Major": "2", "Collab-Version": "2.0.0",
            "Authorization": f"Bearer {token}"}


def _join(client, session, name: str) -> dict:
    r = client.post("/ext/collab/v1/join", json={
        "protocol_major": 2, "version": "2.0.0", "invite": session["invite"],
        "name": name, "hello": {"orchestration": 1, "machine_id": "m_00000000000000aa"}})
    assert r.status_code == 200, r.text
    return r.json()


@pytest.fixture(autouse=True)
def _goals_without_their_intakes(monkeypatch):
    """These tests are about REVISIONS — conflicts, disputes, reports — not
    about where a goal comes from. Since S2.12 a committed goal needs a ready
    intake (tests/test_a_goal_comes_only_from_a_ready_request.py holds that);
    here the one switch is turned back so each test can set a goal in a line
    rather than refine a request first.

    THE GATE PRODUCTION RUNS WITH is held for the same races at the end of
    this file (`…_with_the_intake_gate_on`): a conflict, eight threads racing,
    and a dispute that does not use up its request (review round 2 found the
    gate-off tests could not see H10 and H11)."""
    from collab.server import policy
    monkeypatch.setattr(policy, "INTAKE_REQUIRED_FOR_COMMITTED_GOALS", False)


@pytest.fixture()
def team(client, session):
    session["store"].set_policy("shared", set_by="test")
    return {"bob": _join(client, session, "bob"), "carol": _join(client, session, "carol"),
            "dave": _join(client, session, "dave"), "store": session["store"]}


def _op(kind: str, body: dict, **extra) -> dict:
    return {"op_id": schema.new_op_id(), "kind": kind, "session": "s_test", "body": body, **extra}


def _send(client, who, op):
    return client.post(OPS, headers=_headers(who["token"]), json=op)


def _outcome(response) -> dict:
    assert response.status_code == 200, response.text
    return response.json()["operation"]


def _set(client, who, **body) -> str:
    out = _outcome(_send(client, who, _op("goal.set", {"objective": "ship the report",
                                                       **body})))
    assert out["result"] == "committed" and out["revision"] == 1
    return out["goal_id"]


def _revise(client, who, goal_id, expected, **body):
    return _send(client, who, _op("goal.revise", {"goal_id": goal_id, **body},
                                  expected_revision=expected))


def test_the_second_of_two_edits_on_one_revision_becomes_a_proposal(client, team):
    goal_id = _set(client, team["bob"])
    first = _outcome(_revise(client, team["bob"], goal_id, 1, objective="ship the q3 report"))
    second = _outcome(_revise(client, team["carol"], goal_id, 1, objective="ship the q4 report"))
    assert first["result"] == "committed" and first["revision"] == 2
    assert second["result"] == "conflict" and second["revision"] == 2
    shot = client.get("/ext/collab/v1/snapshot", headers=_headers(team["bob"]["token"])).json()
    assert shot["goal"]["objective"] == "ship the q3 report", "the loser was applied"
    assert [p["id"] for p in shot["proposals"]] == [second["proposal_id"]]


def test_a_conflict_is_shown_to_its_two_authors_and_nobody_else(client, team):
    goal_id = _set(client, team["bob"])
    _outcome(_revise(client, team["bob"], goal_id, 1, objective="a"))
    _outcome(_revise(client, team["carol"], goal_id, 1, objective="b"))
    for who, sees in (("bob", True), ("carol", True), ("dave", False)):
        shot = client.get("/ext/collab/v1/snapshot", headers=_headers(team[who]["token"])).json()
        assert bool(shot["proposals"]) is sees, who


def test_racing_revisions_from_threads_commit_exactly_one(client, team):
    """Eight revisions against revision 1 at once: one revision 2, seven
    proposals, whichever wins."""
    goal_id = _set(client, team["bob"])
    gate = threading.Barrier(8)
    results: list[dict] = []

    def go(n):
        gate.wait()
        results.append(_outcome(_revise(client, team["carol"], goal_id, 1,
                                        objective=f"version {n}")))
    threads = [threading.Thread(target=go, args=(n,)) for n in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert sorted(r["result"] for r in results) == ["committed"] + ["conflict"] * 7
    assert client.get("/ext/collab/v1/snapshot",
                      headers=_headers(team["bob"]["token"])).json()["goal"]["revision"] == 2


def test_competing_cancellations_cancel_once(client, team):
    goal_id = _set(client, team["bob"])
    first = _outcome(_send(client, team["bob"], _op("goal.cancel", {"goal_id": goal_id},
                                                    expected_revision=1)))
    second = _outcome(_send(client, team["carol"], _op("goal.cancel", {"goal_id": goal_id},
                                                       expected_revision=1)))
    assert first["result"] == "cancelled"
    assert second["result"] == "already_cancelled" and second["by"] == team["bob"]["id"]
    late = _revise(client, team["carol"], goal_id, 2, objective="revive it")
    assert late.status_code == 409 and late.json()["detail"]["code"] == "goal_cancelled"


def test_a_reversal_without_new_evidence_opens_a_dispute(client, team):
    goal_id = _set(client, team["bob"], objective="A")
    _outcome(_revise(client, team["carol"], goal_id, 1, objective="B"))
    back = _outcome(_revise(client, team["bob"], goal_id, 2, objective="A"))
    assert back["result"] == "dispute" and back["revision"] == 2
    with_evidence = _outcome(_revise(client, team["bob"], goal_id, 2, objective="A",
                                     evidence=[{"id": "tr_88", "kind": "test"}]))
    assert with_evidence["result"] == "committed" and with_evidence["revision"] == 3


def test_only_the_target_reports_and_someone_else_verifies(client, team):
    goal_id = _outcome(_send(client, team["bob"], _op(
        "goal.set", {"objective": "fix totals", "acceptance": ["q3 totals unchanged"]},
        target={"participant": team["carol"]["id"]})))["goal_id"]
    report = {"goal_id": goal_id, "revision": 1, "evidence": [{"id": "tr_1", "kind": "test"}]}
    stranger = _send(client, team["dave"], _op("goal.complete", report))
    assert stranger.status_code == 403 and stranger.json()["detail"]["code"] == "not_target"
    assert _outcome(_send(client, team["carol"], _op("goal.complete", report)))["result"] == "reported"
    own = _send(client, team["carol"], _op("goal.verify", {"goal_id": goal_id, "revision": 1,
                                                           "result": "verified"}))
    assert own.status_code == 403 and own.json()["detail"]["code"] == "not_independent"
    done = _outcome(_send(client, team["dave"], _op("goal.verify", {
        "goal_id": goal_id, "revision": 1, "result": "verified"})))
    assert done["result"] == "verified"
    goal = client.get("/ext/collab/v1/snapshot", headers=_headers(team["bob"]["token"])).json()["goal"]
    assert goal == {"id": goal_id, "revision": 1, "objective": "fix totals", "state": "verified",
                    "stage": "", "checks": [{"text": "q3 totals unchanged", "passed": True}]}


def test_a_report_about_an_older_revision_is_refused(client, team):
    goal_id = _set(client, team["bob"])
    _outcome(_revise(client, team["bob"], goal_id, 1, objective="newer"))
    stale = _send(client, team["bob"], _op("goal.progress", {"goal_id": goal_id, "revision": 1,
                                                             "stage": "working"}))
    assert stale.status_code == 409 and stale.json()["detail"]["code"] == "stale_revision"


def test_a_refused_change_leaves_no_operation_and_no_event(client, team):
    """State, operation and event are one transaction: the refusal rolls all
    three back."""
    store = team["store"]
    before = (store.count_kind(KIND_OP), store.max_seq())
    missing = _revise(client, team["bob"], "g_nothere", 1, objective="x")
    assert missing.status_code == 404
    assert (store.count_kind(KIND_OP), store.max_seq()) == before


def test_a_session_without_a_mode_takes_no_goal_at_all(client, session):
    """A legacy session's permission matrix allows everything, because each legacy route has its own check.

    Goals have none: there, anybody changed anybody's goal and the participant
    who reported one done verified it themselves. Refused outright, so an older
    session does not gain a feature that would arrive with no rules.
    """
    bob = _join(client, session, "bob")                      # no set_policy: the session has no mode
    assert session["store"].policy().mode == "legacy"
    before = session["store"].max_seq()
    for kind, body in (("goal.set", {"objective": "ship the report"}),
                       ("goal.cancel", {"goal_id": "g_x", "reason": "no"}),
                       ("goal.verify", {"goal_id": "g_x", "revision": {"id": "r1", "seq": 1}, "result": "verified"})):
        refused = _send(client, bob, _op(kind, body))
        if refused.status_code == 400:                       # a body this build's schema shapes differently
            continue
        assert refused.status_code == 409 and refused.json()["detail"]["code"] == "legacy_session", refused.text
    assert session["store"].max_seq() == before, "a refused goal left an event behind"
    asked = _send(client, bob, _op("goal.set", {"objective": "ship the report"}))
    assert asked.status_code == 409 and asked.json()["detail"]["code"] == "legacy_session"


def test_single_mode_leaves_goal_changes_to_the_orchestrator(client, team):
    team["store"].set_policy("single", orchestrator_id=team["bob"]["id"], set_by="test")
    refused = _send(client, team["carol"], _op("goal.set", {"objective": "mine"}))
    assert refused.status_code == 403 and refused.json()["detail"]["code"] == "not_orchestrator"
    assert _send(client, team["bob"], _op("goal.set", {"objective": "ours"})).status_code == 200


def test_a_paused_session_takes_no_new_goal_but_still_takes_reports(client, team):
    from collab.server.policy import DEFAULT_SESSION_POLICY
    goal_id = _set(client, team["bob"])
    team["store"].set_policy("shared", set_by="test",
                             body={"policy": {**DEFAULT_SESSION_POLICY, "paused": True}})
    paused = _send(client, team["carol"], _op("goal.set", {"objective": "more"}))
    assert paused.status_code == 409 and paused.json()["detail"]["code"] == "paused"
    progress = _send(client, team["bob"], _op("goal.progress", {
        "goal_id": goal_id, "revision": 1, "stage": "working"}))
    assert progress.status_code == 200, progress.text


def test_a_task_verb_may_name_its_revision_and_a_stale_one_is_refused(client, team):
    """The same client revision for tasks: any verb on an existing task."""
    r = client.post("/ext/collab/v1/tasks", headers=_headers(team["bob"]["token"]),
                    json={"action": "propose", "title": "t"})
    task = r.json()["task"]
    for verb in ("claim", "cancel"):
        stale = client.post("/ext/collab/v1/tasks", headers=_headers(team["bob"]["token"]),
                            json={"action": verb, "id": task["id"], "revision": task["updated_at"] - 1})
        assert stale.status_code == 409 and "stale_revision" in stale.json()["detail"], verb
    ok = client.post("/ext/collab/v1/tasks", headers=_headers(team["bob"]["token"]),
                     json={"action": "claim", "id": task["id"], "revision": task["updated_at"]})
    assert ok.status_code == 200, ok.text


# --- what the feed says, and to whom ------------------------------------------

def test_the_event_says_what_happened_live_and_on_replay(client, session, team):
    """A reader of the feed must tell a committed revision from a conflict
    kept aside, and learn the goal id the hub minted — from the event itself,
    live and on replay, not only from the HTTP answer the issuer got."""
    hub = session["app"].state.hub
    # Read as bob: the conflict is addressed to him (the author it collided
    # with) and to carol, and to nobody else — see the G3 test below.
    sub = client.portal.call(hub.subscribe, team["bob"]["id"])
    goal_id = _set(client, team["bob"])
    _outcome(_revise(client, team["bob"], goal_id, 1, objective="newer"))
    _outcome(_revise(client, team["carol"], goal_id, 1, objective="other"))
    live = []
    while not sub.queue.empty():
        live.append(sub.queue.get_nowait())
    results = [e.body["outcome"]["result"] for e in live if e.kind == KIND_OP]
    assert results == ["committed", "committed", "conflict"]
    assert live[-1].body["outcome"]["goal_id"] == goal_id
    replay = client.get("/ext/collab/v1/replay?after=0",
                        headers=_headers(team["bob"]["token"])).json()["events"]
    stored = [e["body"]["outcome"]["result"] for e in replay if e["kind"] == KIND_OP]
    assert stored == ["committed", "committed", "conflict"]
    line = live[-1].render_line()
    assert goal_id in line and "conflict" in line


def test_a_target_audience_kind_reaches_only_its_two_parties(client, session, team):
    """`goal.ack` is declared audience=target: the goal's issuer and the target
    that acknowledged it. Not the room — live, replay or history."""
    assert {k for k in schema.ENABLED if schema.KINDS[k].audience == "target"} == \
        {"goal.ack", "budget.reserve", "budget.settle", "budget.release"}, \
        "a new target-audience kind needs its own test here"
    hub = session["app"].state.hub
    outsider = client.portal.call(hub.subscribe, team["dave"]["id"])
    issuer = client.portal.call(hub.subscribe, team["bob"]["id"])
    goal_id = _outcome(_send(client, team["bob"], _op(
        "goal.set", {"objective": "x"}, target={"participant": team["carol"]["id"]})))["goal_id"]
    for q in (outsider.queue, issuer.queue):
        while not q.empty():
            q.get_nowait()
    _outcome(_send(client, team["carol"], _op("goal.ack", {"goal_id": goal_id, "revision": 1,
                                                           "stage": "stored"})))
    assert outsider.queue.empty(), "the room heard an acknowledgement meant for two"
    assert not issuer.queue.empty()
    for who, sees in (("dave", False), ("bob", True), ("carol", True)):
        for route in ("/ext/collab/v1/history", "/ext/collab/v1/replay?after=0"):
            events = client.get(route, headers=_headers(team[who]["token"])).json()["events"]
            acks = [e for e in events if e["kind"] == KIND_OP
                    and e["body"]["op"]["kind"] == "goal.ack"]
            assert bool(acks) is sees, (who, route)


def test_a_reasoning_budget_is_its_holders_business_alone(client, session, team):
    """The budget kinds are declared audience=target and name no target: what
    a participant reserves, settles or releases, and against which account,
    reaches itself and nobody else — live, on replay, in history, on the feed."""
    hub = session["app"].state.hub
    outsider = client.portal.call(hub.subscribe, team["dave"]["id"])
    holder = client.portal.call(hub.subscribe, team["bob"]["id"])
    for q in (outsider.queue, holder.queue):
        while not q.empty():
            q.get_nowait()
    for request in ("rq_1", "rq_2"):
        _outcome(_send(client, team["bob"], _op("budget.reserve", {
            "request_id": request, "account": "bobs-label", "reason": "review.finding",
            "input_tokens": 10, "output_tokens": 10})))
    _outcome(_send(client, team["bob"], _op("budget.settle", {"request_id": "rq_1"})))
    _outcome(_send(client, team["bob"], _op("budget.release", {"request_id": "rq_2"})))
    assert outsider.queue.empty(), "the room heard what one participant may spend"
    assert holder.queue.qsize() == 4
    kinds = ["budget.reserve", "budget.reserve", "budget.settle", "budget.release"]
    for who, sees in (("dave", []), ("bob", kinds)):
        for route in ("/ext/collab/v1/history", "/ext/collab/v1/replay?after=0",
                      "/ext/collab/v1/ops/feed?after=0"):
            answer = client.get(route, headers=_headers(team[who]["token"]))
            assert answer.status_code == 200, answer.text
            assert ("bobs-label" in answer.text) is bool(sees), (who, route)
            if "events" in answer.json():
                assert [e["body"]["op"]["kind"] for e in answer.json()["events"] if e["kind"] == KIND_OP
                        and e["body"]["op"]["kind"].startswith("budget.")] == sees, (who, route)


def test_a_goal_for_someone_who_cannot_receive_it_is_refused(client, session, team):
    old = client.post("/ext/collab/v1/join", json={
        "protocol_major": 2, "version": "2.0.0", "invite": session["invite"],
        "name": "olde", "hello": {}}).json()
    r = _send(client, team["bob"], _op("goal.set", {"objective": "x"},
                                       target={"participant": old["id"]}))
    assert r.status_code == 409 and r.json()["detail"]["code"] == "target_cannot_read"
    gone = _send(client, team["bob"], _op("goal.set", {"objective": "x"},
                                          target={"participant": "p_nobody"}))
    assert gone.status_code == 404 and gone.json()["detail"]["code"] == "unknown_target"


def test_the_snapshot_stays_cheap_with_goals_reviews_and_proposals(tmp_path):
    """The snapshot gained the goal, proposals, policy and per-task reviews —
    each a query on every roster read. Measured with 500 tasks and five
    participants: 1.0 ms median, 1.6 ms worst over 50 reads (WSL2). The bound
    is twenty times that, so a regression to a per-task query shows."""
    import time
    from collab.server.hub import Hub
    from collab.server.store import Store
    store = Store(tmp_path / "hub.db")
    try:
        people = [store.add_participant(f"p{i}", f"t{i}", meta={"orchestration": 1})
                  for i in range(5)]
        for i in range(500):
            store.upsert_task(f"T_{i}", title="t", state="TASK_STATE_SUBMITTED", owner=None,
                              room=None, created_by="p0")
        store.set_policy("shared", set_by="test")
        hub = Hub(store, session_id="s", host_name="p0")
        hub.snapshot(people[0].id)
        spent = []
        for _ in range(20):
            began = time.perf_counter()
            hub.snapshot(people[0].id)
            spent.append(time.perf_counter() - began)
        assert sorted(spent)[10] < 0.02, f"median {sorted(spent)[10] * 1000:.1f} ms"
    finally:
        store.close()


# --- the independent read of goals: G2, G4, G6, N1 ------------------------------

def test_one_participants_conflicts_never_evict_anothers(client, team, monkeypatch):
    """G2: the cap is per issuer, and at it THAT issuer's new proposal is
    refused — nobody's kept edit is deleted to make room."""
    from collab.server import goals
    monkeypatch.setattr(goals, "MAX_PROPOSALS_PER_ISSUER", 2)
    goal_id = _set(client, team["bob"])
    _outcome(_revise(client, team["bob"], goal_id, 1, objective="v2"))
    kept = _outcome(_revise(client, team["dave"], goal_id, 1, objective="dave's"))
    for n in range(2):
        assert _outcome(_revise(client, team["carol"], goal_id, 1, objective=f"c{n}"))["result"] == "conflict"
    over = _revise(client, team["carol"], goal_id, 1, objective="one too many")
    assert over.status_code == 409 and over.json()["detail"]["code"] == "proposal_cap"
    dave_sees = client.get("/ext/collab/v1/snapshot", headers=_headers(team["dave"]["token"])).json()
    assert kept["proposal_id"] in [p["id"] for p in dave_sees["proposals"]]


def test_a_revise_checks_for_a_reversal_without_rereading_every_revision(client, team, monkeypatch):
    """G4: the digest is stored per revision and compared in SQL; revisions are
    bounded per goal."""
    from collab.server import goals
    goal_id = _set(client, team["bob"], objective="A")
    with team["store"]._lock:
        digests = [r[0] for r in team["store"]._db.execute(
            "SELECT digest FROM goal_revisions WHERE goal_id=?", (goal_id,))]
    assert digests and all(len(d) == 64 for d in digests)
    monkeypatch.setattr(goals, "MAX_REVISIONS", 2)
    _outcome(_revise(client, team["bob"], goal_id, 1, objective="B"))
    capped = _revise(client, team["bob"], goal_id, 2, objective="C")
    assert capped.status_code == 409 and capped.json()["detail"]["code"] == "revision_cap"


def test_no_viewer_sees_no_proposals(team):
    """G6: a caller that forgot to say who is asking gets none."""
    from collab.server import goals
    team["store"]._db.execute(
        "INSERT INTO proposals VALUES ('pr_x','g_1',1,2,'conflict','p_a','p_b','op','{}',1.0)")
    assert goals.proposals_for(team["store"], None) == []


def test_an_older_client_is_never_handed_the_goal(client, session, team):
    """N1: the snapshot's goal and proposals reach orchestration readers only."""
    _set(client, team["bob"])
    old = client.post("/ext/collab/v1/join", json={
        "protocol_major": 2, "version": "2.0.0", "invite": session["invite"],
        "name": "olde", "hello": {}}).json()
    shot = client.get("/ext/collab/v1/snapshot", headers=_headers(old["token"])).json()
    assert shot["goal"] is None and shot["proposals"] == []
    for route in ("/ext/collab/v1/history", "/ext/collab/v1/replay?after=0"):
        events = client.get(route, headers=_headers(old["token"])).json()["events"]
        assert not [e for e in events if e["kind"] == KIND_OP], route


# --- G3, G5 ----------------------------------------------------------------------

def test_a_losing_revision_reaches_only_its_two_parties(client, session, team):
    """G3: the plan's «shown only to the two participants each one concerns».
    The kept-aside text is in the issuer's and the collided author's history,
    replay, snapshot and live queue — and in nobody else's."""
    hub = session["app"].state.hub
    queues = {who: client.portal.call(hub.subscribe, team[who]["id"]).queue
              for who in ("bob", "carol", "dave")}
    goal_id = _set(client, team["bob"])
    _outcome(_revise(client, team["bob"], goal_id, 1, objective="bob's version"))
    for q in queues.values():
        while not q.empty():
            q.get_nowait()
    losing = "carol's losing text zq3"
    assert _outcome(_revise(client, team["carol"], goal_id, 1,
                            objective=losing))["result"] == "conflict"
    live = {who: [] for who in queues}
    for who, q in queues.items():
        while not q.empty():
            live[who].append(q.get_nowait())
    for who, sees in (("bob", True), ("carol", True), ("dave", False)):
        token = team[who]["token"]
        said = "".join([
            client.get("/ext/collab/v1/history", headers=_headers(token)).text,
            client.get("/ext/collab/v1/replay?after=0", headers=_headers(token)).text,
            str(client.get("/ext/collab/v1/snapshot", headers=_headers(token)).json()["recent"]),
            str([e.to_dict() for e in live[who]])])
        assert (losing in said) is sees, who


def test_one_piece_of_evidence_excuses_one_reversal(client, team):
    """G5: an evidence item an earlier revision already cited is not new, and
    cannot excuse a second flip back."""
    goal_id = _set(client, team["bob"], objective="A")
    _outcome(_revise(client, team["carol"], goal_id, 1, objective="B"))
    proof = [{"id": "tr_88", "kind": "test"}]
    back = _outcome(_revise(client, team["bob"], goal_id, 2, objective="A", evidence=proof))
    assert back["result"] == "committed" and back["revision"] == 3
    again = _outcome(_revise(client, team["carol"], goal_id, 3, objective="B", evidence=proof))
    assert again["result"] == "dispute", "the same evidence excused a second flip"
    fresh = _outcome(_revise(client, team["carol"], goal_id, 3, objective="B",
                             evidence=[{"id": "tr_93", "kind": "test"}]))
    assert fresh["result"] == "committed"



def test_a_kept_aside_edit_ends_when_the_goal_moves_or_a_party_withdraws_it(client, team):
    """G-a: nothing used to end a proposal, so the per-issuer cap filled for
    good. Now one ends when the goal moves past the revision it was against,
    or when either of its two parties withdraws it — nobody else may."""
    goal_id = _set(client, team["bob"])
    _outcome(_revise(client, team["bob"], goal_id, 1, objective="v2"))
    kept = _outcome(_revise(client, team["carol"], goal_id, 1, objective="lost"))["proposal_id"]
    stranger = client.delete(f"/ext/collab/v1/proposals/{kept}", headers=_headers(team["dave"]["token"]))
    assert stranger.status_code == 404
    gone = client.delete(f"/ext/collab/v1/proposals/{kept}", headers=_headers(team["bob"]["token"]))
    assert gone.status_code == 200
    second = _outcome(_revise(client, team["carol"], goal_id, 1, objective="lost again"))["proposal_id"]
    _outcome(_revise(client, team["bob"], goal_id, 2, objective="v3"))
    shot = client.get("/ext/collab/v1/snapshot", headers=_headers(team["carol"]["token"])).json()
    assert second not in [p["id"] for p in shot["proposals"]], "a stale edit outlived its revision"



# --- the same races with the intake gate ON, as production runs ----------------
# A goal is revised from a new revision of the request that set it (r3 F16):
# `_again` supersedes that request and readies the new brief.

def _ready(client, team, objective, *, requester="dave", handler="bob"):
    made = _outcome(_send(client, team[requester], _op("intake.create", {"text": "x"})))
    ref = {"id": made["intake_id"], "revision": 1}
    _outcome(_send(client, team[handler], _op("intake.claim", {"intake": ref})))
    _outcome(_send(client, team[handler], _op("intake.ready", {"intake": ref, "objective": objective,
                                                                "acceptance": ["a"]})))
    return ref


def _again(client, team, ref, objective, *, requester="dave", handler="bob"):
    made = _outcome(_send(client, team[requester], _op("intake.create",
                                                       {"text": "x", "supersedes": ref})))
    new = {"id": ref["id"], "revision": made["revision"]}
    _outcome(_send(client, team[handler], _op("intake.ready", {"intake": new, "objective": objective,
                                                                "acceptance": ["a"]})))
    return new


def _gated(monkeypatch):
    from collab.server import policy
    monkeypatch.setattr(policy, "INTAKE_REQUIRED_FOR_COMMITTED_GOALS", True)


def _set_from(client, team, ref, objective="A"):
    return _outcome(_send(client, team["bob"], _op("goal.set", {"objective": objective, "acceptance": ["a"]},
                                                   intake=ref)))["goal_id"]


def _revise_from(client, team, who, goal_id, ref, objective, expected, **extra):
    return _send(client, team[who], _op("goal.revise", {"goal_id": goal_id, "objective": objective,
                                                        "acceptance": ["a"], **extra},
                                        intake=ref, expected_revision=expected))


def test_two_edits_on_one_revision_with_the_intake_gate_on(client, team, monkeypatch):
    _gated(monkeypatch)
    first = _ready(client, team, "A")
    goal_id = _set_from(client, team, first)
    q3 = _again(client, team, first, "q3")
    won = _outcome(_revise_from(client, team, "bob", goal_id, q3, "q3", 1))
    lost = _outcome(_revise_from(client, team, "carol", goal_id, q3, "q4", 1))
    assert (won["result"], lost["result"]) == ("committed", "conflict")


def test_racing_revisions_from_threads_with_the_intake_gate_on(client, session, team, monkeypatch):
    _gated(monkeypatch)
    for limiter in session["app"].state.operation_budgets.values():
        monkeypatch.setattr(limiter, "allow", lambda key: True)
    first = _ready(client, team, "A")
    goal_id = _set_from(client, team, first)
    ref = _again(client, team, first, "B")
    gate = threading.Barrier(8)
    results: list[dict] = []

    def go(n):
        gate.wait()
        results.append(_outcome(_revise_from(client, team, "bob", goal_id, ref, "B", 1)))
    threads = [threading.Thread(target=go, args=(n,)) for n in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert len(results) == 8, "every racer got an answer"
    assert sorted(r["result"] for r in results) == ["committed"] + ["conflict"] * 7


def test_a_dispute_with_the_intake_gate_on_keeps_its_request(client, team, monkeypatch):
    _gated(monkeypatch)
    first = _ready(client, team, "A")
    goal_id = _set_from(client, team, first)
    b = _again(client, team, first, "B")
    _outcome(_revise_from(client, team, "bob", goal_id, b, "B", 1))
    back = _again(client, team, b, "A")
    disputed = _outcome(_revise_from(client, team, "bob", goal_id, back, "A", 2))
    assert disputed["result"] == "dispute"
    decided = _outcome(_revise_from(client, team, "bob", goal_id, back, "A", 2,
                                    evidence=[{"id": "tr_88", "kind": "test"}]))
    assert decided["result"] == "committed" and decided["revision"] == 3
