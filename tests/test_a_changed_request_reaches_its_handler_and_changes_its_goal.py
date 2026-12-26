"""A request that its requester changed (S2.12): its handler hears of it, once, and the goal it had
become is changed and not made a second time.

The faults: the hub took a change and NOBODY WAS TOLD, so the request waited for ever; no
command made one; and none could bring it to the goal, since `goal set --intake` asked for a
second goal and was refused.

By the functions the commands run (`intake_cli.run`, `goal_cli.run`), with whole daemons on a real
hub, as in test_a_request_asks_one_question_and_wakes_nobody_while_it_waits.
"""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from collab import goal_cli, intake_cli, peers
from collab.client import intake
from collab.client.hub_client import HubClient, HubError, OpRefused
from test_a_request_asks_one_question_and_wakes_nobody_while_it_waits import (ANSWER, CHECKS, OBJECTIVE, QUESTION, WORDS,  # noqa: F401
                                                                               here_only, team)

ANEW, AGAIN = "zqCHANGEDwords", "zqAGAINwords"
pytestmark = here_only


def change(team, made, text, who="ann"):
    return intake_cli.run(SimpleNamespace(intake_action="change", id=made, text=text), team.profiles[who])


def commit(team, made, to=None):
    return goal_cli.run(SimpleNamespace(goal_action="set", intake=made, to=to, json=False), team.profiles["hal"])


def goal_of(team, goal_id):
    with HubClient(team.live["base"], "hal-token") as hub:
        return hub.goal(goal_id)


def test_the_handler_is_told_of_each_change_once_and_nobody_else_is(team, capsys):
    kept = {}

    def first(daemons):
        kept["made"] = made = team.ask_for()
        kept["asked"] = asked = team.question(made)
        assert change(team, made, f"now {ANEW}") == 0
        assert f"{made} changed: revision 2" in capsys.readouterr().out
        team.until(lambda: team.lines("hal", "changed the request you handle"), "the change before its handler")
        with pytest.raises(intake.IntakeError, match="unknown_question"):
            intake.answer(team.profiles["ann"], made, asked, ANSWER)
        # THE SAME WORDS AGAIN – a person who did not see the first answer – are no third revision.
        assert change(team, made, f"now {ANEW}") == 0 and "already says that" in capsys.readouterr().out
        team.quiet(daemons)

    def after_a_restart(daemons):
        team.quiet(daemons)
        assert len(team.lines("hal", "changed the request you handle")) == 1
        assert change(team, kept["made"], AGAIN) == 0
        team.until(lambda: team.lines("hal", "(revision 3)"), "the second change before its handler")
        team.quiet(daemons)

    team.live_with(first)
    ann, bob = team.typed("ann"), team.typed("bob")
    team.live_with(after_a_restart)
    lines = team.lines("hal", "changed the request you handle")
    assert ["(revision 2)" in lines[0], "(revision 3)" in lines[1], len(lines)] == [True, True, 2]
    assert f"collab intake show {kept['made']}" in lines[0] and "goal" not in lines[0]
    assert ANEW not in json.dumps(team.typed("hal")), "her words, in a line that only says they changed"
    assert team.typed("ann") == ann and team.typed("bob") == bob == []


def test_a_change_made_while_the_handler_was_away_is_told_when_it_is_back(team):
    kept = {}

    def claimed(daemons):
        kept["made"] = team.ask_for()
        team.quiet(daemons)

    def back(daemons):
        team.until(lambda: team.lines("hal", "changed the request you handle"), "the change, after the reconnect")
        team.quiet(daemons)

    team.live_with(claimed)
    assert change(team, kept["made"], ANEW) == 0
    team.live_with(back)
    assert len(team.lines("hal", "changed the request you handle")) == 1


@pytest.mark.parametrize("to", [None, "bob"])
def test_a_goal_being_worked_on_is_changed_and_its_holder_told_once(team, to, capsys, monkeypatch):
    """bob holds it and is at work. ann's change alone moves nothing of the goal: only its handler
    hears of it. Settled again, the goal is the next revision, still bob's, and bob is handed it
    once. What he reports on the old one is refused."""
    team.join("cal", machine_id=peers.machine_id())
    kept, held_up, real = {}, [], HubClient.submit_op

    def submit(self, op):
        if op["kind"] == "goal.ack" and op["body"]["revision"] == 1 and "working" not in kept:
            held_up.append(op["body"]["stage"])
            raise HubError("no answer")
        return real(self, op)
    monkeypatch.setattr(HubClient, "submit_op", submit)

    def life(daemons):
        with HubClient(team.live["base"], "hal-token") as hub:
            team.until(lambda: goal_cli._binding(hub, team.people["bob"].id), "bob's thread published")
        kept["made"] = made = team.ask_for()
        team.settle(made)
        assert commit(team, made, "bob") == 0
        team.until(lambda: team.handed("bob", OBJECTIVE), "the goal before its holder")
        kept["goal"] = goal = team.goals(made)[0][0]
        # HIS WORD BEFORE HIS LISTENER'S, whose first receipts found no hub: this test once waited for them instead of
        # asking why it had to, and failed all the same when one came later still.
        assert held_up
        team.op("bob", "goal.progress", {"goal_id": goal, "revision": 1, "stage": "working"})
        kept["working"] = True

        assert change(team, made, ANEW) == 0
        assert f"{goal}, the goal it became, stays as it is until then" in capsys.readouterr().out
        team.until(lambda: team.lines("hal", "changed the request you handle"), "the change before its handler")
        team.quiet(daemons)
        now = goal_of(team, goal)
        assert (now["revision"], now["stage"], now["holder"]) == (1, "working", team.people["bob"].id)
        assert len(team.typed("bob")) == 1, "the holder was told of a change that nobody has settled"
        assert commit(team, made, to) != 0 and "not ready" in " ".join(capsys.readouterr().err.split())

        team.settle(made, "the Q3 and the Q4 report", ["both pass"])
        assert commit(team, made, to) == 0
        assert f"{goal}: changed to what its request settled, as revision 2" in " ".join(capsys.readouterr().out.split())
        team.until(lambda: team.handed("bob", "the Q3 and the Q4 report"), "the changed goal before its holder")
        assert commit(team, made, to) != 0, "a revision settled once was committed twice"
        team.quiet(daemons)
        now = goal_of(team, goal)
        assert (now["revision"], now["state"], now["holder"], now["acceptance"]) == (2, "active", team.people["bob"].id, ["both pass"])
        assert team.goals(made) == [(goal,), (goal,)] and now["intake"] == {"id": made, "revision": 2}
        done = {"goal_id": goal, "evidence": [{"id": "e1", "kind": "commit", "sha": "abc1234"}]}
        with pytest.raises(OpRefused) as old:
            team.op("bob", "goal.complete", {**done, "revision": 1})
        assert old.value.code == "stale_revision"
        team.op("bob", "goal.complete", {**done, "revision": 2})
        team.op("cal", "goal.verify", {"goal_id": goal, "revision": 2, "result": "verified"})

    team.live_with(life, 200)
    team.live_with(team.quiet)
    [was, now] = team.typed("bob")
    assert "(revision 1)" in was[1] and "replaces" not in was[1] and CHECKS[0] in was[1]
    assert "(revision 2)" in now[1] and "It replaces any earlier revision of this goal you were given" in now[1]
    [told] = team.lines("hal", "changed the request you handle")
    assert f"It has become goal {kept['goal']}" in told and f"collab goal set --intake {kept['made']}" in told
    assert team.lines("hal", "Collab goal") == [] and team.typed("cal") == []


def test_what_cannot_be_changed_is_said_and_nothing_is_sent(team, capsys):
    def said():
        got = capsys.readouterr()
        return " ".join((got.out + got.err).split())

    def life(daemons):
        made = team.ask_for()
        assert change(team, made, ANEW, who="hal") == 1 and "only who made a request changes it" in said()
        assert change(team, made, ANEW, who="bob") == 1 and "unknown_intake" in said()
        team.settle(made)
        assert commit(team, made, "hal") == 0
        goal = team.goals(made)[0][0]
        assert change(team, made, ANEW) == 0
        team.settle(made, "something else")
        said()
        # STILL HELD BY SOMEBODY: the hub's own answer, and what to do about it.
        assert commit(team, made, "bob") == 1
        refused = said()
        assert "not_released" in refused and f"collab goal release {goal}" in refused and goal_of(team, goal)["revision"] == 1
        assert commit(team, made) == 0
        # CANCELLED, the goal is over, and the request may become a new one.
        team.op("hal", "goal.cancel", {"goal_id": goal}, expected_revision=2)
        assert change(team, made, AGAIN) == 0
        team.settle(made, "a third thing")
        assert commit(team, made, "hal") == 0
        third = team.goals(made)[-1][0]
        assert third != goal
        # VERIFIED, it is done.
        team.op("hal", "goal.complete", {"goal_id": third, "revision": 1, "evidence": [{"id": "e", "kind": "commit", "sha": "abc1234"}]})
        team.op("bob", "goal.verify", {"goal_id": third, "revision": 1, "result": "verified"})
        before, _ = team.operations(), said()
        assert change(team, made, "one more") == 1 and "is done and verified" in said()
        dropped = team.ask_for("another")
        intake.cancel(team.profiles["ann"], dropped)
        assert change(team, dropped, "back") == 1 and "does not come back" in said()
        assert [k for _, k in team.operations()[len(before):] if k == "intake.create"] == ["intake.create"], "only the new one"

    team.live_with(life, 200)


def test_a_request_nobody_has_taken_is_changed_and_offered_once(team):
    def life(daemons):
        made = intake.create(team.profiles["ann"], WORDS, to=team.people["hal"].id)["id"]
        team.until(lambda: team.lines("hal", f"Collab intake {made}:"), "the request before its handler")
        assert change(team, made, ANEW) == 0
        team.quiet(daemons)
        assert len(team.typed("hal")) == 1
        assert intake.claim(team.profiles["hal"], made)["revision"] == 2
        assert intake.show(team.profiles["hal"], made)["text"] == ANEW
        team.quiet(daemons)
        assert len(team.typed("hal")) == 1, "told that it changed after reading it as it is"

    team.live_with(life)
