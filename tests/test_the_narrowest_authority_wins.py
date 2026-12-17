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
