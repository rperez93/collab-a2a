"""An agent started by itself for a goal addressed to it, one at a time, and ended when that is done (`auto_start`).

The owner's rule: «Only slots I marked, one at a time». The faults looked for: a start that somebody did not say on this
machine, for each of the three words; a second agent beside one that runs; the same goal starting one again and again;
one ended that a person started, or that is at work; a goal that waits and nobody is told why.

The station's own handler and journal, with a stand-in for the terminal and for the pane's screen.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from collab import runtime_settings, wake
from collab.client import auto_start as A
from collab.client import goal_delivery, station_ipc, thread_binding
from collab.client import station as station_mod
from collab.client.daemon_files import DaemonPaths
from collab.client.station_ipc import StationRefused
from collab.config import SessionProfile
from test_the_station_launches_once import SESSION, _execute, _launch, _wake, station  # noqa: F401 – a fixture

GONE = "4194297\x1f1\x1fgone"


class World:
    """Two slots, `builder` and `second`, whose agents were started by hand and have gone; builder's listener is ours."""

    def __init__(self, st, monkeypatch, tmp_path):
        self.st, self.monkeypatch, self.now, self.screen, self.asked = st, monkeypatch, 1_000_000.0, "> ", []
        self.says()
        for slot in ("builder", "second"):
            assert _execute(st, _launch({"slot": slot}))["state"] == "joined"
            self.leaves(slot)
        self.profile = self.of("builder")
        monkeypatch.setattr("collab.client.daemon_files.is_running", lambda profile: 1)
        monkeypatch.setattr("collab.client.remote_launch.no_station", lambda session: False)
        monkeypatch.setattr(station_mod, "_arm_wake", self.arms)
        monkeypatch.setattr(wake, "_tmux", lambda args, runner=None: (0, self.screen) if "capture-pane" in args else (1, ""))
        monkeypatch.setattr(station_ipc.StationClient, "connect", classmethod(lambda cls, session: self))
        monkeypatch.setattr(A, "_ask", self.asks)
        self.arms(st, self.profile, None, pid=4194297)

    def says(self, *, launch="auto", unattended=True, assign="start"):
        runtime_settings.set_value("team", [{"slot": s, "agent": "codex", "launch": launch} for s in ("builder", "second")])
        runtime_settings.set_value("launch_profiles", {"codex": {"argv": ["fake-codex"], "unattended_start": unattended}})
        runtime_settings.set_value("orchestration_assign", assign)

    def of(self, slot):
        return SessionProfile.load_from(Path(self.st.slots.get(slot)["home"]) / "sessions" / SESSION)

    def leaves(self, slot):
        child = self.st.fake.children[slot]
        child.kill()
        child.wait()

    def arms(self, st, profile, identity, pid=None):
        pane, pid = ("%1", pid) if identity is None else (identity.pane, identity.pid)
        wake.write_config(DaemonPaths(profile.dir).root, wake.WakeConfig(
            command=wake.recipe("tmux").command(target=pane, pid=str(pid), running="codex", collab="/usr/bin/collab")))

    def _call(self, op, **fields):
        return self.st.handle({"op": op, **fields})

    def asks(self, profile, op_id, goal_id):
        """As the hub and the feed bring it to the station: by its issuer, who is whom it is for."""
        self.asked.append((op_id, goal_id))
        op = {**_wake(profile.participant_id, op_id), "body": {"reason": "goal", "goal_id": goal_id}}
        self.answer = _by(self.st, op, profile.participant_id)

    def goal(self, goal_id="g_1", **more):
        box = goal_delivery.Deliveries(self.profile.dir)
        box.note(**{**dict(goal_id=goal_id, revision=1, handle="", generation=0, seq=1, issuer="p_hal", objective="x", checks=[],
                           intake={}, unbound=True), **more})
        return box

    def look(self, later=0.0, holds=lambda row: ""):
        self.now += later
        return A.look(self.profile, holds=holds, now=self.now)

    def runs(self, slot="builder"):
        return self.st.slots.alive(self.st.slots.get(slot))


def _by(st, op, issuer):
    import time
    reply = st.handle({"op": "execute", "operation": op, "issuer_id": issuer, "session_policy": {"legacy": True}})
    until = time.monotonic() + 10
    while reply["state"] in ("reserved", "started") and time.monotonic() < until:
        time.sleep(0.02)
        reply = st.handle({"op": "status", "op_id": op["op_id"]})
    return reply


@pytest.fixture
def world(station, monkeypatch, tmp_path):  # noqa: F811
    return World(station, monkeypatch, tmp_path)


# --- the start --------------------------------------------------------------------------------

def test_a_goal_starts_its_agent_once_as_the_same_member_and_is_given_to_its_new_thread(world):
    before = len(world.st.fake.opened)
    assert world.look() == "" and world.asked == [], "started for nothing"
    box = world.goal()
    assert goal_delivery.settle_unbound(world.profile, now=box.pending()[0]["updated_at"] + 86_400) == [], "given up on before it was started"
    assert world.look() == "slot builder is being started for goal g_1"
    assert (world.answer["state"], world.answer["participant_id"]) == ("joined", "p_builder")
    assert world.runs() and len(world.st.fake.opened) == before + 1 and len(world.st.enrolled) == 2
    assert world.look(20) == "slot builder was started by itself for goal g_1" and len(world.asked) == 1
    goal_delivery.settle_unbound(world.profile)
    [row] = box.pending()
    bound = thread_binding.load(world.profile)
    assert (row["handle"], row["generation"]) == (bound["handle"], bound["generation"]) and "unbound" not in json.loads(row["brief"])
    assert bound["target"]["pid"] == world.st.fake.children["builder"].pid


@pytest.mark.parametrize("said, word", [
    ({"launch": "on_demand"}, "not set to auto"), ({"launch": "attach"}, "not set to auto"), ({"unattended": False}, "unattended_start"),
    ({"assign": "running"}, "orchestration_assign"), ({"assign": "session"}, "orchestration_assign")])
def test_without_any_one_of_the_three_words_nothing_starts_and_the_person_is_told_which(world, said, word):
    world.says(**said)
    world.goal()
    before = len(world.st.fake.opened)
    line = world.look()
    assert line.startswith("goal g_1 waits, and no agent was started for it: ") and word in line and world.asked == []
    # AND THE STATION HAS THE LAST WORD, whoever asks it.
    world.asks(world.profile, "op_" + "1" * 32, "g_1")
    assert world.answer["state"] == "needs_local_action" and word in world.answer["detail"]
    assert len(world.st.fake.opened) == before


def test_as_shipped_nothing_starts():
    assert runtime_settings.get("orchestration_assign") == "session" and runtime_settings.get("team") == []
    assert A.why_not("builder")


def test_only_one_is_at_once_and_the_other_waits_its_turn(world):
    world.asks(world.of("second"), "op_" + "2" * 32, "g_0")
    assert world.runs("second") and world.st.slots.get("second")["auto"]["goal"] == "g_0"
    world.asked.clear()
    world.goal()
    assert "slot second runs, which was started by itself" in world.look() and world.asked == []
    world.asks(world.profile, "op_" + "3" * 32, "g_1")
    assert world.answer["state"] == "failed" and "only one is at once" in world.answer["detail"] and not world.runs()
    world.leaves("second")
    world.look(20)
    assert world.runs()


def test_one_that_a_person_started_does_not_count(world):
    assert _execute(world.st, _launch({"slot": "second"}))["state"] == "joined"
    assert world.runs("second") and "auto" not in world.st.slots.get("second")
    world.goal()
    world.look()
    assert world.runs()


def test_two_that_ask_at_one_moment_start_one(world):
    from concurrent.futures import ThreadPoolExecutor
    ops = [{**_wake(f"p_{s}", "op_" + n * 32), "body": {"reason": "goal", "goal_id": "g_1"}} for s, n in (("builder", "4"), ("second", "5"))]
    with ThreadPoolExecutor(2) as pool:
        states = sorted(r["state"] for r in pool.map(lambda op: _by(world.st, op, op["target"]["participant"]), ops))
    assert states == ["failed", "joined"] and world.runs() != world.runs("second")


def test_a_goal_the_hub_holds_back_starts_nobody_and_one_behind_it_does(world):
    world.goal()
    assert world.look(holds=lambda row: "goal g_1 waits until g_0 is verified") == "goal g_1 waits until g_0 is verified" and not world.asked
    world.goal("g_2", seq=2)
    world.look(holds=lambda row: "held" if row["goal_id"] == "g_1" else "")
    assert [goal for _, goal in world.asked] == ["g_2"]


def test_a_program_that_ends_at_once_is_started_three_times_and_no_more(world, monkeypatch):
    box = world.goal()
    monkeypatch.setattr(A.time, "time", lambda: world.now)
    monkeypatch.setattr(A, "_ask", lambda profile, op_id, goal_id: world.asked.append((op_id, goal_id)))
    for _ in range(60):
        line = world.look(20)
    assert len(world.asked) == A.TRIES == len({op for op, _ in world.asked})
    assert f"{A.TRIES} starts of slot builder came to nothing" in line
    [row] = goal_delivery.settle_unbound(world.profile, now=box.pending()[0]["updated_at"] + 86_400)
    assert row["goal_id"] == "g_1", "and then it is reported, like any goal that has no agent"


def test_what_cannot_be_written_down_is_not_asked_for(world, monkeypatch):
    world.goal()
    monkeypatch.setattr(A, "_write", lambda profile, data: False)
    assert "could not be written down" in world.look() and world.asked == []


def test_no_thread_is_published_while_nobody_is_there(world):
    from collab.client import capabilities
    assert "binding" not in capabilities.build(world.profile, wake_armed=True)
    world.goal()
    world.look()
    assert capabilities.build(world.profile, wake_armed=True)["binding"]["generation"] >= 1
    world.leaves("builder")
    world.says(assign="running")
    assert "binding" in capabilities.build(world.profile, wake_armed=True), "it goes as it did, where nothing is started by itself"


# --- the end ----------------------------------------------------------------------------------

@pytest.fixture
def at_work(world):
    world.box = world.goal()
    world.look()
    goal_delivery.settle_unbound(world.profile)
    return world


def test_it_is_ended_once_its_goal_is_done_and_its_pane_stands_still(at_work):
    world = at_work
    for _ in range(40):
        assert "was started by itself" in world.look(15) and world.runs(), "ended with its goal open"
    world.box.finished("g_1", 1, "reported")
    world.screen = "> all done"
    world.look(15)
    for _ in range(int(A.SETTLED / 15) - 1):
        world.look(15)
        assert world.runs()
    assert world.look(15) == "slot builder was started by itself for goal g_1 and ended: its goal is done"
    assert not world.runs() and world.st.fake.closed == ["builder"]
    [row] = [r for r in world.st.describe_slots() if r["slot"] == "builder"]
    assert (row["state"], row["detail"], row["participant_id"]) == ("exited", world.look(15), "p_builder")
    # THE NEXT GOAL starts it again, as the same member.
    world.goal("g_2", seq=2)
    world.look(15)
    assert world.runs() and len(world.st.enrolled) == 2


def test_it_is_ended_after_an_hour_of_standing_still_whatever_it_has(at_work):
    world = at_work
    for _ in range(int(A.IDLE / 60)):
        world.look(60)
        assert world.runs()
    assert "ended: it was idle for an hour" in world.look(60) and not world.runs()


@pytest.mark.parametrize("works", ["its screen moves", "a sub-agent of its own", "its record says so", "the pane cannot be read", "nobody looked"])
def test_one_at_work_or_not_seen_is_never_ended(at_work, monkeypatch, works):
    from collab.client import native_goal, own_agents
    world = at_work
    world.box.finished("g_1", 1, "reported")
    if works == "a sub-agent of its own":
        monkeypatch.setattr(own_agents, "running", lambda home: 1)
    elif works == "its record says so":
        monkeypatch.setattr(native_goal, "record", lambda profile: (Path("x"), ""))
        monkeypatch.setattr(native_goal, "found", lambda profile, path: {"idle": False})
    elif works == "the pane cannot be read":
        monkeypatch.setattr(wake, "_tmux", lambda args, runner=None: (1, "no server"))
    for n in range(100):
        world.screen = f"working {n}s" if works == "its screen moves" else world.screen
        world.look(4000 if works == "nobody looked" else 60)
        assert world.runs(), n


def test_what_a_person_started_is_never_ended_by_itself(world):
    assert _execute(world.st, _launch({"slot": "builder"}))["state"] == "joined"
    for _ in range(100):
        assert world.look(60) == ""
    entry = world.st.slots.get("builder")
    with pytest.raises(StationRefused):
        world.st.handle({"op": "end_started", "participant": "p_builder", "stamp": entry["stamp"], "why": "x"})
    assert world.runs() and world.st.fake.closed == []


def test_an_agent_that_was_started_again_meanwhile_is_not_the_one_to_end(at_work):
    world = at_work
    with pytest.raises(StationRefused):
        world.st.handle({"op": "end_started", "participant": "p_builder", "stamp": GONE, "why": "its goal is done"})
    assert world.runs()


def test_a_window_that_does_not_close_is_said_and_the_slot_stays_taken(at_work, monkeypatch):
    from collab.client.terminal_backend import Outcome
    world = at_work
    monkeypatch.setattr(station_mod, "CLOSE_WAIT", 0.1)
    monkeypatch.setattr(world.st.fake, "close", lambda identity: Outcome(False, "refused to close: not ours"))
    world.box.finished("g_1", 1, "reported")
    for _ in range(int(A.SETTLED / 60) + 2):
        line = world.look(60)
    assert "could not be ended" in line and world.runs() and A.started(world.st.slots.get("builder"))


# --- where a person looks ---------------------------------------------------------------------

@pytest.mark.parametrize("armed", [True, False])
def test_the_wakes_own_page_says_what_was_started_or_why_nothing_was(tmp_path, monkeypatch, capsys, armed):
    from collab import cli
    monkeypatch.setenv("COLLAB_HOME", str(tmp_path / "home"))
    profile = SessionProfile(session_id="s_mine", url="http://127.0.0.1:1", name="ann", host_name="h", token="t",
                             home=str(tmp_path / "home"), participant_id="p_ann")
    profile.save(make_current=True)
    paths = DaemonPaths(profile.dir)
    paths.root.mkdir(parents=True, exist_ok=True)
    said = "goal g_1 waits, and no agent was started for it: slot builder is not set to auto in `team`"
    paths.status.write_text(json.dumps({"state": "live", "wake": {"started": said}}))
    if armed:
        wake.write_config(paths.root, wake.WakeConfig(command=["true"]))
    assert cli.main(["wake", "show"]) == 0 and f"by itself {said}" in capsys.readouterr().out
    assert cli.main(["wake", "show", "--json"]) == 0 and json.loads(capsys.readouterr().out)["started"] == said
