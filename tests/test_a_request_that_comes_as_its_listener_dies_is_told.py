"""The listener notes what an event of a request means and records the event, two writes, and is killed between them (`Daemon._stream_once`).

RECORDED FIRST, THE REQUEST WAS TOLD TO NOBODY: the event does not come again, nothing reads a request back from the inbox, and not even a further change by whoever
asked brought it back. As shipped, with no first pass, and in 2.5 as well. Noted first, the event comes again. THE OTHER FAULT TO LOOK FOR is one line too many, and
a feed that stands still over an event that cannot be noted.
"""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

import collab
from collab import wake
from collab.client import daemon as d, goal_trace, intake, intake_notices, thread_binding
from collab.client.hub_client import HubClient
from collab.client.inbox import Inbox
from collab.protocol import KIND_OP, Envelope
from whole_daemon import World as Whole, until
from whole_lines import written

SRC, FLOOR = str(Path(collab.__file__).resolve().parents[1]), str(Path(__file__).resolve().parent / "crash_floor")

#: Read by the listener's Python alone, and nothing of the product is another for it but two things: once the file ARMED is there, it is ended by SIGKILL as the
#: SECOND of the two writes of the next event of a request begins, whichever that is; and its look once a minute is one in two seconds.
KILLS = """
import importlib.machinery as m, os, runpy, signal
load, first = m.SourceFileLoader.exec_module, []
def second(which):
    if first and first[0] != which and os.path.exists(os.environ["ARMED"]):
        os.unlink(os.environ["ARMED"])
        os.kill(os.getpid(), signal.SIGKILL)
def of_a_request(op):
    return isinstance(op, dict) and str(op.get("kind", "")).startswith("intake.")
def exec_module(self, module):
    load(self, module)
    if module.__name__ == "collab.client.daemon":
        module.INTAKE_EVERY = 2.0
    if module.__name__ == "collab.client.inbox":
        record = module.Inbox.record
        def records(box, env, **k):
            asked = of_a_request(env.body.get("op") if isinstance(env.body, dict) else None)
            if asked:
                second("record")
            done = record(box, env, **k)
            first[:] = ["record"] if asked and not first else []
            return done
        module.Inbox.record = records
    if module.__name__ == "collab.client.intake_notices":
        note = module.note_event
        def notes(profile, op, *a):
            if of_a_request(op):
                second("note")
            done = note(profile, op, *a)
            first[:] = ["note"] if of_a_request(op) and not first else []
            return done
        module.note_event = notes
m.SourceFileLoader.exec_module = exec_module
runpy.run_path(os.path.join(os.environ["FLOOR"], "sitecustomize.py"))
"""


class Machine(Whole):
    """ann asks; hal's listener is a process of its own, with a stand-in for his agent's pane."""

    def __init__(self, live, tmp_path):
        self.live, self.store, self.people, self.tmp, self.listener = live, live["store"], {}, tmp_path, None
        self.store.set_policy("shared", set_by="test")
        self.ann, self.hal = self.member("ann", tmp_path / "ann"), self.member("hal", tmp_path / "hal")
        self.pane = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"])
        self.own, self.armed, self.hook, self.said = tmp_path / "own", tmp_path / "armed", tmp_path / "hook", tmp_path / "said"
        self.own.mkdir()
        self.hook.mkdir()
        (self.hook / "sitecustomize.py").write_text(KILLS)
        (self.own / "config.json").write_text(json.dumps({"worker_auto_start": False, "proxy": "off"}))
        adapter = tmp_path / "pane" / "collab"
        adapter.parent.mkdir()
        adapter.write_text(f"#!{sys.executable}\nimport json, sys\nopen({str(self.said)!r}, 'a').write(json.dumps(sys.stdin.read()) + chr(10))\n")
        adapter.chmod(0o700)
        root = d.DaemonPaths(self.hal.dir).root
        root.mkdir(parents=True, exist_ok=True)
        wake.write_config(root, wake.WakeConfig(settle=0, min_gap=0, delivery="full", command=[
            str(adapter), "wake", "deliver", "--to", "tmux", "--target", "%3", "--expect-pid", str(self.pane.pid), "--expect-command", "python3"]))
        assert thread_binding.bind_from_wake(self.hal)

    def starts(self):
        env = {"PATH": "/usr/bin:/bin", "HOME": str(self.own), "LANG": "C.UTF-8", "PYTHONPATH": os.pathsep.join([str(self.hook), FLOOR, SRC]), "FLOOR": FLOOR,
               "ARMED": str(self.armed), "COLLAB_HOME": str(self.hal.home), "COLLAB_CONFIG": str(self.own / "config.json"),
               "COLLAB_STATE_DIR": str(self.own / "state"), "COLLAB_PEERS_DIR": str(self.tmp / "peers"), "COLLAB_NO_WORKER": "1", "COLLAB_NO_TUNNEL": "1"}
        status = Path(self.hal.dir) / "status.json"
        status.unlink(missing_ok=True)
        with (self.own / "log").open("a") as log:
            self.listener = subprocess.Popen([sys.executable, "-m", "collab.daemon_main", "s_test"], env=env, cwd=self.own, stdout=log, stderr=log,
                                             stdin=subprocess.DEVNULL, start_new_session=True)
        until(lambda: status.exists() and '"live"' in status.read_text(), "the listener live", 60)

    def ends(self):
        if self.listener is not None and self.listener.poll() is None:
            self.listener.terminate()
            try:
                self.listener.wait(20)
            except subprocess.TimeoutExpired:
                self.listener.kill()
                self.listener.wait()

    def lines(self, needle):
        return [line for line in map(json.loads, written(self.said).splitlines()) if needle in line]

    def close(self):
        self.ends()
        self.pane.kill()
        self.pane.wait()


@pytest.fixture
def machine(live_server, monkeypatch, tmp_path):
    for limiter in live_server["app"].state.operation_budgets.values():
        monkeypatch.setattr(limiter, "allow", lambda key: True)
    made = Machine(live_server, tmp_path)
    yield made
    made.close()


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="the point of the kill is set by a file that Python reads as it starts")
@pytest.mark.parametrize("what", ["a new request", "a change of one that is a goal"])
def test_its_agent_is_told_at_the_next_start_and_once(machine, what):
    """THE LISTENER IS THE REAL ONE, ended by SIGKILL from within at that point. A change of a request that is still open was told before too: the hub is asked of
    those once a minute, and of one that is over it is not."""
    hal, needle = machine.people["hal"].id, "Take it with" if what == "a new request" else "changed the request you handle"
    machine.starts()
    if what != "a new request":
        made = intake.create(machine.ann, "please", to=hal)["id"]
        until(lambda: machine.lines("Take it with"), "the request told", 60)
        ref, brief = {"id": made, "revision": 1}, {"objective": "o", "acceptance": ["c"]}
        intake.claim(machine.hal, made)
        machine.op("hal", "intake.ready", {"intake": ref, **brief})
        machine.op("hal", "goal.set", brief, intake=ref, target={"participant": hal})
        until(lambda: intake.known(machine.hal)[made].get("state") == "committed", "the goal known here", 60)
    machine.armed.write_text("")
    made = intake.create(machine.ann, "please", to=hal)["id"] if what == "a new request" else intake.change(machine.ann, made, "please, another thing")["id"]
    assert machine.listener.wait(30) == -signal.SIGKILL and not machine.armed.exists() and machine.lines(needle) == []
    machine.starts()
    until(lambda: machine.lines(needle), "its agent told", 60)
    machine.ends()
    machine.starts()                                        # and once more, with everything known
    time.sleep(6)
    [line] = machine.lines(needle)
    assert made in line


def test_an_event_that_cannot_be_noted_does_not_hold_up_the_feed(live_server, tmp_path, monkeypatch):
    """OUT OF THE WHOLE OF `_note_intake`, whatever it comes to hold: the trace stands in front of the guard inside it. Raised into the feed, the event was not
    recorded, came again for ever, and nothing behind it arrived."""
    world = Whole.__new__(Whole)
    world.live, world.store, world.people = live_server, live_server["store"], {}
    world.store.set_policy("shared", set_by="test")
    ann, hal = world.member("ann", tmp_path / "ann"), world.member("hal", tmp_path / "hal")
    raised = []

    def breaks(*_a, **_k):
        raised.append(1)
        raise RuntimeError("nobody thought of this")
    monkeypatch.setattr(goal_trace, "intake_event", breaks)

    def meanwhile(daemons):
        box = daemons["hal"].inbox
        for n in range(2):
            made = intake.create(ann, f"please {n}", to=world.people["hal"].id)["id"]
            until(lambda: any(made in json.dumps(env.body) for env in box.after(0, 500, only=KIND_OP)), "the event recorded")
        with HubClient(world.live["base"], "ann-token") as hub:
            hub.send(Envelope(kind="chat", sender="ann", sender_id=world.people["ann"].id, text="and a word behind it"))
        until(lambda: any(env.text == "and a word behind it" for env in box.after(0, 500)), "what came behind it")
        assert daemons["hal"].failures == 0
    world.run_all([hal], meanwhile)
    assert len(raised) == 2, "once for each, and not again and again"


def test_a_request_that_a_repair_recorded_first_is_told_by_a_listener_that_runs(live_server, tmp_path, monkeypatch):
    """The listener finds the event in its inbox already, as it did where `collab recv --repair` was quicker than the feed. NOTED ALL THE SAME. Asked only of an
    event that the inbox does not have yet, the request was told to nobody. THE EVENT IS RECORDED HERE BY HAND, as the repair of an older collab
    did it, 2.5 or an early 3.0: this one's takes nothing past the listener's place (`test_a_repair_stops_at_the_listeners_place.py`), and one that ran before
    the update may have left this state behind."""
    world = Whole.__new__(Whole)
    world.live, world.store, world.people = live_server, live_server["store"], {}
    world.store.set_policy("shared", set_by="test")
    ann, hal = world.member("ann", tmp_path / "ann"), world.member("hal", tmp_path / "hal")
    read, repaired = d.Envelope.from_dict, []

    def reads(data):
        env = read(data)
        if env.kind == KIND_OP and not repaired:            # it has come from the hub, and nothing is done with it yet
            box = Inbox(hal.dir)
            repaired.append(box.record(env, repaired=True))
            box.close()
        return env
    monkeypatch.setattr(d, "Envelope", SimpleNamespace(from_dict=reads))

    def meanwhile(_daemons):
        made = intake.create(ann, "please", to=world.people["hal"].id)["id"]
        until(lambda: made in intake.known(hal), "the request known here")
    world.run_all([hal], meanwhile)
    assert repaired == [True]


@pytest.mark.parametrize("meanwhile", ["nothing", "settled", "asked about", "a goal again"])
def test_a_change_whose_event_comes_again_makes_no_second_line(live_server, tmp_path, meanwhile):
    """Noted, told, and the listener killed before it was recorded; its agent goes on with the request, and the event comes again. For a moment «refining» stands
    here once more. The next look puts there what the hub says, and says nothing."""
    world = Whole.__new__(Whole)
    world.live, world.store, world.people = live_server, live_server["store"], {}
    world.store.set_policy("shared", set_by="test")
    ann, hal = world.member("ann", tmp_path / "ann"), world.member("hal", tmp_path / "hal")
    made, seen = intake.create(ann, "please", to=world.people["hal"].id)["id"], []

    def look():
        with HubClient(world.live["base"], "hal-token") as hub:
            due = intake_notices.pass_once(hal, hub, {})
        for intake_id, key, _ in due:
            intake_notices.mark(hal, intake_id, key)
        seen.extend(key for _, key, _ in due)

    def arrives(body):
        intake_notices.note_event(hal, {"kind": "intake.create", "body": {"id": made, **body}}, world.people["ann"].id, world.people["hal"].id)
    for _ in range(2):                                      # a new one, and the same event once more
        arrives({})
        look()
    assert seen == ["new:1"]
    intake.claim(hal, made)
    intake.change(ann, made, "please, another thing")
    change = {"supersedes": {"id": made, "revision": 1}}
    arrives(change)
    look()
    assert seen == ["new:1", "changed:2"]
    if meanwhile == "asked about":
        intake.ask(hal, made, "which one?")
    elif meanwhile != "nothing":
        intake.ready(hal, made, "mine", ["c"])
    if meanwhile == "a goal again":
        world.op("hal", "goal.set", {"objective": "mine", "acceptance": ["c"]}, intake={"id": made, "revision": 2}, target={"participant": world.people["hal"].id})
    arrives(change)
    assert intake.known(hal)[made]["state"] == "refining"
    look()
    assert seen == ["new:1", "changed:2"]
    assert intake.known(hal)[made]["state"] == {"nothing": "refining", "settled": "ready", "asked about": "awaiting_clarification", "a goal again": "committed"}[meanwhile]
