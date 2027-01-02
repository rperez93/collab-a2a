"""A message has been recorded, and its listener is killed before the bell has it, or something raises between the two (`Waker.begin`, `Daemon._stream_once`).

NOBODY RANG FOR IT, at no later start; the next message's bell said «1 new event», and `collab recv --notice`, which that bell names, showed the new one alone. As
shipped, and in 2.5 as well. THE OTHER FAULTS TO LOOK FOR: a bell for what is old, for what has been rung for, or for what somebody else has answered.
"""
from __future__ import annotations

import json
import os
import random
import signal
import subprocess
import sys
import time

import pytest

from collab import wake, worker
from collab.client import daemon as d
from collab.client.hub_client import HubClient
from collab.client.inbox import Inbox
from collab.protocol import Envelope
from test_a_request_that_comes_as_its_listener_dies_is_told import FLOOR, SRC, Machine, machine  # noqa: F401 – `machine` is a fixture
from whole_daemon import World as Whole, until

#: As in the file it comes from: read by the listener's Python alone. Ended by SIGKILL as the next message is in the inbox, while ARMED is there.
KILLS = """
import importlib.machinery as m, os, runpy, signal
load = m.SourceFileLoader.exec_module
def exec_module(self, module):
    load(self, module)
    if module.__name__ == "collab.client.inbox":
        record = module.Inbox.record
        def records(box, env, **k):
            done = record(box, env, **k)
            if done and env.kind == "chat" and os.path.exists(os.environ["ARMED"]):
                os.unlink(os.environ["ARMED"])
                os.kill(os.getpid(), signal.SIGKILL)
            return done
        module.Inbox.record = records
m.SourceFileLoader.exec_module = exec_module
runpy.run_path(os.path.join(os.environ["FLOOR"], "sitecustomize.py"))
"""


def _says(machine, text):  # noqa: F811
    with HubClient(machine.live["base"], "ann-token") as hub:
        hub.send(Envelope(kind="chat", sender="ann", sender_id=machine.people["ann"].id, text=text, to="hal", to_id=machine.people["hal"].id))


def _recv(machine, *flags):  # noqa: F811
    """`collab recv`, as hal's agent types it."""
    env = {"PATH": "/usr/bin:/bin", "HOME": str(machine.own), "LANG": "C.UTF-8", "PYTHONPATH": os.pathsep.join([FLOOR, SRC]), "COLLAB_HOME": str(machine.hal.home),
           "COLLAB_CONFIG": str(machine.own / "config.json"), "COLLAB_STATE_DIR": str(machine.own / "state"), "COLLAB_PEERS_DIR": str(machine.tmp / "peers"),
           "COLLAB_NO_WORKER": "1", "COLLAB_SESSION": "s_test"}
    code = f"import sys; from collab.cli import main; sys.argv = ['collab', 'recv', *{list(flags)!r}]; sys.exit(main())"
    done = subprocess.run([sys.executable, "-c", code], env=env, cwd=machine.own, capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    return done.stdout


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="the point of the kill is set by a file that Python reads as it starts")
@pytest.mark.parametrize("delivery", ["notice", "full"])
def test_it_is_rung_for_at_the_next_start_and_once(machine, delivery):  # noqa: F811
    """THE LISTENER IS THE REAL ONE, ended by SIGKILL from within. Told by its number and shown by the command that the bell names, or handed whole."""
    (machine.hook / "sitecustomize.py").write_text(KILLS)
    root = d.DaemonPaths(machine.hal.dir).root
    config = wake.read_config(root)
    config.delivery = delivery
    wake.write_config(root, config)
    bell = "new event(s)" if delivery == "notice" else "the FIRST word"
    machine.starts()
    machine.armed.write_text("")
    _says(machine, "the FIRST word")
    assert machine.listener.wait(30) == -signal.SIGKILL and machine.lines(bell) == []
    machine.starts()
    until(lambda: machine.lines(bell), "the bell", 60)
    machine.ends()
    machine.starts()                                        # and once more, with nothing new
    time.sleep(4)
    assert len(machine.lines(bell)) == 1
    if delivery == "notice":
        assert "the FIRST word" in _recv(machine, "--notice")


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="the point of the kill is set by a file that Python reads as it starts")
def test_one_rung_for_and_not_read_and_one_that_was_never_rung_for_are_both_shown(machine):  # noqa: F811
    """Two mends in one place. The first stands in the record of its bell, the second in no record at all: its listener was killed. The bell of the next start
    has to name both. ITS TIME IS PUT BACK, in place of the half hour after which a second bell may ring."""
    (machine.hook / "sitecustomize.py").write_text(KILLS)
    root = d.DaemonPaths(machine.hal.dir).root
    config, record = wake.read_config(root), root / "attention.json"
    config.delivery = "notice"
    wake.write_config(root, config)
    machine.starts()
    _says(machine, "the FIRST word")
    until(lambda: machine.lines("new event(s)") and not json.loads(record.read_text())["expires_at"], "the first bell", 60)
    machine.armed.write_text("")
    _says(machine, "the SECOND word")
    assert machine.listener.wait(30) == -signal.SIGKILL
    rang = json.loads(record.read_text())
    record.write_text(json.dumps({**rang, "at": rang["at"] - 1_900, "since": rang["since"] - 1_900}))
    machine.starts()
    until(lambda: len(machine.lines("new event(s)")) == 2, "the second bell", 60)
    assert "and 1 from before that you have not read" in machine.lines("new event(s)")[1]
    shown = _recv(machine, "--notice")
    assert 0 < shown.index("the FIRST word") < shown.index("the SECOND word")


def test_a_bell_that_raises_costs_no_other_note(live_server, tmp_path, monkeypatch):
    """Its folder cannot be made, or is another user's. Behind all the others that cost nothing; in front of them it would have cost a goal's note, a question's."""
    world = Whole.__new__(Whole)
    world.live, world.store, world.people = live_server, live_server["store"], {}
    world.store.set_policy("shared", set_by="test")
    world.member("ann", tmp_path / "ann")
    hal, heard = world.member("hal", tmp_path / "hal"), []

    def raises(self, env, **more):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(wake.Waker, "note", raises)
    monkeypatch.setattr(d.Daemon, "_note_our_task", lambda self, env: heard.append(env.text))

    def meanwhile(_daemons):
        with HubClient(world.live["base"], "ann-token") as hub:
            for text in ("one", "two"):
                hub.send(Envelope(kind="chat", sender="ann", sender_id=world.people["ann"].id, text=text, to="hal", to_id=world.people["hal"].id))
        until(lambda: "two" in heard, "the note behind it")
        assert [text for text in heard if text in ("one", "two")] == ["one", "two"]
    world.run_all([hal], meanwhile)


def test_a_note_that_raises_costs_no_bell(live_server, tmp_path, monkeypatch):
    """THE LISTENER LIVES ON, so that no start finds it, nor is it the newest by then. The bell stood behind nine other notes."""
    world = Whole.__new__(Whole)
    world.live, world.store, world.people = live_server, live_server["store"], {}
    world.store.set_policy("shared", set_by="test")
    world.member("ann", tmp_path / "ann")
    hal = world.member("hal", tmp_path / "hal")
    root, raised = d.DaemonPaths(hal.dir).root, []
    root.mkdir(parents=True, exist_ok=True)
    wake.write_config(root, wake.WakeConfig(settle=3_600, command=["true"]))

    def raises(self, env):
        if env.text == "one" and not raised:
            raised.append(1)
            raise RuntimeError("nobody thought of this")
    monkeypatch.setattr(d.Daemon, "_note_our_task", raises)

    def says(text):
        with HubClient(world.live["base"], "ann-token") as hub:
            hub.send(Envelope(kind="chat", sender="ann", sender_id=world.people["ann"].id, text=text, to="hal", to_id=world.people["hal"].id))

    def meanwhile(daemons):
        waits = daemons["hal"].waker.pending
        says("one")
        until(lambda: raised, "the note that raises")
        says("two")
        until(lambda: waits.exists() and '"two"' in waits.read_text(), "the message behind it")
        lines = [json.loads(line) for line in waits.read_text().splitlines()]
        assert [line["text"] for line in lines] == ["one", "two"]
        until(lambda: daemons["hal"].waker.noted() == lines[1]["seq"], "the feed's own note of the highest number")
    world.run_all([hal], meanwhile)


# --- the look at a start ------------------------------------------------------------------------

class Home:
    """An inbox and its bell. `.comes(env)` is what the feed does with an event, up to the point of a kill; `.starts()` is the next listener's look."""

    def __init__(self, tmp_path, delivery="full", number=0):
        self.root, self.clock, self.worker = tmp_path, [1_790_000_000.0], (0, ())
        self.root.mkdir(exist_ok=True)
        wake.write_config(self.root, wake.WakeConfig(settle=0, min_gap=0, delivery=delivery, command=["true"]))
        self.inbox, self.told = Inbox(self.root), []
        self.waker = self._waker()
        if number is not None:
            assert self.waker._keep(number)

    def _waker(self):
        waker = wake.Waker(self.root, "s_test")
        waker.now = lambda: self.clock[0]
        return waker

    def comes(self, env, killed=""):
        self.inbox.record(env)
        if killed == "behind the record":
            return
        if killed == "behind the line":
            self.waker.note(env, own_name="hal")
        else:
            self.waker.arrived(env, own_name="hal")

    def starts(self):
        """Says whether it took something up."""
        self.waker = self._waker()
        newest, unread = self.inbox.newest_to_ring_for(own_id="p_hal", own_name="hal")
        return self.waker.begin(newest, unread=unread, handled=self.worker)

    def delivers(self, for_main=False):
        """What waits is handed over; its numbers."""
        self.clock[0] += 1
        batch = self.waker.take_for_main() if for_main else self.waker.take()
        seqs = [event["seq"] for event in batch.events() if not for_main or event["kind"] == "system"] if batch else []
        if batch:
            self.waker.succeeded(batch)
        self.told += seqs
        return seqs


@pytest.fixture
def home(tmp_path):
    made = Home(tmp_path / "session")
    yield made
    made.inbox.close()


def _message(seq, who="ann", **more):
    return Envelope(kind=more.pop("kind", "chat"), seq=seq, sender=who, sender_id=more.pop("sender_id", f"p_{who}"), to="hal", to_id="p_hal", text=f"word {seq}", **more)


def _alarm(seq, **more):
    return Envelope(kind="system", seq=seq, sender=more.pop("sender", "collab"), text="SECURITY", body={"event": "approval-security"}, **more)


def _waits(waker):
    return [event["seq"] for event in wake.Batch(waker.pending).events()] if waker.pending.exists() else []


def test_the_newest_that_the_bell_never_had_is_taken_up_and_no_other(home):
    home.inbox.record(_message(1))
    home.comes(_message(2))
    home.comes(_message(3), "behind the record")
    assert home.starts() and _waits(home.waker) == [2, 3] and home.waker.noted() == 3
    assert not home.starts() and _waits(home.waker) == [2, 3], "killed again right behind it"


@pytest.mark.parametrize("first", ["an alarm taken out of a batch with talk in it", "with the clock put back, twenty batches filed"])
@pytest.mark.parametrize("killed", ["", "behind the line"])
def test_what_was_handed_over_and_left_the_files_is_not_told_again(home, first, killed):
    """The two roads that ended the form before this one; and the same where the listener had been killed between the line and its number: the files know the
    message at the next start, and no more at the one after. [1, 1, 0, 0] it was told then."""
    alarm = first.startswith("an alarm")
    if alarm:
        home.comes(_message(1))
        home.comes(_alarm(2), killed)
    else:
        for seq in range(1, 22):
            home.clock[0] += 60
            home.comes(_message(seq))
            home.delivers()
        home.clock[0] -= 7_200
        home.comes(_message(22), killed)
    newest, told = 2 if alarm else 22, []
    for _ in range(4):
        home.starts()
        told.append(home.delivers(for_main=alarm).count(newest))
    assert told == [1, 0, 0, 0] and newest not in home.waker._numbers()


def test_where_the_number_cannot_be_written_nothing_is_told_twice(home, monkeypatch):
    """AND IT IS SAID HERE WHAT THAT COSTS: one that its listener was killed over is rung for by nobody then, as before there was any look."""
    home.comes(_message(1))
    with monkeypatch.context() as full:
        real = wake.private_text

        def writes(path, *a, **k):
            if "noted" in str(path):
                raise OSError(28, "No space left on device")
            return real(path, *a, **k)
        full.setattr(wake, "private_text", writes)
        home.comes(_alarm(2))
        assert _waits(home.waker) == [1, 2], "the line is written all the same"
        for _ in range(4):
            home.starts()
            home.delivers(for_main=True)
        assert home.told == [2]
        home.comes(_message(3), "behind the record")
        assert not home.starts() and 3 not in _waits(home.waker)
    assert home.starts() and 3 in _waits(home.waker), "and once it can be written, while it is still the newest"


@pytest.mark.parametrize("kept", [None, "", "x", "7.5", "-3"])
def test_a_start_that_finds_no_number_writes_one_and_rings_for_nothing(tmp_path, kept):
    """The first after an update. What an older collab had handed over stands in no file for certain."""
    home = Home(tmp_path / "session", number=None)
    home.inbox.record(_message(7))
    if kept is not None:
        home.waker.ensure()
        (home.waker.home / "noted").write_text(kept)
    assert not home.starts() and _waits(home.waker) == [] and home.waker.noted() == 7
    home.comes(_message(8), "behind the record")
    assert home.starts() and _waits(home.waker) == [8]
    home.inbox.close()


def test_in_an_empty_home_the_first_message_is_owed_like_any_other(tmp_path):
    home = Home(tmp_path / "session", number=None)
    assert not home.starts() and home.waker.noted() == 0
    home.comes(_message(1), "behind the record")
    assert home.starts()
    home.inbox.close()


def test_behind_a_host_that_was_put_back_the_old_one_is_not_rung_for_again(home):
    """A lower number comes after a higher one. The highest stands."""
    home.comes(_message(50))
    home.delivers()
    home.comes(_message(40))
    (home.waker.done / next(home.waker.done.glob("*.jsonl")).name).unlink()
    assert home.waker.noted() == 50 and not home.starts()


def test_an_inbox_that_was_begun_anew_rings_for_nothing_below_the_number(home):
    """Its files were lost and the bell's were not. In doubt there is no bell."""
    assert home.waker._keep(50)
    home.comes(_message(40), "behind the record")
    assert not home.starts() and _waits(home.waker) == []


@pytest.mark.parametrize("behind", ["presence", "activity"])
def test_whatever_stands_behind_it_hides_nothing(home, behind):
    """The last row of the inbox was asked, and a status line of the listener's own was that as a rule."""
    home.comes(_message(5), "behind the record")
    home.inbox.record(_message(6, "hal", kind=behind))
    home.inbox.record(_message(7, "hal"))
    home.inbox.record(_message(8, "hal", sender_id=""))
    assert home.starts() and _waits(home.waker) == [5]


@pytest.mark.parametrize("why", ["read", "the worker has passed it", "the listener answered it itself", "switched off", "from before it was armed"])
def test_what_needs_no_bell_has_none(home, why):
    home.comes(_message(7), "behind the record")
    if why == "read":
        home.inbox.mark_read([7])
    elif why == "the worker has passed it":
        home.worker = (7, ())
    elif why == "the listener answered it itself":
        home.worker = (3, (7,))
    else:
        config = wake.read_config(home.root)
        config.command, config.since_seq = ([], 0) if why == "switched off" else (["true"], 7)
        wake.write_config(home.root, config)
    assert not home.starts() and _waits(home.waker) == []


def test_the_agents_own_business_is_rung_for_though_the_worker_has_passed_it_and_whoever_it_is_from(home):
    """The hub's alarm is no conversation: the worker goes by it, and only the agent can act on it. Of this member's only its WORDS are left out."""
    home.worker = (7, (7,))
    home.comes(_alarm(7, sender="hal", sender_id="p_hal"), "behind the record")
    assert home.starts() and _waits(home.waker) == [7]


def test_a_line_that_a_kill_has_torn_swallows_no_other(home):
    """In the middle of a letter as well. The line that came behind it stuck to it, and both were lost to the bell."""
    home.comes(_message(1))
    home.inbox.record(_message(2))
    with home.waker.pending.open("ab") as torn:
        torn.write('{"seq": 2, "at": 1.0, "text": "é'.encode()[:-1])
    assert home.starts() and _waits(home.waker) == [1, 2]
    home.comes(_message(3))
    assert home.delivers() == [1, 2, 3]


@pytest.mark.parametrize("torn", [False, True])
def test_a_batch_that_was_being_folded_as_it_died_is_taken_back(home, monkeypatch, torn):
    """Lines that came while a delivery had failed are moved into it, by way of a file of their own. Killed in that, nobody read that file again."""
    home.comes(_message(1))
    batch = home.waker.take()
    for seq in (2, 3):
        home.comes(_message(seq))
    replace = os.replace

    class Died(BaseException):
        pass

    def dies(source, target):
        replace(source, target)
        if str(target).endswith(".folding"):
            raise Died
    with monkeypatch.context() as killed:
        killed.setattr(os, "replace", dies)
        with pytest.raises(Died):
            home.waker.take()
    if torn:
        with batch.path.open("a") as half:
            half.write('{"seq": 2, "at": 1.0, "ki')
    home.starts()
    assert home.delivers() == [1, 2, 3] and not list(home.waker.home.glob("*.folding"))


@pytest.mark.parametrize("since", ["through with it but for the file", "read, its batch still waiting", "its batch handed over whole, and filed away"])
def test_a_fold_is_not_told_twice_nor_one_from_long_ago_anew(home, since):
    """Left by a kill under an older collab, which never took one back."""
    for seq in (1, 2, 3):
        home.comes(_message(seq))
    batch = home.waker.take()
    lines = batch.path.read_text().splitlines(keepends=True)
    if not since.startswith("through"):
        batch.path.write_text(lines[0])
    (home.waker.home / f"{batch.path.stem}.folding").write_text("".join(lines[1:]))
    if since.startswith("read"):
        home.inbox.mark_read([2])
    elif since.startswith("its batch"):
        home.waker.succeeded(batch)
    home.starts()
    assert _waits(home.waker) == ([3] if since.startswith("read") else []) and not list(home.waker.home.glob("*.folding"))


@pytest.mark.parametrize("fails", ["opened", "written in part"])
def test_a_fold_that_the_disk_did_not_take_is_tried_again_by_the_same_listener(home, monkeypatch, fails):
    """It lived on and could hand the batch over without those lines; the file then belonged to no batch that waits, and nothing took it back."""
    home.comes(_message(1))
    batch = home.waker.take()
    home.comes(_message(2))
    with monkeypatch.context() as full:
        real = wake.private_open

        def opens(path, mode="r", **more):
            if path != batch.path:
                return real(path, mode, **more)
            if fails == "written in part":
                with real(path, mode, **more) as part:
                    part.write('{"seq": 2, "a')
            raise OSError(28, "No space left on device")
        full.setattr(wake, "private_open", opens)
        assert [event["seq"] for event in home.waker.take().events()] == [1]
    home.comes(_message(3))
    assert _waits(home.waker) == [2, 3] and not list(home.waker.home.glob("*.folding"))
    assert home.delivers() == [1, 2, 3]


def test_by_chance_nothing_is_told_twice_and_nothing_by_nobody(tmp_path):
    """Messages, alarms, status lines, deliveries, starts, kills behind the record, the line and the number, the clock put back; in half of the homes a worker has
    the talk, and only what is the agent's own is handed over. ONE KILL IN THREE PLACES was told twice by this form's first plan, and a walk like this found it."""
    for seed in range(60):
        chance = random.Random(seed)
        home, talk_is_a_workers, said, seq = Home(tmp_path / str(seed)), seed % 2, [], 0
        for _ in range(60):
            move = chance.choice(["says"] * 5 + ["alarm"] * 3 + ["status"] * 2 + ["delivers"] * 4 + ["starts", "clock"])
            if move in ("says", "alarm", "status"):
                seq += 1
                env = _alarm(seq) if move == "alarm" else _message(seq) if move == "says" else _message(seq, "hal", kind="activity")
                killed = chance.choice(["", "", "", "behind the record", "behind the line", "behind the number"])
                if move == "status":
                    home.inbox.record(env)
                    continue
                home.comes(env, killed)
                if move == "alarm" or not talk_is_a_workers:
                    said.append(seq)
                if killed:
                    home.starts()
            elif move == "delivers":
                home.delivers(for_main=bool(talk_is_a_workers))
            elif move == "clock":
                home.clock[0] += chance.choice([-7_200, 3_600])
            else:
                home.starts()
        for _ in range(3):
            home.starts()
            home.delivers(for_main=bool(talk_is_a_workers))
        assert sorted(home.told) == said, f"seed {seed}"
        home.inbox.close()


@pytest.mark.parametrize("answered", [False, True])
def test_the_listener_asks_its_inbox_and_its_worker(profile, monkeypatch, answered):
    """A thousand unread from before ring for nothing."""
    home = Home(d.DaemonPaths(profile.dir).root)
    for seq in range(1, 60):
        home.inbox.record(_message(seq))
    daemon = d.Daemon.__new__(d.Daemon)
    monkeypatch.setattr(d.Daemon, "inbox", home.inbox)
    daemon.profile, daemon.paths, daemon.waker = profile, d.DaemonPaths(profile.dir), home.waker
    if answered:
        (profile.dir / "worker.db").touch()
        monkeypatch.setattr(worker, "Store", lambda _dir: type("S", (), {"snapshot": lambda self: {"cursor": 0, "answered_here": [59]}})())
    daemon._take_up_the_last()
    assert _waits(daemon.waker) == ([] if answered else [59])
    home.inbox.close()
