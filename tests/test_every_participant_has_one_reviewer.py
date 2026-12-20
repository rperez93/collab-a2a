"""Every participant has one reviewer — the hub half: assignment generations (R3.2, plan 4.4).

HUB HALF ONLY: the hub CONFIRMS a reviewer assignment against the roster
generation it was computed from, keeps one current reviewer per subject by
generation, and from then on takes a subject's follow-ups only from that
reviewer. The rendezvous hashing that computes who reviews whom, rebalancing
on join and leave, cross-machine adoption, and «coverage restored within two
intervals after a reviewer stops» are the daemon lane's review loop and are
not covered here.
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
    session["store"].set_policy("shared", set_by="test")
    for limiter in session["app"].state.operation_budgets.values():
        monkeypatch.setattr(limiter, "allow", lambda key: True)
    return {n: _join(client, session, n) for n in ("rev1", "rev2", "bob")} | {"store": session["store"]}


def _op(kind, body, **extra):
    return {"op_id": schema.new_op_id(), "kind": kind, "session": "s_test", "body": body, **extra}


def _send(client, who, op):
    return client.post(OPS, headers=_h(who["token"]), json=op)


def _roster(client, who):
    return client.get("/ext/collab/v1/capabilities", headers=_h(who["token"])).json()["roster_rev"]


def _assign(client, team, who, reviewer, generation):
    return _send(client, team[who], _op("review.assign", {"subject": team["bob"]["id"],
                                                          "reviewer": team[reviewer]["id"],
                                                          "roster_generation": generation}))


def _ask(team, who_is_asked="bob", evidence=1):
    return _op("followup.sent", {"subject": team[who_is_asked]["id"], "condition": "no_progress",
                                 "evidence_revision": evidence, "question": "what is blocking you?"},
               target={"participant": team[who_is_asked]["id"]})


def test_an_assignment_is_confirmed_against_the_roster_it_was_computed_from(client, team):
    now = _roster(client, team["rev1"])
    stale = _assign(client, team, "rev1", "rev1", now - 1)
    assert stale.status_code == 409 and stale.json()["detail"]["code"] == "stale_roster"
    made = _assign(client, team, "rev1", "rev1", now).json()["operation"]
    assert (made["result"], made["generation"]) == ("assigned", 1)
    again = _assign(client, team, "rev2", "rev1", now).json()["operation"]
    assert again["result"] == "already_assigned"
    moved = _assign(client, team, "rev2", "rev2", now).json()["operation"]
    assert (moved["result"], moved["generation"]) == ("assigned", 2)


def test_only_the_current_reviewer_sends_a_follow_up(client, team):
    now = _roster(client, team["rev1"])
    _assign(client, team, "rev1", "rev1", now)
    _assign(client, team, "rev2", "rev2", now)            # rev1 is the former reviewer now
    late = _send(client, team["rev1"], _ask(team))
    assert late.status_code == 409 and late.json()["detail"]["code"] == "not_reviewer"
    assert _send(client, team["rev2"], _ask(team)).status_code == 200


def test_the_confirmed_reviewer_takes_a_finding_another_made(client, team):
    _send(client, team["rev1"], _op("review.finding", {"subject": team["bob"]["id"],
                                                       "condition": "no_progress", "evidence_revision": 1}))
    _assign(client, team, "rev2", "rev2", _roster(client, team["rev2"]))
    taken = _send(client, team["rev2"], _ask(team)).json()["operation"]
    assert (taken["result"], taken["handler"], taken["generation"]) == ("asked", team["rev2"]["id"], 2)


def test_a_removed_reviewer_reviews_nobody(client, team):
    now = _roster(client, team["rev1"])
    _assign(client, team, "rev1", "rev1", now)
    team["store"].revoke(team["rev1"]["id"])
    assert _send(client, team["rev2"], _ask(team)).status_code == 200, "nobody holds the subject now"
    replaced = _assign(client, team, "rev2", "rev2", _roster(client, team["rev2"]))
    assert replaced.json()["operation"]["generation"] == 2


def test_a_repeated_assignment_writes_no_event(client, team):
    now = _roster(client, team["rev1"])
    for _ in range(3):
        _assign(client, team, "rev1", "rev1", now)
    with team["store"]._lock:
        rows = team["store"]._db.execute("SELECT payload FROM events WHERE kind='op'").fetchall()
    assert sum(1 for (p,) in rows if json.loads(p)["body"]["op"]["kind"] == "review.assign") == 1
