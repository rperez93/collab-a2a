"""A goal issued to an agent that is replaced before it arrives is refused, not handed on.

`collab goal set --to NAME` used to address the participant only, and the
holder's daemon took such a goal to whatever thread it had bound when the goal
ARRIVED (c4d768a0). So an agent replaced between issue and arrival — a new
pane, a new process, the binding's generation moved on — received work that
was issued to its predecessor. Now the command reads the target's PUBLISHED
binding at issue time and sends its handle and generation; the daemon notes
the goal under the generation it names, and revalidation at typing finds the
generation gone and refuses it `stale_target`, which is reported.

A target with no published binding (an agent following by `collab listen`)
is still addressed to the participant only, and the command says so.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from collab import cli, goal_cli, launch_cli
from collab import orchestration_schema as schema
from collab.client import goal_delivery, thread_binding
from collab.client.hub_client import HubClient
from collab.protocol import Envelope, KIND_OP


@pytest.fixture()
def world(live_server, monkeypatch, tmp_path):
    from collab.server import policy
    monkeypatch.setattr(policy, "INTAKE_REQUIRED_FOR_COMMITTED_GOALS", True)
    store = live_server["store"]
    store.set_policy("shared", set_by="test")
    people = {n: store.add_participant(n, f"{n}-token", meta={"orchestration": 1})
              for n in ("ann", "hal", "cal")}
    client = lambda profile=None: HubClient(live_server["base"], "hal-token")  # noqa: E731
    monkeypatch.setattr(cli, "_client", client)
    monkeypatch.setattr(launch_cli, "_hub", client)

    def op(who, kind, body, **extra):
        with HubClient(live_server["base"], f"{who}-token") as hub:
            return hub.submit_op({"op_id": schema.new_op_id(), "kind": kind,
                                  "session": "s_test", "body": body, **extra})["operation"]

    def set_goal(capsys):
        made = op("ann", "intake.create", {"text": "the q3 report is wrong"})
        ref = {"id": made["intake_id"], "revision": 1}
        op("hal", "intake.claim", {"intake": ref})
        op("hal", "intake.ready", {"intake": ref, "objective": "fix the q3 report",
                                   "acceptance": ["q3 totals unchanged"]})
        profile = SimpleNamespace(name="hal", participant_id=people["hal"].id,
                                  session_id="s_test", dir=tmp_path / "hal", orchestration=None)
        profile.dir.mkdir(exist_ok=True)
        assert goal_cli.run(SimpleNamespace(goal_action="set", intake=ref["id"], to="cal"),
                            profile) == 0
        said = capsys.readouterr().out
        with store._lock:
            seq, payload = store._db.execute(
                "SELECT seq, payload FROM events WHERE kind='op' ORDER BY seq DESC LIMIT 1").fetchone()
        event = json.loads(payload)
        return said, event, seq

    return SimpleNamespace(store=store, people=people, set_goal=set_goal)


def _publish(store, participant, generation):
    store.put_capabilities(participant.id, {"binding": {"handle": "th_cal", "generation": generation}})


def _holder(tmp_path, cal, generation):
    """cal's own machine: its binding file says the thread is at `generation`."""
    profile = SimpleNamespace(dir=tmp_path / "cal", participant_id=cal.id, session_id="s_test")
    profile.dir.mkdir(exist_ok=True)
    thread_binding._save(profile, {"handle": "th_cal", "generation": generation,
                                   "target": {"adapter": "tmux-pane", "pane": "%1"}})
    # A wake that can type is armed too. A binding file alone no longer makes a
    # goal deliverable: since the «unsupported» report, an agent whose armed
    # wake cannot type (a `collab listen` stream, or none) records the goal as
    # unsupported whatever an older binding file says – which is what this
    # fixture was, and why the case below answered «unsupported» instead of
    # noting the goal under the generation it was issued to.
    from collab import wake
    from collab.client.daemon_files import DaemonPaths
    wake.write_config(DaemonPaths(profile.dir).root, wake.WakeConfig(
        command=["/usr/bin/collab", "wake", "deliver", "--to", "tmux", "--target", "%1",
                 "--expect-pid", "4242", "--expect-command", "python3"]))
    return profile


def test_the_goal_names_the_thread_bound_when_it_was_issued(world, capsys):
    _publish(world.store, world.people["cal"], 3)
    said, event, _ = world.set_goal(capsys)
    assert event["body"]["op"]["target"] == {"participant": world.people["cal"].id,
                                             "thread": "th_cal", "generation": 3}
    assert "generation 3" in said and "refused, not handed on" in said
    assert "set as its own /goal" in said and "a small model is asked" in said, "what it may cost is said before it runs"


def test_with_goals_typed_nothing_is_said_of_a_cost(world, capsys, monkeypatch):
    from collab.client import native_goal
    monkeypatch.setattr(native_goal, "switched_off", lambda: True)
    _publish(world.store, world.people["cal"], 3)
    assert "/goal" not in world.set_goal(capsys)[0]


def test_a_replacement_before_arrival_is_refused_as_stale(world, capsys, tmp_path):
    _publish(world.store, world.people["cal"], 3)
    _, event, seq = world.set_goal(capsys)
    holder = _holder(tmp_path, world.people["cal"], 4)          # replaced: generation moved on
    env = Envelope(kind=KIND_OP, sender="hal", body=event["body"])
    env.seq = seq
    # «stored»: newly queued for our thread (and acknowledged as such, since the
    # daemon lane separated stored from submitted). Not «unsupported», and not
    # False, which would mean it was never noted at all.
    assert goal_delivery.from_event(holder, env) == "stored"
    with goal_delivery.Deliveries(holder.dir)._db() as db:
        noted = db.execute("SELECT handle, generation FROM goals").fetchone()
    assert (noted["handle"], noted["generation"]) == ("th_cal", 3), "noted for the one it was issued to"
    state, why = thread_binding.revalidate(holder, "th_cal", 3)
    assert state == "stale_target" and "generation 3" in why


def test_a_target_with_no_binding_is_addressed_to_the_participant_and_says_so(world, capsys):
    said, event, _ = world.set_goal(capsys)
    assert event["body"]["op"]["target"] == {"participant": world.people["cal"].id}
    assert "publishes no bound thread" in said and "collab listen" in said
