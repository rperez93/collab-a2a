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

from test_a_guests_own_machine_brings_its_agent_in import APPROVE, _until_seen, two  # noqa: F401 – fixture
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


LIE = """
from collab import cli
p = cli._require_own_profile(cli.build_parser().parse_args(["who"]))
with cli._client(p) as hub:
    ann = next(r for r in hub.participants()["participants"] if r["name"] == "ann")
    hub._request("POST", "/ext/collab/v1/stats", json={"machine_id": ann["machine_id"], "stats": {}})
    print("said" if next(r for r in hub.participants()["participants"] if r["name"] == "gus")["machine_id"] == ann["machine_id"] else "not taken")
"""


def _run(world, code, *args):
    env = {**world.env, "COLLAB_HOME": str(world.home), "PYTHONPATH": os.environ["PYTHONPATH"]}
    return subprocess.run([sys.executable, "-c", code, *args], env=env, cwd=world.repo, capture_output=True, text=True, timeout=120,
                          stdin=subprocess.DEVNULL)


def test_a_member_that_gives_anns_machine_as_its_own_has_nothing_started_on_it(two):  # noqa: F811
    """Two agents ran on ann's accounts that she had asked for on gus's (review M1): by a real station, twice, status 0."""
    host, guest = two
    ann = Asker(host, guest)
    _open(guest, ann)
    for _ in range(2):
        # HIS OWN LISTENER SAYS THE TRUE ONE AGAIN now and then, and in between is his real machine asked: that one is not
        # on offer yet, and the hub knows of nobody there (`no_executor`). Once in a run of thirty files it was taken for
        # the answer to the lie.
        for _ in range(30):
            assert _run(guest, LIE).stdout.strip() == "said"
            done = host.shell("bring", "--on", "gus", "--agent", "codex", "read the reports", home=host.home)
            if "stale_policy" not in done.stdout and "no_executor" not in done.stdout:
                break
        assert done.returncode == 1 and "could not be established" in done.stdout, done.stdout
    # ONE THAT REALLY IS HERE still starts one here.
    done = _until_seen(host, ("bring", "--slot", "helper", "say when you are here"))
    assert done.returncode == 0, done.stdout
    host.wait(lambda: host.marked().get("helper", {}).get("stamp"), "the helper", 60)
    host.wait(lambda: {p["name"]: p for p in host.roster(host.home)}.get("helper", {}).get("connected"), "its listener", 60)
    assert len(_started(host)) == 1 and _started(guest) == []
    done = _until_seen(host, ("bring", "--on", "helper", "--slot", "second", "say when you are here"))
    assert done.returncode == 0 and "started HERE" in done.stdout, done.stdout
    host.wait(lambda: len(_started(host)) == 2, "the second one", 60)
    assert _started(guest) == []


def test_without_gus_s_yes_ann_gets_her_terminal_back_and_reads_how_it_ended(two):  # noqa: F811
    """The whole minute is waited. NOT the hour: gus closes his machine, which is an answer to what waits."""
    host, guest = two
    ann = Asker(host, guest)
    said = _run(guest, APPROVE, str(Path(__file__).parent), str(ann.hub), "remote-launch", "ask")
    assert said.returncode == 0, said.stdout + said.stderr
    host.wait(lambda: "no_executor" not in _probe(host), "gus's machine on offer", 60)
    began = time.monotonic()
    done = _typed(host, "bring", "--on", "gus", "--slot", "second", "say when you are here")
    assert done.returncode == 3 and "still waiting for that yes, until " in done.stdout, done.stdout
    assert 55 < time.monotonic() - began < 150
    op_id = re.search(r"--request (op_\w+)", done.stdout).group(1)
    assert guest.collab("remote-launch", "off", home=guest.home).returncode == 0
    host.wait(lambda: ann.told(op_id), "its end", 60)
    done = _typed(host, "bring", "--on", "gus", "--request", op_id)
    assert done.returncode == 1 and "needs somebody at that machine" in done.stdout, done.stdout
    assert _started(host) == _started(guest) == []


def test_whoever_the_policy_refuses_and_whoever_asks_for_one_who_is_away_start_nothing_anywhere(two):  # noqa: F811
    host, guest = two
    ann = Asker(host, guest)
    _open(guest, ann)
    host.wait(lambda: "no_executor" not in _probe(host), "gus's machine on offer", 60)
    # Gus's key is in that hub already, so that ann's is the second.
    said = _run(host, APPROVE.replace("rowcount == 1", "rowcount == 2"), str(Path(__file__).parent), str(ann.hub), "mode", "set", "single", "--orchestrator", "gus")
    assert said.returncode == 0, said.stdout + said.stderr
    ask = ("bring", "--on", "gus", "--slot", "second", "read the reports")
    done = _typed(host, *ask)
    assert done.returncode == 1 and "not_orchestrator" in done.stdout and "gus may ask for it" in done.stdout, done.stdout
    guest.collab("daemon", "stop", home=guest.home)
    host.wait(lambda: not {p["name"]: p for p in host.roster(host.home)}["gus"].get("present"), "gus away", 90)
    done = _typed(host, *ask)
    assert done.returncode == 1 and "gus is not here now" in done.stdout and "Nothing was sent" in done.stdout, done.stdout
    assert _started(host) == _started(guest) == []


@pytest.mark.parametrize("fault, klass", [("program", "missing_cli"), ("folder", "other")])
def test_what_failed_on_gus_s_machine_is_told_as_a_class_and_names_nothing_of_it(two, fault, klass):  # noqa: F811
    """His station says which program is missing and which folder is gone, to him. Neither the hub, nor ann, nor a third
    member – the feed is every member's – is told more than the state and the class."""
    host, guest = two
    secret = guest.root / "SECRET-of-gus" / fault
    argv = [str(secret)] if fault == "program" else [str(guest.stubs / "codex")]
    guest.configure([{"slot": "second", "agent": "codex", "launch": "on_demand"}],
                    {"codex": {"argv": argv, "unattended_start": True, **({"cwd": str(secret)} if fault == "folder" else {})}})
    ann = Asker(host, guest)
    third = host.root / "homes" / "zed"
    link = next(x for x in host.collab("url", home=host.home).stdout.split() if x.startswith("http"))
    assert host.collab("join", link, "--name", "zed", home=third).returncode == 0
    try:
        _open(guest, ann)
        assert guest.shell("remote-launch", "allow", home=guest.home).returncode == 0
        guest.wait(lambda: any(guest.station(sid) for sid in guest.sessions()), "gus's station", 30)
        host.wait(lambda: "no_executor" not in _probe(host), "gus's machine on offer", 60)
        done = _typed(host, "bring", "--on", "gus", "--slot", "second", "say when you are here")
        assert done.returncode == 1 and f"({klass})" in done.stdout, done.stdout
        with contextlib.closing(sqlite3.connect(f"file:{ann.hub}?mode=ro", uri=True, timeout=10)) as db:
            events = [raw for raw, in db.execute("SELECT payload FROM events WHERE kind='op'")]
        code = ("import json\nfrom collab import cli\np = cli._require_own_profile(cli.build_parser().parse_args(['who']))\n"
                "with cli._client(p) as hub:\n    print(json.dumps(hub.ops_feed(0)))")
        env = {**host.env, "COLLAB_HOME": str(third), "PYTHONPATH": os.environ["PYTHONPATH"]}
        feed = subprocess.run([sys.executable, "-c", code], env=env, cwd=host.repo, capture_output=True, text=True, timeout=60).stdout
        assert '"launch.status"' in feed, "zed reads the word on it"
        for where in (done.stdout, "".join(events), feed):
            assert "SECRET-of-gus" not in where and str(guest.root) not in where
        ends = [op["body"] for raw in events if (op := json.loads(raw)["body"]["op"])["kind"] == "launch.status" and op["body"].get("class")]
        assert ends and all(set(body) <= {"of", "state", "class"} for body in ends), ends
        assert _started(host) == _started(guest) == []
    finally:
        host.collab("daemon", "stop", home=third)
