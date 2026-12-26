"""Every row of the plan's 4.3 permission matrix, as a test (S2.2).

The fault this prevents is the one 4.3 names: «anyone can currently complete,
fail or cancel anyone's task». In a shared session reporting is the owner's;
in single-orchestrator mode planning is the orchestrator's; and in BOTH a guest
has exactly the planning rights of the host — being host buys session
administration, not a louder voice on the board.

Where a route exists the row is tested through it. Rows with no route yet
(ties, standby, settings, human-only changes) are tested against
`permissions.allowed` with the expected answers written out by hand, never
derived from the table they check.

A LEGACY session — one with no policy record, which is every session created
before this build — must behave exactly as before, words and status codes
included. That is the last group.
"""

from __future__ import annotations

import pytest

from collab import orchestration_schema as schema
from collab.server import permissions as perm
from collab.server.permissions import Actor, Policy, allowed

TASKS = "/ext/collab/v1/tasks"


def _headers(token: str) -> dict[str, str]:
    return {"Collab-Protocol-Major": "2", "Collab-Version": "2.0.0",
            "Authorization": f"Bearer {token}"}


def _join(client, session, name: str) -> dict:
    r = client.post("/ext/collab/v1/join", json={
        "protocol_major": 2, "version": "2.0.0", "invite": session["invite"],
        "name": name, "hello": {"orchestration": 1, "machine_id": "m_00000000000000aa"}})
    assert r.status_code == 200, r.text
    return r.json()


@pytest.fixture()
def room(client, session):
    host = session["store"].participant_for_token(session["host_token"])
    bob, carol = _join(client, session, "bob"), _join(client, session, "carol")
    return {"host": {"id": host.id, "token": session["host_token"]}, "bob": bob,
            "carol": carol, "store": session["store"]}


def _shared(room):
    room["store"].set_policy("shared", set_by="test")


def _single(room, who="bob"):
    room["store"].set_policy("single", orchestrator_id=room[who]["id"], set_by="test")


def _task(client, who, action, task_id="", **extra):
    body = {"action": action, **({"id": task_id} if task_id else {}), **extra}
    return client.post(TASKS, headers=_headers(who["token"]), json=body)


def _proposed(client, who, title="a thing") -> str:
    r = _task(client, who, "propose", title=title)
    assert r.status_code == 200, r.text
    return r.json()["task"]["id"]


def _claimed(client, who) -> str:
    task_id = _proposed(client, who)
    assert _task(client, who, "claim", task_id).status_code == 200
    return task_id


# --- shared mode: a guest has the host's planning rights ----------------------

def test_new_sessions_are_shared_and_old_ones_are_legacy(tmp_path, monkeypatch):
    from collab.server.session import create_session
    from collab.server.store import Store
    monkeypatch.setenv("COLLAB_HOME", str(tmp_path / ".collab"))
    cfg = create_session("alice", 9000)
    store = Store(cfg.db_path)
    try:
        assert store.policy().mode == "shared" and store.policy().revision == 1
    finally:
        store.close()
    old = Store(tmp_path / "old.db")
    try:
        assert old.policy().mode == "legacy" and old.policy().revision == 0
    finally:
        old.close()


def test_chat_and_proposing_a_plan_are_anyones(client, room):
    """Row: chat, direct message, propose a plan — any participant, both modes."""
    for mode in (_shared, _single):
        mode(room)
        for who in ("host", "bob", "carol"):
            assert _task(client, room[who], "propose", title="plan").status_code == 200
        r = client.post("/ext/collab/v1/messages", headers=_headers(room["carol"]["token"]),
                        json={"text": "hello", "room": "general"})
        assert r.status_code == 200, r.text


def test_setting_the_goals_scope_is_anyones_in_shared_mode(client, room):
    """Row: set, revise or cancel a goal — any participant in shared mode; a
    batch is the goal's scope on today's board. Host and guest alike."""
    _shared(room)
    for who in ("bob", "host"):
        start = client.post("/ext/collab/v1/batch", headers=_headers(room[who]["token"]),
                            json={"action": "start", "name": f"by {who}"})
        assert start.status_code == 200, start.text
        close = client.post("/ext/collab/v1/batch", headers=_headers(room[who]["token"]),
                            json={"action": "close"})
        assert close.status_code == 200, close.text


def test_setting_the_goals_scope_is_the_orchestrators_in_single_mode(client, room):
    _single(room, "bob")
    refused = client.post("/ext/collab/v1/batch", headers=_headers(room["host"]["token"]),
                          json={"action": "start", "name": "host"})
    assert refused.status_code == 403 and "not_orchestrator" in refused.json()["detail"]
    assert client.post("/ext/collab/v1/batch", headers=_headers(room["bob"]["token"]),
                       json={"action": "start", "name": "bob"}).status_code == 200
    project = client.post("/ext/collab/v1/projects", headers=_headers(room["carol"]["token"]),
                          json={"action": "propose", "title": "carol's idea"})
    assert project.status_code == 200, "proposing stays open to everyone"


def _operation(client, who, kind, body, **extra):
    r = client.post("/ext/collab/v1/ops", headers=_headers(who["token"]), json={
        "op_id": schema.new_op_id(), "kind": kind, "session": "s_test", "body": body, **extra})
    return r.status_code, (r.json()["operation"] if r.status_code == 200 else r.json()["detail"])


def _changes(client, who, goal, words, revision, **more):
    """The whole way of a change: a request of one's own, settled by oneself, and the goal named."""
    made = _operation(client, who, "intake.create", {"text": words})[1]["intake_id"]
    ref, brief = {"intake": {"id": made, "revision": 1}}, {"objective": words, "acceptance": [f"{words} passes"]}
    _operation(client, who, "intake.claim", ref)
    assert _operation(client, who, "intake.ready", {**ref, **brief})[0] == 200
    return _operation(client, who, "goal.revise", {"goal_id": goal, **brief, **more}, **ref, expected_revision=revision)


@pytest.fixture()
def held(client, room):
    """The host's goal, held by carol, in a shared session."""
    _shared(room)
    with room["store"]._lock:                       # the fixture's host is of a collab that reads no operations
        room["store"]._db.execute("UPDATE participants SET meta=json_set(meta, '$.orchestration', 1) WHERE id=?", (room["host"]["id"],))
        room["store"]._db.commit()
    made = _operation(client, room["host"], "intake.create", {"text": "x"})[1]["intake_id"]
    ref, brief = {"intake": {"id": made, "revision": 1}}, {"objective": "x", "acceptance": ["x passes"]}
    _operation(client, room["host"], "intake.claim", ref)
    _operation(client, room["host"], "intake.ready", {**ref, **brief})
    return _operation(client, room["host"], "goal.set", brief, **ref, target={"participant": room["carol"]["id"]})[1]["goal_id"]


def test_revising_anybodys_goal_is_anyones_in_shared_mode_and_the_orchestrators_in_single(client, room, held):
    """Row: set, revise or cancel a goal. From 2026-12-22 to 2026-12-24 a goal was revised only through the request that set it."""
    assert _changes(client, room["bob"], held, "a guest's words", 1)[1]["result"] == "committed"
    assert _changes(client, room["host"], held, "the host's words", 2)[1]["result"] == "committed"
    _single(room, "carol")
    code, said = _changes(client, room["carol"], held, "the orchestrator's", 3)
    assert (code, said["result"]) == (200, "committed")
    made = _operation(client, room["carol"], "intake.create", {"text": "y"})[1]["intake_id"]
    code, said = _operation(client, room["bob"], "goal.revise", {"goal_id": held, "objective": "y"}, intake={"id": made, "revision": 1}, expected_revision=4)
    assert (code, said["code"]) == (403, "not_orchestrator")


def test_a_change_of_words_gives_nobody_the_goal(client, room, held):
    """The queue goes by whoever gave it (decided 2026-12-24)."""
    from collab.server import goals
    _changes(client, room["bob"], held, "other words", 1)
    with room["store"]._lock:
        assert goals._given_by(room["store"]._db, held) == room["host"]["id"]
        assert goals.owner(room["store"]._db, held, {}) == room["carol"]["id"]


def test_whoever_wrote_the_checks_may_verify_by_them_and_it_is_said(client, room, held):
    """Nobody is refused for it (decided 2026-12-24): with two members it would leave nobody."""
    _changes(client, room["bob"], held, "other words", 1)
    _operation(client, room["carol"], "goal.complete", {"goal_id": held, "revision": 2, "evidence": [{"id": "e1", "kind": "test"}]})
    code, said = _operation(client, room["bob"], "goal.verify", {"goal_id": held, "revision": 2, "result": "verified"})
    assert (code, said["checks_by"]["side"]) == (200, ["verifier"])


def test_a_reported_goal_is_anyones_to_change_who_says_that_it_was_reported(client, room, held):
    _operation(client, room["carol"], "goal.complete", {"goal_id": held, "revision": 1, "evidence": [{"id": "e1", "kind": "test"}]})
    assert _changes(client, room["bob"], held, "other words", 1)[1]["result"] == "conflict"
    assert _changes(client, room["bob"], held, "other words still", 1, over_report=True)[1]["was"] == "reported"


def test_claim_release_and_hand_off_own_are_anyones(client, room):
    """Row: claim, release own, hand off own task — any participant."""
    for mode in (_shared, _single):
        mode(room)
        task_id = _claimed(client, room["carol"])
        assert _task(client, room["carol"], "release", task_id).status_code == 200
        assert _task(client, room["carol"], "claim", task_id).status_code == 200
        assert _task(client, room["carol"], "handoff", task_id, to="bob").status_code == 200
        assert _task(client, room["bob"], "claim", task_id).status_code == 200


@pytest.mark.parametrize("verb", ["update", "fail", "complete"])
def test_reporting_is_the_current_owners_and_nobody_elses(client, room, verb):
    """Row: report a result or failure — the current owner. «Anyone can
    complete anyone's task» was the gap; the host is not an exception."""
    _shared(room)
    task_id = _claimed(client, room["bob"])
    for stranger in ("carol", "host"):
        r = _task(client, room[stranger], verb, task_id)
        assert r.status_code == 403 and "not_owner" in r.json()["detail"], (stranger, r.text)
    assert _task(client, room["bob"], verb, task_id).status_code == 200


def test_cancel_is_anyones_in_shared_mode_and_the_orchestrators_in_single(client, room):
    """Row: cancel a task — any peer in shared mode; the orchestrator in single."""
    _shared(room)
    assert _task(client, room["carol"], "cancel", _claimed(client, room["bob"])).status_code == 200
    _single(room, "bob")
    task_id = _claimed(client, room["carol"])
    refused = _task(client, room["host"], "cancel", task_id)
    assert refused.status_code == 403 and "not_orchestrator" in refused.json()["detail"]
    assert _task(client, room["bob"], "cancel", task_id).status_code == 200


def test_another_owners_task_is_not_transferred_on_silence(client, room):
    """Row: reassign another's task — transfer only after release. The host
    freeing an offline owner's claim is exactly a transfer on silence (4.4),
    so a shared session refuses it; a legacy one keeps today's behaviour."""
    _shared(room)
    task_id = _claimed(client, room["bob"])               # bob has no open feed: offline
    r = _task(client, room["host"], "release", task_id)
    assert r.status_code == 403 and "not_released" in r.json()["detail"]
    assert _task(client, room["bob"], "release", task_id).status_code == 200
    assert _task(client, room["carol"], "claim", task_id).status_code == 200


def test_requesting_a_launch_is_anyones_in_shared_and_the_orchestrators_in_single(
        client, room):
    """Row: request a launch or wake — any participant; orchestrator in single."""
    def launch(who):
        return client.post("/ext/collab/v1/ops", headers=_headers(room[who]["token"]), json={
            "op_id": schema.new_op_id(), "kind": "launch.request", "session": "s_test",
            "body": {"agent_kind": "codex", "brief": "review"}})
    _shared(room)
    assert launch("carol").status_code == 200
    _single(room, "bob")
    refused = launch("carol")
    assert refused.status_code == 403 and refused.json()["detail"]["code"] == "not_orchestrator"
    assert launch("bob").status_code == 200


# --- rows with no route yet: the answers, written out --------------------------

BOB, CAROL, HOST = Actor("p_bob"), Actor("p_carol"), Actor("p_host", is_host=True)
SHARED = Policy(mode="shared", revision=1, set_by="p_bob")
SINGLE = Policy(mode="single", revision=2, orchestrator_id="p_bob", set_by="p_bob")


def test_verifying_is_for_someone_independent_of_the_work():
    """Row: verify and close — an independent reviewer on that revision."""
    task = {"owner_id": "p_carol", "reporter_id": "p_carol"}
    for policy in (SHARED, SINGLE):
        assert not allowed("task.verify", CAROL, policy, task)
        assert allowed("task.verify", BOB, policy, task)
        assert allowed("task.verify", HOST, policy, task)


def test_pausing_assignments_is_anyones_or_the_orchestrators_or_a_humans():
    """Row: pause or resume shared assignments."""
    assert allowed("assignments.pause", CAROL, SHARED)
    assert not allowed("assignments.pause", CAROL, SINGLE)
    assert allowed("assignments.pause", BOB, SINGLE)
    assert allowed("assignments.pause", Actor("p_carol", human=True), SINGLE)


def test_a_tie_is_broken_by_the_selected_peer_or_the_orchestrator():
    """Row: break a tie."""
    assert allowed("tie.break", CAROL, SHARED, {"selected_id": "p_carol"})
    assert not allowed("tie.break", BOB, SHARED, {"selected_id": "p_carol"})
    assert allowed("tie.break", BOB, SINGLE, {"selected_id": "p_carol"})
    assert not allowed("tie.break", CAROL, SINGLE, {"selected_id": "p_carol"})


def test_policy_and_mode_change_only_by_a_verified_human():
    """Row: change session policy or mode — any human in shared mode, the human
    who set the mode in single. A token is never a human: the host's token
    without a verified gesture is refused like anyone's."""
    assert not allowed("policy.change", HOST, SHARED)
    assert allowed("policy.change", Actor("p_carol", human=True), SHARED)
    assert not allowed("policy.change", Actor("p_carol", human=True), SINGLE)
    assert allowed("policy.change", Actor("p_bob", human=True), SINGLE)


def test_revoking_and_rotating_are_the_hosts_humans():
    """Row: revoke a participant, rotate the invite — the host's human."""
    for action in ("participant.revoke", "invite.rotate"):
        for policy in (SHARED, SINGLE):
            assert not allowed(action, HOST, policy), "a host token is not a human"
            assert not allowed(action, Actor("p_bob", human=True), policy)
            assert allowed(action, Actor("p_host", is_host=True, human=True), policy)


def test_letting_agents_in_from_other_machines_is_the_hosts_humans():
    """Row: let agents enter from other members' machines (S2.6) – a member could else allow its own."""
    for policy in (SHARED, SINGLE):
        assert not allowed("agents.admit", HOST, policy), "a host token is not a human"
        assert not allowed("agents.admit", Actor("p_bob", human=True), policy)
        assert allowed("agents.admit", Actor("p_host", is_host=True, human=True), policy)


def test_letting_a_machine_keep_a_copy_is_the_hosts_humans():
    """Row: enrol a standby (4.11) — its copy holds every private room."""
    for policy in (SHARED, SINGLE):
        assert not allowed("standby.enrol", HOST, policy), "a host token is not a human"
        assert not allowed("standby.enrol", Actor("p_bob", human=True), policy)
        assert allowed("standby.enrol", Actor("p_host", is_host=True, human=True), policy)


def test_handing_the_session_to_another_machine_is_the_hosts_humans():
    """Row: hand the session over (4.11) – the host's human gives up hosting it."""
    for policy in (SHARED, SINGLE):
        assert not allowed("session.handoff", HOST, policy), "a host token is not a human"
        assert not allowed("session.handoff", Actor("p_bob", human=True), policy)
        assert allowed("session.handoff", Actor("p_host", is_host=True, human=True), policy)


def test_promoting_a_standby_is_not_available_in_this_build():
    """Row: promote a standby — per 4.11, which is M6."""
    for policy in (SHARED, SINGLE):
        assert not allowed("standby.promote", Actor("p_host", is_host=True, human=True), policy)


def test_nobody_changes_another_users_settings():
    """Row: change someone's settings, layout, tools, credentials, launch
    profiles — nobody but that user. Not the host, not the orchestrator."""
    mine = {"owner_of": "p_carol"}
    for policy in (SHARED, SINGLE):
        assert allowed("settings.change", CAROL, policy, mine)
        assert not allowed("settings.change", BOB, policy, mine)
        assert not allowed("settings.change", Actor("p_host", is_host=True, human=True),
                           policy, mine)


#: Which test above covers which row. Held equal to the matrix below, so a row
#: added without a test — or a test renamed away from its row — fails.
ROW_TESTS = {
    "plan.propose": "test_chat_and_proposing_a_plan_are_anyones",
    "goal.change": "test_setting_the_goals_scope_is_the_orchestrators_in_single_mode",
    "task.claim": "test_claim_release_and_hand_off_own_are_anyones",
    "task.release_own": "test_claim_release_and_hand_off_own_are_anyones",
    "task.handoff_own": "test_claim_release_and_hand_off_own_are_anyones",
    "task.report": "test_reporting_is_the_current_owners_and_nobody_elses",
    "task.verify": "test_verifying_is_for_someone_independent_of_the_work",
    "task.cancel": "test_cancel_is_anyones_in_shared_mode_and_the_orchestrators_in_single",
    "task.reassign": "test_another_owners_task_is_not_transferred_on_silence",
    "launch.request": "test_requesting_a_launch_is_anyones_in_shared_and_the_orchestrators_in_single",
    "assignments.pause": "test_pausing_assignments_is_anyones_or_the_orchestrators_or_a_humans",
    "tie.break": "test_a_tie_is_broken_by_the_selected_peer_or_the_orchestrator",
    "policy.change": "test_policy_and_mode_change_only_by_a_verified_human",
    "participant.revoke": "test_revoking_and_rotating_are_the_hosts_humans",
    "invite.rotate": "test_revoking_and_rotating_are_the_hosts_humans",
    "agents.admit": "test_letting_agents_in_from_other_machines_is_the_hosts_humans",
    "standby.enrol": "test_letting_a_machine_keep_a_copy_is_the_hosts_humans",
    "session.handoff": "test_handing_the_session_to_another_machine_is_the_hosts_humans",
    "standby.promote": "test_promoting_a_standby_is_not_available_in_this_build",
    "settings.change": "test_nobody_changes_another_users_settings",
}


def test_every_row_of_the_matrix_is_a_test_here():
    assert set(ROW_TESTS) == set(perm.MATRIX)
    for name in ROW_TESTS.values():
        assert callable(globals().get(name)), name


def test_every_operation_kind_has_a_permission_row():
    """A kind cannot be enabled without somebody deciding who may issue it."""
    assert set(schema.KINDS) == set(perm.OPERATION_ACTIONS)
    assert set(perm.OPERATION_ACTIONS.values()) <= set(perm.MATRIX)


def test_host_and_guest_get_identical_planning_answers_in_shared_mode():
    for action, (shared, _) in perm.MATRIX.items():
        if shared in ("host_human",):
            continue                                  # administration, not planning
        subject = {"owner_id": "p_x", "reporter_id": "p_x", "released": True,
                   "selected_id": "p_x", "owner_of": "p_x"}
        assert bool(allowed(action, HOST, SHARED, subject)) == \
            bool(allowed(action, CAROL, SHARED, subject)), action


# --- legacy: an old session keeps its old behaviour ----------------------------

def test_a_legacy_session_still_lets_anyone_complete_anyones_task(client, room):
    """The gap 4.3 closes stays open in a session created before this build —
    by design: it is not reinterpreted until somebody upgrades it."""
    assert room["store"].policy().mode == "legacy"
    task_id = _claimed(client, room["bob"])
    assert _task(client, room["carol"], "complete", task_id).status_code == 200


def test_a_legacy_session_keeps_its_words_and_codes(client, room):
    task_id = _claimed(client, room["bob"])
    r = _task(client, room["carol"], "release", task_id)
    assert r.status_code == 403
    assert r.json()["detail"] == (f"only bob can release {task_id}"
                                  " (the host may release it once they are offline)")
    freed = _task(client, room["host"], "release", task_id)
    assert freed.status_code == 200, "the host still frees an offline claim in legacy"


def test_a_legacy_session_puts_no_one_in_charge_of_the_batch(client, room):
    for who in ("carol", "host"):
        assert client.post("/ext/collab/v1/batch", headers=_headers(room[who]["token"]),
                           json={"action": "start", "name": who}).status_code == 200
        client.post("/ext/collab/v1/batch", headers=_headers(room[who]["token"]),
                    json={"action": "close"})


# --- closing a task: report, then an independent verification ----------------

def _batch(client, who):
    r = client.get("/ext/collab/v1/batch", headers=_headers(who["token"]))
    return r.json()["batch"]


def test_the_owners_complete_is_a_report_that_waits_for_someone_else(client, room):
    """4.3: the owner reports; somebody independent verifies and closes. The
    batch counts verified work only, and says what is waiting so the bar does
    not look stalled."""
    _shared(room)
    client.post("/ext/collab/v1/batch", headers=_headers(room["bob"]["token"]),
                json={"action": "start", "name": "sprint"})
    task_id = _claimed(client, room["bob"])
    r = _task(client, room["bob"], "complete", task_id, note="tests green")
    assert r.status_code == 200, r.text
    reported = r.json()
    assert reported["awaiting_verification"] is True and reported["independent_reviewers"] == 2
    task = reported["task"]
    assert task["state"] == "TASK_STATE_WORKING"
    assert task["review"]["state"] == "awaiting_verification"
    assert task["review"]["reported_by"] == room["bob"]["id"]
    figures = _batch(client, room["bob"])
    assert figures["done"] == 0 and figures["reported"] == 1

    own = _task(client, room["bob"], "verify", task_id, result="verified",
                revision=task["review"]["on_revision"])
    assert own.status_code == 403 and "not_independent" in own.json()["detail"]
    stale = _task(client, room["carol"], "verify", task_id, result="verified",
                  revision=task["review"]["on_revision"] - 1)
    assert stale.status_code == 409
    ok = _task(client, room["carol"], "verify", task_id, result="verified",
               revision=task["review"]["on_revision"])
    assert ok.status_code == 200, ok.text
    assert ok.json()["task"]["state"] == "TASK_STATE_COMPLETED"
    assert "review" not in ok.json()["task"]
    figures = _batch(client, room["bob"])
    assert figures["done"] == 1 and figures["reported"] == 0


def test_a_rejected_report_goes_back_to_work_with_the_note(client, room):
    _single(room, "bob")
    task_id = _claimed(client, room["carol"])
    revision = _task(client, room["carol"], "complete", task_id).json()["task"]["review"]["on_revision"]
    r = _task(client, room["host"], "verify", task_id, result="rejected",
              revision=revision, note="the q3 totals moved")
    assert r.status_code == 200, r.text
    task = r.json()["task"]
    assert task["state"] == "TASK_STATE_WORKING" and "review" not in task
    assert "verification rejected: the q3 totals moved" in task["detail"]


def test_a_sole_participants_report_stays_awaiting_independent_verification(
        client, session):
    session["store"].set_policy("shared", set_by="test")
    host = {"token": session["host_token"]}
    task_id = _claimed(client, host)
    r = _task(client, host, "complete", task_id)
    assert r.status_code == 200 and r.json()["independent_reviewers"] == 0
    assert r.json()["task"]["state"] == "TASK_STATE_WORKING"


def test_work_after_a_report_withdraws_it(client, room):
    """A report is about one revision. The owner changing the task afterwards
    means what was reported is no longer what is there."""
    _shared(room)
    task_id = _claimed(client, room["bob"])
    revision = _task(client, room["bob"], "complete", task_id).json()["task"]["review"]["on_revision"]
    assert _task(client, room["bob"], "update", task_id, detail="one more fix").status_code == 200
    r = _task(client, room["carol"], "verify", task_id, result="verified", revision=revision)
    assert r.status_code == 409 and "nothing_reported" in r.json()["detail"]


def test_a_report_against_an_old_revision_is_refused(client, room):
    _shared(room)
    task_id = _claimed(client, room["bob"])
    for verb in ("complete", "fail"):
        r = _task(client, room["bob"], verb, task_id, revision=1.0)
        assert r.status_code == 409 and "stale_revision" in r.json()["detail"], verb


def test_failing_is_the_owners_too(client, room):
    _single(room, "bob")
    task_id = _claimed(client, room["carol"])
    assert _task(client, room["bob"], "fail", task_id).status_code == 403
    assert _task(client, room["carol"], "fail", task_id).status_code == 200


def test_a_legacy_session_completes_as_before_and_has_no_verify(client, room):
    task_id = _claimed(client, room["bob"])
    r = _task(client, room["bob"], "verify", task_id, result="verified", revision=1.0)
    assert r.status_code == 400 and r.json()["detail"] == "unknown action 'verify'"
    done = _task(client, room["bob"], "complete", task_id)
    assert done.json()["task"]["state"] == "TASK_STATE_COMPLETED"
    assert "review" not in done.json()["task"] and "awaiting_verification" not in done.json()
    client.post("/ext/collab/v1/batch", headers=_headers(room["bob"]["token"]),
                json={"action": "start", "name": "legacy"})
    assert "reported" not in _batch(client, room["bob"])


def test_an_offline_owners_claim_is_freed_once_the_owner_is_removed(client, room, host_headers):
    """Decision 2: in M2 the one proof that a former owner's write authority
    has ended is that it was removed. The refusal says so."""
    _shared(room)
    task_id = _claimed(client, room["bob"])
    refused = _task(client, room["host"], "release", task_id)
    assert refused.status_code == 403
    assert "removed from the session" in refused.json()["detail"]
    assert "collab kick bob" in refused.json()["detail"]
    assert client.post("/ext/collab/v1/revoke", headers=host_headers,
                       json={"name": "bob"}).status_code == 200
    assert _task(client, room["host"], "release", task_id).status_code == 200


def test_who_may_verify_is_asked_in_one_place(monkeypatch, client, room):
    """R3.2 narrows verification to the assigned reviewer by changing
    `permissions.may_verify` alone; the route must not decide it elsewhere."""
    from collab.server import permissions
    _shared(room)
    task_id = _claimed(client, room["bob"])
    revision = _task(client, room["bob"], "complete", task_id).json()["task"]["review"]["on_revision"]
    monkeypatch.setattr(permissions, "may_verify",
                        lambda *a, **k: permissions.Decision(False, "not_assigned", "assigned only"))
    r = _task(client, room["carol"], "verify", task_id, result="verified", revision=revision)
    assert r.status_code == 403 and "not_assigned" in r.json()["detail"]


def test_a_new_session_starts_in_the_mode_its_creator_chose(tmp_path, monkeypatch):
    """`orchestration_mode` is read once, at creation, by `cmd_host`; in
    `single` the host is the orchestrator. Not an approval: nobody else has
    joined a session that is only now being created."""
    from collab.server.session import create_session
    from collab.server.store import Store
    monkeypatch.setenv("COLLAB_HOME", str(tmp_path / ".collab"))
    cfg = create_session("alice", 9000, mode="single")
    store = Store(cfg.db_path)
    try:
        policy = store.policy()
        host = store.participant_for_token(cfg.host_token)
        assert policy.mode == "single" and policy.orchestrator_id == host.id
        assert policy.set_by == host.id
        assert policy.extra["policy"]["permissions_profile"] == "single-v1"
    finally:
        store.close()
    with pytest.raises(ValueError):
        create_session("alice", 9001, mode="legacy")


def test_an_unclaimed_task_is_its_proposers_to_update_or_fail(client, room):
    """F7: 2.4.0 let anybody update or fail an unclaimed task; the owner rule
    with no owner let nobody. Now the proposer may, until somebody claims it."""
    _shared(room)
    for verb in ("update", "fail"):
        task_id = _proposed(client, room["carol"])
        stranger = _task(client, room["bob"], verb, task_id)
        assert stranger.status_code == 403 and "not_owner" in stranger.json()["detail"]
        assert _task(client, room["carol"], verb, task_id).status_code == 200, verb
    claimed = _proposed(client, room["carol"])
    assert _task(client, room["bob"], "claim", claimed).status_code == 200
    assert _task(client, room["carol"], "update", claimed).status_code == 403, \
        "once claimed, only the owner"


def test_a_legacy_session_still_lets_anyone_update_an_unclaimed_task(client, room):
    task_id = _proposed(client, room["carol"])
    assert _task(client, room["bob"], "update", task_id).status_code == 200
