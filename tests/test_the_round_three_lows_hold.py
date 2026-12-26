"""The lows of review round 3 (hub and client), each held by a test that fails
without its fix: F6 a corrected report reaches the verifier; F7 delivery
evidence never goes quiet; F4 no batch the brief never settled; F13 one
answer for a taken request id; F14 request ids begin in_; F12 the route
probe not starved by strangers, and its state on the host's snapshot; client
F11 `collab ask` reads whole words and survives rows of any shape; client F12
`collab goal` cleans what it prints.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from collab import orchestration_schema as schema
from collab.server import report_budget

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
    monkeypatch.setattr(policy, "INTAKE_REQUIRED_FOR_COMMITTED_GOALS", False)
    session["store"].set_policy("shared", set_by="test")
    for limiter in session["app"].state.operation_budgets.values():
        monkeypatch.setattr(limiter, "allow", lambda key: True)
    return {n: _join(client, session, n) for n in ("ann", "bob", "cal")} | {
        "store": session["store"], "session": session}


def _op(kind, body, **extra):
    return {"op_id": schema.new_op_id(), "kind": kind, "session": "s_test", "body": body, **extra}


def _send(client, who, op):
    return client.post(OPS, headers=_h(who["token"]), json=op)


def _ok(r):
    assert r.status_code == 200, r.text
    return r.json()["operation"]


def _goal(client, team):
    return _ok(_send(client, team["ann"], _op("goal.set", {"objective": "ship"},
                                              target={"participant": team["bob"]["id"]})))["goal_id"]


def _events(team, kind):
    with team["store"]._lock:
        rows = team["store"]._db.execute("SELECT payload FROM events WHERE kind='op'").fetchall()
    return [json.loads(p)["body"] for (p,) in rows if json.loads(p)["body"]["op"]["kind"] == kind]


def test_f6_a_corrected_report_is_recorded_and_the_verifier_reads_the_latest(client, team):
    goal = _goal(client, team)
    first = [{"id": "e1", "kind": "test", "result": "failed"}]
    fixed = [{"id": "e2", "kind": "test", "result": "passed"}]
    _ok(_send(client, team["bob"], _op("goal.complete", {"goal_id": goal, "revision": 1, "evidence": first})))
    same = _ok(_send(client, team["bob"], _op("goal.complete", {"goal_id": goal, "revision": 1, "evidence": first})))
    assert same["result"] == "already_reported"
    corrected = _ok(_send(client, team["bob"], _op("goal.complete", {"goal_id": goal, "revision": 1,
                                                                     "evidence": fixed})))
    assert corrected["result"] == "report_corrected"
    assert len(_events(team, "goal.complete")) == 2
    seen = client.get(f"/ext/collab/v1/goals/{goal}", headers=_h(team["cal"]["token"])).json()["goal"]
    assert seen["report"]["evidence"] == fixed


def test_f7_delivery_evidence_is_written_after_a_long_working_loop(client, team, monkeypatch):
    monkeypatch.setattr(report_budget, "EVENTS_PER_SUBJECT", 3)
    goal = _goal(client, team)
    for _ in range(6):
        _send(client, team["bob"], _op("goal.progress", {"goal_id": goal, "revision": 1, "stage": "working"}))
    for stage in ("stored", "stored", "submitted"):
        _ok(_send(client, team["bob"], _op("goal.ack", {"goal_id": goal, "revision": 1, "stage": stage})))
    assert [b["op"]["body"]["stage"] for b in _events(team, "goal.ack")] == ["stored", "submitted"]


def test_f4_a_goal_from_a_request_carries_no_batch_it_never_settled(client, team, monkeypatch):
    from collab.server import policy
    monkeypatch.setattr(policy, "INTAKE_REQUIRED_FOR_COMMITTED_GOALS", True)
    made = _ok(_send(client, team["ann"], _op("intake.create", {"text": "x"})))
    ref = {"id": made["intake_id"], "revision": 1}
    _ok(_send(client, team["bob"], _op("intake.claim", {"intake": ref})))
    _ok(_send(client, team["bob"], _op("intake.ready", {"intake": ref, "objective": "o", "acceptance": ["a"]})))
    r = _send(client, team["bob"], _op("goal.set", {"objective": "o", "acceptance": ["a"], "batch": "b_1"},
                                       intake=ref))
    assert r.status_code == 409 and r.json()["detail"]["code"] == "intake_mismatch"


def test_f13_f14_a_request_id_begins_in_and_a_taken_one_has_one_answer(client, team):
    bad = _send(client, team["ann"], _op("intake.create", {"id": "g_session", "text": "x"}))
    assert bad.status_code == 400 and bad.json()["detail"]["code"] == "bad_intake_id"
    _ok(_send(client, team["ann"], _op("intake.create", {"id": "in_taken", "text": "x"})))
    mine = _send(client, team["ann"], _op("intake.create", {"id": "in_taken", "text": "y"}))
    theirs = _send(client, team["cal"], _op("intake.create", {"id": "in_taken", "text": "y"}))
    assert mine.json()["detail"] == theirs.json()["detail"] and mine.status_code == theirs.status_code == 409


def test_f12_a_rate_limited_identity_is_not_unreachable(monkeypatch):
    from collab.server import route_probe
    verdict = route_probe.Verdict(route_probe.RATE_LIMITED, "x", 0.0)
    w = route_probe.Watcher()
    w.record(route_probe.Verdict(route_probe.UNREACHABLE, "x", 0.0), 0.0)
    w.record(verdict, 100.0)
    assert w.failures == 1 and w.next_at == 100.0 + route_probe.HEALTHY_EVERY
    assert w.state()["state"] == "rate_limited"


def test_f12_the_probe_names_429_as_rate_limited(live_server):
    from collab.server import route_probe
    base = live_server["base"]
    import httpx
    for _ in range(61):
        httpx.get(base + "/ext/collab/v1/identity")
    assert route_probe.probe(base, "s_test").state == route_probe.RATE_LIMITED


def test_f12_the_route_check_is_on_the_hosts_snapshot_only(client, team, host_headers):
    assert client.get("/ext/collab/v1/snapshot", headers=host_headers).json()["route_check"] == {
        "state": "unchecked"}
    assert "route_check" not in client.get("/ext/collab/v1/snapshot", headers=_h(team["ann"]["token"])).json()


# --- client F11 and F12 ------------------------------------------------------

def test_client_f11_ask_reads_whole_words_and_the_more_specific_intent():
    from collab.memory_cli import pick
    assert pick("why is the goal blocked?")[0] == "blocked"
    assert pick("what was shown?")[0] == ""
    assert pick("who owns T3?")[0] == "holders"
    assert pick("why did the plan change?")[0] == "changes"


def test_client_f11_ask_skips_and_counts_rows_it_does_not_understand():
    from collab import memory_cli

    class Hub:
        def memory_timeline(self, after, limit):
            return {"rows": [{"seq": 1}, {"kind": "goal.set", "subject": "g_1", "detail": [1]},
                             {"kind": "goal.set", "subject": "g_1", "detail": {"target": {"x": 1}}},
                             {"kind": "goal.set", "subject": "g_1", "seq": 4, "detail": {}}, "junk"],
                    "cursor": 9, "complete_to_seq": 9}
    read = memory_cli.read_rows(Hub())
    assert read["not_understood"] == 4 and len(read["rows"]) == 1
    memory_cli.answer("what is unfinished?", read)


def test_client_f12_goal_show_cleans_what_it_prints(client, team, capsys, monkeypatch):
    from collab import cli, goal_cli
    goal = _goal(client, team)
    with team["store"]._lock:
        team["store"]._db.execute("UPDATE participants SET name=? WHERE id=?",
                                  ("b\x1b[2Job", team["bob"]["id"]))
        rec = json.loads(team["store"]._db.execute("SELECT record FROM goals").fetchone()[0])
        rec["objective"] = "ship\x1b]0;owned\x07 it"
        team["store"]._db.execute("UPDATE goals SET record=?", (json.dumps(rec),))
        team["store"]._db.commit()

    def snapshot():
        return client.get("/ext/collab/v1/snapshot", headers=_h(team["ann"]["token"])).json()

    class Fake:
        """The hub client's three reads, answered by the real app."""
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def bounded_snapshot(self):
            return snapshot()

        def goal(self, goal_id):
            return client.get(f"/ext/collab/v1/goals/{goal_id}", headers=_h(team["ann"]["token"])).json()["goal"]

        def policy(self):
            return {"mode": "shared"}
    monkeypatch.setattr(cli, "_client", lambda profile: Fake())
    profile = SimpleNamespace(participant_id=team["ann"]["id"], session_id="s_test", dir=None)
    assert goal_cli.run(SimpleNamespace(goal_action="show", goal_id=goal), profile) == 0
    out = capsys.readouterr().out
    assert "\x1b" not in out and "\x07" not in out and "ship]0;owned it" in out
