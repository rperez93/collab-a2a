"""A launch given to another machine ends in a word to whoever asked, whether that machine says one or not (S2.6).

THE FAULT, seen with real processes (scenario 15): gus had opened his machine and stopped his listener, and the
roster showed him offline. The hub gave him three launches in two minutes, each good for thirty seconds, and nobody
told ann a word of any of them. The hub now asks whether the executor is here, by the one rule for that, and
says itself how a request ended that nobody spoke of.
"""
from __future__ import annotations

import asyncio
import json
import time

import pytest

from collab.server import remote_launch
from test_a_remote_launch_names_no_command import _code, _launch, _post, _status, world  # noqa: F401 – fixture


def _presence(client, monkeypatch, who, says):
    hub = client.app.state.hub
    real = hub.presence
    monkeypatch.setattr(hub, "presence", lambda pid: says if pid == who["id"] else real(pid))


def _expire(client, later):
    hub = client.app.state.hub
    return asyncio.run(remote_launch.expire(hub, hub.store, "s_test", time.time() + later))


def _told(store, of):
    with store._lock:
        rows = store._db.execute("SELECT sender, sender_id, payload FROM events WHERE kind='op' ORDER BY seq").fetchall()
    said = [(r["sender"], r["sender_id"], json.loads(r["payload"])["body"]) for r in rows]
    return [(who, pid, b["issuer"], b["op"]["body"]) for who, pid, b in said
            if b["op"]["kind"] == "launch.status" and b["op"]["body"]["of"] == of]


@pytest.mark.parametrize("says, taken", [(True, True), (None, True), (False, False)], ids=["here", "not seen yet", "gone"])
def test_a_machine_whose_listener_is_gone_is_given_no_launch(client, world, monkeypatch, says, taken):  # noqa: F811
    """Its capabilities were sent a moment ago, in all three."""
    _presence(client, monkeypatch, world["sam"], says)
    r = _post(client, world["ann"]["token"], _launch())
    assert (r.status_code == 200) is taken and (taken or _code(r) == "no_executor"), r.text


def test_a_launch_that_ends_with_no_word_is_ended_by_the_hub_once(client, world):  # noqa: F811
    op = {**_launch(), "ttl_seconds": 30}
    assert _post(client, world["ann"]["token"], op).status_code == 200
    # NOT AS IT ENDS: its executor's own word says more, and may be on its way.
    assert _expire(client, 30 + remote_launch.GRACE - 5) == 0 and _told(world["store"], op["op_id"]) == []
    assert _expire(client, 30 + remote_launch.GRACE + 1) == 1
    [(sender, pid, issuer, said)] = _told(world["store"], op["op_id"])
    assert (sender, pid or "", issuer) == ("collab", "", "") and (said["state"], said["class"]) == ("unavailable", "timeout")
    assert _expire(client, 3000) == 0, "told a second time"
    # AND IT IS THE END: a word that comes later changes nothing and is told to nobody.
    late = _post(client, world["sam"]["token"], _status(op["op_id"], "failed"))
    assert late.status_code == 200 and (late.json()["operation"]["result"], late.json()["operation"]["state"]) == ("replay", "unavailable")
    assert len(_told(world["store"], op["op_id"])) == 1


@pytest.mark.parametrize("word", ["reserved", "started", "uncertain", "failed"])
def test_one_that_somebody_spoke_of_is_not_the_hubs_to_end(client, world, word):  # noqa: F811
    """`started` and silent since is a launch that may have worked: «unavailable» of it would be a guess."""
    op = {**_launch(), "ttl_seconds": 30}
    _post(client, world["ann"]["token"], op)
    assert _post(client, world["sam"]["token"], _status(op["op_id"], word)).status_code == 200
    assert _expire(client, 600) == 0


def test_one_whose_executor_had_asked_for_a_way_in_is_uncertain_and_may_still_be_settled(client, world):  # noqa: F811
    op, store = {**_launch(), "ttl_seconds": 30}, world["store"]
    _post(client, world["ann"]["token"], op)
    with store._lock:
        store._db.execute("INSERT INTO launch_invites (op_id, code_hash, executor_id, machine_id, agent_kind, name, expires_at, asks)"
                          " VALUES (?,'h',?,'m_00000000000000bb','codex','rev',0,1)", (op["op_id"], world["sam"]["id"]))
        store._db.commit()
    assert _expire(client, 600) == 1 and _told(store, op["op_id"])[0][3]["state"] == "uncertain"
    r = _post(client, world["sam"]["token"], _status(op["op_id"], "failed"))
    assert r.json()["operation"]["state"] == "failed" and len(_told(store, op["op_id"])) == 2


def test_one_on_the_askers_own_machine_is_its_own_daemons_to_speak_of(client, world):  # noqa: F811
    op = {**_launch("m_00000000000000aa"), "ttl_seconds": 30}
    assert _post(client, world["ann"]["token"], op).status_code == 200
    assert _expire(client, 600) == 0


def test_the_timeline_says_whose_word_it_was(client, world):  # noqa: F811
    from collab.server import memory
    op = {**_launch(), "ttl_seconds": 30}
    _post(client, world["ann"]["token"], op)
    _expire(client, 600)
    row, = [r for r in memory.timeline(world["store"], world["zed"]["id"], after=0, limit=200)["rows"] if r["kind"] == "launch.status"]
    assert (row["actor"], row["subject"]) == ("collab", op["op_id"])


@pytest.fixture()
def quick(monkeypatch):
    """Named before `client`: the hub reads the first as it starts."""
    monkeypatch.setattr(remote_launch, "SWEEP_SECONDS", 0.05)
    monkeypatch.setattr(remote_launch, "GRACE", 0.0)


def test_the_hub_does_it_by_itself_and_whoever_asked_reads_it_on_the_feed(quick, client, world):  # noqa: F811
    """Each case above asks for it. That a running hub ever does was held by none of them."""
    from test_an_operation_repeated_is_one_operation import _headers
    op = {**_launch(), "ttl_seconds": 1}
    assert _post(client, world["ann"]["token"], op).status_code == 200
    until = time.monotonic() + 15
    while not (said := _told(world["store"], op["op_id"])):
        assert time.monotonic() < until, "the launch has ended, and nobody told whoever asked"
        time.sleep(0.05)
    assert [row[3]["state"] for row in said] == ["unavailable"]
    feed = client.get("/ext/collab/v1/ops/feed?after=0", headers=_headers(world["ann"]["token"])).json()
    assert [o for o in feed["operations"] if '"unavailable"' in json.dumps(o) and op["op_id"] in json.dumps(o)]
