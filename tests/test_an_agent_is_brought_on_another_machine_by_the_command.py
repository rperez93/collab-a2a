"""`collab bring --on NAME`, whole: typed on ann's machine, and the agent starts on gus's (S2.6, scenario 15).

REAL PROCESSES, as in test_a_guests_own_machine_brings_its_agent_in: one hub, two stations, every listener and `collab`
itself, with stand-in agent programs. The two machines are SIMULATED on one computer – each its own state, machine id,
peers registry and tmux, over loopback and with one clock. On two hosts it is `benchmarks/hosts` that shows it.
"""
from __future__ import annotations

import contextlib
import json
import os
import re
import secrets
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from test_a_guests_own_machine_brings_its_agent_in import two  # noqa: F401 – fixture
from test_an_agent_that_starts_collab_appears_once import pytestmark  # noqa: F401
from test_another_agent_is_woken_to_review_and_only_daemons_launch import Asker, _open, _started


#: gus and his key, in one process: it opens his machine with «ask», and then says yes to the one request that waits.
ASKED_EACH_TIME = """
import sqlite3, sys, time
tests, database = sys.argv[1:]
sys.path.insert(0, tests)
from collab import cli, consent_hello
from collab.client import approval as strong, remote_launch
from test_strong_approval_client import FakeHello
def refuse(*a, **kw):
    raise AssertionError("a test reached the real Windows Hello / PowerShell")
consent_hello._run = refuse
hello = FakeHello()
strong._hello = lambda: hello
def typed(*words):
    args = cli.build_parser().parse_args(["remote-launch", *words])
    assert args.func(args) == 0, words
profile = cli._require_own_profile(cli.build_parser().parse_args(["who"]))
with cli._client(profile) as hub:
    api = strong.ApprovalClient(hub)
    begun = api.enrol_begin("hello")
    api.enrol_finish(begun["challenge_id"], hello.enrol(
        strong.hello_key_name(profile.session_id, profile.participant_id), begun["challenge"]))
with sqlite3.connect(database, timeout=10) as db:
    db.execute("UPDATE approval_keys SET created_at=created_at-700, usable_at=usable_at-700")
typed("ask")
print("OPENED", flush=True)
said = sys.stdin.readline().split()
if said[0] == "late":
    args = cli.build_parser().parse_args(["remote-launch", "approve", said[1]])
    raise SystemExit(0 if args.func(args) == 1 and len(hello.windows) == 1 else 9)
typed("approve", remote_launch.asking(profile)[0]["op_id"])
"""


def _states(text):
    return [m.group(1) for m in re.finditer(r"^  \d\d:\d\d:\d\d  ([^\[:]+?)(?:   \[| as |:|$)", text, re.M)]


def _briefs(ann, words):
    with contextlib.closing(sqlite3.connect(f"file:{ann.hub}?mode=ro", uri=True, timeout=10)) as db:
        said = db.execute("SELECT e.sender, p.name, e.payload FROM events e LEFT JOIN participants p ON p.id = e.recipient_id"
                          " WHERE e.kind='chat'").fetchall()
    return [(sender, to) for sender, to, raw in said if json.loads(raw).get("text") == words]


def _typed(world, *words):
    """AS AN AGENT RUNS IT, with no terminal: the window opens on the other machine, so none is needed here. Not through
    `World.shell`, which has one pane and cannot run two commands at a time."""
    end = time.monotonic() + 45
    while "stale_policy" in (done := world.collab(*words, home=world.home, timeout=200)).stdout and time.monotonic() < end:
        time.sleep(1)
    return done


def test_it_starts_there_once_and_nothing_starts_here_whatever_the_other_machine_answers(two):  # noqa: F811
    host, guest = two
    ann, words = Asker(host, guest), "read the reports and say what is missing"

    # CLOSED: refused, with what gus would type; nothing here instead, and a status that says so.
    done = _typed(host, "bring", "--on", "gus", "--slot", "second", words)
    assert done.returncode == 1 and "`collab remote-launch ask`" in done.stdout, done.stdout
    # AWAY AND UNKNOWN: nothing is sent.
    done = _typed(host, "bring", "--on", "zoe", "--slot", "second", words)
    assert done.returncode == 1 and "nobody in this session is called zoe" in done.stdout, done.stdout
    assert _started(host) == _started(guest) == []

    # OPEN, and typed twice under one id, the second while the first still runs.
    _open(guest, ann)
    assert guest.shell("remote-launch", "allow", home=guest.home).returncode == 0
    guest.wait(lambda: any(guest.station(sid) for sid in guest.sessions()), "gus's station", 30)
    asked = ("bring", "--on", "gus", "--slot", "second", "--request", "op_" + secrets.token_hex(16), words)
    host.wait(lambda: "no_executor" not in _probe(host), "gus's machine on offer", 60)
    both = []
    threads = [threading.Thread(target=lambda: both.append(_typed(host, *asked))) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=200)
    again = _typed(host, *asked[:3], "--request", asked[6])       # and after it has joined
    assert len(both) == 2
    for done in (*both, again):
        assert done.returncode == 0, done.stdout
        states = _states(done.stdout)
        assert states[0] == "requested" and states[-1] in ("joined", "the brief handed over"), done.stdout
        assert re.search("the brief (was )?handed over", done.stdout), done.stdout
        assert ann.there not in done.stdout and str(guest.root) not in done.stdout, "it names something of that machine"
    assert len(_started(guest)) == 1 and _started(host) == [], "one agent, there, and none here"
    assert "second" in guest.marked() and "second" not in host.marked()
    assert _briefs(ann, words) == [("ann", "second")]


@pytest.mark.parametrize("taken_back", [False, True], ids=["yes", "taken back, then yes"])
def test_where_gus_is_asked_each_time_it_waits_for_him_and_starts_only_what_is_still_wanted(two, taken_back):  # noqa: F811
    host, guest = two
    ann, lines = Asker(host, guest), []
    env = {**guest.env, "COLLAB_HOME": str(guest.home), "PYTHONPATH": os.environ["PYTHONPATH"]}
    with subprocess.Popen([sys.executable, "-c", ASKED_EACH_TIME, str(Path(__file__).parent), str(ann.hub)], env=env, cwd=guest.repo,
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True) as gus:
        try:
            opening = []
            while "OPENED" not in (line := gus.stdout.readline()):
                opening.append(line)
                assert line, opening
            assert guest.shell("remote-launch", "ask", home=guest.home).returncode == 0
            guest.wait(lambda: any(guest.station(sid) for sid in guest.sessions()), "gus's station", 30)
            host.wait(lambda: "no_executor" not in _probe(host), "gus's machine on offer", 60)
            time.sleep(12)                                  # ann's copy of the policy: see `_until_seen`
            env = {**host.env, "COLLAB_HOME": str(host.home)}
            with subprocess.Popen([str(host.bin / "collab"), "bring", "--on", "gus", "--slot", "second", "say when you are here"], env=env,
                                  cwd=host.repo, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True) as asked:
                try:
                    # READ AS IT COMES: held back until the end, the line that a yes is waited for would come after the yes.
                    while "waiting for their person's yes" not in (line := asked.stdout.readline()):
                        lines.append(line)
                        assert line, lines
                    assert "collab remote-launch approve op_" in line and _started(guest) == _started(host) == []
                    guest.wait(lambda: "approve op_" in guest.collab("remote-launch", home=guest.home).stdout, "the request in gus's list", 60)
                    if taken_back:
                        op_id = re.search(r"approve (op_\w+)", line).group(1)
                        done = _typed(host, "bring", "--take-back", op_id)
                        assert done.returncode == 0 and "taken back" in done.stdout, done.stdout
                    gus.stdin.write(f"late {op_id}\n" if taken_back else "yes\n")
                    gus.stdin.flush()
                    rest = asked.stdout.read()
                    assert asked.wait(timeout=120) == int(taken_back), rest
                finally:
                    asked.kill()
            assert "taken back" in rest if taken_back else _states(rest)[-2:] == ["joined", "the brief handed over"], rest
            assert gus.wait(timeout=60) == 0, gus.stdout.read()
            time.sleep(10 if taken_back else 0)             # his listener looks every few seconds: a start would come in that time
        finally:
            gus.kill()
    assert len(_started(guest)) == int(not taken_back) and _started(host) == []


def _probe(world):
    """Is that machine offered yet? Read, not asked: a request to find out would start one."""
    env = {**world.env, "COLLAB_HOME": str(world.home)}
    code = ("from collab import cli\np = cli._require_own_profile(cli.build_parser().parse_args(['who']))\n"
            "with cli._client(p) as hub:\n"
            "    rows = hub.capabilities()['participants']\n"
            "print('open' if any(((r['capabilities'] or {}).get('station')) for r in rows) else 'no_executor')")
    return subprocess.run([sys.executable, "-c", code], env=env, cwd=world.repo, capture_output=True, text=True, timeout=60).stdout or "no_executor"
