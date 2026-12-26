"""The goal loop as it is today, typed as people and agents type it (R3.12 B).

Request → two orchestrators race for it → goal → report → FAILED CHECK → retry → second failure
→ release → given to somebody else → verified. A real hub, station and daemons in a private tmux
with stub agent CLIs, by the harness and the helpers of test_a_request_becomes_a_goal_from_the_
command_line. `builder` and `helper` are agents in panes; `ann` and `bob` orchestrate from homes
of their own; the person asks.

WHAT IS DONE BY HAND HERE BECAUSE NOTHING DOES IT, and so is no loop yet:
- SPLITTING a goal into assignments. No goal knows a parent, and one request gives one goal.
- CHOOSING who works. `collab who-can` answers; a person or an agent reads it and types `--to`.
- STARTING an agent for a goal. `bring` and `goal give` are two commands: a launch can name a goal
  in the contract, and no command sends one that does.
- GIVING ON a goal that was released. It stays with nobody until somebody types `goal give`.
- STOPPING. Past the policy's retries a report is still taken; the line says so, and no more.
- DEPENDENCIES. No command states one, and nothing waits for one that is stated.
Each is a proposal of its own. None is bent into passing here.
"""
from __future__ import annotations

import re
import secrets
import threading
import time
from collections import Counter

import pytest

from test_a_request_becomes_a_goal_from_the_command_line import binding, builder_runs, run, world  # noqa: F401
from test_an_agent_that_starts_collab_appears_once import _home_of

pytestmark = pytest.mark.skipif(not __import__("shutil").which("tmux") or not __import__("shutil").which("git"), reason="needs tmux and git")

OBJECTIVE, CHECK, NOTE = "fix the q3 report " + secrets.token_hex(3), "q3 totals unchanged", "the totals moved " + secrets.token_hex(3)
OTHER = {"ann": "bob", "bob": "ann"}


def read_by(world, slot):  # noqa: F811
    """What the agent in `slot` was pointed at, as it read it."""
    import json
    log = world.stub_logs().get(int(world.marked()[slot]["pid"]), "")
    return [" ".join(json.loads(line[5:]).split()) for line in log.splitlines() if line.startswith('FILE "')]


def executions(world):  # noqa: F811
    return Counter((slot, *found) for slot in world.marked() if slot in ("builder", "helper") for text in read_by(world, slot)
                   for found in re.findall(r"^Collab goal (g_\w+) \(revision (\d+)\)", text))


def helper_runs(world, command, seconds=120):  # noqa: F811
    pid = int(world.marked()["helper"]["pid"])
    before = world.stub_logs().get(pid, "").count("RAN rc=")
    world.type(world.marked()["helper"]["pane"], "!run " + command)
    log = world.wait(lambda: (text := world.stub_logs().get(pid, "")).count("RAN rc=") > before and text, f"the helper to run {command!r}", seconds)
    return log.rsplit("RAN rc=", 1)[1].split("\n", 1)[0]


def at_once(world, *commands):  # noqa: F811
    """Each (who, *args) as a process of its own, let go together."""
    done, start = {}, threading.Barrier(len(commands))

    def one(who, *args):
        start.wait()
        done[who] = run(world, *args, who=who)
    going = [threading.Thread(target=one, args=command) for command in commands]
    for each in going:
        each.start()
    for each in going:
        each.join(130)
    return done


def test_1_of_two_orchestrators_one_gets_the_request_and_only_that_one_its_goal(world):  # noqa: F811
    made = run(world, "intake", "new", "please fix the q3 report")
    intake = re.search(r"request (\S+) recorded", made.stdout).group(1)
    claims = at_once(world, *((who, "intake", "claim", intake) for who in ("ann", "bob")))
    won = [who for who, done in claims.items() if done.returncode == 0]
    assert len(won) == 1, {w: d.stdout for w, d in claims.items()}
    world.facts.update(intake=intake, winner=won[0], loser=OTHER[won[0]])
    done = run(world, "intake", "ready", intake, "--objective", OBJECTIVE, "--check", CHECK, who=won[0])
    assert done.returncode == 0, done.stdout + done.stderr
    commits = at_once(world, *((who, "goal", "set", "--intake", intake, "--to", "builder") for who in ("ann", "bob")))
    assert [who for who, done in commits.items() if done.returncode == 0] == won, {w: d.stdout for w, d in commits.items()}
    world.facts["goal"] = goal = re.search(r"\b(g_[0-9a-f]+): committed", commits[won[0]].stdout).group(1)
    world.wait(lambda: executions(world), "the goal, read by the builder", 150)
    assert executions(world) == {("builder", goal, "1"): 1}


@pytest.mark.parametrize("nth,says", [(1, "allows 1 retry: go on"), (2, "tell your person before you go on")])
def test_2_a_failed_check_comes_back_to_the_builder_with_why(world, nth, says):  # noqa: F811
    goal, loser = world.facts["goal"], world.facts["loser"]
    if nth == 1:
        assert builder_runs(world, f"collab goal progress {goal} started").startswith("0")
    done = builder_runs(world, f"collab goal complete {goal} --commit {secrets.token_hex(20)}")
    assert done.startswith("0"), done
    own = builder_runs(world, f"collab goal verify {goal} --result verified")
    assert not own.startswith("0"), "the builder verified its own work"
    judged = run(world, "goal", "verify", goal, "--result", "rejected", "--note", NOTE, who=loser)
    assert judged.returncode == 0, judged.stdout + judged.stderr
    told = world.wait(lambda: (t := [x for x in read_by(world, "builder") if x.startswith("Collab check: ")]) and len(t) == nth and t,
                      "the rejection, read by the builder", 180)
    # `loser` is an orchestrator of this machine's own person, so this speaks as them (`who_speaks`).
    assert f'your user through their orchestrator "{loser}" rejected your report on goal {goal}' in told[-1] and NOTE in told[-1] and says in told[-1], told[-1]


def test_3_it_changes_hands_only_when_the_builder_lets_go(world):  # noqa: F811
    goal, winner = world.facts["goal"], world.facts["winner"]
    brought = world.shell("bring", "--slot", "helper", "brief: stand by", home=world.me)
    assert brought.returncode == 0, brought.stdout + brought.stderr
    world.wait(lambda: (m := world.marked().get("helper")) and m.get("stamp"), "the helper", 120)
    home, session = _home_of(world, "helper")
    world.wait(lambda: (home / "sessions" / session / "binding.json").exists(), "the helper's thread bound", 60)
    held = run(world, "goal", "give", goal, "--to", "helper", who=winner)
    assert held.returncode != 0 and "still held" in " ".join((held.stdout + held.stderr).split()), held.stdout
    let_go = builder_runs(world, f'collab goal release {goal} --reason "the totals beat me"')
    assert let_go.startswith("0"), let_go
    world.wait(lambda: run(world, "goal", "give", goal, "--to", "helper", who=winner).returncode == 0, "the goal given to the helper", 60)
    world.wait(lambda: any(who == "helper" for who, *_ in executions(world)), "the goal, read by the helper", 180)
    late = builder_runs(world, f"collab goal complete {goal} --commit {secrets.token_hex(20)}")
    assert "does not change it" in late, late


def test_4_the_helper_does_it_and_somebody_else_says_so(world):  # noqa: F811
    goal, loser = world.facts["goal"], world.facts["loser"]
    done = helper_runs(world, f"collab goal complete {goal} --commit {secrets.token_hex(20)}")
    assert done.startswith("0"), done
    judged = run(world, "goal", "verify", goal, "--result", "verified", who=loser)
    assert judged.returncode == 0, judged.stdout + judged.stderr
    for who in (None, "ann", "bob"):
        shown = run(world, "goal", "show", goal, who=who).stdout
        assert "verified" in shown and OBJECTIVE in shown, (who, shown)


def test_5_and_nothing_was_carried_out_twice(world):  # noqa: F811
    """The builder was handed revision 1 once, the helper what it was given once, and the two
    failures came to the builder alone."""
    time.sleep(30)                                          # longer than two wakes are apart
    done, goal = executions(world), world.facts["goal"]
    assert set(done.values()) == {1} and len(done) == 2 and done[("builder", goal, "1")] == 1, done
    assert len([x for x in read_by(world, "builder") if x.startswith("Collab check: ")]) == 2
    assert not [x for x in read_by(world, "helper") if x.startswith("Collab check: ")]
