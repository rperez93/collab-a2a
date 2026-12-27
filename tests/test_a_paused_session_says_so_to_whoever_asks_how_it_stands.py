"""`collab mode` and `collab status` say that a session is paused, by whom and why.

A pause holds every new goal, launch and wake back. Whoever wondered why nothing began and asked `collab mode` read «shared mode ·
policy revision 2» and no more. `collab status` said it, and not that it was of the last time the hub had answered. Both say it in
one sentence, made in one place (`cli._paused_since`). A pause typed while the host is away waits on its author's machine and takes effect once the host is back, so
it can also begin when nobody expects it any more (seen in a container, 2026-12-27).
"""
from __future__ import annotations

import json
import os
import time
from types import SimpleNamespace

import pytest

from collab import cli, goal_cli, mode_cli
from collab.client.daemon import DaemonPaths
from collab.client.hub_client import HubClient
from collab.config import SessionProfile
from collab.server import policy

PAUSE = {"by": "p_ann", "at": time.time(), "reason": "release\x1b[2J freeze\nnow", "policy_revision": 2}


@pytest.fixture
def world(live_server, monkeypatch):
    store = live_server["store"]
    bob = store.add_participant("bob", "bob-token", meta={"orchestration": 1})
    store.set_policy("shared", set_by="test")
    monkeypatch.setattr(cli, "_client", lambda profile: HubClient(live_server["base"], "bob-token"))
    profile = SimpleNamespace(name="bob", participant_id=bob.id, session_id="s_test")

    def paused(yes, reason=""):
        with store._lock:
            policy.write_pause(store._db, yes, bob.id, time.time(), reason)
            store._db.commit()
    return SimpleNamespace(store=store, paused=paused, show=lambda: mode_cli.run(SimpleNamespace(mode_action=None), profile))


def test_collab_mode_says_who_paused_it_and_why_and_nothing_once_it_goes_on(world, capsys):
    """It said the mode and the revision, and that agents may enter, in a session where none could be started."""
    assert world.show() == 0 and "paused" not in capsys.readouterr().out
    world.paused(True, "release freeze")
    assert world.show() == 0
    said = capsys.readouterr().out
    assert "the session is paused since " in said and ', by bob («release freeze»): ' + cli.PAUSE_STOPS in said
    assert "`collab unpause` lifts it" in said and "shared mode · policy revision 2" in said
    world.paused(False)
    assert world.show() == 0 and "paused" not in capsys.readouterr().out


def test_a_pause_is_said_by_collab_mode_also_where_nobody_can_say_whose_it_is(world, monkeypatch, capsys):
    """The policy itself has the flag; the name and the reason come by a second question, which can fail."""
    world.paused(True, "release freeze")
    monkeypatch.setattr(goal_cli, "_snapshot", lambda hub: {})
    assert world.show() == 0
    said = capsys.readouterr().out
    assert f"the session is paused: {cli.PAUSE_STOPS}" in said and "release freeze" not in said


@pytest.mark.parametrize("live", [True, False])
def test_collab_status_says_it_from_what_the_listener_last_heard(tmp_path, monkeypatch, capsys, live):
    """It asks nobody: with the host away the line stands with «when last connected» beside it, as every figure of the hub's does."""
    monkeypatch.setenv("COLLAB_HOME", str(tmp_path / "home"))
    monkeypatch.chdir(tmp_path)
    profile = SessionProfile(session_id="s_pau", url="http://127.0.0.1:1", name="bob", host_name="h", token="t",
                             home=str(tmp_path / "home"), participant_id="p_bob")
    profile.save(make_current=True)
    root = DaemonPaths(profile.dir).root
    root.mkdir(parents=True, exist_ok=True)
    (root / "status.json").write_text(json.dumps({"state": "live" if live else "reconnecting", "heartbeat": time.time(), "at": time.time()}))
    monkeypatch.setattr(cli, "is_running", lambda p: os.getpid())
    monkeypatch.setattr(cli, "daemon_state", lambda status, running: status["state"])

    def said(snapshot):
        (root / "snapshot.json").write_text(json.dumps({"participants": [{"id": "p_ann", "name": "ann"}], **snapshot}))
        assert cli.main(["status"]) == 0
        return [row for row in capsys.readouterr().out.splitlines() if row.strip().startswith("paused")]
    assert said({}) == said({"paused": None}) == []
    line, = said({"paused": PAUSE})
    assert "paused since " in line and ", by ann («release" in line and "freeze now»): " in line and "\x1b[2J" not in line
    assert ("when last connected" in line) is not live
    assert cli.main(["status", "--json"]) == 0
    assert ", by ann («release" in json.loads(capsys.readouterr().out)["paused"]


def test_whatever_begins_something_is_told_whose_pause_it_is_and_what_lifts_it(world):
    """`collab bring` said «refused by the hub (paused: new work is paused; running work continues)»: not whose, not why, and no way on."""
    world.paused(True, "release\x1b[2J freeze")
    assert policy.said_of_the_pause(world.store) == ("new work is paused – `collab unpause` lifts it, or `p` on the dashboard; what is under way "
                                                     "goes on · by bob: “release[2J freeze”")
    world.paused(False)
    world.store.set_policy("shared", set_by="test", body={"policy": {**policy.DEFAULT_SESSION_POLICY, "paused": True}})
    assert policy.said_of_the_pause(world.store) == policy.PAUSED, "nobody is on record: none is named"


def test_a_machine_that_refuses_by_itself_says_what_lifts_the_sessions_pause_and_no_other(tmp_path):
    from collab.server.policy import Layer, check, validate_layer
    op = {"op_id": "op_" + "0" * 32, "kind": "wake.request", "session": "s", "target": {"participant": "p_1"}, "body": {"reason": "human"}}
    for whose, says in (("session policy", True), ("participant consent", False), ("local authority", False)):
        verdict = check(op, [Layer(whose, validate_layer({"paused": True}))])
        assert verdict.code == "paused" and ("`collab unpause` lifts it" in verdict.reason) is says, whose


@pytest.fixture(params=["n" * 64, '"' * 63 + "a", "\\" * 63 + "b", "界" * 64, "a b" * 21])
def longest(request, world):
    """The hub's sentence for the longest name and reason that it takes."""
    who = world.store.add_participant(request.param, "long-token", meta={"orchestration": 1})
    with world.store._lock:
        policy.write_pause(world.store._db, True, who.id, time.time(), "why " * 1250)
        world.store._db.commit()
    said = policy.said_of_the_pause(world.store)
    assert len("paused: " + said) <= policy.REFUSAL_CHARS and said.startswith(policy.PAUSED + " · by ") and said.endswith("…”")
    return said


def test_nothing_cuts_it_whichever_command_says_it(longest, monkeypatch, tmp_path):
    """Each cut the hub's sentence at 160 or 200 characters, the way on with it: `collab goal`, `bring`, `intake` and `again`, and
    the machine that a new agent was to start on."""
    from collab import launch_cli, routes
    from collab.client import hub_client, intake, operations, station_forward
    from collab.orchestration_schema import new_op_id, validate
    answer = {"state": "refused", "code": "paused", "detail": longest}
    monkeypatch.setattr(operations, "submit", lambda profile, op: answer)
    with pytest.raises(intake.IntakeError) as refused:
        intake._submitted(None, {"op_id": "op_1", "kind": "intake.create"})
    assert longest in str(refused.value)
    assert longest in operations.describe_untold({"op_id": "op_1", "kind": "launch.request", "state": "refused", "answer": answer})
    # The commands, with an outbox that hands on that answer.
    op = {"op_id": new_op_id(), "kind": "goal.cancel", "body": {"goal_id": "g_1"}, "expected_revision": 1}
    box = SimpleNamespace(enqueue=lambda op: {"state": "queued", "op": op}, again=lambda op_id: True, path=tmp_path,
                          get=lambda op_id: {"state": operations.FORMER_HOST, "op": op})
    monkeypatch.setattr(operations, "Outbox", lambda where: box)
    for name, value in (("_send_from_outbox", lambda profile, box, op_id: answer), ("_not_negotiated", lambda profile, op: ""), ("_with_policy", lambda profile, op: op)):
        monkeypatch.setattr(launch_cli, name, value)
    profile = SimpleNamespace(session_id="s_test", dir=tmp_path, participant_id="p_1", home=str(tmp_path))
    state, line = launch_cli.request(profile, {"op_id": new_op_id(), "kind": "launch.request", "session": "s_test", "body": {"slot": "x"}})
    assert (state, longest in line) == ("refused", True), line
    printed = []
    goal_cli._submitted(profile, op, None, printed.append, as_json=False, said=None, explained=None, known=0, also=None)
    monkeypatch.setattr(cli, "fail", printed.append)
    assert goal_cli.run_again(SimpleNamespace(request=op["op_id"], json=False), profile) == 1
    assert len(printed) == 2 and all(longest in one for one in printed), printed

    # At another machine's door, where the outcome goes to whoever asked as an operation, whose detail has its own limit.
    class Hub:
        __enter__, __exit__ = lambda self: self, lambda self, *a: None

        def launch_invite(self, *a):
            raise hub_client.OpRefused(409, "paused", longest)
    monkeypatch.setattr(station_forward, "_hub", lambda profile: Hub())
    monkeypatch.setattr(routes, "for_a_newcomer", lambda profile: "http://127.0.0.1:9")
    station = SimpleNamespace(execute=lambda op, **more: {"needs_invite": {"slot": "x", "name": "x", "agent_kind": "codex"}})
    asked = new_op_id()
    done = station_forward.execute(profile, station, {"op_id": asked})
    assert done["detail"] == "paused: " + longest
    validate({"op_id": new_op_id(), "kind": "launch.status", "session": "s_test", "body": {"of": asked, "state": done["state"], "class": done["class"], "detail": done["detail"]}})
