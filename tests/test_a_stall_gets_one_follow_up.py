"""A stall gets one follow-up — the hub half: the issue key (R3.4, plan 4.2).

HUB HALF ONLY: what is kept here is the KEY — one finding per (audience,
subject, condition, evidence revision) however many reviewers report it, one
question per key until the evidence moves, one current handler with a
versioned claim. The review loop that finds stalls, the ladder's other steps
and the wording of the question (an owner decision: a template or a model)
are the daemon lane's and are not covered here; nor is who counts as a
reviewer (HR2).
"""

from __future__ import annotations

import json
import time

import pytest

from collab import orchestration_schema as schema
from collab.server import review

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
    session["store"].set_policy("shared", set_by="test")
    for limiter in session["app"].state.operation_budgets.values():
        monkeypatch.setattr(limiter, "allow", lambda key: True)
    return {n: _join(client, session, n) for n in ("rev1", "rev2", "bob")} | {"store": session["store"]}


def _op(kind, body, **extra):
    return {"op_id": schema.new_op_id(), "kind": kind, "session": "s_test", "body": body, **extra}


def _send(client, who, op):
    return client.post(OPS, headers=_h(who["token"]), json=op)


def _finding(evidence=1, note="no commit in 40 min", condition="no_progress"):
    return _op("review.finding", {"subject": "g_1", "condition": condition,
                                  "evidence_revision": evidence, "note": note})


def _ask(team, evidence=1):
    return _op("followup.sent", {"subject": "g_1", "condition": "no_progress",
                                 "evidence_revision": evidence, "question": "what is blocking g_1?"},
               target={"participant": team["bob"]["id"]})


def _events(team, kind):
    with team["store"]._lock:
        rows = team["store"]._db.execute("SELECT payload FROM events WHERE kind='op'").fetchall()
    return [json.loads(p)["body"] for (p,) in rows if json.loads(p)["body"]["op"]["kind"] == kind]


def test_two_reviewers_seeing_one_stall_make_one_finding(client, team):
    first = _send(client, team["rev1"], _finding()).json()["operation"]
    second = _send(client, team["rev2"], _finding(note="other words, same stall")).json()["operation"]
    assert (first["result"], second["result"]) == ("recorded", "coalesced")
    assert second["generation"] == first["generation"] == 1 and second["handler"] == team["rev1"]["id"]
    assert len(_events(team, "review.finding")) == 1, "a coalesced finding writes no event"


def test_one_question_per_condition_until_the_evidence_moves(client, team):
    _send(client, team["rev1"], _finding())
    asked = _send(client, team["rev1"], _ask(team))
    assert asked.status_code == 200 and asked.json()["operation"]["result"] == "asked"
    again = _send(client, team["rev1"], _ask(team))
    assert again.status_code == 409 and again.json()["detail"]["code"] == "already_asked"
    moved = _send(client, team["rev2"], _finding(evidence=2)).json()["operation"]
    assert moved["result"] == "recorded" and moved["generation"] == 2
    assert _send(client, team["rev2"], _ask(team, evidence=2)).status_code == 200
    stale = _send(client, team["rev1"], _finding(evidence=1))
    assert stale.status_code == 409 and stale.json()["detail"]["code"] == "stale_evidence"


def test_only_the_handler_asks_and_a_removed_handlers_claim_passes_on(client, team):
    _send(client, team["rev1"], _finding())
    held = _send(client, team["rev2"], _ask(team))
    assert held.status_code == 409 and held.json()["detail"]["code"] == "issue_held"
    team["store"].revoke(team["rev1"]["id"])
    taken = _send(client, team["rev2"], _ask(team)).json()["operation"]
    assert (taken["result"], taken["generation"], taken["handler"]) == ("asked", 2, team["rev2"]["id"])


def test_a_vanished_machine_raises_one_recovery(client, team):
    body = {"subject": "m_gone", "condition": "machine_silent", "evidence_revision": 7}
    answers = [_send(client, team[w], _op("recovery.attempt", body)).json()["operation"]["result"]
               for w in ("rev1", "rev2", "rev1")]
    assert answers == ["recorded", "coalesced", "coalesced"]


def test_the_key_stays_one_indexed_lookup_on_a_large_table(team):
    """Measured 2026-12-19, three runs: 100,000 issues (5,000 open). One
    finding — the key lookup, the open count and the insert — 0.37–0.67 ms;
    the table's two indexes make each a seek, not a scan."""
    store = team["store"]
    policy = store.policy()
    with store._lock:
        store._db.executemany(
            "INSERT INTO issues (audience, family, subject, condition, evidence_revision, generation,"
            " state, handler_id, asked, at) VALUES ('session','finding',?,?,1,1,?, 'p',0,0)",
            [(f"g_{n}", f"c_{n % 7}", "open" if n % 20 == 0 else "superseded") for n in range(100_000)])
        store._db.commit()
        began = time.perf_counter()
        store._db.execute("BEGIN IMMEDIATE")
        out = review.apply(store._db, {"kind": "review.finding", "body": {
            "subject": "g_new", "condition": "no_progress", "evidence_revision": 1}}, "p", 0.0, policy=policy)
        store._db.rollback()
        took = time.perf_counter() - began
    assert out["result"] == "recorded"
    assert took < 0.05, f"one finding took {took * 1000:.1f} ms"
    print(f"\nissue key on 100,000 rows: {took * 1000:.2f} ms")


def test_open_issues_are_capped_per_session(client, team, monkeypatch):
    monkeypatch.setattr(review, "MAX_OPEN_ISSUES", 1)
    assert _send(client, team["rev1"], _finding()).status_code == 200
    full = _send(client, team["rev1"], _finding(condition="other"))
    assert full.status_code == 429 and full.json()["detail"]["code"] == "issues_full"
