"""The cheap low findings of review round 2 (hub), each held by a test that
fails without its fix: L1 a bound on pause flips, L2 a pause read that one bad
old revision cannot break, the «open» pause case closed, L4 a goal-bearing
launch re-checked inside its commit, L5 a removed handler replaced, L6 only a
well-formed op id traced, L7 goal ids that look like goal ids, L9 a validated
summary scope, L10 a pause that does not make the pauser the mode's setter.
"""

from __future__ import annotations

import json

import pytest

from collab import orchestration_schema as schema
from collab.server import policy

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
    monkeypatch.setattr(policy, "INTAKE_REQUIRED_FOR_COMMITTED_GOALS", False)
    session["store"].set_policy("shared", set_by="the-human")
    for limiter in session["app"].state.operation_budgets.values():
        monkeypatch.setattr(limiter, "allow", lambda key: True)
    return {n: _join(client, session, n) for n in ("ann", "bob", "cal")} | {
        "store": session["store"], "session": session}


def _op(kind, body, **extra):
    return {"op_id": schema.new_op_id(), "kind": kind, "session": "s_test", "body": body, **extra}


def _send(client, who, op):
    return client.post(OPS, headers=_h(who["token"]), json=op)


def _code(r):
    return r.json()["detail"]["code"]


def test_l1_one_participants_pauses_are_bounded_and_nobody_elses_are_spent(client, team):
    """Three pauses in ten minutes for one participant; the fourth is refused
    with the real wait. Another participant's pause is still accepted."""
    for _ in range(policy.PAUSES_PER_PARTICIPANT):
        assert _send(client, team["cal"], _op("assignments.pause", {"reason": "x"})).status_code == 200
        assert _send(client, team["ann"], _op("assignments.resume", {})).status_code == 200
    late = _send(client, team["cal"], _op("assignments.pause", {"reason": "again"}))
    assert late.status_code == 429 and _code(late) == "pause_flipping"
    wait = late.json()["detail"]["retry_after"] if "retry_after" in late.json()["detail"] \
        else int(late.headers.get("retry-after", "0"))
    assert policy.PAUSE_FLIP_WINDOW - 30 <= wait <= policy.PAUSE_FLIP_WINDOW + 1, wait
    assert _send(client, team["bob"], _op("assignments.pause", {"reason": "mine"})).status_code == 200


def test_a_resume_is_never_refused_so_no_member_can_hold_the_session_paused(client, team):
    """The review's burst: with the session paused, one member sends
    resume, pause, resume, pause, resume, pause as fast as it can. Under the
    session-wide cap that spent every flip and ended PAUSED, and the host's
    resume was refused for ten minutes – repeatably. Now the burst runs out of
    pauses, and anybody's resume is accepted however many flips came before."""
    assert _send(client, team["bob"], _op("assignments.pause", {"reason": "start paused"})).status_code == 200
    burst = [_send(client, team["cal"], _op(kind, {"reason": "burst"})).status_code
             for kind in ("assignments.resume", "assignments.pause") * 6]
    assert burst.count(429) >= 1, "the member ran out of pauses"
    lifted = _send(client, team["ann"], _op("assignments.resume", {}))
    assert lifted.status_code == 200, lifted.text
    assert policy.pause_state(team["store"]) is None, "anybody can end the pause"
    # and again, at once: still nothing stops a resume
    assert _send(client, team["bob"], _op("assignments.pause", {"reason": "bob"})).status_code == 200
    assert _send(client, team["ann"], _op("assignments.resume", {})).status_code == 200


def test_a_revision_that_copies_a_pause_forward_is_not_counted_as_a_pause(client, team):
    """A mode change written without a body carries the earlier pause record
    forward (so it cannot drop a pause). Counting every row with a record
    would have charged those copies to the pauser."""
    assert _send(client, team["cal"], _op("assignments.pause", {"reason": "x"})).status_code == 200
    for _ in range(5):
        team["store"].set_policy("shared", set_by="the-human")
    assert _send(client, team["ann"], _op("assignments.resume", {})).status_code == 200
    assert _send(client, team["cal"], _op("assignments.pause", {"reason": "second"})).status_code == 200


def test_l2_one_unreadable_old_revision_does_not_break_the_snapshot(client, team):
    store = team["store"]
    assert _send(client, team["cal"], _op("assignments.pause", {"reason": "x"})).status_code == 200
    paused = {"policy": {**policy.DEFAULT_SESSION_POLICY, "paused": True}}
    middle = store.set_policy("shared", set_by="the-human", body=paused).revision
    store.set_policy("shared", set_by="the-human", body=paused)
    with store._lock:      # the walk back to the pause record crosses this one
        store._db.execute("UPDATE session_policy SET body='{not json' WHERE revision=?", (middle,))
        store._db.commit()
    seen = client.get("/ext/collab/v1/snapshot", headers=_h(team["ann"]["token"]))
    assert seen.status_code == 200 and seen.json()["paused"] is not None


def test_the_open_pause_case_is_closed(client, team):
    store = team["store"]
    assert _send(client, team["cal"], _op("assignments.pause", {"reason": "x"})).status_code == 200
    store.set_policy("single", orchestrator_id=team["ann"]["id"], set_by="the-human")
    assert policy.session_layer(store).doc["paused"] is True, "a mode change keeps the pause"
    store.set_policy("shared", set_by="the-human", body={"policy": {}})
    assert policy.session_layer(store).doc["paused"] is True, "an empty envelope fails closed"


def test_l4_a_launch_for_a_goal_cancelled_meanwhile_is_refused_in_the_commit(client, team):
    from collab.server import operations
    goal = _send(client, team["ann"], _op("goal.set", {"objective": "x"},
                                          target={"participant": team["bob"]["id"]})).json()
    goal_id = goal["operation"]["goal_id"]
    _send(client, team["ann"], _op("goal.cancel", {"goal_id": goal_id}, expected_revision=1))
    with team["store"]._lock:
        with pytest.raises(operations.Refused):
            operations._goal_still_open(team["store"]._db, {
                "kind": "launch.request", "body": {"goal_id": goal_id}})


def test_l5_a_removed_handler_is_replaced_and_the_answers_kept(client, team):
    ann, bob, cal = team["ann"], team["bob"], team["cal"]
    made = _send(client, ann, _op("intake.create", {"text": "x"})).json()["operation"]
    ref = {"id": made["intake_id"], "revision": 1}
    _send(client, bob, _op("intake.claim", {"intake": ref}))
    _send(client, bob, _op("intake.clarify", {"intake": ref, "question_id": "q", "question": "?"}))
    _send(client, ann, _op("intake.respond", {"intake": ref, "question_id": "q", "answer": "a"}))
    team["store"].revoke(bob["id"])
    taken = _send(client, cal, _op("intake.claim", {"intake": ref}))
    assert taken.status_code == 200 and taken.json()["operation"]["result"] == "claimed"
    page = client.get(f"/ext/collab/v1/intakes/{ref['id']}", headers=_h(cal["token"])).json()["intake"]
    assert page["handler_id"] == cal["id"] and page["questions"][0]["answer"] == "a"
    assert page["state"] == "refining"


def test_l6_only_a_well_formed_op_id_is_traced(client, team, monkeypatch):
    from collab import diagnostics
    traced = []
    monkeypatch.setattr(diagnostics, "tracing_enabled", lambda: True)
    monkeypatch.setattr(diagnostics, "trace", lambda name, **kw: traced.append(kw))
    monkeypatch.setattr(diagnostics, "pseudonym", lambda pid: "p")
    import threading
    real = threading.Thread

    class Inline(real):
        def start(self):
            self.run()
    monkeypatch.setattr(threading, "Thread", Inline)
    bad = {"op_id": "../../etc\x1b[2J", "kind": "goal.set", "session": "s_test", "body": {}}
    assert _send(client, team["ann"], bad).status_code == 400
    assert traced == []
    good = _op("goal.set", {})
    _send(client, team["ann"], good)
    assert [t["op"] for t in traced] == [good["op_id"]]


def test_l7_a_goal_id_begins_g(client, team):
    for wrong in ("session", "op_" + "0" * 32, "T3"):
        r = _send(client, team["ann"], _op("goal.set", {"goal_id": wrong, "objective": "x"}))
        assert r.status_code == 400 and _code(r) == "bad_goal_id", wrong


def test_l9_a_summary_scope_is_a_goal_id(client, team):
    for scope in ("goal:session", "goal:../x", "everything", "goal:" + "g" * 90):
        r = client.get("/ext/collab/v1/memory/summary", params={"scope": scope},
                       headers=_h(team["ann"]["token"]))
        assert r.status_code == 400 and _code(r) == "invalid_scope", scope
    assert client.get("/ext/collab/v1/memory/summary", params={"scope": "goal:g_1234abcd"},
                      headers=_h(team["ann"]["token"])).status_code == 200


def test_l10_a_pause_keeps_the_modes_setter(client, team):
    assert _send(client, team["cal"], _op("assignments.pause", {"reason": "x"})).status_code == 200
    current = team["store"].policy()
    assert current.set_by == "the-human"
    assert current.extra["pause"]["by"] == team["cal"]["id"]



def test_r3_f9_an_unreadable_envelope_reads_paused_everywhere_and_a_resume_repairs_it(client, team):
    """Enforcement read an empty envelope as PAUSED while the snapshot said
    running and a resume answered `already_running`, writing nothing: the only
    exit was pause-then-resume. One reading now, and a resume writes a good
    policy."""
    store = team["store"]
    store.set_policy("shared", set_by="the-human", body={"policy": {}})
    seen = client.get("/ext/collab/v1/snapshot", headers=_h(team["ann"]["token"])).json()
    assert seen["paused"]["reason"] == "policy unreadable"
    resumed = _send(client, team["cal"], _op("assignments.resume", {"reason": "repair"}))
    assert resumed.status_code == 200 and resumed.json()["operation"]["result"] == "resumed"
    assert policy.session_layer(store).doc["paused"] is False
    assert client.get("/ext/collab/v1/snapshot", headers=_h(team["ann"]["token"])).json()["paused"] is None


def test_skills_peers_reads_the_hubs_status_and_not_a_404_in_the_address(monkeypatch, capsys):
    """`collab skills peers` said «this session's hub predates skill lists»
    whenever the error's TEXT held «404» – so a hub on port 40404 that could
    not be reached was described as too old. Only the hub's own 404 says that."""
    import argparse
    from collab import cli
    from collab.client.hub_client import HubError, _with_status

    class Hub:
        def __init__(self, error):
            self.error = error

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def participant_skills(self, **_):
            raise self.error

    profile = argparse.Namespace(name="ann", url="http://127.0.0.1:40404", session_id="s")
    monkeypatch.setattr(cli, "_require_profile", lambda args: profile)
    args = argparse.Namespace(action="peers", args="", note="", json=False, session=None)
    for error, old_hub in (
            (HubError("cannot reach the hub at http://127.0.0.1:40404: refused"), False),
            (_with_status(HubError("participant skill lists failed (404): Not Found"),
                          argparse.Namespace(status_code=404)), True)):
        monkeypatch.setattr(cli, "_client", lambda profile, error=error: Hub(error))
        cli.cmd_skills(args)
        said = capsys.readouterr()
        assert ("predates skill lists" in said.out + said.err) is old_hub, said
