"""In single-orchestrator mode only the orchestrator handles a request (review r3 F3).

`intake.claim` asked no permission while committing the goal needs
`goal.change` — the orchestrator's alone in single mode. So any participant
could claim a team request it could never commit, after which the
orchestrator got 404 on claim and on commit; the only exit was the requester
cancelling, and the squatter claimed the next one. Who may handle a request is
now who may commit its goal, and the orchestrator may take over a request a
non-orchestrator still holds (from before the mode changed), recorded.
"""

from __future__ import annotations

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
def team(client, session):
    session["store"].set_policy("shared", set_by="test")
    return {n: _join(client, session, n) for n in ("orch", "ann", "eve")} | {"store": session["store"]}


def _op(kind, body, **extra):
    return {"op_id": schema.new_op_id(), "kind": kind, "session": "s_test", "body": body, **extra}


def _send(client, who, op):
    return client.post(OPS, headers=_h(who["token"]), json=op)


def _single(team):
    team["store"].set_policy("single", orchestrator_id=team["orch"]["id"], set_by="test")


def _request(client, team):
    made = _send(client, team["ann"], _op("intake.create", {"text": "x"})).json()["operation"]
    return {"id": made["intake_id"], "revision": 1}


def test_a_participant_who_cannot_commit_cannot_claim(client, team):
    _single(team)
    ref = _request(client, team)
    squat = _send(client, team["eve"], _op("intake.claim", {"intake": ref}))
    assert squat.status_code == 403 and squat.json()["detail"]["code"] == "not_permitted"
    mine = _send(client, team["orch"], _op("intake.claim", {"intake": ref}))
    assert mine.status_code == 200 and mine.json()["operation"]["result"] == "claimed"


def test_the_orchestrator_takes_over_a_request_held_from_before_the_mode_changed(client, team):
    ref = _request(client, team)
    assert _send(client, team["eve"], _op("intake.claim", {"intake": ref})).status_code == 200
    _single(team)
    taken = _send(client, team["orch"], _op("intake.claim", {"intake": ref}))
    assert taken.status_code == 200, taken.text
    assert taken.json()["operation"]["taken_over_from"] == team["eve"]["id"]
    page = client.get(f"/ext/collab/v1/intakes/{ref['id']}", headers=_h(team["orch"]["token"]))
    assert page.json()["intake"]["handler_id"] == team["orch"]["id"]


def test_in_shared_mode_anybody_still_claims(client, team):
    ref = _request(client, team)
    assert _send(client, team["eve"], _op("intake.claim", {"intake": ref})).status_code == 200
