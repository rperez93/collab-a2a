"""A remote launch names a machine, never a command — the hub's half (S2.6).

The hub routes a launch aimed at another machine to the one station there
whose owner opened it to remote launches, records that executor, admits it —
and nobody else beside the request's own parties — to report on the request,
and keeps the request's state moving forward only. The executing station's
own consent and limits come last, on its side, and are not tested here (the
daemon lane's half, built against this).
"""

from __future__ import annotations

import json
import time

import pytest

from collab import orchestration_schema as schema

from test_an_operation_repeated_is_one_operation import _code, _headers, _join, _post


def _station(client, who, value="allow"):
    doc = {"rev": 1, "cli": "codex"} | ({"station": {"remote_launch": value}} if value else {})
    r = client.put("/ext/collab/v1/capabilities", headers=_headers(who["token"]), json=doc)
    assert r.status_code == 200, r.text
    _approved(client.app.state.hub.store, who, value)


def _approved(store, who, mode, machine="m_00000000000000bb"):
    """The hub's record that the machine's owner said so with the enrolled key; none for no mode."""
    with store._lock:
        store._db.execute("DELETE FROM remote_launch_grants WHERE participant_id=?", (who["id"],))
        if mode:
            store._db.execute("INSERT INTO remote_launch_grants VALUES (?,?,?,'ar_test',0)", (who["id"], machine, mode))
        store._db.commit()


def _launch(machine="m_00000000000000bb", **target):
    return {"op_id": schema.new_op_id(), "kind": "launch.request", "session": "s_test",
            "target": {"machine": machine, **target}, "body": {"agent_kind": "codex", "brief": "review"}}


def _status(of, state):
    return {"op_id": schema.new_op_id(), "kind": "launch.status", "session": "s_test",
            "body": {"of": of, "state": state}}


@pytest.fixture()
def world(client, session):
    for limiter in session["app"].state.operation_budgets.values():
        limiter.limit = 10**6
    people = {"ann": _join(client, session, "ann", machine="m_00000000000000aa"),
              "sam": _join(client, session, "sam", machine="m_00000000000000bb"),
              "bea": _join(client, session, "bea", machine="m_00000000000000bb"),
              "zed": _join(client, session, "zed", machine="m_00000000000000aa")}
    _station(client, people["sam"])
    _station(client, people["bea"], value=None)        # on that machine, no station opened
    return people | {"store": session["store"]}


def _executor_of(store, op_id):
    with store._lock:
        return store._db.execute("SELECT executor_id FROM operations WHERE op_id=?",
                                 (op_id,)).fetchone()[0]


def test_the_one_open_station_is_chosen_and_recorded(client, world):
    op = _launch()
    r = _post(client, world["ann"]["token"], op)
    assert r.status_code == 200, r.text
    assert r.json()["operation"]["executor"] == world["sam"]["id"]
    assert _executor_of(world["store"], op["op_id"]) == world["sam"]["id"]
    feed = client.get("/ext/collab/v1/ops/feed?after=0", headers=_headers(world["zed"]["token"])).json()
    shown = [o for o in feed["operations"] if op["op_id"] in json.dumps(o)]
    assert shown and world["sam"]["id"] in json.dumps(shown[0]), "every reader sees who was picked"


@pytest.mark.parametrize("record", [(None,), ("ask",), ("allow", "m_00000000000000aa")], ids=["none", "another mode", "another machine"])
def test_a_station_that_says_so_without_its_owners_key_is_no_executor(client, world, record):
    """What it publishes is any program's on that machine to say (R13)."""
    _approved(world["store"], world["sam"], *record)
    r = _post(client, world["ann"]["token"], _launch())
    assert r.status_code == 409 and _code(r) == "no_executor"
    _approved(world["store"], world["sam"], "allow")
    assert _post(client, world["ann"]["token"], _launch()).status_code == 200


def test_no_open_station_and_a_stale_one_are_no_executor(client, world):
    r = _post(client, world["ann"]["token"], _launch("m_00000000000000dd"))
    assert r.status_code == 409 and _code(r) == "no_executor"
    with world["store"]._lock:
        world["store"]._db.execute("UPDATE capabilities SET updated_at=? WHERE participant_id=?",
                                   (time.time() - 3600, world["sam"]["id"]))
        world["store"]._db.commit()
    r = _post(client, world["ann"]["token"], _launch())
    assert r.status_code == 409 and _code(r) == "no_executor", "stale capabilities vouch for nothing"


def test_of_two_open_stations_on_one_machine_the_first_key_that_claimed_it_carries_out(client, world):
    """It was refused as ambiguous, so whoever named that machine as its own closed it to everybody (R14-2)."""
    store = world["store"]
    with store._lock:
        store._db.execute("INSERT INTO machine_owners VALUES ('m_00000000000000bb',?,1)", (world["sam"]["id"],))
        store._db.commit()
    _station(client, world["bea"])
    r = _post(client, world["ann"]["token"], _launch())
    assert r.status_code == 200 and r.json()["operation"]["executor"] == world["sam"]["id"]
    _station(client, world["sam"], value=None)
    r = _post(client, world["ann"]["token"], _launch())
    assert r.status_code == 409 and _code(r) == "no_executor", "off for its owner is not open for another"


def test_a_launch_names_no_participant(client, world):
    r = _post(client, world["ann"]["token"], _launch(participant=world["sam"]["id"]))
    assert r.status_code == 400 and _code(r) == "launch_names_no_participant"


def test_only_the_issuer_and_the_recorded_executor_report(client, world):
    op = _launch()
    _post(client, world["ann"]["token"], op)
    for stranger in ("bea", "zed"):          # same machine as the station; the issuer's machine
        r = _post(client, world[stranger]["token"], _status(op["op_id"], "started"))
        assert r.status_code == 403 and _code(r) == "not_owner", stranger
    r = _post(client, world["sam"]["token"], _status(op["op_id"], "started"))
    assert r.status_code == 200 and r.json()["operation"]["state"] == "started"
    r = _post(client, world["ann"]["token"], _status(op["op_id"], "unavailable"))
    assert r.status_code == 200 and r.json()["operation"]["state"] == "unavailable", \
        "the issuer may say how it ended from its own machine"


def test_the_state_moves_forward_only_and_the_first_ending_stands(client, world):
    op = _launch()
    _post(client, world["ann"]["token"], op)
    say = lambda state: _post(client, world["sam"]["token"], _status(op["op_id"], state)).json()["operation"]  # noqa: E731
    assert say("started")["result"] == "advanced"
    back = say("reserved")
    assert (back["result"], back["state"]) == ("replay", "started")
    assert say("uncertain")["state"] == "uncertain"
    assert say("joined")["result"] == "advanced", "an uncertain launch is resolved by an ending"
    late = say("failed")
    assert (late["result"], late["state"]) == ("replay", "joined")
    states = [o["body"]["op"]["body"]["state"] for o in (
        e for e in client.get("/ext/collab/v1/history?limit=500",
                              headers=_headers(world["ann"]["token"])).json()["events"]
        if (e.get("body") or {}).get("op", {}).get("kind") == "launch.status")]
    assert states == ["started", "uncertain", "joined"], "a replay writes no event"


def test_a_revoked_executor_is_refused_and_the_issuer_can_still_end_it(client, world):
    op = _launch()
    first = _post(client, world["ann"]["token"], op).json()
    world["store"].revoke(world["sam"]["id"])
    r = _post(client, world["sam"]["token"], _status(op["op_id"], "joined"))
    assert r.status_code in (401, 403)
    r = _post(client, world["ann"]["token"], _status(op["op_id"], "unavailable"))
    assert r.status_code == 200 and r.json()["operation"]["state"] == "unavailable"
    # H9: the request retried after its executor went away is its recorded answer.
    again = _post(client, world["ann"]["token"], op)
    assert again.status_code == 200 and again.json() == {"operation": first["operation"],
                                                         "replayed": True}
