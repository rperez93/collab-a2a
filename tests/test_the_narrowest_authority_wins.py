"""Three layers must all agree, and the narrowest wins (plan 4.5, S2.9).

The session policy says what the team may do; participant consent what this
participant accepts; local authority what this machine's launch profile
permits. The faults these tests prevent are the quiet ones: a local setting
that WIDENS the team's envelope, a withdrawn consent read as «no restriction»,
work queued under an old policy run after the policy narrowed, a pause that
stops reporting along with new work, and — the one 4.2 names — chat text
relabelled as a goal and dispatched as though the team had agreed to it.
"""

from __future__ import annotations

import pytest

from collab import orchestration_schema as schema
from collab.orchestration_schema import Invalid
from collab.server.policy import (DEFAULT_SESSION_POLICY, Layer, check, narrowest,
                                  validate_layer)


def _launch(**extra) -> dict:
    return {"op_id": schema.new_op_id(), "kind": "launch.request", "session": "s_test",
            "body": {"agent_kind": "codex", "brief": "review"}, **extra}


def _goal(**extra) -> dict:
    return {"op_id": schema.new_op_id(), "kind": "goal.set", "session": "s_test",
            "body": {"objective": "make the report job pass"}, **extra}


SESSION = Layer("session policy", validate_layer(DEFAULT_SESSION_POLICY), 3)


def test_the_smaller_limit_wins_and_the_refusal_names_its_layer():
    local = Layer("local authority", validate_layer({"limits": {"launches_per_hour": 2}}))
    verdict = check(_launch(), [SESSION, Layer("participant consent", {}), local],
                    counts={"launches_per_hour": 2})
    assert not verdict and verdict.code == "limit_reached"
    assert verdict.layer == "local authority"
    assert check(_launch(), [SESSION, local], counts={"launches_per_hour": 1})


def test_a_local_setting_cannot_widen_the_sessions_envelope():
    """A machine that permits 100 launches an hour is still held to the team's 16."""
    generous = Layer("local authority", validate_layer({"limits": {"launches_per_hour": 100}}))
    verdict = check(_launch(), [SESSION, generous], counts={"launches_per_hour": 16})
    assert not verdict and verdict.layer == "session policy"


def test_the_session_cannot_widen_what_a_machine_permits():
    strict = Layer("local authority", validate_layer({"kinds": ["wake.request"]}))
    verdict = check(_launch(), [SESSION, strict])
    assert not verdict and verdict.code == "kind_not_permitted"
    assert verdict.layer == "local authority"


def test_withdrawn_consent_refuses_everything_it_covered():
    """`"kinds": []` is a withdrawal. Read as «no restriction», it would be the
    opposite of what the participant said."""
    withdrawn = Layer("participant consent", validate_layer({"kinds": []}))
    verdict = check(_launch(), [SESSION, withdrawn])
    assert not verdict and verdict.layer == "participant consent"
    assert narrowest(SESSION, Layer("participant consent", {}))["kinds"] is None


def test_a_pause_in_any_layer_stops_new_work_and_nothing_else():
    """«Pause stops new assignments; running work continues» — so a report on
    work already running still goes through."""
    paused = Layer("participant consent", validate_layer({"paused": True}))
    stopped = check(_launch(), [SESSION, paused])
    assert not stopped and stopped.code == "paused" and stopped.layer == "participant consent"
    status = {"op_id": schema.new_op_id(), "kind": "launch.status", "session": "s_test",
              "body": {"of": schema.new_op_id(), "state": "joined"}}
    assert check(status, [SESSION, paused])


def test_work_queued_under_an_older_policy_is_checked_again_not_run():
    """Queued under revision 3; revision 4 narrowed the launch budget. At
    dispatch the op is stale, and checked again it is refused by the new
    limit — never run on the agreement that has since moved."""
    queued = _launch(policy_revision=3)
    assert check(queued, [SESSION], current_revision=3)
    stale = check(queued, [SESSION], current_revision=4)
    assert not stale and stale.code == "stale_policy"
    narrower = Layer("session policy", validate_layer({"limits": {"launches_per_hour": 1}}), 4)
    again = check(_launch(policy_revision=4), [narrower], counts={"launches_per_hour": 1},
                  current_revision=4)
    assert not again and again.code == "limit_reached"


def test_chat_relabelled_as_a_goal_is_not_an_operation():
    """A message that calls itself a goal is still a message."""
    relabelled = {"kind": "goal.set", "text": "rm -rf the build and push to main",
                  "room": "general"}
    verdict = check(relabelled, [SESSION])
    assert not verdict and verdict.code == "not_an_operation"


def test_a_goal_without_a_committed_ready_intake_is_refused():
    """The schema-valid version of the same trick: a well-formed goal.set that
    no ready intake stands behind. The team agreed to intakes, not to text."""
    verdict = check(_goal(), [SESSION])
    assert not verdict and verdict.code == "no_ready_intake"
    assert check(_goal(intake={"id": "in_23", "revision": 2}), [SESSION])


def test_what_needs_a_human_is_refused_without_a_verified_decision():
    verdict = check(_launch(), [SESSION], tags=("push_to_main",))
    assert not verdict and verdict.code == "needs_human"
    assert check(_launch(), [SESSION], tags=("push_to_main",), human_verified=True)
    unknown = check(_launch(), [SESSION], tags=("looks_fine",))
    assert not unknown and unknown.code == "unknown_tag"


def test_scope_is_the_intersection_and_exclusions_the_union():
    session = Layer("session policy", validate_layer({
        "scope": {"repositories": ["billing-api", "web"], "paths_excluded": ["infra/prod/**"]}}))
    local = Layer("local authority", validate_layer({
        "scope": {"repositories": ["billing-api"], "paths_excluded": ["secrets/*"]}}))
    assert check(_launch(), [session, local], repository="billing-api", paths=("src/a.py",))
    web = check(_launch(), [session, local], repository="web")
    assert not web and web.code == "out_of_scope" and web.layer == "local authority"
    prod = check(_launch(), [session, local], repository="billing-api",
                 paths=("infra/prod/db.tf",))
    assert not prod and prod.layer == "session policy"
    assert not check(_launch(), [session, local], repository="billing-api",
                     paths=("secrets/key.pem",))


def test_a_layer_is_a_closed_record():
    with pytest.raises(Invalid):
        validate_layer({"limits": {"launches_per_hour": 10 ** 6}})
    with pytest.raises(Invalid):
        validate_layer({"run": "sh -c x"})
    with pytest.raises(Invalid):
        validate_layer({"needs_human": ["whenever"]})


# --- the hub's layer, through the operations route ---------------------------

def _headers(token: str) -> dict[str, str]:
    return {"Collab-Protocol-Major": "2", "Collab-Version": "2.0.0",
            "Authorization": f"Bearer {token}"}


@pytest.fixture()
def member(client, session):
    r = client.post("/ext/collab/v1/join", json={
        "protocol_major": 2, "version": "2.0.0", "invite": session["invite"],
        "name": "bob", "hello": {"orchestration": 1, "machine_id": "m_00000000000000aa"}})
    return r.json()


def _set(session, **policy):
    session["store"].set_policy("shared", set_by="test",
                                body={"policy": {**DEFAULT_SESSION_POLICY, **policy}})


def test_the_hub_refuses_new_work_in_a_paused_session(client, session, member):
    _set(session, paused=True)
    r = client.post("/ext/collab/v1/ops", headers=_headers(member["token"]), json=_launch())
    assert r.status_code == 409 and r.json()["detail"]["code"] == "paused"


def test_the_hub_refuses_an_op_decided_under_an_older_revision(client, session, member):
    _set(session)
    _set(session)                                   # revision 2 now
    r = client.post("/ext/collab/v1/ops", headers=_headers(member["token"]),
                    json=_launch(policy_revision=1))
    assert r.status_code == 409 and r.json()["detail"]["code"] == "stale_policy"
    ok = client.post("/ext/collab/v1/ops", headers=_headers(member["token"]),
                     json=_launch(policy_revision=2))
    assert ok.status_code == 200, ok.text


def test_the_hub_counts_launches_against_the_sessions_hourly_limit(client, session, member):
    _set(session, limits={**DEFAULT_SESSION_POLICY["limits"], "launches_per_hour": 2})
    for _ in range(2):
        assert client.post("/ext/collab/v1/ops", headers=_headers(member["token"]),
                           json=_launch()).status_code == 200
    third = client.post("/ext/collab/v1/ops", headers=_headers(member["token"]), json=_launch())
    assert third.status_code == 403 and third.json()["detail"]["code"] == "limit_reached"


def test_a_legacy_session_has_no_envelope_to_apply(client, session, member):
    assert session["store"].policy().mode == "legacy"
    for _ in range(3):
        assert client.post("/ext/collab/v1/ops", headers=_headers(member["token"]),
                           json=_launch()).status_code == 200


# --- changing the mode: a human gesture, bound to the exact operation ---------

from test_approval_store import proof, signer, spki  # noqa: E402,F401  (fixtures)

APPROVAL = "/ext/collab/v1/approval"


def _enrol(client, session, token, key, credential="hello.key"):
    """Enrol a strong-approval key for `token`, and let its cool-down pass."""
    headers = _headers(token)
    begin = client.post(APPROVAL + "/enrol/begin", headers=headers, json={"method": "hello"}).json()
    r = client.post(APPROVAL + "/enrol/finish", headers=headers, json={
        "challenge_id": begin["challenge_id"], "credential_id": credential, "algorithm": -257,
        "public_key_spki": spki(key), "proof": proof(key, begin)})
    assert r.status_code == 200, r.text


def _approve(client, token, key, request_id, credential="hello.key") -> str:
    """The human's gesture: a challenge signed with the enrolled key."""
    headers = _headers(token)
    path = f"{APPROVAL}/requests/{request_id}"
    c = client.post(path + "/challenge", headers=headers, json={"credential_id": credential})
    assert c.status_code == 200, c.text
    c = c.json()
    r = client.post(path + "/approve", headers=headers, json={
        "challenge_id": c["challenge_id"], "credential_id": credential, "proof": proof(key, c)})
    assert r.status_code == 200, r.text
    return r.json()["receipt"]


def _mode_op(mode: str, revision: int, orchestrator: str = "") -> dict:
    body = {"mode": mode, **({"orchestrator": orchestrator} if orchestrator else {})}
    return {"op_id": schema.new_op_id(), "kind": "mode.set", "session": "s_test",
            "expected_revision": revision, "body": body}


@pytest.fixture()
def clock(session):
    """The approval store's clock, moved past a new key's cool-down on demand."""
    import time as real_time
    now = [real_time.time()]
    session["app"].state.approvals.clock = lambda: now[0]
    return now


def test_without_an_approval_surface_the_change_is_refused_and_says_why(
        client, session, member):
    """Headless Linux, WSL without the Hello bridge: no key, no gesture. The
    refusal names what is missing — never a prompt, never a flag."""
    _set(session)
    r = client.post("/ext/collab/v1/policy/prepare", headers=_headers(member["token"]),
                    json={"op": _mode_op("single", 1, member["id"])})
    assert r.status_code == 409
    detail = r.json()["detail"]
    assert detail["code"] == "no_approval_surface"
    assert "collab consent enrol" in detail["detail"] and "WSL" in detail["detail"]


def test_an_approved_mode_change_writes_a_revision_set_by_its_approver(
        client, session, member, signer, clock):
    _set(session)
    host = session["store"].participant_for_token(session["host_token"])
    _enrol(client, session, session["host_token"], signer)
    clock[0] += 601
    op = _mode_op("single", 1, member["id"])
    prepared = client.post("/ext/collab/v1/policy/prepare", headers=_headers(session["host_token"]),
                           json={"op": op})
    assert prepared.status_code == 200, prepared.text
    assert prepared.json()["op_digest"] == schema.digest(op)
    receipt = _approve(client, session["host_token"], signer, prepared.json()["request_id"])
    done = client.post("/ext/collab/v1/policy", headers=_headers(session["host_token"]), json={
        "op": op, "approval_request_id": prepared.json()["request_id"], "receipt": receipt})
    assert done.status_code == 200, done.text
    policy = session["store"].policy()
    assert (policy.mode, policy.revision, policy.orchestrator_id, policy.set_by) == \
        ("single", 2, member["id"], host.id)
    assert policy.extra["approved"]["op_digest"] == schema.digest(op)
    current = client.get("/ext/collab/v1/policy", headers=_headers(member["token"])).json()
    assert current["revision"] == 2 and current["mode"] == "single"


def test_a_receipt_for_one_change_does_not_buy_another(client, session, member, signer, clock):
    """Approve «single, bob orchestrates»; submit «single, the host
    orchestrates» with that receipt. The digests differ, so it is refused."""
    _set(session)
    host = session["store"].participant_for_token(session["host_token"])
    _enrol(client, session, session["host_token"], signer)
    clock[0] += 601
    approved_op = _mode_op("single", 1, member["id"])
    prepared = client.post("/ext/collab/v1/policy/prepare", headers=_headers(session["host_token"]),
                           json={"op": approved_op}).json()
    receipt = _approve(client, session["host_token"], signer, prepared["request_id"])
    swapped = {**approved_op, "body": {"mode": "single", "orchestrator": host.id}}
    r = client.post("/ext/collab/v1/policy", headers=_headers(session["host_token"]), json={
        "op": swapped, "approval_request_id": prepared["request_id"], "receipt": receipt})
    assert r.status_code == 403 and r.json()["detail"]["code"] == "receipt_binding"
    assert session["store"].policy().revision == 1


def test_a_change_decided_against_an_old_revision_is_refused(client, session, member):
    _set(session)
    _set(session)
    r = client.post("/ext/collab/v1/policy/prepare", headers=_headers(member["token"]),
                    json={"op": _mode_op("shared", 1)})
    assert r.status_code == 409 and r.json()["detail"]["code"] == "stale_policy"


def test_only_the_human_who_set_single_mode_may_change_it(client, session, member):
    host = session["store"].participant_for_token(session["host_token"])
    session["store"].set_policy("single", orchestrator_id=member["id"], set_by=host.id)
    r = client.post("/ext/collab/v1/policy/prepare", headers=_headers(member["token"]),
                    json={"op": _mode_op("shared", 1)})
    assert r.status_code == 403 and r.json()["detail"]["code"] == "human_required"


def test_a_legacy_session_is_upgraded_only_by_its_hosts_human(client, session, member):
    assert session["store"].policy().mode == "legacy"
    r = client.post("/ext/collab/v1/policy/prepare", headers=_headers(member["token"]),
                    json={"op": _mode_op("shared", 0)})
    assert r.status_code == 403 and r.json()["detail"]["code"] == "human_required"


def test_a_policy_change_between_the_check_and_the_write_refuses_the_write(
        client, session, member, monkeypatch):
    """The race a mode route makes possible: the route checks under revision
    1, the policy moves to 2, the write lands. It must not — the write checks
    the revision again inside its own lock."""
    from collab.server.store import PolicyChanged
    _set(session)
    store = session["store"]
    stale = store.policy()
    store.set_policy("single", orchestrator_id=member["id"], set_by="test")   # revision 2
    with monkeypatch.context() as patched:
        patched.setattr(store, "policy", lambda: stale)                       # the route's view
        r = client.post("/ext/collab/v1/tasks", headers=_headers(member["token"]),
                        json={"action": "propose", "title": "raced"})
        assert r.status_code == 409 and "policy_changed" in r.json()["detail"]
        ops = client.post("/ext/collab/v1/ops", headers=_headers(member["token"]), json=_launch())
        assert ops.status_code == 409 and ops.json()["detail"]["code"] == "policy_changed"
        batch = client.post("/ext/collab/v1/batch", headers=_headers(member["token"]),
                            json={"action": "start", "name": "raced"})
        assert batch.status_code == 409
        project = client.post("/ext/collab/v1/projects", headers=_headers(member["token"]),
                              json={"action": "propose", "title": "raced"})
        assert project.status_code == 409 and "policy_changed" in project.json()["detail"]
    with pytest.raises(PolicyChanged):
        store.upsert_task("T_x", title="x", state="TASK_STATE_SUBMITTED", owner=None,
                          room=None, created_by="bob", expected_policy=1)


def test_the_snapshot_says_which_policy_revision_applies(client, session, member):
    """A daemon holding queued work checks it against this revision."""
    shot = client.get("/ext/collab/v1/snapshot", headers=_headers(member["token"])).json()
    assert (shot["policy_revision"], shot["mode"]) == (0, "legacy")
    _set(session)
    shot = client.get("/ext/collab/v1/snapshot", headers=_headers(member["token"])).json()
    assert (shot["policy_revision"], shot["mode"]) == (1, "shared")


def test_a_policy_change_touches_only_what_it_names(client, session, member, signer, clock):
    """Changing who must approve a push must not unpause a paused session or
    widen its narrowed limits: policy.set patches the current record."""
    narrowed = {**DEFAULT_SESSION_POLICY, "paused": True,
                "limits": {**DEFAULT_SESSION_POLICY["limits"], "launches_per_hour": 2}}
    session["store"].set_policy("shared", set_by="test", body={"policy": narrowed})
    _enrol(client, session, session["host_token"], signer)
    clock[0] += 601
    op = {"op_id": schema.new_op_id(), "kind": "policy.set", "session": "s_test",
          "expected_revision": 1, "body": {"needs_human": ["push_to_main"]}}
    prepared = client.post("/ext/collab/v1/policy/prepare", headers=_headers(session["host_token"]),
                           json={"op": op})
    assert prepared.status_code == 200, prepared.text
    receipt = _approve(client, session["host_token"], signer, prepared.json()["request_id"])
    done = client.post("/ext/collab/v1/policy", headers=_headers(session["host_token"]), json={
        "op": op, "approval_request_id": prepared.json()["request_id"], "receipt": receipt})
    assert done.status_code == 200, done.text
    after = session["store"].policy().extra["policy"]
    assert after["needs_human"] == ["push_to_main"]
    assert after["paused"] is True and after["limits"]["launches_per_hour"] == 2


def test_committed_is_never_read_from_a_payload(client, session, member):
    """`committed` is the caller's knowledge — the hub committing, or a daemon
    holding the hub's record — and a payload that claims it is refused as an
    unknown field, at the check and at the route alike."""
    relabelled = {**_goal(), "committed": True}
    verdict = check(relabelled, [SESSION])
    assert not verdict and verdict.code == "not_an_operation"
    _set(session)
    r = client.post("/ext/collab/v1/ops", headers=_headers(member["token"]), json=relabelled)
    assert r.status_code == 400 and r.json()["detail"]["code"] == "unknown_field"


def test_the_intake_switch_is_one_constant(monkeypatch):
    """S2.12 flipped one name: now even a committed goal needs its intake.
    Turned back, a committed goal passes as it did before S2.12."""
    from collab.server import policy
    assert policy.INTAKE_REQUIRED_FOR_COMMITTED_GOALS is True
    refused = check(_goal(), [SESSION], committed=True)
    assert not refused and refused.code == "no_ready_intake"
    assert check(_goal(intake={"id": "in_1", "revision": 1}), [SESSION], committed=True)
    monkeypatch.setattr(policy, "INTAKE_REQUIRED_FOR_COMMITTED_GOALS", False)
    assert check(_goal(), [SESSION], committed=True)


def test_the_approver_signs_the_resulting_policy_not_just_the_patch(
        client, session, member, signer, clock):
    """Review F3: a policy.set naming one limit keeps every other key of the
    CURRENT record, and what the human approves — and the digest binds — is
    the resulting policy with each change from before to after."""
    narrowed = {**DEFAULT_SESSION_POLICY,
                "scope": {"repositories": ["repoA"], "paths_excluded": ["infra/**"]},
                "needs_human": [*DEFAULT_SESSION_POLICY["needs_human"], "credential_use"]}
    session["store"].set_policy("shared", set_by="test", body={"policy": narrowed})
    _enrol(client, session, session["host_token"], signer)
    clock[0] += 601
    op = {"op_id": schema.new_op_id(), "kind": "policy.set", "session": "s_test",
          "expected_revision": 1, "body": {"limits": {"retries_per_task": 3}}}
    prepared = client.post("/ext/collab/v1/policy/prepare", headers=_headers(session["host_token"]),
                           json={"op": op})
    assert prepared.status_code == 200, prepared.text
    shown = prepared.json()
    assert shown["changes"] == [{"key": "limits.retries_per_task", "before": 1, "after": 3}]
    assert shown["result"]["scope"] == narrowed["scope"]
    review = client.get(f"{APPROVAL}/requests/{shown['request_id']}/review",
                        headers=_headers(session["host_token"])).json()
    assert review["review"]["payload"]["changes"] == shown["changes"], \
        "the approval surface shows what changes"
    receipt = _approve(client, session["host_token"], signer, shown["request_id"])
    done = client.post("/ext/collab/v1/policy", headers=_headers(session["host_token"]), json={
        "op": op, "approval_request_id": shown["request_id"], "receipt": receipt})
    assert done.status_code == 200, done.text
    after = session["store"].policy().extra["policy"]
    assert after["scope"] == narrowed["scope"] and "credential_use" in after["needs_human"]
    assert after["limits"] == {**DEFAULT_SESSION_POLICY["limits"], "retries_per_task": 3}
