"""An agent that had gone is started for a goal and ended after it, by its own listener and station (`auto_start`).

ONE STORY WITH REAL PROCESSES: a real hub, station, listeners and tmux, and a stand-in for the agent's program. What each
of the three words does, one at a time, and all that must not start: `test_an_agent_is_started_for_a_goal_only_where_…`.
Only the five minutes in which its pane has to stand still are not waited for: the looks are made with a later clock.
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import sqlite3
import subprocess
import sys

from test_a_guests_own_machine_brings_its_agent_in import _databases_with, _until_seen, two  # noqa: F401 – fixture
from test_an_agent_that_starts_collab_appears_once import pytestmark  # noqa: F401
from test_another_agent_is_woken_to_review_and_only_daemons_launch import _give, _goals, _started

BEFORE, AFTER = "count the open requests", "count the closed ones"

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


def _says(world, launch, assign):
    path = world.root / "config.json"
    data = json.loads(path.read_text())
    data["team"] = [{**slot, "launch": launch} for slot in data["team"]]
    path.write_text(json.dumps({**data, "orchestration_assign": assign}))


def test_a_goal_starts_the_agent_that_had_gone_and_it_is_ended_when_that_is_done(two):  # noqa: F811
    host, _guest = two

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
    assert members()["helper"]["id"] == came["id"] and set(members()) == {"ann", "gus", "helper"}
    assert len(_started(host)) == 2 and len(_goals(host, BEFORE)) == 1

    # ITS GOAL IS DONE, and its pane stands still.
    goal = re.search(r"Collab goal (g_\w+)", _goals(host, BEFORE)[0])[1]
    done = host.collab("goal", "complete", goal, "--commit", "abc1234", home=there)
    assert done.returncode == 0, done.stdout + done.stderr
    session = came_session(there)
    said = subprocess.run([sys.executable, "-c", LOOKS, str(there), session], env={**host.env, "PYTHONPATH": os.environ["PYTHONPATH"],
                          "COLLAB_HOME": str(there)}, cwd=host.repo, capture_output=True, text=True, timeout=120)
    assert "ended: its goal is done" in said.stdout, said.stdout + said.stderr
    host.wait(lambda: "helper" not in host.marked(), "its window to be closed", 15)
    [slot] = [s for s in host.station(session)["slots"] if s["slot"] == "helper"]
    assert slot["state"] == "exited" and "started by itself for goal" in slot["detail"], slot
    assert members()["helper"]["connected"], "its listener stays, for the next one"


def came_session(home):
    return next(p.name for p in (home / "sessions").iterdir() if (p / "profile.json").exists())

