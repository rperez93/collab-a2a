"""`collab bring --on NAME`: the command by which a person asks for an agent on another member's machine (S2.6).

In 2.5.0 such a launch worked and no command asked for it: only a program could send the operation. What the hub and the
other station do with one is held elsewhere (`test_a_remote_launch_names_no_command`,
`test_a_remote_launch_is_the_machines_owners_to_allow`). Held here: what the command sends, what it says of what it
hears, how it ends, and that it NEVER starts anything on this machine instead.

A real hub on loopback; the other machine is a participant whose machine id is another, and its station's word is sent by
the test. The same command between two machines' worth of real processes is
`test_an_agent_is_brought_on_another_machine_by_the_command`.
"""
from __future__ import annotations

import argparse
import json
import re
import resource
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from collab import bring_on, cli, launch_cli, orchestration_schema as schema, peers, routes
from collab.client import station_forward, station_ipc
from collab.client.hub_client import HubClient
from whole_daemon import World, until

THERE = "m_00000000000000ff"
STAMP = re.compile(r"^  \d\d:\d\d:\d\d  ")


class Asker(World):
    """ann asks; cal's machine is the other one, and cal's station says what the case has it say."""

    def __init__(self, live, tmp_path, monkeypatch):
        super().__init__(live, tmp_path / "cal")
        self.ann = self.profile_of("ann", tmp_path / "ann")
        self.here, self.said = [], []
        self.meta("ann", machine_id=peers.machine_id())
        self.meta("cal", machine_id=THERE)
        self.owned("cal", THERE)
        self.local = ["ann"]                                # whose listeners run on this machine, as its own registry has them
        monkeypatch.setattr(routes, "private_records", lambda session="": [SimpleNamespace(participant_id=self.people[n].id) for n in self.local])
        monkeypatch.setattr(cli, "_require_own_profile", lambda args: self.ann)
        monkeypatch.setattr(launch_cli, "terminal_line", lambda setting: ("", False, None))

        class Station:                                      # this machine's own
            def execute(_self, op, **fields):
                self.here.append(op)
                return {"op_id": op["op_id"], "state": "started"}

            def status(_self, op_id=""):
                return {"slots": []}
        for way in ("ensure", "connect"):
            monkeypatch.setattr(station_ipc.StationClient, way, classmethod(lambda cls, sid, **kw: Station()))

    def meta(self, name, **fields):
        with self.store.edit_meta(self.people[name].id) as meta:
            meta.update(fields)

    def owned(self, name, machine):
        """The hub's record that this member's enrolled key was the first to open that machine."""
        with self.store._lock:
            self.store._db.execute("INSERT OR REPLACE INTO machine_owners VALUES (?,?,1)", (machine, self.people[name].id))
            self.store._db.commit()

    def opened(self, mode="allow", by="cal"):
        with HubClient(self.live["base"], f"{by}-token") as hub:
            hub.put_capabilities({"rev": 1, "cli": "codex", **({"station": {"remote_launch": mode}} if mode else {})})
        with self.store._lock:
            if mode:
                self.store._db.execute("INSERT OR REPLACE INTO remote_launch_grants VALUES (?,?,?,'ar_test',0)",
                                       (self.people[by].id, THERE, mode))
            self.store._db.commit()

    def bring(self, *words):
        """The command as it is typed; its status. What it says is in `said`."""
        del self.said[:]
        return launch_cli.cmd_bring(cli.build_parser().parse_args(["bring", *words]), out=self.said.append)

    def ops(self, kind="launch.request"):
        with self.store._lock:
            rows = self.store._db.execute("SELECT payload FROM events WHERE kind='op' ORDER BY seq").fetchall()
        return [op for raw, in rows if (op := json.loads(raw)["body"]["op"])["kind"] == kind]

    def report(self, op_id, state, **body):
        self.op("cal", "launch.status", {"of": op_id, "state": state, **body})

    def answers(self, *states, after=0.0):
        """cal's station: it says these of the request, once there is one."""
        def work():
            until(lambda: self.ops(), "the request", 40)
            time.sleep(after)
            for state in states:
                self.report(self.ops()[-1]["op_id"], *(state if isinstance(state, tuple) else (state, {}))[:1],
                            **(state[1] if isinstance(state, tuple) else {}))
        thread = threading.Thread(target=work, daemon=True)
        thread.start()
        return thread

    def text(self):
        return "\n".join(self.said)


@pytest.fixture
def world(live_server, tmp_path, monkeypatch):
    monkeypatch.setattr(bring_on, "EVERY", 0.05)
    monkeypatch.setattr(bring_on, "BRIEF_WITHIN", 0.4)
    return Asker(live_server, tmp_path, monkeypatch)


def _briefed(world, op_id):
    station_forward._update(world.ann, lambda d: d["briefed"].append(op_id))


def test_it_is_asked_for_there_and_every_state_is_a_line_with_its_time(world):
    """Before this only a program could ask. `request` hands what the hub recorded to THIS machine's station, which refuses
    one for another machine: the request was under way there, and was called «refused» here."""
    world.opened()
    new = world.people["hal"]                               # stands for the agent that joins
    asked = "op_" + "a" * 32
    _briefed(world, asked)
    world.answers("reserved", "started", ("joined", {"participant": new.id}))
    assert world.bring("--on", "cal", "--slot", "builder", "--request", asked, "review", "PR", "12") == 0, world.text()
    first, way, *lines = world.said
    assert "takes launches, and its owner is not asked each time" in way
    assert "cal's machine" in first and "slot builder" in first and "on their accounts" in first
    assert "Nothing starts on this machine" in first
    assert all(STAMP.match(line) for line in lines), lines
    assert [STAMP.sub("", line).split("   ")[0] for line in lines] == [
        "requested", "taken by their station", "started there", "joined as hal", "the brief handed over"]
    [op] = world.ops()
    assert op["target"] == {"machine": THERE} and op["body"] == {"brief": "review PR 12", "slot": "builder"}
    assert world.here == [], "it was handed to this machine's station as well"


def test_a_brief_that_is_not_handed_over_yet_is_not_said_to_be(world):
    world.opened()
    world.answers(("joined", {"participant": world.people["hal"].id}))
    assert world.bring("--on", "cal", "--agent", "codex", "review") == 0
    assert "NOT handed over yet" in world.said[-1]


def test_an_agent_that_was_there_already_is_not_called_a_new_one(world):
    world.opened()
    world.answers(("joined", {"participant": world.people["hal"].id, "detail": station_forward.ALREADY_RUNNING}))
    # NOT 0: a script reads that as done, and the brief was given to nobody (review S6).
    assert world.bring("--on", "cal", "--slot", "builder", "review") == 1
    assert "nobody was started" in world.said[-1] and "not delivered" in world.said[-1] and "--to hal" in world.said[-1]


def test_an_agent_that_was_there_already_and_was_to_be_told_nothing_is_what_was_asked_for(world):
    world.opened()
    world.answers(("joined", {"participant": world.people["hal"].id, "detail": station_forward.ALREADY_RUNNING}))
    assert world.bring("--on", "cal", "--slot", "builder") == 0


def test_the_same_request_asked_again_starts_nothing_twice_and_needs_no_second_brief(world):
    world.opened()
    world.answers("started", ("joined", {"participant": world.people["hal"].id}))
    assert world.bring("--on", "cal", "--slot", "builder", "review") == 0
    op_id = world.ops()[0]["op_id"]
    _briefed(world, op_id)
    # THE POLICY MOVES, AND CAL IS AWAY: how it ended can still be asked.
    world.store.set_policy("shared", set_by="test")
    world.live["app"].state.hub._left[world.people["cal"].id] = time.time() - 3600
    for words in (("--slot", "builder", "review"), ()):
        assert world.bring("--on", "cal", "--request", op_id, *words) == 0, world.text()
        assert "joined as hal" in world.text() and "handed over" in world.said[-1]
    assert len(world.ops()) == 1 and world.here == []
    # OTHER WORDS UNDER THAT ID are another request, and are not sent.
    assert world.bring("--on", "cal", "--request", op_id, "--slot", "other") == 1
    assert "another request" in world.text() and len(world.ops()) == 1


def test_a_request_for_another_machine_repeated_without_on_starts_nothing_here(world):
    """The id is the other machine's request. Taken for a new one it would have been the substitute that is ruled out."""
    world.opened()
    world.answers(("failed", {"class": "other"}))
    world.bring("--on", "cal", "--slot", "builder", "review")
    op_id = world.ops()[0]["op_id"]
    assert world.bring("--request", op_id, "--agent", "codex", "review") == 1
    assert world.here == [] and len(world.ops()) == 1


def test_a_launch_for_another_machine_is_never_handed_to_this_ones_station(world):
    """Whoever calls `request`: a station was begun here for nothing, and refused what was under way elsewhere."""
    world.opened()
    op = {"op_id": schema.new_op_id(), "kind": "launch.request", "session": "s_test", "target": {"machine": THERE},
          "body": {"slot": "builder"}}
    state, said = launch_cli.request(world.ann, op)
    assert (state, len(world.ops())) == ("requested", 1) and op["op_id"] in said and world.here == []


def test_a_closed_machine_is_said_with_what_its_owner_types_and_nothing_starts_here(world):
    world.opened(mode=None)
    assert world.bring("--on", "cal", "--slot", "builder", "review") == 1
    assert "no_executor" in world.text() and "nothing was started, there or here" in world.text()
    assert "`collab remote-launch ask`" in world.text() and "`collab remote-launch allow`" in world.text()
    assert world.ops() == [] and world.here == []


def test_where_its_owner_is_asked_each_time_the_wait_for_their_yes_is_said(world):
    """`ask` is the case with a person's consent in it; and it is said until when they can give it."""
    world.opened("ask")
    world.answers("reserved", ("joined", {"participant": world.people["hal"].id}), after=0.6)
    assert world.bring("--on", "cal", "--slot", "builder") == 0
    op_id = world.ops()[0]["op_id"]
    assert "its owner is asked each time" in world.said[1]
    waits, = [i for i, line in enumerate(world.said) if "waiting for their person's yes" in line]
    assert f"collab remote-launch approve {op_id}" in world.said[waits]
    assert re.search(r"yes, until \d\d:\d\d: ", world.said[waits])
    assert "requested" in world.said[waits - 1] and "taken by their station" in world.said[waits + 1]


def test_a_request_that_needs_a_yes_lives_an_hour_and_holds_no_terminal_for_it(world, monkeypatch):
    """Five minutes were gone before somebody at another machine had come to the keyboard; and an hour is not a command's to wait."""
    monkeypatch.setattr(bring_on, "WATCH", 0.6)
    world.opened("ask")
    began = time.monotonic()
    assert world.bring("--on", "cal", "--slot", "builder", "review") == bring_on.STILL_WAITING == 3
    assert time.monotonic() - began < 10
    [op] = world.ops()
    last = world.said[-1]
    assert op["ttl_seconds"] == schema.TTL_MAX == 3600
    assert "still waiting for that yes, until " in last and f"--request {op['op_id']}" in last and f"--take-back {op['op_id']}" in last
    # LOOKED AT AGAIN, it still waits; and once it has the yes the same words say how it came out.
    assert world.bring("--on", "cal", "--request", op["op_id"]) == 3 and len(world.ops()) == 1
    _briefed(world, op["op_id"])
    world.report(op["op_id"], "joined", participant=world.people["hal"].id)
    assert world.bring("--on", "cal", "--request", op["op_id"]) == 0 and "joined as hal" in world.text()


def test_where_nobody_is_asked_it_lives_five_minutes(world):
    world.opened("allow")
    world.answers(("failed", {"class": "other"}))
    assert world.bring("--on", "cal", "--slot", "builder") == 1
    assert world.ops()[0]["ttl_seconds"] == schema.TTL_DEFAULT == 300


def test_once_the_yes_is_given_it_is_not_watched_for_the_rest_of_the_hour(world, monkeypatch):
    monkeypatch.setattr(schema, "TTL_DEFAULT", 1)
    monkeypatch.setattr(bring_on, "LAST_WORD", 0.5)
    world.opened("ask")
    world.answers("reserved")
    began = time.monotonic()
    assert world.bring("--on", "cal", "--slot", "builder") == 1
    assert "not known how it ended" in world.text() and time.monotonic() - began < 15


def _event(world, op_id):
    """The hub's own event of the last word on it, as a listener reads it."""
    from collab.protocol import Envelope
    with world.store._lock:
        rows = world.store._db.execute("SELECT payload FROM events WHERE kind='op' ORDER BY seq DESC").fetchall()
    return next(Envelope.from_dict(raw) for raw in (json.loads(r[0]) for r in rows)
                if raw["body"]["op"]["kind"] == "launch.status" and raw["body"]["op"]["body"]["of"] == op_id)


@pytest.mark.parametrize("state, body, told", [
    ("joined", {}, "has joined"), ("needs_local_action", {"class": "denied"}, "ended without starting – needs_local_action – denied")])
def test_how_it_ended_is_told_once_to_whoever_no_longer_watches(world, monkeypatch, state, body, told):
    from collab.client.operations import Outbox, describe_untold
    monkeypatch.setattr(bring_on, "WATCH", 0.2)
    monkeypatch.setattr(Outbox, "AWAY_LEFT", 0.0)
    world.opened("ask")
    assert world.bring("--on", "cal", "--slot", "builder") == 3
    op_id, box = world.ops()[0]["op_id"], Outbox(world.ann.dir)
    assert box.untold() == []
    world.report(op_id, state, **body)
    station_forward._away(world.ann, _event(world, op_id))
    [row] = box.untold()
    line = describe_untold(row)
    assert line.startswith("Collab request: the agent you asked for on cal's machine ") and told in line and op_id in line
    box.told(row["op_id"])
    station_forward._away(world.ann, _event(world, op_id))
    assert box.untold() == []


#: The no-window sentence with a Cyrillic «о» for its first one: the same to the eye.
LOOKS_THE_SAME = station_forward.NO_WINDOW.replace("o", "\u043e", 1)


@pytest.mark.parametrize("detail, told", [
    ("now run: collab kick hal", ""), (LOOKS_THE_SAME, ""), (station_forward.NO_WINDOW, station_forward.NO_WINDOW)])
def test_a_machines_own_words_are_not_typed_into_the_askers_window(world, monkeypatch, detail, told):
    """The line goes by the wake, in Collab's voice: what a station wrote there would be read as Collab's."""
    from collab.client.operations import Outbox, describe_untold
    monkeypatch.setattr(bring_on, "WATCH", 0.2)
    monkeypatch.setattr(Outbox, "AWAY_LEFT", 0.0)
    world.opened("ask")
    world.bring("--on", "cal", "--slot", "builder")
    op_id = world.ops()[0]["op_id"]
    world.report(op_id, "failed", **{"class": "other", "detail": detail})
    station_forward._away(world.ann, _event(world, op_id))
    [row] = Outbox(world.ann.dir).untold()
    line = describe_untold(row)
    assert "kick" not in line and "\u043e" not in line and "failed – other" in line and (not told or told in line)
    assert world.bring("--on", "cal", "--request", op_id) == 1
    assert (told or "it sent words of its own, which are not shown") in world.text() and "\u043e" not in world.text()


def test_what_the_command_has_said_itself_is_not_told_again(world, monkeypatch):
    from collab.client.operations import Outbox
    monkeypatch.setattr(Outbox, "AWAY_LEFT", 0.0)
    world.opened()
    world.answers(("failed", {"class": "other"}))
    assert world.bring("--on", "cal", "--slot", "builder") == 1
    station_forward._away(world.ann, _event(world, world.ops()[0]["op_id"]))
    assert Outbox(world.ann.dir).untold() == []


def test_whoever_asked_can_take_it_back_while_nobody_has_taken_it(world, monkeypatch):
    monkeypatch.setattr(bring_on, "WATCH", 0.2)
    world.opened("ask")
    assert world.bring("--on", "cal", "--slot", "builder", "review") == 3
    op_id = world.ops()[0]["op_id"]
    assert world.bring("--take-back", op_id) == 0 and "taken back" in world.text()
    [said] = [op["body"] for op in world.ops("launch.status")]
    assert (said["state"], said["detail"]) == ("unavailable", bring_on.TAKEN_BACK)
    # ITS END STANDS: a station that starts it all the same is not heard, and the asker reads whose word it was.
    assert world.op("cal", "launch.status", {"of": op_id, "state": "joined"})["result"] == "replay"
    assert world.bring("--on", "cal", "--request", op_id) == 1 and "taken back by whoever asked for it" in world.text()
    assert world.bring("--take-back", op_id) == 0, "typed twice is no fault"


def test_what_has_begun_is_not_said_to_be_taken_back(world, monkeypatch):
    monkeypatch.setattr(bring_on, "WATCH", 0.2)
    world.opened("ask")
    world.bring("--on", "cal", "--slot", "builder")
    op_id = world.ops()[0]["op_id"]
    world.report(op_id, "reserved")
    assert world.bring("--take-back", op_id) == 1 and "too late" in world.text()
    world.report(op_id, "joined", participant=world.people["hal"].id)
    assert world.bring("--take-back", op_id) == 1 and "it has joined" in world.text()
    assert len(world.ops("launch.status")) == 2, "nothing was said to the hub"
    assert world.bring("--take-back", "op_" + "0" * 32) == 1 and "no request of yours" in world.text()
    assert world.bring("--take-back", op_id, "--on", "cal") == 2


def test_without_that_yes_it_ends_and_says_so(world):
    world.opened("ask")
    world.answers(("needs_local_action", {"class": "denied"}), after=0.4)
    assert world.bring("--on", "cal", "--slot", "builder") == 1
    assert "needs somebody at that machine" in world.said[-2] and "(denied)" in world.said[-2]
    assert "nothing was started here" in world.said[-1] and "`collab remote-launch`" in world.said[-1]
    assert world.here == []


def test_whoever_the_sessions_policy_refuses_is_told_who_may_ask(world):
    world.opened()
    world.store.set_policy("single", orchestrator_id=world.people["hal"].id, set_by="test")
    assert world.bring("--on", "cal", "--slot", "builder") == 1
    assert "not_orchestrator" in world.text() and "hal may ask for it" in world.text()
    assert "takes launches" not in world.text(), "whoever may not ask is not told which machine is open"
    assert world.ops() == [] and world.here == []


def test_a_name_that_is_nobodys_or_is_away_sends_nothing(world):
    assert world.bring("--on", "zoe", "--slot", "builder") == 1
    assert "nobody in this session is called zoe" in world.text()
    world.opened()                                          # and gone since: its machine is open, and nobody is there
    left = world.live["app"].state.hub._left
    left[world.people["cal"].id] = time.time() - 3600
    assert world.bring("--on", "cal", "--slot", "builder") == 1
    assert "cal is not here now" in world.text() and "Nothing was sent" in world.text()
    left.clear()
    assert world.bring("--on", "cal", "review") == 1
    assert "--agent KIND" in world.text() and "--slot SLOT" in world.text()
    assert world.ops() == [] and world.here == []


@pytest.mark.parametrize("words", [("--on", "cal", "--wake", "hal"), ("--on", "cal", "--to", "hal", "x"), ("--on", ""), ("--on", " ")])
def test_on_goes_with_neither_wake_nor_to_and_an_empty_name_is_not_here(world, words):
    """`--on "$WHO"` with nothing in it would have started the agent on this machine, on the asker's accounts."""
    world.opened()
    assert world.bring(*words, "--agent", "codex") == 2
    assert world.ops() == [] and world.ops("wake.request") == [] and world.here == []


def test_a_member_on_this_machine_is_where_it_starts_and_that_is_said(world):
    world.local.append("hal")
    assert world.bring("--on", "hal", "--agent", "codex", "review") == 0
    assert "hal is on this machine" in world.said[0] and "HERE" in world.said[0]
    [op] = world.here
    assert "target" not in op and op["body"] == {"brief": "review", "agent_kind": "codex"}


@pytest.mark.parametrize("body, shown", [
    ({"class": "other"}, "their machine gave no reason (other)"),
    ({"class": "missing_cli"}, "the agent's program is not installed there (missing_cli)"),
    ({"class": "other", "detail": station_forward.NO_WINDOW}, f"other: {station_forward.NO_WINDOW}"),
    ({"class": "missing_cli", "detail": "/home/cal/bin/codex is not installed"},
     "the agent's program is not installed there (missing_cli): it sent words of its own, which are not shown"),
    ({}, "no reason was given")])
def test_the_reason_is_the_one_that_came_and_none_is_made_up(world, body, shown):
    world.opened()
    world.answers(("failed", body))
    assert world.bring("--on", "cal", "--slot", "builder") == 1
    assert f"failed there: {shown}" in world.text() and "/home/cal" not in world.text()


def test_a_name_or_a_reason_cannot_paint_on_the_askers_terminal(world):
    """The hub takes no control character in a reason; the command does not lean on that, since a hub is somebody's program."""
    said = []
    world.opened()
    watch = bring_on._Watch(world.ann, None, {"op_id": "op_" + "0" * 32, "body": {}}, {}, "cal", [], lambda t: said.append(t))
    assert watch._ended("2026-12-27T06:00:00Z", {"state": "failed", "class": "x" * 900, "detail": "y" * 900}) == 1
    assert len(said[0]) < 300
    with world.store._lock:
        world.store._db.execute("DELETE FROM machine_owners")
        world.store._db.execute("DELETE FROM remote_launch_grants")
        world.store._db.execute("UPDATE participants SET name=? WHERE id=?", ("cal\x1b[2J", world.people["cal"].id))
        world.store._db.commit()
    assert world.bring("--on", "cal\x1b[2J", "--slot", "builder") == 1
    assert "could not be established" in world.text() and "\x1b" not in world.text()


def test_a_member_that_says_it_is_on_this_machine_starts_nothing_here(world):
    """SHOWN IN REVIEW (M1) with two real stations: the asker's machine id read off the roster, posted by another member as
    its own, and two agents ran on the asker's accounts for one who had asked for them on the other's."""
    world.opened()
    with HubClient(world.live["base"], "cal-token") as hub:
        hub._request("POST", "/ext/collab/v1/stats", json={"machine_id": peers.machine_id(), "stats": {}})
    for owned in (False, True):                             # and with a key that claimed the id before its owner's did
        if owned:
            world.owned("cal", peers.machine_id())
        assert world.bring("--on", "cal", "--agent", "codex", "read the reports") == 1
        assert "could not be established" in world.text() and "Nothing was sent" in world.text()
    assert world.here == [] and world.ops() == []
    # Away as well: a word of the roster's, whoever's it is (S2).
    world.live["app"].state.hub._left[world.people["cal"].id] = time.time() - 3600
    assert world.bring("--on", "cal", "--agent", "codex") == 1 and world.here == []


def test_a_member_that_says_it_is_on_somebody_elses_machine_has_nobody_else_pay(world):
    """`--on hal` went to cal's machine and accounts, and said so only once it had been sent (review S1)."""
    world.opened()
    world.meta("hal", machine_id=THERE)
    world.live["app"].state.store.put_capabilities(world.people["hal"].id, {"rev": 1, "cli": "codex"})
    assert world.bring("--on", "hal", "--slot", "builder", "review") == 1
    assert "opened by cal's key" in world.text() and "Nothing was sent" in world.text()
    # A MACHINE THAT NOBODY'S KEY OPENED is nobody's by any record.
    world.meta("hal", machine_id="m_00000000000000ee")
    assert world.bring("--on", "hal", "--slot", "builder", "review") == 1 and "nobody's key has opened" in world.text()
    assert world.ops() == [] and world.here == []


def test_an_agent_that_a_member_brought_in_stands_for_that_members_machine(world, monkeypatch):
    world.opened()
    world.meta("hal", machine_id=THERE)
    world.live["app"].state.store.put_capabilities(world.people["hal"].id, {"rev": 1, "cli": "codex"})
    real = bring_on._roster
    monkeypatch.setattr(bring_on, "_roster", lambda hub: (lambda found: {**found, "rows": [
        {**row, "launched": {"party": world.people["cal"].id}} if row["name"] == "hal" else row for row in found["rows"]]})(real(hub)))
    world.answers(("failed", {"class": "other"}))
    assert world.bring("--on", "hal", "--slot", "builder") == 1
    assert world.ops()[0]["target"] == {"machine": THERE} and "not asked each time" in world.said[1]


def test_a_request_refused_for_an_older_policy_can_be_made_again_under_its_id(world, monkeypatch):
    """The kept one was sent again as it was, and met the same refusal for ever (review S3)."""
    world.opened()
    world.store.set_policy("shared", set_by="test")
    now = world.store.policy().revision
    revision = [now - 1]
    monkeypatch.setattr(launch_cli, "_with_policy", lambda p, op: {**op, "policy_revision": revision[0]})
    asked = ("--on", "cal", "--slot", "builder", "review", "--request", "op_" + "b" * 32)
    assert world.bring(*asked) == 1 and "stale_policy" in world.text() and "type the same again in some ten seconds" in world.text()
    revision[0] = now
    world.answers(("failed", {"class": "other"}))
    assert world.bring(*asked) == 1 and "stale_policy" not in world.text() and "requested" in world.text()
    assert len(world.ops()) == 1


def test_nothing_is_said_not_to_have_started_that_may_have_and_how_it_ended_can_be_asked_when_its_member_has_gone(world):
    """«Nothing was started» was said of a request that had brought an agent (review S5)."""
    world.opened()
    world.answers(("joined", {"participant": world.people["hal"].id}))
    assert world.bring("--on", "cal", "--slot", "builder") == 0
    op_id = world.ops()[0]["op_id"]
    assert world.bring("--on", "cal", "--slot", "other", "--request", op_id) == 1
    assert f"{op_id} stands as it was" in world.text() and "nothing was started" not in world.text()
    world.meta("cal", machine_id="m_00000000000000aa")
    assert world.bring("--on", "cal", "--request", op_id) == 0 and "joined as hal" in world.text()
    world.store.revoke(world.people["cal"].id)
    assert world.bring("--on", "cal", "--request", op_id) == 0 and "joined as hal" in world.text()


def _interrupt(monkeypatch, where, name):
    def stop(*a, **kw):
        raise KeyboardInterrupt
    monkeypatch.setattr(where, name, stop)


def test_ctrl_c_before_it_is_sent_leaves_nothing(world, monkeypatch):
    world.opened()
    with monkeypatch.context() as m:
        _interrupt(m, bring_on, "_roster")
        assert world.bring("--on", "cal", "--slot", "builder") == 130 and "Nothing was sent" in world.text()
    # QUEUED, AND NOT YET GONE OUT: the listener sent it later, and an agent started after the person had stopped (S4).
    from collab.client.operations import Outbox
    with monkeypatch.context() as m:
        _interrupt(m, launch_cli, "_send_from_outbox")
        assert world.bring("--on", "cal", "--slot", "builder") == 130
    op_id = re.search(r"op_\w+", world.said[-1]).group()
    assert "is taken back" in world.said[-1]
    assert Outbox(world.ann.dir).due(now=time.time() + 3600) == [] and world.ops() == []
    assert world.bring("--take-back", op_id) == 0 and "never taken by the hub" in world.text()


@pytest.mark.parametrize("arrived", [True, False])
def test_ctrl_c_while_it_is_being_sent_says_its_id_and_it_can_be_taken_back(world, monkeypatch, arrived):
    from collab.client.operations import Outbox
    world.opened()
    real = HubClient.submit_op

    def cut(self, op):
        if arrived:
            real(self, op)
        raise KeyboardInterrupt
    with monkeypatch.context() as m:
        m.setattr(HubClient, "submit_op", cut)
        assert world.bring("--on", "cal", "--slot", "builder") == 130
    op_id = re.search(r"op_\w+", world.said[-1]).group()
    assert "may go on" in world.said[-1] and f"--take-back {op_id}" in world.said[-1]
    assert world.bring("--take-back", op_id) == 1 and "at this moment" in world.text(), "the sender's lease"
    with Outbox(world.ann.dir)._db() as db:
        db.execute("UPDATE ops SET lease_until=1")
    assert world.bring("--take-back", op_id) == 0, world.text()
    assert ("A yes that comes now starts nothing" if arrived else "never reached the hub") in world.text()
    assert len(world.ops("launch.status")) == int(arrived)
    if not arrived:
        assert Outbox(world.ann.dir).due(now=time.time() + 3600) == []


def test_ctrl_c_while_it_is_watched_leaves_the_request_going_and_says_so(world, monkeypatch):
    world.opened()
    with monkeypatch.context() as m:
        _interrupt(m, bring_on._Watch, "_look")
        assert world.bring("--on", "cal", "--slot", "builder") == 130
    op_id = world.ops()[0]["op_id"]
    assert "the request goes on" in world.said[-1] and f"--request {op_id}" in world.said[-1] and f"--take-back {op_id}" in world.said[-1]


@pytest.mark.parametrize("life", [3, 3600])
def test_an_agent_that_joins_after_the_requests_end_is_not_known_to_the_asker(world, monkeypatch, life):
    """A yes in the last seconds: the hub takes no `joined` once the request is over. An hour of it is made old here."""
    from collab.client.hub_client import OpRefused
    monkeypatch.setattr(bring_on, "WATCH", 0.0)
    world.opened("ask")
    with monkeypatch.context() as m:
        m.setattr(schema, "TTL_MAX", life)
        assert world.bring("--on", "cal", "--slot", "builder", "review") in (1, 3)
    op_id = world.ops()[0]["op_id"]
    world.report(op_id, "reserved")
    world.report(op_id, "started")
    with world.store._lock:
        seq, raw = world.store._db.execute("SELECT seq, payload FROM events WHERE kind='op' ORDER BY seq LIMIT 1").fetchone()
        event = json.loads(raw)
        event["ts"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - life - 5))
        world.store._db.execute("UPDATE events SET payload=? WHERE seq=?", (json.dumps(event), seq))
        world.store._db.execute("UPDATE operations SET expires_at=? WHERE op_id=?", (time.time() - 5, op_id))
        world.store._db.commit()
    with pytest.raises(OpRefused) as late:
        world.report(op_id, "joined", participant=world.people["hal"].id)
    assert late.value.code == "expired"
    monkeypatch.setattr(bring_on, "LAST_WORD", 0.5)
    assert world.bring("--on", "cal", "--request", op_id) == 1
    assert "not known how it ended" in world.said[-1] and "An agent may be there" in world.said[-1]


def test_what_comes_back_names_nothing_of_the_other_machine(world):
    world.opened()
    world.answers("started", ("failed", {"class": "no_profile"}))
    world.bring("--on", "cal", "--slot", "builder", "review")
    assert THERE not in world.text() and peers.machine_id() not in world.text()


def test_it_waits_as_long_as_the_request_lives_and_then_says_what_stands(world, monkeypatch):
    """A request that was taken and never spoken of again: the hub says nothing of it, and the command must not hang."""
    monkeypatch.setattr(schema, "TTL_DEFAULT", 2)
    monkeypatch.setattr(bring_on, "LAST_WORD", 0.5)
    monkeypatch.setattr(bring_on, "_operation", (lambda real: lambda *a, **kw: {**real(*a, **kw), "ttl_seconds": 2})(bring_on._operation))
    world.opened()
    world.answers("started")
    began = time.monotonic()
    assert world.bring("--on", "cal", "--slot", "builder") == 1
    assert time.monotonic() - began < 8
    last, op_id = world.said[-1], world.ops()[0]["op_id"]
    assert "not known how it ended" in last and "«started there»" in last and "An agent may be there" in last
    assert f"collab bring --on cal --request {op_id}" in last and world.here == []


def test_a_hub_that_goes_away_meanwhile_is_said_once_and_asked_again(world, monkeypatch):
    world.opened()
    real, fails = HubClient.ops_feed, iter([True] * 4)

    def sometimes(self, after=0, **kw):
        from collab.client.hub_client import HubError
        if next(fails, False):
            raise HubError("away")
        return real(self, after, **kw)
    monkeypatch.setattr(HubClient, "ops_feed", sometimes)
    world.answers(("joined", {"participant": world.people["hal"].id}))
    assert world.bring("--on", "cal", "--slot", "builder") == 0
    assert world.text().count("does not answer just now") == 1 and "joined as hal" in world.text()


@pytest.mark.parametrize("page", [{}, {"participants": 3}, {"participants": [4]}, {"participants": [], "served_at": float("nan")},
                                  {"participants": [], "served_at": 1e300}, {"participants": [{"id": "p", "capabilities": {"station": 5}}]}])
def test_a_page_that_makes_no_sense_ends_in_no_traceback(world, page):
    class Hub:
        def capabilities(self, **_):
            return page

        def ops_feed(self, after):
            return {"operations": [7, {"event": 3}, {"event": {"body": {"op": {"body": 2}}}}, {"event": {"ts": 9, "body": {"op": {
                "op_id": op["op_id"], "body": {}}}}}, {"event": {"ts": None, "body": {"op": {"kind": "launch.status", "body": {
                    "of": op["op_id"], "state": "failed", "class": 8, "detail": []}}}}}], "cursor": -4, "committed_seq": "x"}
    op, said = {"op_id": "op_" + "0" * 32, "body": {"slot": "x"}}, []
    assert bring_on._Watch(world.ann, Hub(), op, {"executor": "p"}, "cal", [{"id": "p", "name": "cal", "cap_rev": 2}], said.append).run() == 1
    assert "failed there: no reason was given" in said[1]


def _cost(work):
    def cpu():
        used = resource.getrusage(resource.RUSAGE_SELF)
        return used.ru_utime + used.ru_stime
    before, began, peak = cpu(), time.monotonic(), resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    work()
    return cpu() - before, time.monotonic() - began, (resource.getrusage(resource.RUSAGE_SELF).ru_maxrss - peak) / 1024


def _watched(world, monkeypatch, handler, life=6):
    """The wait alone, for a request that lives `life` seconds, against a hub that answers as `handler` does."""
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class Peer(BaseHTTPRequestHandler):
        asked = 0

        def do_GET(self):
            type(self).asked += 1
            try:
                handler(self)
            except OSError:
                pass                                        # the reader hung up, as it should

        def log_message(self, *_):
            pass
    server = ThreadingHTTPServer(("127.0.0.1", 0), Peer)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(bring_on, "EVERY", 1.0)
    monkeypatch.setattr(bring_on, "LAST_WORD", 0.0)
    monkeypatch.setattr(HubClient, "check_host", lambda self, **kw: None)
    op = {"op_id": schema.new_op_id(), "kind": "launch.request", "session": "s_test", "body": {"slot": "x"},
          "target": {"machine": THERE}, "ttl_seconds": life}
    said, codes = [], []
    try:
        with HubClient(f"http://127.0.0.1:{server.server_port}", "t") as hub:
            cost = _cost(lambda: codes.append(bring_on._Watch(world.ann, hub, op, {"seq": 5}, "cal", [], said.append).run()))
    finally:
        server.shutdown()
        server.server_close()
    assert codes == [1] and "not known how it ended" in said[-1], said
    return cost, Peer.asked


def _send(peer, body):
    peer.send_response(200)
    peer.send_header("Content-Type", "application/json")
    peer.send_header("Content-Length", str(len(body)))
    peer.end_headers()
    peer.wfile.write(body)


def test_a_hub_that_always_has_more_costs_neither_a_core_nor_the_memory(world, monkeypatch):
    """2 MiB a page and «there is more» for ever: 53 pages and 1.35 s of CPU in 6.9 s, +13 MiB, the server's half of it
    included, since it runs in this process. After `CATCH_UP` pages it is one a second, for the request's life."""
    seq = [10]
    junk = [{"event": {"body": {"op": {"kind": "x", "body": {"of": "y" * 900}}}}, "outcome": None}] * 1900

    def flood(peer):
        seq[0] += 1
        _send(peer, json.dumps({"operations": junk, "cursor": seq[0], "committed_seq": 2**50}).encode())
    (cpu, wall, grew), asked = _watched(world, monkeypatch, flood)
    print(f"\nflood: {asked} pages, {cpu:.2f} s CPU in {wall:.1f} s, +{grew:.0f} MiB")
    assert asked <= bring_on.CATCH_UP + 8 and wall < 25 and grew < 120


@pytest.mark.parametrize("how", ["silent", "trickle", "no end"])
def test_a_hub_that_says_nothing_or_never_finishes_holds_it_for_the_requests_life_only(world, monkeypatch, how):
    """For a request that lives 6 s: silent 11.0 s and 0.03 s of CPU, trickling 15.1 s and 0.08 s, a body without an end
    6.1 s and 0.09 s, +3 MiB. One exchange may outlast the request by its own 15 s, and no more."""
    def answer(peer):
        if how == "silent":
            time.sleep(30)
        elif how == "trickle":
            peer.send_response(200)
            peer.send_header("Content-Length", "1000000")
            peer.end_headers()
            for _ in range(300):
                peer.wfile.write(b" ")
                time.sleep(0.1)
        else:
            peer.send_response(200)
            peer.end_headers()
            while True:
                peer.wfile.write(b"x" * 1024 * 1024)
    (cpu, wall, grew), asked = _watched(world, monkeypatch, answer)
    print(f"\n{how}: {asked} asked, {cpu:.3f} s CPU in {wall:.1f} s, +{grew:.0f} MiB")
    assert wall < 6 + 16 + 2 and grew < 60


def test_nothing_of_collabs_own_asks_another_machine_by_itself():
    """Auto-start, a retry or a review pass that came this way would spend somebody else's accounts with nobody asking."""
    src = Path(bring_on.__file__).parent
    uses = {str(path.relative_to(src)) for path in src.rglob("*.py") if re.search(r"import bring_on\b|bring_on import|[\"']--on[\"']", path.read_text())}
    assert uses == {"launch_cli.py", "cli.py"}, uses
    assert (src / "launch_cli.py").read_text().count("bring_on.run(") == 1
    assert not hasattr(cli.build_parser().parse_args(["start"]), "on"), "`collab start` starts here"
    assert cli.build_parser().parse_args(["bring", "x"]).on is None
    assert isinstance(cli.build_parser(), argparse.ArgumentParser)


def test_with_the_host_away_the_whole_reason_is_given(world, monkeypatch):
    """It was cut at 200 characters, in the middle of its last sentence: «This request was n). Nothing was sent now»; and so was
    the reason why a request could not be taken back."""
    from collab.client.hub_client import HubError
    reason = "cannot reach this session's host at https://127.0.0.1:40561: " + "a reason of some length " * 10 + "This request was not sent"

    def away(*_, **__):
        raise HubError(reason)
    monkeypatch.setattr(bring_on, "WATCH", 0.2)
    world.opened("ask")
    assert world.bring("--on", "cal", "--slot", "builder", "review") == 3
    op_id = world.ops()[0]["op_id"]
    monkeypatch.setattr(bring_on, "_roster", away)
    assert world.bring("--on", "cal", "--slot", "builder", "another") == 1 and f"({reason})" in world.text()
    monkeypatch.setattr(launch_cli, "_hub", away)
    assert world.bring("--take-back", op_id) == 1 and f"({reason})" in world.text()
    assert len(world.ops()) == 1 and world.here == []
