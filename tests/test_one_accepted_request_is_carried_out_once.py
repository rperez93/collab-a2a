"""«One execution per accepted request» (R3.12 B), attacked at every joint.

AN EXECUTION is a goal's revision handed to an agent: one line in the stand-in pane of whoever
holds it. From one request, whatever is lost, repeated or killed on the way: one goal, and each
of its revisions handed over once. ONLY A DELIVERY CUT OFF IN THE MIDDLE MAY GIVE NONE, and then
it says so; none may give two.

Joints held elsewhere and not repeated: the station killed as it starts an agent
(test_an_agent_that_starts_collab_appears_once, 5c and 5d; test_the_station_launches_once), a
binding replaced on the way (test_a_request_becomes_a_goal_from_the_command_line, case 6).
"""
from __future__ import annotations

import os
import re
import signal
import subprocess
import sys
import threading
import time
from collections import Counter
from types import SimpleNamespace

import pytest

from collab import goal_cli
from collab.client import goal_delivery, intake
from collab.client.daemon import Daemon
from collab.client.hub_client import HubClient, HubError
from collab.client.operations import Outbox
from test_a_request_asks_one_question_and_wakes_nobody_while_it_waits import here_only, team  # noqa: F401
from whole_daemon import until

pytestmark = here_only
CHECKS = ["q3 totals unchanged"]


def executions(team) -> Counter:  # noqa: F811
    """(who, goal, revision) of every goal that was put before an agent."""
    return Counter((who, *found) for who in team.profiles for text in team.lines(who, "Collab goal ")
                   for found in re.findall(r"^Collab goal (g_\w+) \(revision (\d+)\)", text))


def commit(team, made, to="hal", who="hal"):  # noqa: F811
    return goal_cli.run(SimpleNamespace(goal_action="set", intake=made, to=to, json=False), team.profiles[who])


def goals(team):  # noqa: F811
    return [g for g, in team.rows("SELECT goal_id FROM goals")]


def test_with_every_answer_of_the_hub_lost_once_and_every_command_typed_again(team, monkeypatch):  # noqa: F811
    """The first operation of each kind from each member is recorded and its answer thrown away.
    The person, or the agent, types the same command again, and the listeners send what waited."""
    real, lost, seen = HubClient.submit_op, Counter(), set()

    def submit(self, op):
        answer = real(self, op)
        if (self.token, op["kind"]) not in seen:
            seen.add((self.token, op["kind"]))
            lost[op["kind"]] += 1
            raise HubError("the answer is lost")
        return answer
    monkeypatch.setattr(HubClient, "submit_op", submit)

    def typed_until_done(command):
        for _ in range(4):
            try:
                return command()
            except intake.IntakeError:
                team.clock.ahead += 70                      # past the outbox's longest wait
        raise AssertionError("never answered")

    def life(daemons):
        ann, hal = team.profiles["ann"], team.profiles["hal"]
        made = typed_until_done(lambda: intake.create(ann, "the q3 report", to=team.people["hal"].id))["id"]
        team.until(lambda: team.lines("hal", f"Collab intake {made}:"), "the request before its handler")
        typed_until_done(lambda: intake.claim(hal, made))
        typed_until_done(lambda: intake.ready(hal, made, "fix it", CHECKS))
        assert [commit(team, made) for _ in range(3)].count(0) <= 1
        team.until(lambda: executions(team), "the goal before its holder", 120)
        team.quiet(daemons)

    team.live_with(life, 240)
    assert {"intake.create", "intake.claim", "intake.ready", "goal.set", "goal.ack"} <= set(lost), lost
    [goal] = goals(team)
    assert executions(team) == {("hal", goal, "1"): 1} and len(team.rows("SELECT id FROM intakes")) == 1


def test_a_request_on_its_way_is_not_called_gone_by_the_listener_that_looks_for_it(team, monkeypatch):  # noqa: F811
    """Written down here before it is at the hub. The listener's pass asked for it in between, heard «unknown» and put it
    down as gone; the answer was lost, and the same command typed again made a second request."""
    from collab.client import intake_notices
    ann, real, passes = team.profiles["ann"], HubClient.submit_op, []

    def submit(self, op):
        if op["kind"] == "intake.create" and not passes:
            passes.append(intake_notices.pass_once(ann, self, {}))
            real(self, op)
            raise HubError("the answer is lost")
        return real(self, op)
    monkeypatch.setattr(HubClient, "submit_op", submit)
    with pytest.raises(intake.IntakeError) as told:
        intake.create(ann, "the q3 report", to=team.people["hal"].id)
    team.clock.ahead += 70
    again = intake.create(ann, "the q3 report", to=team.people["hal"].id)
    assert passes and again["id"] in str(told.value)
    assert team.rows("SELECT id FROM intakes") == [(again["id"],)]


def _elsewhere(code, *args):
    """Python in a PROCESS OF ITS OWN, as the listener and each typed command are; it says when it is ready."""
    return subprocess.Popen([sys.executable, "-c", code, *map(str, args)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)


def test_the_listener_writing_at_that_moment_does_not_wipe_out_that_the_request_was_made(team, monkeypatch):  # noqa: F811
    """Each reads the whole record and writes the whole record. The listener's was the last, without the request that
    was made in between; its answer was lost; the same command typed again made a second one."""
    ann, real, lost = team.profiles["ann"], HubClient.submit_op, []

    def submit(self, op):
        answer = real(self, op)
        if op["kind"] == "intake.create" and not lost:
            lost.append(op["op_id"])
            raise HubError("the answer is lost")
        return answer
    monkeypatch.setattr(HubClient, "submit_op", submit)
    listener = _elsewhere("""
import sys, time
from pathlib import Path
from types import SimpleNamespace
from collab import atomic
from collab.client import intake
scratch = atomic.scratch
def slowly(path):
    print("read", flush=True)
    time.sleep(1.5)
    return scratch(path)
atomic.scratch = slowly
intake.remember(SimpleNamespace(dir=Path(sys.argv[1])), "in_other", role="candidate")
""", ann.dir)
    assert listener.stdout.readline() == "read\n"
    with pytest.raises(intake.IntakeError):
        intake.create(ann, "the q3 report", to=team.people["hal"].id)
    assert listener.wait(20) == 0
    team.clock.ahead += 70
    again = intake.create(ann, "the q3 report", to=team.people["hal"].id)
    assert team.rows("SELECT id FROM intakes") == [(again["id"],)]
    assert set(intake.known(ann)) == {again["id"], "in_other"}, "one wiped out what the other wrote"


def test_the_same_request_typed_in_two_places_at_one_moment_is_one(team):  # noqa: F811
    ann = team.profiles["ann"]
    code = """
import sys
from collab.client import intake
from collab.config import SessionProfile
profile = SessionProfile.load_from(__import__("pathlib").Path(sys.argv[1]))
print("ready", flush=True)
sys.stdin.readline()
print(intake.create(profile, "the q3 report", to=sys.argv[2])["id"], flush=True)
"""
    both = [_elsewhere(code, ann.dir, team.people["hal"].id) for _ in range(4)]
    assert [p.stdout.readline() for p in both] == ["ready\n"] * 4
    for p in both:
        p.stdin.write("\n")
        p.stdin.flush()
    said = {p.stdout.readline().strip() for p in both}
    assert [p.wait(30) for p in both] == [0] * 4
    assert team.rows("SELECT id FROM intakes") == [(one,) for one in said] and len(said) == 1


@pytest.mark.parametrize("ended", ["refused", "expired", "withdrawn"])
def test_a_request_that_never_got_there_is_not_asked_for_for_ever(team, monkeypatch, ended):  # noqa: F811
    from collab.client import intake_notices, operations
    ann = team.profiles["ann"]
    monkeypatch.setattr(HubClient, "submit_op", lambda self, op: (_ for _ in ()).throw(HubError("no answer")))
    with pytest.raises(intake.IntakeError):
        intake.create(ann, "the q3 report")
    [(made, row)] = intake.known(ann).items()
    found = operations.Outbox.get
    with HubClient(ann.url, ann.token) as hub:
        intake_notices.pass_once(ann, hub, {})
        assert intake.known(ann)[made]["state"] == "queued"
        monkeypatch.setattr(operations.Outbox, "get", lambda self, op_id: {**found(self, op_id), "state": ended} if op_id == row["op_id"] else found(self, op_id))
        intake_notices.pass_once(ann, hub, {})
    assert intake.known(ann)[made]["state"] == "gone"


def test_offered_to_two_orchestrators_who_both_go_for_it(team):  # noqa: F811
    """A request to the team. Both claim it, both settle it, both commit it for themselves, at once."""
    def life(daemons):
        made = intake.create(team.profiles["ann"], "the q3 report")["id"]
        done, start = {}, threading.Barrier(2)

        def goes(who):
            start.wait()
            steps = []
            for step in (lambda: intake.claim(team.profiles[who], made, 1), lambda: intake.ready(team.profiles[who], made, f"{who}'s way", CHECKS),
                         lambda: commit(team, made, who, who) == 0 or pytest.fail("refused")):
                try:
                    step()
                    steps.append(True)
                except (intake.IntakeError, pytest.fail.Exception):
                    steps.append(False)
            done[who] = steps
        racing = [threading.Thread(target=goes, args=(who,)) for who in ("hal", "bob")]
        for one in racing:
            one.start()
        for one in racing:
            one.join(60)
        assert sorted(done.values()) == [[False] * 3, [True] * 3], done
        team.until(lambda: executions(team), "the goal before whoever got it")
        team.quiet(daemons)

    team.live_with(life, 200)
    [goal] = goals(team)
    assert list(executions(team).values()) == [1] and next(iter(executions(team)))[1:] == (goal, "1")


def test_over_restarts_a_replayed_feed_and_a_changed_request_each_revision_once(team, monkeypatch):  # noqa: F811
    kept, noted, real = {}, [], goal_delivery.from_event
    monkeypatch.setattr(goal_delivery, "from_event", lambda *a, **kw: (noted.append(real(*a, **kw)), noted[-1])[1])

    def first(daemons):
        kept["made"] = made = team.ask_for("the q3 report")
        assert intake.create(team.profiles["ann"], "the q3 report", to=team.people["hal"].id)["result"] == "already_sent"
        team.settle(made)
        assert commit(team, made) == 0
        team.until(lambda: executions(team), "the goal before its holder")

    def second(daemons):
        team.quiet(daemons)                                 # what was replayed has its time, before anything supersedes it
        assert "replayed" in noted, "the goal did not come a second time: the case tests nothing"
        assert sum(executions(team).values()) == 1, executions(team)
        intake.change(team.profiles["ann"], kept["made"], "the q3 and the q4 report")
        team.settle(kept["made"], "both reports")
        assert commit(team, kept["made"], None) == 0
        team.until(lambda: len(executions(team)) == 2, "the changed goal before its holder")
        team.quiet(daemons)

    team.live_with(first)
    noted.clear()
    # THE FEED FROM ITS BEGINNING: the listener has lost its place in it, and among its goals.
    for name in ("inbox.db", "inbox.db-wal", "inbox.db-shm", "inbox.jsonl"):
        (team.profiles["hal"].dir / name).unlink(missing_ok=True)
    Outbox(team.profiles["hal"].dir).set_meta(Daemon.GOAL_CURSOR, "0")
    team.live_with(second)
    team.live_with(team.quiet)
    [goal] = goals(team)
    assert executions(team) == {("hal", goal, "1"): 1, ("hal", goal, "2"): 1}


_DAEMON = """
import asyncio
from collab.client.daemon import Daemon
from collab.config import SessionProfile
profile = SessionProfile.load("s_test")
asyncio.run(Daemon(profile).run())
"""


@pytest.mark.parametrize("when,handed", [("before", 0), ("after", 1)])
def test_a_listener_killed_as_it_hands_the_goal_over_never_hands_it_twice(team, when, handed):  # noqa: F811
    """SIGKILL, dealt by the pane itself just before or just after it takes the line. Nobody can
    tell the two apart afterwards: the goal is held, it says so, and its holder decides."""
    hal = team.profiles["hal"]
    pane = team.home / "panes" / "hal"
    adapter = (pane / "collab").read_text()
    kill = f"if row[0] == 'goal' and not os.path.exists({str(pane / 'dealt')!r}): open({str(pane / 'dealt')!r}, 'w').close(); os.kill(os.getppid(), 9)"
    lines = adapter.splitlines()
    at = next(n for n, line in enumerate(lines) if line.startswith("open("))
    lines.insert(at if when == "before" else at + 1, kill + ("; sys.exit(1)" if when == "before" else ""))
    (pane / "collab").write_text("\n".join(lines) + "\n")

    def listener():
        return subprocess.Popen([sys.executable, "-c", _DAEMON], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                env={**os.environ, "COLLAB_HOME": str(hal.home), "PYTHONPATH": os.pathsep.join(p for p in sys.path if p)})

    def state():
        box = goal_delivery.Deliveries(hal.dir)
        return (box.get(goals(team)[0], 1) or {}).get("state") if goals(team) and box.path.exists() else None
    one = listener()
    try:
        until(lambda: goal_cli_binding(team), "hal's thread published", 60)
        made = intake.create(team.profiles["ann"], "the q3 report", to=team.people["hal"].id)["id"]
        intake.claim(hal, made)
        intake.ready(hal, made, "fix it", CHECKS)
        assert commit(team, made) == 0
        assert one.wait(90) == -signal.SIGKILL
        assert sum(executions(team).values()) == handed and state() == "typing"
        two = listener()
        try:
            until(lambda: state() == "uncertain", "the goal held as uncertain", 60)
            time.sleep(20)                                  # longer than two wakes are apart
            assert sum(executions(team).values()) == handed and state() == "uncertain"
            shown = goal_delivery.figures(hal)
            assert shown["uncertain"], shown                # what `collab status` and NEEDS YOU say it from
        finally:
            two.terminate()
            two.wait(30)
    finally:
        one.kill()
        one.wait()


def goal_cli_binding(team):  # noqa: F811
    with HubClient(team.live["base"], "hal-token") as hub:
        return goal_cli._binding(hub, team.people["hal"].id)
