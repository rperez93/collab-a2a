"""What `collab kill` and `collab remote-launch off` do with this machine's station. (S2.6)

It was in no command's reach: begun by `allow`, it ran on after the session's hub and listener until the machine
stopped, and nothing named it. It ends with them now, unless an agent it started still runs. That agent is a person's
to close, so the station stays with it, the line says which one it is, and what is said to end it is run here.

The first three are real throughout but for the agents' own programs: hub, listeners, station and a private tmux.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import threading
from types import SimpleNamespace

import pytest

from collab import peers, remote_launch_cli
from collab.client import station as station_mod
from collab.client import station_end, station_forward, station_ipc
from collab.client.exclusive import decode, stamp_for
from collab.client.station_ipc import StationClient, StationRefused
from test_an_agent_that_starts_collab_appears_once import _world
from test_station_local_control import stations  # noqa: F401 – a fixture
from test_the_station_launches_once import _execute, _launch, station  # noqa: F401 – a fixture

in_tmux = pytest.mark.skipif(not shutil.which("tmux") or not shutil.which("git"), reason="needs tmux and git")


@pytest.fixture
def machine(tmp_path_factory):
    world = _world(tmp_path_factory, "station-end", [{"slot": "builder", "agent": "codex"}])
    try:
        yield world
    finally:
        left = world.teardown()
        assert not left, f"processes outlived the test: {left}"


def _hosted(world):
    """A session hosted by a person, with no agent; its id and how to join it."""
    done = world.shell("host", "--name", "ann")
    assert done.returncode == 0, done.stdout
    link = re.search(r"collab join (http\S+)", done.stdout)
    assert link, done.stdout
    return next(p.name for p in (world.person() / "sessions").glob("s_*")), link[1].strip("'\"")


def _opened(machine, sid):
    """Its station, begun as `allow` begins it: by a command typed in the terminal."""
    begin = machine.root / "begin.py"
    begin.write_text("import sys\nfrom collab.remote_launch_cli import _station\nprint(repr(_station(sys.argv[1])))\n")
    said = machine.root / "begun"
    machine.type(machine._cmd, f"{sys.executable} {begin} {sid} > {said} 2>&1")
    machine.wait(lambda: said.exists() and said.read_text().strip(), "the station begun", 30)
    assert said.read_text().strip() == "''" and len(machine.running("station_main")) == 1


@in_tmux
def test_a_station_begun_for_others_and_with_no_agent_is_gone_after_kill(machine):
    sid, _ = _hosted(machine)
    _opened(machine, sid)
    done = machine.shell("kill", home=machine.person())
    assert done.returncode == 0 and "the station that started agents here is ended too" in done.stdout, done.stdout
    machine.wait(lambda: not machine.running("station_main") and not machine.running("hub_main"), "both gone", 20)
    assert "a station still runs" not in machine.shell("sessions", home=machine.person()).stdout


@in_tmux
def test_a_guests_kill_says_for_whom_the_station_goes_on_and_the_hosts_ends_it(machine):
    """The rule itself is asked below, without a hub; here, that a guest's `kill` asks it at all."""
    sid, link = _hosted(machine)
    ann, bob = machine.person(), machine.root / "bob" / ".collab"
    _opened(machine, sid)
    joined = machine.shell("join", link, "--name", "bob", home=bob)
    assert joined.returncode == 0, joined.stdout
    left = machine.shell("kill", home=bob)
    assert left.returncode == 0 and "you are a guest here" in left.stdout, left.stdout
    assert 'the station that starts agents here goes on for "ann"' in left.stdout, left.stdout
    assert len(machine.running("station_main")) == 1
    done = machine.shell("kill", home=ann)
    assert done.returncode == 0 and "is ended too" in done.stdout, done.stdout
    machine.wait(lambda: not machine.running("station_main"), "the station gone", 20)


@in_tmux
def test_a_station_with_an_agent_stays_and_what_the_line_says_ends_it(machine):
    """`kill` closes nobody's agent. The way out it names is taken word for word, from a folder that knows nothing."""
    machine.type("main:0", "collab")
    machine.wait(lambda: "nothing has started" in machine.screen(), "the preview", 30)
    machine.tmux("send-keys", "-t", "main:0", "Enter")
    machine.wait(lambda: (m := machine.marked().get("builder")) and m["stamp"], "the agent's window", 150)
    sid = machine.sessions()[0]
    machine.wait(lambda: [s for s in machine.station(sid).get("slots", []) if s["state"] == "joined"], "the agent joined", 60)
    pane = machine.marked()["builder"]
    (began,) = machine.running("station_main")
    done = machine.shell("kill", home=machine.person())
    assert done.returncode == 0, done.stdout
    assert "an agent that this machine's station started still runs" in done.stdout and "builder" in done.stdout, done.stdout
    assert f"close its pane, then `collab kill {sid}` ends the station" in done.stdout
    assert machine.running("station_main") == [began] and machine.marked()["builder"]["stamp"] == pane["stamp"]
    # Again, and it still closes nobody.
    assert "still runs" in machine.shell("kill", sid, home=machine.root / "elsewhere" / ".collab").stdout
    assert machine.running("station_main") == [began] and "builder" in machine.marked()

    machine.tmux("kill-pane", "-t", pane["pane"])
    listed = machine.shell("sessions", home=machine.person()).stdout
    assert f"a station still runs for {sid}" in listed and f"collab kill {sid}" in listed, listed
    machine.wait(lambda: not decode(pane["stamp"]).alive(), "the agent gone", 20)
    last = machine.shell("kill", sid, home=machine.root / "elsewhere" / ".collab")
    assert last.returncode == 0 and "is ended too" in last.stdout, last.stdout
    machine.wait(lambda: not machine.running("station_main") and not machine.running("daemon_main"),
                 "the station and its agent's listener gone", 20)


def test_a_launch_that_has_begun_keeps_the_station_and_one_that_comes_after_is_not_taken(station, monkeypatch):  # noqa: F811
    """Asked first and ended after, a launch in between would have opened its window with no station to hold it."""
    gate, real = threading.Event(), station_mod._enrol
    monkeypatch.setattr(station_mod, "_enrol", lambda *a, **k: gate.wait(10) and real(*a, **k))
    first = _launch({"slot": "builder"})
    _execute(station, first, wait=False)
    assert [a["slot"] for a in station.handle({"op": "end_unused"})["agents"]] == ["builder"]
    gate.set()
    assert _execute(station, first)["state"] == "joined"
    assert station.handle({"op": "end_unused"})["state"] == "live" and not station._stopping.is_set()
    station.fake.stop_children()
    assert station.handle({"op": "end_unused"}) == {"state": "stopping", "agents": [], "unseen": [], "unread": False}
    assert station.fake.closed == [], "it closes no window"
    with pytest.raises(StationRefused) as refused:
        _execute(station, _launch({"slot": "builder"}), wait=False)
    assert refused.value.kind == "stopping" and len(station.fake.opened) == 1


@pytest.mark.parametrize("readable", [True, False])
def test_a_journal_that_cannot_be_read_is_not_taken_for_one_with_nothing_cut_short(station, monkeypatch, readable):  # noqa: F811
    """With a full or damaged disk the listener of an agent that may be running was stopped: it heard nothing any more,
    and nobody was told."""
    stopped = []
    monkeypatch.setattr(station_mod, "stop_orphan_listeners", lambda st, slots=None: stopped.append(slots) or ([], []))
    monkeypatch.setattr(station.slots, "all", lambda: {"builder": {}, "gone": {}})
    cut_short = SimpleNamespace(op_id="op_1", receipt={"slot": "builder"})

    def uncertain():
        if not readable:
            raise sqlite3.DatabaseError("database disk image is malformed")
        return [cut_short]
    monkeypatch.setattr(station.journal, "uncertain", uncertain)
    monkeypatch.setattr(station_mod, "reconcile_uncertain", lambda st: st.journal.uncertain() and [])
    reply = station.handle({"op": "end_unused", "listeners": True})
    station._stop_what_is_gone()
    assert (reply["unseen"], reply["unread"]) == ((["builder"], False) if readable else ([], True))
    assert stopped == ([{"gone"}] if readable else [])


@pytest.mark.parametrize("reply, waits, state, words", [
    ({"unread": True}, 5.0, "ended", "no listener was stopped"),
    ({"unseen": ["builder"]}, 5.0, "ended", '"builder"'),
    ({}, 0.0, "ending", "is ending: it still stops the listeners")])
def test_what_is_said_of_the_end_is_what_is_known_of_it(stations, monkeypatch, reply, waits, state, words):  # noqa: F811
    stamp = _begun(stations, "s_said")

    class Told:
        def end_unused(self, **fields):
            if waits:
                os.kill(stamp.pid, signal.SIGTERM)
            return {"state": "stopping", "agents": [], **reply}
    monkeypatch.setattr(StationClient, "connect", classmethod(lambda cls, sid: Told()))
    monkeypatch.setattr(station_end, "GONE_WAIT", waits)
    said = station_end.end("s_said")
    assert said.state == state and words in f"{said.line} {said.how}" and "did not answer" not in said.line


def test_a_request_that_reaches_a_station_as_it_ends_waits_for_the_next_one(monkeypatch):
    """Reported as failed, a launch nobody had refused was lost."""
    def ending(*args, **fields):
        raise StationRefused("the station is ending; ask again", "stopping")
    monkeypatch.setattr(StationClient, "connect", classmethod(lambda cls, sid: object()))
    monkeypatch.setattr(station_forward, "execute", ending)
    monkeypatch.setattr(station_forward, "session_policy", lambda profile: {"legacy": True})
    monkeypatch.setattr(station_forward, "_report", lambda *a, **k: pytest.fail("it was reported"))
    assert station_forward.hand_over(SimpleNamespace(session_id="s_x"), {"op_id": "op_1", "kind": "launch.request"}, "p") is None


def _begun(started, sid):
    started.append(sid)
    StationClient.ensure(sid)
    return decode(station_ipc.read_record(sid)["stamp"])


def test_a_guest_who_leaves_ends_it_only_where_nobody_else_here_is_in_the_session(stations, tmp_path):  # noqa: F811
    """Two of one session on a machine share its station: the first to leave took it from the other."""
    stamp = _begun(stations, "s_shared")
    peers.announce(session_id="s_shared", name="bob", role="guest", url="http://127.0.0.1:1", repo="", home=str(tmp_path / "bob"))
    kept = station_end.end("s_shared", home=str(tmp_path / "ann"), asked=False)
    assert kept.state == "others" and '"bob"' in kept.line and stamp.alive() and station_end.orphans() == []
    peers.withdraw("s_shared", os.getpid())
    assert [sid for sid, _ in station_end.orphans()] == ["s_shared"]
    assert station_end.end("s_shared", home=str(tmp_path / "ann"), asked=False).state == "ended" and not stamp.alive()
    assert station_end.end("s_shared") is None and station_end.orphans() == []


def test_an_agent_that_took_its_slot_itself_does_not_keep_it(stations):  # noqa: F811
    """The station did not start that one, and ending the station leaves it be."""
    stamp = _begun(stations, "s_adopted")
    child = subprocess.Popen(["sleep", "60"])
    try:
        StationClient.connect("s_adopted").adopt("builder", "p_me", stamp_for(child.pid).encode(), name="codex-1")
        assert station_end.end("s_adopted").state == "ended" and not stamp.alive() and child.poll() is None
    finally:
        child.kill()
        child.wait()


def test_one_that_does_not_answer_is_said_to_run_still(stations, monkeypatch):  # noqa: F811
    stamp = _begun(stations, "s_stuck")
    monkeypatch.setattr(StationClient, "connect", classmethod(
        lambda cls, sid: (_ for _ in ()).throw(station_ipc.StationNotRunning(sid))))
    said = station_end.end("s_stuck")
    assert said.state == "stuck" and str(stamp.pid) in said.line and "collab kill s_stuck" in said.how and stamp.alive()


@pytest.mark.parametrize("state, ends", [("joined", False), ("exited", True)])
def test_an_older_collabs_station_is_asked_before_the_stop_that_would_close_its_agents(stations, monkeypatch, state, ends):  # noqa: F811
    """It knows no `end_unused`, and its `stop` closes every agent it started."""
    stamp, stopped = _begun(stations, "s_older"), []

    class Older:
        def end_unused(self, **fields):
            raise StationRefused("unknown request 'end_unused'", "unknown_op")

        def status(self):
            return {"slots": [{"slot": "builder", "name": "codex-1", "started_by": "station", "state": state}]}

        def stop(self):
            stopped.append(True)
            os.kill(stamp.pid, signal.SIGTERM)
    monkeypatch.setattr(StationClient, "connect", classmethod(lambda cls, sid: Older()))
    said = station_end.end("s_older")
    assert (said.state, bool(stopped), stamp.alive()) == (("ended", True, False) if ends else ("agents", False, True))


def test_turning_it_off_ends_the_station_it_began(stations, monkeypatch, capsys):  # noqa: F811
    """And says so, in the words and in the JSON; with no station there is nothing to say of one."""
    stamp = _begun(stations, "s_off")
    monkeypatch.setattr("collab.cli._client", lambda profile: (_ for _ in ()).throw(OSError("no hub")))
    me = SimpleNamespace(session_id="s_off", participant_id="p_me", home="", dir="/nonexistent")
    args = SimpleNamespace(action="off", op=None, json=True)
    assert remote_launch_cli.run(args, me) == 0
    said = json.loads(capsys.readouterr().out)
    assert said["station"] == "ended" and "ended too" in said["detail"] and not stamp.alive()
    assert remote_launch_cli.run(args, me) == 0 and "station" not in json.loads(capsys.readouterr().out)
