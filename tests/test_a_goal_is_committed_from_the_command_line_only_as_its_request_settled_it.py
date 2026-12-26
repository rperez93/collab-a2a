"""`collab goal` commits a goal only as its ready request settled it.

The command has no free-text objective, so the one way it can set a goal is
the brief a requester answered for, unchanged. These tests drive the real
command against a real hub over HTTP, through this machine's outbox, and hold:
that `set` refuses a request that is not ready before sending anything; that
the goal carries the brief and names its request; that `show` tells the
holder, the request and the report; that `cancel` and `verify` act on the
revision the hub holds; that an older client — which negotiated no operations
— reads no goal through the new route; and that the parser takes no
objective at all.
"""

from __future__ import annotations

import argparse
from types import SimpleNamespace

import pytest

from collab import cli, goal_cli, launch_cli
from collab import orchestration_schema as schema
from collab.client.hub_client import HubClient


@pytest.fixture()
def world(live_server, monkeypatch, tmp_path):
    store = live_server["store"]
    store.set_policy("shared", set_by="test")
    people = {n: store.add_participant(n, f"{n}-token", meta={"orchestration": 1})
              for n in ("ann", "hal", "cal")}
    people["olde"] = store.add_participant("olde", "olde-token")
    acting = {"who": "hal"}
    client = lambda profile=None: HubClient(live_server["base"], f"{acting['who']}-token")  # noqa: E731
    monkeypatch.setattr(cli, "_client", client)
    monkeypatch.setattr(launch_cli, "_hub", client)

    def run(who, **args):
        acting["who"] = who
        profile = SimpleNamespace(name=who, participant_id=people[who].id, session_id="s_test",
                                  dir=tmp_path / who, orchestration=None)
        profile.dir.mkdir(exist_ok=True)
        if "pause_action" in args:
            return goal_cli.run_pause(SimpleNamespace(**args), profile)
        return goal_cli.run(SimpleNamespace(**args), profile)

    def op(who, kind, body, **extra):
        with HubClient(live_server["base"], f"{who}-token") as hub:
            return hub.submit_op({"op_id": schema.new_op_id(), "kind": kind,
                                  "session": "s_test", "body": body, **extra})["operation"]

    yield SimpleNamespace(store=store, people=people, run=run, op=op, base=live_server["base"])


def _intake(w, *, ready=True):
    made = w.op("ann", "intake.create", {"text": "the q3 report is wrong"})
    ref = {"id": made["intake_id"], "revision": 1}
    w.op("hal", "intake.claim", {"intake": ref})
    if ready:
        w.op("hal", "intake.ready", {"intake": ref, "objective": "fix the q3 report",
                                     "acceptance": ["q3 totals unchanged"]})
    return ref


def _set(w, ref, to=None, who="hal"):
    return w.run(who, goal_action="set", intake=ref["id"], to=to)


def test_set_commits_the_brief_unchanged_and_names_its_request(world, capsys):
    ref = _intake(world)
    assert _set(world, ref, to="cal") == 0, capsys.readouterr()
    assert "committed" in capsys.readouterr().out
    with world.store._lock:
        row = world.store._db.execute("SELECT record FROM goals").fetchone()
    import json
    record = json.loads(row["record"])
    assert record["objective"] == "fix the q3 report"
    assert record["acceptance"] == ["q3 totals unchanged"]
    assert record["intake"] == ref and record["target"]["participant"] == world.people["cal"].id


def test_set_refuses_a_request_that_is_not_ready_and_sends_nothing(world, capsys):
    ref = _intake(world, ready=False)
    assert _set(world, ref) == 1
    said = capsys.readouterr()
    assert "not ready" in said.err + said.out
    with world.store._lock:
        assert world.store._db.execute("SELECT COUNT(*) FROM goals").fetchone()[0] == 0


def test_a_request_you_are_not_party_to_cannot_be_committed(world, capsys):
    """Only the requester and the handler can read a request's brief."""
    ref = _intake(world)
    assert _set(world, ref, who="cal") == 1
    out = capsys.readouterr()
    assert "unknown_intake" in out.err + out.out


def test_show_cancel_and_verify_act_on_the_revision_the_hub_holds(world, capsys):
    ref = _intake(world)
    _set(world, ref, to="cal")
    with world.store._lock:
        goal_id = world.store._db.execute("SELECT goal_id FROM goals").fetchone()[0]
    world.op("cal", "goal.complete", {"goal_id": goal_id, "revision": 1,
                                      "evidence": [{"id": "e1", "kind": "test", "result": "passed"}]})
    capsys.readouterr()
    assert world.run("ann", goal_action="show", goal_id=None) == 0
    shown = capsys.readouterr().out
    assert goal_id in shown and "fix the q3 report" in shown and "held by cal" in shown
    assert f"from request {ref['id']}" in shown and "reported by cal" in shown
    assert world.run("cal", goal_action="verify", goal_id=goal_id, result="verified",
                     note="") == 1, "the reporter does not verify their own report"
    assert world.run("ann", goal_action="verify", goal_id=goal_id, result="verified",
                     note="checked") == 0
    assert world.run("ann", goal_action="cancel", goal_id=goal_id, reason="") == 1
    assert "goal_verified" in capsys.readouterr().err


def test_an_older_client_reads_no_goal_through_the_route(world):
    """The route asks `_reader` about the event that set the goal: a client
    that negotiated no operations reads none, exactly as on the feed."""
    _set(world, _intake(world))
    with world.store._lock:
        goal_id = world.store._db.execute("SELECT goal_id FROM goals").fetchone()[0]
    import httpx
    seen = {who: httpx.get(f"{world.base}/ext/collab/v1/goals/{goal_id}",
                           headers={"Collab-Protocol-Major": "2", "Collab-Version": "2.0.0",
                                    "Authorization": f"Bearer {who}-token"}).status_code
            for who in ("ann", "olde")}
    assert seen == {"ann": 200, "olde": 404}


def test_the_parser_takes_no_objective(world):
    parser = argparse.ArgumentParser()
    goal_cli.add_parser(parser.add_subparsers(), lambda p: None, func=None)
    with pytest.raises(SystemExit):
        parser.parse_args(["goal", "set", "--objective", "anything"])
    parsed = parser.parse_args(["goal", "set", "--intake", "in_1", "--to", "cal"])
    assert (parsed.intake, parsed.to) == ("in_1", "cal")


def test_pause_needs_a_reason_and_resume_clears_it(world, capsys):
    assert world.run("cal", pause_action="pause", reason="  ") == 1
    assert world.store.policy().extra.get("policy", {}).get("paused") is not True
    assert world.run("cal", pause_action="pause", reason="prod incident") == 0
    assert "paused for everybody" in capsys.readouterr().out
    from collab.server.policy import pause_state
    assert pause_state(world.store)["reason"] == "prod incident"
    assert world.run("ann", pause_action="resume", reason="") == 0
    assert pause_state(world.store) is None


def test_the_pause_parsers_take_a_reason(world):
    parser = argparse.ArgumentParser()
    goal_cli.add_pause_parsers(parser.add_subparsers(), lambda p: None, func=None)
    assert parser.parse_args(["pause", "the deploy is broken"]).reason == "the deploy is broken"
    with pytest.raises(SystemExit):
        parser.parse_args(["pause"])
    # `unpause`, because `collab resume` already reopens a kept session.
    assert parser.parse_args(["unpause"]).pause_action == "resume"
