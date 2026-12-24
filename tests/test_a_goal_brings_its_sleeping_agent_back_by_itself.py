"""An agent that had gone is started for a goal and ended after it, by its own listener and station (`auto_start`).

ONE STORY WITH REAL PROCESSES: a real hub, station, listeners and tmux, and a stand-in for the agent's program. First ann is
alone with her agents: a goal of hers starts one, and it is ended when that is done. Then another is at work and SOMEBODY
JOINS from another machine: it is ended there and then, nothing is started any more, and ann goes on with its goal by hand.
Only the five minutes in which a pane has to stand still are not waited for: those looks are made with a later clock.
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import sqlite3
import subprocess
import sys

import pytest

from test_a_guests_own_machine_brings_its_agent_in import TEAM, _databases_with, _until_seen
from test_an_agent_that_starts_collab_appears_once import World, pytestmark  # noqa: F401
from test_another_agent_is_woken_to_review_and_only_daemons_launch import _give, _goals, _started

BEFORE, NEXT, AFTER = "count the open requests", "count the closed ones", "count the ones nobody has"

LOOKS = """
import sys, time
from pathlib import Path
from collab.client import auto_start
from collab.config import SessionProfile
home, session = sys.argv[1:]
profile = SessionProfile.load_from(Path(home) / "sessions" / session)
now = time.time()
for n in range(9):
    said = auto_start.look(profile, holds=lambda row: "", now=now + 60 * n)
    print(said)
    if "ended" in said:
        break
"""

#: What NEEDS YOU of this participant's dashboard says about agents and goals.
SAYS = """
import json, sys
from pathlib import Path
from collab.client import goal_delivery
from collab.config import SessionProfile
home, session = sys.argv[1:]
print(json.dumps(goal_delivery.figures(SessionProfile.load_from(Path(home) / "sessions" / session)).get("to_start") or []))
"""


@pytest.fixture
def alone(tmp_path):
    """ann, who hosts, and a second machine that nobody has joined from yet."""
    host, guest = World(tmp_path / "host"), World(tmp_path / "guest")
    host.home, guest.home = host.root / "homes" / "ann", guest.root / "homes" / "gus"
    try:
        for world in (host, guest):
            world.configure(TEAM, {"codex": {"argv": [str(world.stubs / "codex")], "unattended_start": True}})
            world.guard_programs()
            world.start_server()
        assert host.collab("host", "--name", "ann", home=host.home).returncode == 0
        yield host, guest
    finally:
        for world, stop in ((guest, ("daemon", "stop")), (host, ("kill", "--all"))):
            world.collab(*stop, home=world.home)
        left = [guest.teardown(), host.teardown()]
        assert left == [[], []], left


def _python(world, home, code, *args):
    return subprocess.run([sys.executable, "-c", code, str(home), *args], env={**world.env, "PYTHONPATH": os.environ["PYTHONPATH"],
                          "COLLAB_HOME": str(home)}, cwd=world.repo, capture_output=True, text=True, timeout=120)


def _says(world, launch, assign):
    path = world.root / "config.json"
    data = json.loads(path.read_text())
    data["team"] = [{**slot, "launch": launch} for slot in data["team"]]
    path.write_text(json.dumps({**data, "orchestration_assign": assign}))


def test_a_goal_starts_the_agent_that_had_gone_until_somebody_joins(alone):
    host, guest = alone
    session = came_session(host.home)

    def members():
        return {p["name"]: p for p in host.roster(host.home)}

    def named():
        """The thread that the hub was told of it last; None for none."""
        hub, = _databases_with(host.root, "capabilities")
        with contextlib.closing(sqlite3.connect(f"file:{hub}?mode=ro", uri=True, timeout=10)) as db:
            [raw] = [json.loads(doc) for who, doc in db.execute("SELECT participant_id, doc FROM capabilities") if who == came["id"]] or [{}]
        return raw.get("binding")
    first = _until_seen(host, ("bring", "--slot", "helper", "brief: say when you are here"))
    assert first.returncode == 0, first.stdout
    host.wait(lambda: "helper" in members() and members()["helper"]["connected"] and host.marked().get("helper", {}).get("stamp"),
              "the agent, brought by a person", 90)
    came, there = members()["helper"], next(h for h in host.homes() if "station-" in str(h))
    host.wait(lambda: any("FILE" in log or "SENT" in log for log in host.stub_logs().values()), "it at work", 90)
    host.wait(named, "its thread at the hub", 60)
    host.tmux("kill-pane", "-t", host.marked()["helper"]["pane"])
    host.wait(lambda: "helper" not in host.marked(), "its window to close", 15)

    # THE THREE WORDS, said on this machine; and time for its listener to say that nobody is there.
    _says(host, "auto", "start")
    host.wait(lambda: named() is None, "its thread to be named no more", 60)

    _give(host, "helper", BEFORE)
    host.wait(lambda: host.marked().get("helper", {}).get("stamp"), "it to be started for the goal", 120)
    host.wait(lambda: _goals(host, BEFORE), "the goal before it", 150)
    assert members()["helper"]["id"] == came["id"] and set(members()) == {"ann", "helper"}
    assert len(_started(host)) == 2 and len(_goals(host, BEFORE)) == 1

    # ITS GOAL IS DONE, and its pane stands still.
    goal = re.search(r"Collab goal (g_\w+)", _goals(host, BEFORE)[0])[1]
    done = host.collab("goal", "complete", goal, "--commit", "abc1234", home=there)
    assert done.returncode == 0, done.stdout + done.stderr
    said = _python(host, there, LOOKS, session)
    assert "ended: its goal is done" in said.stdout, said.stdout + said.stderr
    host.wait(lambda: "helper" not in host.marked(), "its window to be closed", 15)
    [slot] = [s for s in host.station(session)["slots"] if s["slot"] == "helper"]
    assert slot["state"] == "exited" and "started by itself for goal" in slot["detail"], slot
    assert members()["helper"]["connected"], "its listener stays, for the next one"

    host.wait(lambda: named() is None, "its thread to be named no more", 60)

    # ANOTHER IS AT WORK, and gus joins from his machine.
    _give(host, "helper", NEXT)
    host.wait(lambda: _goals(host, NEXT), "the next goal before an agent that was started for it", 150)
    assert len(_started(host)) == 3
    link = next(x for x in host.collab("url", home=host.home).stdout.split() if x.startswith("http"))
    import time
    joined = guest.collab("join", link, "--name", "gus", home=guest.home)
    began = time.monotonic()
    assert joined.returncode == 0, joined.stderr
    host.wait(lambda: "helper" not in host.marked(), "it to be ended", 60)
    print(f"ended {time.monotonic() - began:.1f} s after the join")

    def says():
        return json.loads(_python(host, host.home, SAYS, session).stdout.splitlines()[0])
    host.wait(says, "NEEDS YOU to say so", 30)
    [row] = says()
    assert (row["ended_for"], row["slot"]) == ("gus", "helper")

    # NOTHING IS STARTED ANY MORE, not for a goal of ann's either; and she goes on with the one before by hand.
    _give(host, "helper", AFTER)
    status = there / "sessions" / session
    host.wait(lambda: any("gus is in the session" in p.read_text() for p in status.rglob("status.json")), "its listener to say why", 60)
    assert "helper" not in host.marked() and len(_started(host)) == 3
    again = _until_seen(host, ("bring", "--slot", "helper"))
    assert again.returncode == 0, again.stdout
    host.wait(lambda: len(_goals(host, NEXT)) == 2, "the goal it was at before the agent that ann brought", 150)
    assert len(_started(host)) == 4 and members()["helper"]["id"] == came["id"] and says() == []


def came_session(home):
    return next(p.name for p in (home / "sessions").iterdir() if (p / "profile.json").exists())

