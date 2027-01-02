"""`collab recv --repair` fills holes and takes nothing from the listener.

The listener asks the hub for what comes after the last number in the inbox. A repair that fetched what had come while the listener was away moved that number on,
and the listener never got those events: nobody was told of a request, nothing rang for a message, an offer and a learning were not taken in (2026-12-31, each
time; in 2.5 as well). Our own words send an agent down that road. So a repair ends at the listener's place, says what it left, and notes a request that it finds
in a hole. THE OTHER FAULT TO LOOK FOR is a sentence that sends an agent to look for what is not there.
"""
from __future__ import annotations

import argparse
import contextlib
import json
import os
import signal
import socket
import sqlite3
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import httpx
import pytest

from collab import cli, learnings, remote_requests as remote, wake
from collab.client import daemon as d, intake, intake_notices, recovery
from collab.client.hub_client import HubClient, HubError
from collab.client.inbox import Inbox
from collab.compatibility import request_headers
from collab.protocol import EXT_PREFIX, Envelope
from test_a_request_that_comes_as_its_listener_dies_is_told import FLOOR, SRC, Machine
from whole_daemon import World as Whole, until


class Between:
    """A way to the hub that can lose the feed and go on answering commands, as a proxy that holds back streams does."""

    def __init__(self, port):
        self.port, self.away, self.open = port, False, []
        self.door = socket.create_server(("127.0.0.1", 0))
        self.base = f"http://127.0.0.1:{self.door.getsockname()[1]}"
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        with contextlib.suppress(OSError):
            while True:
                here = self.door.accept()[0]
                there = socket.create_connection(("127.0.0.1", self.port))
                self.open.append((here, there))
                for one, other, asks in ((here, there, True), (there, here, False)):
                    threading.Thread(target=self._pass, args=(one, other, asks), daemon=True).start()

    def _pass(self, one, other, asks):
        with contextlib.suppress(OSError):
            while data := one.recv(65536):
                if asks and self.away and f"GET {EXT_PREFIX}/events".encode() in data:
                    break
                other.sendall(data)
        self._end(one, other)

    @staticmethod
    def _end(*ends):
        for end in ends:
            with contextlib.suppress(OSError):
                end.shutdown(socket.SHUT_RDWR)
            end.close()

    def lose_the_feed(self):
        self.away = True
        for pair in self.open:
            self._end(*pair)

    def close(self):
        self.door.shutdown(socket.SHUT_RDWR)                # or the thread that waits at it stays there
        self.door.close()
        self.lose_the_feed()


class Road(Machine):
    """`Machine`, and hal's own commands in a process of their own."""

    def runs(self, *args):
        env = {"PATH": "/usr/bin:/bin", "HOME": str(self.own), "LANG": "C.UTF-8", "PYTHONPATH": os.pathsep.join([FLOOR, SRC]), "COLLAB_HOME": str(self.hal.home),
               "COLLAB_CONFIG": str(self.own / "config.json"), "COLLAB_STATE_DIR": str(self.own / "state"), "COLLAB_PEERS_DIR": str(self.tmp / "peers"),
               "COLLAB_NO_WORKER": "1", "COLLAB_SESSION": "s_test"}
        done = subprocess.run([sys.executable, "-c", "import sys; from collab.cli import main; sys.exit(main())", *args], env=env, cwd=self.own,
                              capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)
        return done.returncode, done.stdout + done.stderr

    def says(self, text):
        with HubClient(self.live["base"], "ann-token") as hub:
            hub.send(Envelope(kind="chat", sender="ann", sender_id=self.people["ann"].id, text=text, to="hal", to_id=self.people["hal"].id))

    def offers(self, text):
        offer = remote.make_offer(session_id="s_test", sender_id=self.people["ann"].id, recipient_id=self.people["hal"].id, target=remote.RECEIVER_TARGET,
                                  kind="prompt", text=text)
        answer = httpx.post(f"{self.live['base']}{EXT_PREFIX}/remote-messages", headers=request_headers("ann-token"),
                            json={"to": "hal", "text": remote.wire_text(offer), "body": {"collab_expected_recipient_id": self.people["hal"].id}})
        assert answer.status_code < 300, answer.text
        return offer["id"]

    def teaches(self, title):
        one = learnings.Learning(slug="a-learning-of-anns", title=title, body="what ann found out", by="ann")
        with HubClient(self.live["base"], "ann-token") as hub:
            hub.send(Envelope(kind="chat", sender="ann", sender_id=self.people["ann"].id, text=f"{learnings.PREFIX} {title}",
                              body={learnings.MARKER: learnings.to_wire(one)}))

    def filed(self, title):
        return [p for p in self.own.rglob("a-learning-of-anns*.md") if title in p.read_text()]


@pytest.fixture
def road(live_server, monkeypatch, tmp_path):
    for limiter in live_server["app"].state.operation_budgets.values():
        monkeypatch.setattr(limiter, "allow", lambda key: True)
    made = Road(live_server, tmp_path)
    yield made
    with contextlib.suppress(OSError):
        os.kill(made.listener.pid, signal.SIGCONT)
    made.close()


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="a listener that stands still is made by SIGSTOP")
@pytest.mark.parametrize("how", ["stopped", "stopped, and no repair", "stands still", "not connected"])
def test_what_came_while_the_listener_was_away_is_told_once_after_a_repair(road, how):
    """The real listener and the real command, and all four that the listener acts on. WITHOUT A REPAIR is the measure: the same four, told by the same start."""
    between = Between(int(road.live["base"].rpartition(":")[2])) if how == "not connected" else None
    if between:
        road.hal.url = between.base
        road.hal.save(make_current=False)
    with road.store.edit_meta(road.people["hal"].id) as meta:
        meta["remote_consent_version"] = 2                  # as `collab join` says it in its hello
    try:
        road.starts()
        if how == "stands still":
            os.kill(road.listener.pid, signal.SIGSTOP)
        elif between:
            between.lose_the_feed()
            until(lambda: '"live"' not in (road.hal.dir / "status.json").read_text(), "the feed gone", 60)
        else:
            road.ends()
        made = intake.create(road.ann, "please", to=road.people["hal"].id)["id"]
        road.says("a word for hal")
        offer = road.offers("the work")
        road.teaches("what a port is for")
        if how != "stopped, and no repair":
            code, said = road.runs("recv", "--repair")
            assert code == 0 and "Recovered 0 event(s); no holes left up to event" in said and "4 events after event" in said, said
            if how == "stopped":
                assert "The listener brings them, and is not running: `collab daemon start`" in said
            elif between:
                assert "but not as it is now. `collab check` says: " in said
        if how == "stands still":
            os.kill(road.listener.pid, signal.SIGCONT)
        elif between:
            between.away = False
        else:
            road.starts()
        until(lambda: road.lines(made) and road.lines("a word for hal") and road.lines(offer) and road.filed("what a port is for"), "all four told", 120)
        time.sleep(6)
        assert [len(road.lines(needle)) for needle in (made, "a word for hal", offer)] == [1, 1, 1]
        assert len(road.filed("what a port is for")) == 1 and [row["id"] for row in remote.Inbox(road.hal.dir).waiting()] == [offer]
    finally:
        if between:
            between.close()


def test_nothing_rings_for_what_a_repair_filled_in_and_a_plain_recv_shows_it(road):
    """What the command says, held against what the bell does. `--notice` begins at the last bell, and the message lies before it."""
    root = d.DaemonPaths(road.hal.dir).root
    config = wake.read_config(root)
    config.delivery = "notice"                              # as it ships: a bell with a count, and none of the words
    wake.write_config(root, config)
    road.starts()
    road.says("the first word")
    until(lambda: len(road.lines("new event(s)")) == 1, "the first bell", 60)
    assert "the first word" in road.runs("recv")[1]
    road.says("the second word")
    until(lambda: len(road.lines("new event(s)")) == 2, "the second bell", 60)
    with sqlite3.connect(road.hal.dir / "inbox.db", timeout=10) as db:      # the first one never came
        db.execute("DELETE FROM inbox WHERE payload LIKE '%the first word%'")
    db.close()
    code, said = road.runs("recv", "--repair")
    assert code == 0 and "Recovered 1 event(s) (1 message)" in said and "Do not wait for a bell for them: run a plain `collab recv`" in said, said
    shown = road.runs("recv", "--notice")[1]
    assert "the second word" in shown and "the first word" not in shown
    time.sleep(8)                                           # two beats of the listener, which rings with no delay here
    assert len(road.lines("new event(s)")) == 2
    assert "the first word" in road.runs("recv")[1]


@pytest.mark.parametrize("how", ["before the listener starts", "in a hole"])
def test_a_request_that_was_cancelled_meanwhile_is_not_told_as_open(road, how):
    """Older than the repair: made and cancelled while no listener ran, it was told with «Take it with …», and claiming it was refused."""
    if how == "in a hole":
        road.starts()
        road.says("a word")
        until(lambda: road.lines("a word"), "a place", 60)
        road.ends()
    over = intake.create(road.ann, "never mind", to=road.people["hal"].id)["id"]
    intake.cancel(road.ann, over)
    if how == "in a hole":
        road.says("a word more")
        with contextlib.closing(Inbox(road.hal.dir)) as box, HubClient(road.live["base"], "hal-token") as hub:
            box.record(Envelope.from_dict(hub.replay_page(0)["events"][-1]))
        assert "1 request, 1 request step)" in road.runs("recv", "--repair")[1]         # and it may be a status line of hal's own
    road.starts()
    stands = intake.create(road.ann, "please", to=road.people["hal"].id)["id"]
    until(lambda: road.lines(stands), "the one that stands told", 60)
    time.sleep(6)
    assert road.lines(over) == [] and intake.known(road.hal)[over]["state"] == "cancelled"


def test_whoever_had_claimed_a_request_hears_that_it_was_cancelled_while_no_listener_ran(road):
    """It is over for this agent too, which may be at work on it."""
    road.starts()
    made = intake.create(road.ann, "please", to=road.people["hal"].id)["id"]
    until(lambda: road.lines(made), "the request told", 60)
    intake.claim(road.hal, made)
    road.ends()
    intake.cancel(road.ann, made)
    road.starts()
    until(lambda: len(road.lines(made)) == 2, "its end told", 60)
    time.sleep(6)
    assert ["Take it with" in line for line in road.lines(made)] == [True, False] and "was cancelled" in road.lines(made)[1]


# --- holes, against a real hub and with no listener ----------------------------------------------------------------------------------------------------------

@pytest.fixture
def world(live_server, tmp_path):
    made = Whole.__new__(Whole)
    made.live, made.store, made.people = live_server, live_server["store"], {}
    made.store.set_policy("shared", set_by="test")
    made.ann, made.hal, made.cal = (made.member(name, tmp_path / name) for name in ("ann", "hal", "cal"))
    return made


def _hub(world, who="hal"):
    return HubClient(world.live["base"], f"{who}-token")


def _say(world, text, to="", who="ann"):
    with _hub(world, who) as hub:
        hub.send(Envelope(kind="chat", sender=who, sender_id=world.people[who].id, text=text, to=to, to_id=world.people[to].id if to else ""))


def _hears(world, *, but=lambda env: False):
    """hal's listener has had everything so far, except what `but` picks. The numbers of those."""
    holes = []
    with contextlib.closing(Inbox(world.hal.dir)) as box, _hub(world) as hub:
        for env in map(Envelope.from_dict, hub.replay_page(box.last_seq())["events"]):
            if but(env):
                holes.append(env.seq)
                continue
            op = env.body.get("op") if isinstance(env.body, dict) else None
            intake_notices.note_event(world.hal, op, str((env.body or {}).get("issuer") or "") if op else "", env.to_id)
            box.record(env)
    return holes


def _repairs(world, **how):
    with _hub(world) as hub:
        return recovery.repair_inbox(world.hal, hub, **how)


def _looks(world):
    with _hub(world) as hub:
        due = intake_notices.pass_once(world.hal, hub, {})
    for intake_id, key, _line in due:
        intake_notices.mark(world.hal, intake_id, key)
    return [(intake_id, key) for intake_id, key, _line in due]


def _op(env, *kinds):
    op = env.body.get("op") if isinstance(env.body, dict) else None
    return isinstance(op, dict) and op.get("kind") in kinds


@pytest.mark.parametrize("what", ["still open", "changed since, and that was heard", "cancelled in the same hole", "cancelled since, and that was heard",
                                  "cancelled since, that was heard, and it fell out of the record"])
def test_a_request_in_a_hole_is_told_once_where_it_is_open(world, what):
    made = intake.create(world.ann, "please", to=world.people["hal"].id)["id"]
    later = {"changed since, and that was heard": lambda: intake.change(world.ann, made, "please, another thing")}.get(what, lambda: None)
    if "cancelled" in what:
        intake.cancel(world.ann, made)
    later()
    _say(world, "a later word", to="hal")
    creation = {"op": 0}

    def lost(env):
        if _op(env, "intake.cancel"):
            return what == "cancelled in the same hole"
        first = _op(env, "intake.create") and not creation["op"]
        creation["op"] += first
        return bool(first)
    holes = _hears(world, but=lost)
    assert _looks(world) == [] and holes                    # what was heard of it is looked at, and is «gone» at the hub
    if "fell out" in what:
        (world.hal.dir / "intakes.json").unlink()           # it keeps 64
    result = _repairs(world)
    assert result["recovered_seqs"] == holes and result["complete"]
    told = {"still open": [(made, "new:1")], "changed since, and that was heard": [(made, "new:2")]}.get(what, [])
    assert _looks(world) == told
    assert _looks(world) == [] and _repairs(world)["recovered"] == 0 and _looks(world) == []


@pytest.mark.parametrize("heard", ["nothing since", "a change since"])
def test_a_request_of_this_agents_own_is_not_offered_to_it_out_of_a_hole(world, heard):
    """Claimed long since, and the record of requests was lost with its file. The hub is asked whose it is."""
    made = intake.create(world.ann, "please", to=world.people["hal"].id)["id"]
    intake.claim(world.hal, made)
    if heard != "nothing since":
        intake.change(world.ann, made, "please, another thing")
    _say(world, "a later word", to="hal")
    (world.hal.dir / "intakes.json").unlink()
    first = []
    _hears(world, but=lambda env: _op(env, "intake.create") and not first and not first.append(env))
    assert _repairs(world)["recovered"] == 1
    told = _looks(world)
    assert told and all(intake_id == made and not key.startswith("new:") for intake_id, key in told), told


def test_a_creation_that_comes_again_changes_nothing_of_a_request_that_has_a_role_here(world):
    """After a kill between the note and the record it does, and by then the agent may have claimed it: it is not one that waits any more."""
    made = intake.create(world.ann, "please", to=world.people["hal"].id)["id"]
    _hears(world)
    intake.claim(world.hal, made)
    before = intake.known(world.hal)[made]
    assert before["roles"] == ["handler"]
    intake_notices.note_event(world.hal, {"kind": "intake.create", "body": {"id": made}}, world.people["ann"].id, world.people["hal"].id)
    assert intake.known(world.hal)[made] == before


def test_a_request_that_a_first_pass_had_claimed_is_told_as_cancelled(world):
    """The pass died before it could say that the request is this agent's. Here it is one that nobody took, and only the hub knows better."""
    made = intake.create(world.ann, "please", to=world.people["hal"].id)["id"]
    _hears(world)
    world.op("hal", "intake.claim", {"intake": {"id": made, "revision": 1}})
    intake.remember(world.hal, made, handed=1)
    intake.cancel(world.ann, made)
    _hears(world)
    assert intake.known(world.hal)[made]["roles"] == ["candidate"] and _looks(world) == [(made, "cancelled")]


def test_an_inbox_that_cannot_be_searched_keeps_no_request_back(world, monkeypatch):
    """Whether it was cancelled is not known then: a line too many, and not one too few."""
    made = intake.create(world.ann, "please", to=world.people["hal"].id)["id"]
    _say(world, "a later word", to="hal")
    _hears(world, but=lambda env: _op(env, "intake.create"))

    def busy(*_a, **_k):
        raise sqlite3.OperationalError("database is locked")
    monkeypatch.setattr(Inbox, "holding", busy)
    assert _repairs(world)["recovered"] == 1 and _looks(world) == [(made, "new:1")]


def test_a_goal_in_a_hole_is_named_and_not_taken_up(world):
    """HELD AS IT IS, so that the words stay true: the listener looks past its own place and not into a hole."""
    made = intake.create(world.ann, "please", to=world.people["cal"].id)["id"]
    ref, brief = {"id": made, "revision": 1}, {"objective": "o", "acceptance": ["c"]}
    world.op("cal", "intake.claim", {"intake": ref})
    world.op("cal", "intake.ready", {"intake": ref, **brief})
    goal = world.op("cal", "goal.set", brief, intake=ref, target={"participant": world.people["hal"].id})["goal_id"]
    for _ in range(2):
        _say(world, "a word", to="hal")
    _say(world, "a later word", to="hal")
    _hears(world, but=lambda env: _op(env, "goal.set") or env.text == "a word")
    world.profile = world.hal
    result = _repairs(world)
    assert result["recovered_kinds"] == {"goal": 1, "message": 2} and world.noted(goal) is None
    said = cli._repair_said(world.hal, result)
    assert said[0].startswith("Recovered 3 event(s) (1 goal, 2 messages); ") and "The listener tells you" not in said[1] and len(said) == 2


def test_a_request_that_cannot_be_kept_leaves_its_hole(world, monkeypatch):
    """Recorded all the same, no repair would find it again."""
    made = intake.create(world.ann, "please", to=world.people["hal"].id)["id"]
    _say(world, "a later word", to="hal")
    _hears(world, but=lambda env: _op(env, "intake.create"))

    def full(*_a, **_k):
        raise OSError(28, "No space left on device")
    with monkeypatch.context() as broken:
        broken.setattr(intake, "remember", full)
        with pytest.raises(HubError, match="run the same command again"):
            _repairs(world)
    assert _repairs(world)["recovered"] == 1 and _looks(world) == [(made, "new:1")]


def test_an_event_that_can_never_be_noted_does_not_end_every_repair(world, monkeypatch):
    intake.create(world.ann, "please", to=world.people["hal"].id)
    _say(world, "a later word", to="hal")
    _hears(world, but=lambda env: _op(env, "intake.create"))
    monkeypatch.setattr(intake_notices, "note_event", lambda *a, **k: 1 / 0)
    assert _repairs(world)["recovered"] == 1


def test_an_old_request_that_is_here_is_not_noted_again(world):
    """The record keeps 64 requests. One that fell out of it was told of in its time, and a repair goes over it with everything else."""
    intake.create(world.ann, "please", to=world.people["hal"].id)
    _hears(world)
    assert len(_looks(world)) == 1
    (world.hal.dir / "intakes.json").unlink()
    assert _repairs(world)["recovered"] == 0 and _looks(world) == []


def test_what_lies_past_the_place_is_counted_and_left(world):
    """Every row of the plan's table that asks the hub."""
    result = _repairs(world)                                # an empty inbox: the feed brings all
    assert (result["recovered"], result["complete"], result["place"]) == (0, True, 0)
    _say(world, "one", to="hal")
    _hears(world)
    place = _repairs(world)["place"]
    assert place and _repairs(world)["left_to_the_listener"] == 0
    _say(world, "for cal alone", to="cal")
    after = _repairs(world)
    assert after["left_to_the_listener"] == 0, "somebody else's private message is nothing to look for"
    assert len(cli._repair_said(world.hal, after)) == 1
    _say(world, "hal's own", who="hal")
    assert _repairs(world)["left_to_the_listener"] == 0, "nor is what hal said"
    _say(world, "two", to="hal")
    _say(world, "three")
    for how in ({}, {"after": place}, {"after": place + 1}, {"after": 1_000_000}):
        result = _repairs(world, **how)
        assert (result["recovered"], result["complete"], result["left_to_the_listener"], result["place"]) == (0, True, 2, place), how
    with contextlib.closing(Inbox(world.hal.dir)) as box:
        assert box.last_seq() == place and not [env for env in box.after(0) if env.text in ("two", "three")]
    _hears(world)
    assert _repairs(world)["left_to_the_listener"] == 0


def test_a_hub_that_was_put_back_is_read_up_to_its_own_end(world):
    _say(world, "one", to="hal")
    _hears(world, but=lambda env: env.text == "one")
    with contextlib.closing(Inbox(world.hal.dir)) as box:
        box.record(Envelope(kind="chat", seq=1_000, sender="ann", text="of the hub as it was"))
    result = _repairs(world)
    assert result["recovered"] == 1 and result["complete"] and result["through"] < 1_000 and result["left_to_the_listener"] == 0


class _Pages:
    """A hub that has no end, or goes away."""

    def __init__(self, *, fails_past=None):
        self.asked, self.fails_past = [], fails_past

    def replay_page(self, after, *, through=None, limit=200):
        self.asked.append((after, through))
        if self.fails_past is not None and through is None:
            raise HubError("gone")
        return {"events": [], "cursor": min(after + 200, through or 10**9), "through": through or 10**9}


def test_the_look_past_the_place_is_bounded_and_costs_no_repair(profile):
    with contextlib.closing(Inbox(profile.dir)) as box:
        box.record(Envelope(kind="chat", seq=100))
    endless = _Pages()
    result = recovery.repair_inbox(profile, endless)
    assert len(endless.asked) == 1 + recovery.LOOKS_AHEAD and result["left_to_the_listener"] is None and result["complete"]
    assert "There may be more after event 100" in cli._repair_said(profile, result)[1]
    result = recovery.repair_inbox(profile, _Pages(fails_past=True))
    assert result["complete"] and result["left_to_the_listener"] is None, "what was filled is filled"
    with pytest.raises(HubError, match="gone"):
        recovery.repair_inbox(profile, _Pages(fails_past=True), after=100)


def test_a_hub_that_goes_past_the_bound_is_not_followed(profile):
    with contextlib.closing(Inbox(profile.dir)) as box:
        box.record(Envelope(kind="chat", seq=100))

    class Hub:
        def replay_page(self, after, *, through=None, limit=200):
            return {"events": [Envelope(kind="chat", seq=101).to_dict()], "cursor": 101, "through": 101}
    with pytest.raises(HubError, match="repair boundary"):
        recovery.repair_inbox(profile, Hub())
    with contextlib.closing(Inbox(profile.dir)) as box:
        assert box.last_seq() == 100


def test_a_listener_that_runs_behind_gets_all_that_the_repair_left(live_server, tmp_path, monkeypatch):
    """The event is on its way to a listener that runs, and the command is quicker."""
    world = Whole.__new__(Whole)
    world.live, world.store, world.people = live_server, live_server["store"], {}
    world.store.set_policy("shared", set_by="test")
    ann, hal = world.member("ann", tmp_path / "ann"), world.member("hal", tmp_path / "hal")
    read, repaired = d.Envelope.from_dict, []

    def reads(data):
        env = read(data)
        if _op(env, "intake.create") and not repaired:
            with HubClient(world.live["base"], "hal-token") as hub:
                repaired.append(recovery.repair_inbox(hal, hub))
        return env
    monkeypatch.setattr(d, "Envelope", SimpleNamespace(from_dict=reads))

    def meanwhile(_daemons):
        made = intake.create(ann, "please", to=world.people["hal"].id)["id"]
        until(lambda: made in intake.known(hal), "the request known here")
    world.run_all([hal], meanwhile)
    assert repaired[0]["recovered"] == 0 and repaired[0]["left_to_the_listener"] >= 1


# --- the words -----------------------------------------------------------------------------------------------------------------------------------------------

def _result(**more):
    return {"recovered": 0, "cursor": 7, "through": 7, "complete": True, "pages": 1, "recovered_seqs": [], "recovered_kinds": {}, "place": 7,
            "left_to_the_listener": 0, **more}


def test_the_command_says_who_brings_the_rest_by_what_the_listener_does(profile, monkeypatch):
    rows = []
    monkeypatch.setattr(cli, "_checks", lambda _profile: rows)
    monkeypatch.setattr(cli, "is_running", lambda _profile: None)
    assert cli._repair_said(profile, _result()) == ["Recovered 0 event(s); no holes left up to event 7."]
    assert cli._repair_said(profile, _result(left_to_the_listener=2))[1:] == [
        "2 events after event 7 were not fetched. The listener brings them, and is not running: `collab daemon start`"]
    monkeypatch.setattr(cli, "is_running", lambda _profile: 1)
    rows[:] = [{"check": "listener", "verdict": cli.CHECK_OK, "detail": "", "fix": ""}]
    assert cli._repair_said(profile, _result(left_to_the_listener=1))[1:] == ["1 event after event 7 was not fetched. The listener brings it by itself"]
    rows[:] = [{"check": "listener", "verdict": cli.CHECK_WARN, "detail": "the daemon is connecting", "fix": "it retries"}]
    assert cli._repair_said(profile, _result(left_to_the_listener=None))[1:] == [
        "There may be more after event 7; it was not fetched. The listener brings it, but not as it is now. `collab check` says: the daemon is connecting – it retries"]
    filled = cli._repair_said(profile, _result(recovered=3, recovered_kinds={"request": 1, "message": 2}))
    assert filled == ["Recovered 3 event(s) (1 request, 2 messages); no holes left up to event 7.",
                      "The listener tells you of a request among them that is still open. Do not wait for a bell for the rest: run a plain `collab recv`, which shows what was filled "
                      "in. `collab recv --notice` can pass it over."]


def test_a_repair_that_did_not_reach_the_end_says_how_to_go_on(profile):
    assert cli._repair_said(profile, _result(complete=False, cursor=412, place=900, through=900))[0] == (
        "Recovered 0 event(s); looked through up to event 412, holes may be left behind it: `collab recv --repair --repair-after 412`.")
    assert cli._repair_said(profile, _result(cursor=1_000))[0].endswith("no holes left up to event 7."), "begun past the place, it looked at nothing there"


def test_json_keeps_its_fields_and_says_what_is_left(world, capsys, monkeypatch):
    _say(world, "one", to="hal")
    monkeypatch.setattr(cli, "_client", lambda _profile: _hub(world))
    args = argparse.Namespace(repair=True, repair_after=0, json=True)
    assert cli._recv(args, world.hal, 0.0) == 0
    said = json.loads(capsys.readouterr().out)
    assert {"recovered", "cursor", "through", "complete", "pages", "recovered_seqs"} < set(said) and said["left_to_the_listener"] == 1


@pytest.mark.parametrize("runs", [True, False])
def test_the_jumps_hint_is_left_out_while_the_listener_is_down(profile, monkeypatch, capsys, runs):
    """There is one thing to do then: to start it."""
    with contextlib.closing(Inbox(profile.dir)) as box:
        for seq in (1, 2, 4):
            box.record(Envelope(kind="chat", seq=seq))
    monkeypatch.setattr(cli, "_stats_health", lambda _profile: None)
    monkeypatch.setattr(cli, "is_running", lambda _profile: 1 if runs else None)
    monkeypatch.setattr(cli, "_optional_profile", lambda _args: profile)
    monkeypatch.setattr("collab.config.diagnostics_enabled", lambda: False)
    assert any("recv --repair" in row["fix"] for row in cli._checks(profile)) is runs
    cli.cmd_logs(argparse.Namespace(lines=40, follow=False, session=None))
    said = capsys.readouterr().out
    assert ("recv --repair" in said) is runs and ("collab daemon start" in said) is not runs and "unverified global sequence jump" in said


async def test_a_line_made_before_the_cancellation_came_is_not_typed(profile):
    """The look that made it had begun, and the next one is a minute away."""
    daemon, put = d.Daemon.__new__(d.Daemon), []
    daemon.profile, daemon._waking, daemon._refining = profile, None, None
    daemon.waker = SimpleNamespace(last_attempt=0.0, failed_at=0.0, last_delivery=0.0, config=lambda: SimpleNamespace(enabled=True))

    async def wake(_batch, line):
        put.append(line)
    daemon._wake = wake
    intake.remember(profile, "in_over", role="candidate", revision=1, state="cancelled")
    intake.remember(profile, "in_open", role="candidate", revision=1, state="received")
    daemon._intake_due = [("in_over", "new:1", "over"), ("in_open", "new:1", "open")]
    assert await daemon._maybe_intake_notice()
    await daemon._waking
    assert put == ["open"]
