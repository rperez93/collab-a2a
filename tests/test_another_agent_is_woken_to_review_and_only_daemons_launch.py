"""Scenario 15 of the plan, as ONE STORY (R3.12, with L1.5, L1.8, L1.10, L1.11, S2.5, S2.6, S2.12 and R3.13).

«No roles; «wake another agent to review PRs»; retried; remote, unavailable, named sleeper.» «Only the
daemon launches. One new participant joins and receives the goal once despite retry. The requester sees that
a daemon is unavailable and no local substitute starts. A named wake reuses the same identity. No permanent
role remains.»

REAL PROCESSES: the hub, two stations, every listener and `collab` itself; the agent programs are stand-ins
that write down what they are handed. TWO MACHINES ARE SIMULATED on one computer, as in
test_a_guests_own_machine_brings_its_agent_in: each has its own state, its own machine id, its own registry of
peers and its own tmux; the network between them is loopback and there is one clock. SO THIS DOES NOT MAKE S2.6
WHOLE: that wants two computers.

THE REQUEST TO ANOTHER MACHINE IS THE OPERATION ITSELF, sent with ann's own credentials: `collab bring` has no
word for a machine.
"""
from __future__ import annotations

import contextlib
import json
import os
import secrets
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import pytest

from test_a_guests_own_machine_brings_its_agent_in import APPROVE, TEAM, _databases_with, _until_seen, two  # noqa: F401 – fixture
from test_an_agent_that_starts_collab_appears_once import pytestmark  # noqa: F401

OBJECTIVE, ELSEWHERE = "review the open pull requests", "review them on the other machine"

#: `launch.request` for another machine, as `client.operations` would send it.
ASK = """
import json, sys
from collab import cli, orchestration_schema as schema
from collab.client.hub_client import OpRefused
op_id, machine, slot, ttl = sys.argv[1:]
profile = cli._require_own_profile(cli.build_parser().parse_args(["who"]))
op = {"op_id": op_id, "kind": "launch.request", "session": profile.session_id, "body": {"slot": slot},
      "target": {"machine": machine}, "ttl_seconds": int(ttl)}
with cli._client(profile) as hub:
    try:
        print(json.dumps(hub.submit_op(op)["operation"]))
    except OpRefused as no:
        print(json.dumps({"refused": no.code, "detail": no.detail}))
"""


def _python(world, code, *args):
    env = {**world.env, "COLLAB_HOME": str(world.home), "PYTHONPATH": os.environ["PYTHONPATH"]}
    done = subprocess.run([sys.executable, "-c", code, *args], env=env, cwd=world.repo, capture_output=True, text=True,
                          timeout=120, stdin=subprocess.DEVNULL)
    assert done.returncode == 0, done.stdout + done.stderr
    return done.stdout


def _started(world):
    """Which agent programs this machine ever started, by who they are."""
    return [log.splitlines()[0] for log in world.stub_logs().values()]


def _goals(world, objective):
    """The files with this goal that an agent here was pointed at, as it read them."""
    read = [json.loads(line[5:]) for log in world.stub_logs().values() for line in log.splitlines() if line.startswith('FILE "')]
    return [text for text in read if objective in text and "Collab goal g_" in text]


def _give(world, who, objective):
    """ann's own request, settled by herself and given to `who`; typed TWICE, as after a lost answer."""
    def run(*args):
        return world.collab(*args, home=world.home)
    made = run("intake", "new", objective, "--to", "ann")
    asked = next(w for w in made.stdout.replace(";", " ").split() if w.startswith("in_"))
    run("intake", "claim", asked)
    ready = run("intake", "ready", asked, "--objective", objective, "--check", "each has a verdict")
    assert ready.returncode == 0, ready.stdout + ready.stderr
    first, again = (run("goal", "set", "--intake", asked, "--to", who) for _ in range(2))
    assert first.returncode == 0 and again.returncode != 0, first.stdout + first.stderr + again.stdout


class Asker:
    """ann, asking for an agent on gus's machine; and what she hears of it."""

    def __init__(self, host, guest):
        self.host, self.there = host, {p["name"]: p for p in host.roster(host.home)}["gus"]["machine_id"]
        self.hub, = _databases_with(host.root, "approval_keys")

    def ask(self, op_id="", ttl=300):
        return json.loads(_python(self.host, ASK, op_id or "op_" + secrets.token_hex(16), self.there, "second", str(ttl)))

    def taken(self, op_id, ttl=300, seconds=120):
        """Asked, under one id, until the hub takes it: every four seconds, since a member has so many operations a minute."""
        end = time.monotonic() + seconds
        while "refused" in (said := self.ask(op_id, ttl)):
            assert time.monotonic() < end, said
            time.sleep(4)

    def told(self, op_id):
        """In order, every word that was reported of a request."""
        with contextlib.closing(sqlite3.connect(f"file:{self.hub}?mode=ro", uri=True, timeout=10)) as db:
            ops = [json.loads(raw)["body"].get("op") or {} for raw, in db.execute("SELECT payload FROM events WHERE kind='op' ORDER BY seq")]
        return [o["body"]["state"] for o in ops if o.get("kind") == "launch.status" and o["body"]["of"] == op_id]


def _open(guest, ann):
    said = _python(guest, APPROVE, str(Path(__file__).parent), str(ann.hub), "remote-launch", "allow")
    assert "allow" in said, said


def test_another_agent_is_brought_once_wherever_it_is_asked_for_and_a_sleeper_wakes_as_itself(two):  # noqa: F811
    host, guest = two
    guest.configure([*TEAM, {"slot": "own", "agent": "codex", "launch": "on_demand"}],
                    {"codex": {"argv": [str(guest.stubs / "codex")], "unattended_start": True}})
    settings = (host.root / "config.json").read_bytes(), (guest.root / "config.json").read_bytes()

    def members():
        return {p["name"]: p for p in host.roster(host.home)}
    assert set(members()) == {"ann", "gus"} and _started(host) == _started(guest) == []

    # «WAKE ANOTHER AGENT TO REVIEW THE PRs», twice, the second with the first one's id: one newcomer, by the station.
    op = "op_" + secrets.token_hex(16)
    bring = ("bring", "--slot", "helper", "--request", op, "brief: say when you are here")
    first = _until_seen(host, bring)
    assert first.returncode == 0, first.stdout
    host.wait(lambda: "helper" in members() and host.marked().get("helper", {}).get("stamp"), "the newcomer", 60)
    host.shell(*bring, home=host.home)
    came = members()["helper"]
    host.wait(lambda: members()["helper"]["connected"], "its listener", 60)
    _give(host, "helper", OBJECTIVE)
    host.wait(lambda: _goals(host, OBJECTIVE), "the goal before it", 150)

    # THE OTHER MACHINE, before its owner opened it: refused with a reason, and nothing starts anywhere instead.
    ann = Asker(host, guest)
    assert ann.there != members()["ann"]["machine_id"]
    refused = ann.ask()
    assert refused.get("refused") == "no_executor", refused
    assert _started(guest) == [] and len(_started(host)) == 1

    # ITS OWNER OPENS IT, with their key; and no station runs there yet. The one who asked is told so WHEN THE REQUEST
    # ENDS, and nothing starts, there or here.
    _open(guest, ann)
    unheard = "op_" + secrets.token_hex(16)
    ann.taken(unheard, ttl=30)
    host.wait(lambda: ann.told(unheard), "a word of the request that no station took", 60)
    assert ann.told(unheard) == ["unavailable"] and _started(guest) == [] and len(_started(host)) == 1

    # ITS STATION RUNS once gus has brought in an agent of his own: neither `collab start` nor the dashboard begins one
    # where no slot starts by itself, and nor does opening the machine. The same request twice: one agent, there, started by that machine's own station.
    done = _until_seen(guest, ("bring", "--slot", "own"))
    assert done.returncode == 0, done.stdout
    guest.wait(lambda: "own" in members() and members()["own"]["connected"], "gus's own agent", 60)
    far = "op_" + secrets.token_hex(16)
    ann.taken(far)
    host.wait(lambda: "second" in members() and members()["second"]["connected"], "the agent on the other machine", 90)
    ann.ask(far)
    assert members()["second"]["machine_id"] == ann.there and "second" in guest.marked() and "second" not in host.marked()
    _give(host, "second", ELSEWHERE)
    guest.wait(lambda: _goals(guest, ELSEWHERE), "the goal on the other machine", 150)

    # A NAMED SLEEPER is woken as itself: the same member, and no second one.
    host.tmux("kill-pane", "-t", host.marked()["helper"]["pane"])
    host.wait(lambda: "helper" not in host.marked(), "its window to close", 15)
    woken = _until_seen(host, ("bring", "--wake", "helper"))
    assert woken.returncode == 0, woken.stdout
    host.wait(lambda: host.marked().get("helper", {}).get("stamp"), "the woken agent's window", 60)
    assert members()["helper"]["id"] == came["id"] and set(members()) == {"ann", "gus", "helper", "own", "second"}
    assert len(_started(host)) == 2 and len(_started(guest)) == 2

    # EACH GOAL ONCE, and NO ROLE IS LEFT: neither in the settings of either machine nor on the roster.
    assert len(_goals(host, OBJECTIVE)) == 1 and len(_goals(guest, ELSEWHERE)) == 1, (_goals(host, ""), _goals(guest, ""))
    assert ((host.root / "config.json").read_bytes(), (guest.root / "config.json").read_bytes()) == settings
    assert not [key for person in members().values() for key in person if "role" in key]
    assert "shared" in host.collab("mode", home=host.home).stdout


@pytest.mark.xfail(strict=True, reason="the hub gives a request to an executor that is gone, for as long as its last capabilities are "
                                       "called fresh (15 minutes), and nobody says a word of it to whoever asked")
def test_whoever_asks_a_machine_whose_listener_is_gone_is_told_and_nothing_starts_instead(two):  # noqa: F811
    """«The requester sees that a daemon is unavailable and no local substitute starts.»"""
    host, guest = two
    ann = Asker(host, guest)
    _open(guest, ann)
    ann.taken("op_" + secrets.token_hex(16), ttl=30)
    guest.collab("daemon", "stop", home=guest.home)
    host.wait(lambda: not {p["name"]: p for p in host.roster(host.home)}["gus"]["connected"], "gus shown as offline", 60)
    time.sleep(35)                                      # past what the hub gives a feed that only dropped
    op = "op_" + secrets.token_hex(16)
    said = ann.ask(op, ttl=30)
    time.sleep(0 if "refused" in said else 40)
    assert _started(host) == _started(guest) == []
    assert said.get("refused") == "no_executor" or ann.told(op) == ["unavailable"], (said, ann.told(op))
