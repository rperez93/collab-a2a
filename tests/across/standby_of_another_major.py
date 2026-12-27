"""Run by `test_a_handoff_across_majors_lets_nothing_go.py` INSIDE THE HOST'S OWN TREE, with that tree's tests beside it (not a
test of this suite). The host, its store and its commands are of that tree; the standby's machine runs the one in OTHER_SRC."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time

import pytest
from test_a_planned_handoff_loses_nothing import no_real_prompt, world  # noqa: F401

import collab
from collab import standby_main


def _env(world):  # noqa: F811
    home = str(world.bob.home)
    return {**os.environ, "PYTHONPATH": os.environ["OTHER_SRC"], "COLLAB_HOME": home, "HOME": home, "COLLAB_FIRST_RUN": "0",
            "COLLAB_NO_UPDATE_CHECK": "1", "COLLAB_NO_TUNNEL": "1"}


def _bob(world, *argv):  # noqa: F811
    done = subprocess.run([sys.executable, "-m", "collab.cli", *argv, "--session", "s_test"], env=_env(world), cwd=world.bob.home,
                          capture_output=True, text=True, timeout=90, stdin=subprocess.DEVNULL)
    return done.returncode, done.stdout + done.stderr


def _told(capfd, **what):
    with capfd.disabled():
        print("\nTOLD " + json.dumps({"host": collab.__version__, **what}))


def test_it_does_not_enrol(world, capfd):  # noqa: F811
    _told(capfd, offer=_bob(world, "standby", "offer"), offers=world.ask("alice", "GET", "/replica").json()["offers"])


@pytest.mark.parametrize("serving", ["nothing", "its process"])
def test_an_enrolled_one_is_found_out_before_anything_is_let_go(world, capfd, serving, monkeypatch):  # noqa: F811
    """THE HARD CASE: enrolled, whole and «ready» before one of the two was updated, at the address members were told of."""
    from collab.server import replica_routes
    monkeypatch.setattr(replica_routes, "VERSION_KEPT", 0.0, raising=False)     # else its answer of a moment ago stands for a minute
    world.standby()
    assert world.ask("alice", "GET", "/replica").json()["standby"]["state"] == "ready"
    standby_main.stop(world.here)
    waiting = None
    if serving == "its process":            # what a listener of the other tree keeps running there
        waiting = subprocess.Popen([sys.executable, "-m", "collab.standby_main", "s_test"], env=_env(world), cwd=world.bob.home)
    try:
        time.sleep(4)
        assert waiting is None or waiting.poll() is None
        synced = _bob(world, "standby", "sync")
        shown = world.ask("alice", "GET", "/replica").json()["standby"]
        windows = len(world.hello.windows)
        code = world.run("alice", "handoff", "bob")
        said = capfd.readouterr()
        _told(capfd, serving=serving, sync=synced, shown=[shown["state"], shown["why"]], handoff=[code, said.err], windows=len(world.hello.windows) - windows,
              authority=world.store.authority()["state"], events=[e for e, _ in world.told(world.store.path)], written=world.say("cal", "still here"))
    finally:
        if waiting is not None:
            waiting.terminate()
            waiting.wait(20)
