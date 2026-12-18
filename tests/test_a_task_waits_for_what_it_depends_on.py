"""A task whose dependency is not done is BLOCKED, and the hub says so.

The dashboard asked for it (item c after S2.3): «blocked» computed by the hub,
in the snapshot, not inferred by each client from a board it may have half of.
A dependency blocks until it is COMPLETED — in a shared session that means
verified, not merely reported — and a task with no dependencies reads exactly
as it always did.
"""

from __future__ import annotations


def _headers(token: str) -> dict[str, str]:
    return {"Collab-Protocol-Major": "2", "Collab-Version": "2.0.0",
            "Authorization": f"Bearer {token}"}


def _join(client, session, name):
    r = client.post("/ext/collab/v1/join", json={
        "protocol_major": 2, "version": "2.0.0", "invite": session["invite"],
        "name": name, "hello": {"orchestration": 1}})
    return r.json()


def _task(client, who, **body):
    r = client.post("/ext/collab/v1/tasks", headers=_headers(who["token"]), json=body)
    assert r.status_code == 200, r.text
    return r.json()["task"]


def _board(client, who) -> dict:
    shot = client.get("/ext/collab/v1/snapshot", headers=_headers(who["token"])).json()
    return {t["id"]: t for t in shot["tasks"]}


def test_a_task_is_blocked_until_its_dependency_is_verified(client, session):
    session["store"].set_policy("shared", set_by="test")
    bob, carol = _join(client, session, "bob"), _join(client, session, "carol")
    first = _task(client, bob, action="propose", title="the schema")
    second = _task(client, bob, action="propose", title="the report", depends_on=[first["id"]])
    board = _board(client, carol)
    assert board[second["id"]]["blocked"] is True
    assert board[second["id"]]["blocked_by"] == [first["id"]]
    assert board[second["id"]]["depends_on"] == [first["id"]]
    _task(client, bob, action="claim", id=first["id"])
    reported = _task(client, bob, action="complete", id=first["id"])
    assert _board(client, carol)[second["id"]]["blocked"] is True, \
        "a report is not done: blocked until somebody verifies it"
    _task(client, carol, action="verify", id=first["id"], result="verified",
          revision=reported["review"]["on_revision"])
    assert _board(client, carol)[second["id"]]["blocked"] is False


def test_a_dependency_must_be_a_task_that_exists(client, session):
    bob = _join(client, session, "bob")
    r = client.post("/ext/collab/v1/tasks", headers=_headers(bob["token"]),
                    json={"action": "propose", "title": "x", "depends_on": ["T_nothere"]})
    assert r.status_code == 400 and "T_nothere" in r.json()["detail"]
    too_many = client.post("/ext/collab/v1/tasks", headers=_headers(bob["token"]),
                           json={"action": "propose", "title": "x", "depends_on": ["T"] * 33})
    assert too_many.status_code == 400


def test_a_task_with_no_dependencies_reads_as_it_always_did(client, session):
    bob = _join(client, session, "bob")
    task = _task(client, bob, action="propose", title="plain")
    row = _board(client, bob)[task["id"]]
    assert not {"depends_on", "blocked", "blocked_by"} & set(row)
