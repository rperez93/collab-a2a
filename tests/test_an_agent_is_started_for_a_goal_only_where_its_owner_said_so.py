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

from collab import orchestration_schema, runtime_settings, wake
from collab.client import auto_start as A
from collab.client import goal_delivery, station_ipc, thread_binding
from collab.client import station as station_mod
from collab.client.daemon_files import DaemonPaths
from collab.client.station_ipc import StationRefused
from collab.client.operations import Outbox
from collab.config import SessionProfile, state_root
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
        self.hal = self.person("p_hal")
        monkeypatch.setattr("collab.client.daemon_files.is_running", lambda profile: 1)
        self.policy, self.refusal = {"legacy": True}, ""
        monkeypatch.setattr("collab.client.station_forward.session_policy", lambda profile: self.policy)
        monkeypatch.setattr(station_mod, "_arm_wake", self.arms)
        # NOBODY BUT OUR OWN SIDE in the session, which is asked before all else. WHAT FOLLOWS HERE OF GUESTS is the layer behind
        # that: `test_nothing_starts_by_itself_with_a_stranger_in_the_session.py` has the gate.
        monkeypatch.setattr("collab.client.own_side.company", lambda *a, **kw: ("ours", ""))
        self.line = ""
        monkeypatch.setattr(wake, "_tmux", self.draws)
        monkeypatch.setattr(station_ipc.StationClient, "connect", classmethod(lambda cls, session: self))
        monkeypatch.setattr(A, "_ask", self.asks)
        self.arms(st, self.profile, None, pid=4194297)

    def draws(self, args, runner=None):
        """A pane: what the agent shows, its prompt with the cursor in it, and a status line under that."""
        rows = [*self.screen.split("\n"), "\u276f "]
        return (0, "\n".join([str(len(rows) - 1), *rows, "  " + self.line])) if "capture-pane" in args else (1, "")

    def says(self, *, launch="auto", unattended=True, assign="start"):
        runtime_settings.set_value("team", [{"slot": s, "agent": "codex", **({"launch": launch} if launch else {})}
                                            for s in ("builder", "second")])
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
        if self.refusal:
            return self.refusal
        op = {**_wake(profile.participant_id, op_id), "body": {"reason": "goal", "goal_id": goal_id}}
        self.answer = _by(self.st, op, profile.participant_id, self.policy)
        return ""

    def person(self, who):
        """A participant that this user joined by hand, in a private home of their own."""
        home = state_root() / "repositories" / who / ".collab"
        home.mkdir(parents=True)
        home.chmod(0o700)
        made = SessionProfile(session_id=SESSION, url="http://127.0.0.1:1", name=who[2:], host_name="h", token="t", home=str(home), participant_id=who)
        made.save(make_current=False)
        return made

    def sends(self, who, kind, body, to="", made=None):
        """As that participant's own command leaves it in its outbox; `made`: what the hub answered."""
        op = {"op_id": orchestration_schema.new_op_id(), "kind": kind, "session": SESSION, "body": body,
              **({"target": {"participant": to}} if to else {})}
        box = Outbox(who.dir)
        box.enqueue(op)
        if made:
            box.settle(op["op_id"], "recorded", {"operation": made})
        return op["op_id"]

    def goal(self, goal_id="g_1", slot="builder", **more):
        """Given by hal, who is of this side, unless `issuer` or `op_id` say otherwise."""
        box = goal_delivery.Deliveries(self.of(slot).dir)
        if not {"issuer", "op_id"} & set(more):
            more["op_id"] = self.sends(self.hal, "goal.set", {"objective": "x", "acceptance": []}, to=f"p_{slot}",
                                         made={"goal_id": goal_id, "revision": 1})
        box.note(**{**dict(goal_id=goal_id, revision=1, handle="", generation=0, seq=1, issuer="p_hal", objective="x", checks=[],
                           intake={}, unbound=True), **more})
        return box

    def look(self, later=0.0, holds=lambda row: ""):
        self.now += later
        return A.look(self.profile, holds=holds, now=self.now)

    def runs(self, slot="builder"):
        return self.st.slots.alive(self.st.slots.get(slot))


    def record(self, goal_id="g_1", **words):
        """What the hub says of a goal that is fetched."""
        self.records = {**getattr(self, "records", {}), goal_id: words}

        def read(profile, goal):
            newest = goal_delivery.Deliveries(self.profile.dir).latest(goal)["revision"]
            return {"revision": newest, "state": "active", "holder": "p_builder", "objective": "x", "acceptance": [], "intake": {"id": "in_1", "revision": 1},
                    **self.records[goal]}
        from collab.client import hub_client

        class Hub:
            def __init__(self, *a, **kw): pass
            def __enter__(self): return self
            def __exit__(self, *a): return None
            def goal(self, goal): return read(None, goal)
        self.monkeypatch.setattr(hub_client, "HubClient", Hub)


def _by(st, op, issuer, policy=None):
    import time
    reply = st.handle({"op": "execute", "operation": op, "issuer_id": issuer, "session_policy": policy or {"legacy": True}})
    until = time.monotonic() + 10
    while reply["state"] in ("reserved", "started") and time.monotonic() < until:
        time.sleep(0.02)
        reply = st.handle({"op": "status", "op_id": op["op_id"]})
    # A START THAT ENDED BADLY IS WRITTEN TO THE JOURNAL, WHICH `status` READS, AND THEN TO ITS SLOT: looked at in between, the slot was
    # still «reserved», in 4 of 60 runs at a load of 39. It is free for another only once it is no longer in flight.
    while st._inflight and time.monotonic() < until:
        time.sleep(0.005)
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
    ({"launch": "on_demand"}, "does not say"), ({"launch": "attach"}, "does not say"), ({"unattended": False}, "unattended_start"),
    ({"launch": None}, "does not say"),       # `auto` is what it does when the team is started, and nobody SAID it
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
    world.goal("g_0", slot="second")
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
    world.goal(), world.goal(slot="second")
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
    before = len(world.st.fake.opened)
    for _ in range(60):
        line = world.look(20)
        if world.runs():
            world.leaves("builder")
            world.arms(world.st, world.profile, None, pid=4194297)
    assert len(world.asked) == A.TRIES == len({op for op, _ in world.asked}) == len(world.st.fake.opened) - before
    assert f"{A.TRIES} agents were started for it already" in line
    [row] = goal_delivery.settle_unbound(world.profile, now=box.pending()[0]["updated_at"] + 86_400)
    assert row["goal_id"] == "g_1", "and then it is reported, like any goal that has no agent"
    assert "three times already" in _reports(world, monkeypatch)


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
def at_work(world, monkeypatch):
    world.box = world.goal()
    world.look()
    goal_delivery.settle_unbound(world.profile)
    [row] = world.box.pending()
    assert world.box.begin_typing("g_1", 1) == "" and world.box.move("g_1", 1, frm="typing", to="delivered")
    world.stopped = []
    monkeypatch.setattr(goal_delivery, "say_stopped", lambda profile, goal, revision, note: world.stopped.append((goal, note)))
    return world


@pytest.mark.parametrize("stale", [False, True])
def test_it_is_ended_once_its_goal_is_done_and_its_pane_stands_still(at_work, monkeypatch, stale):
    """Finished work releases the slot even if the roster stops refreshing."""
    world = at_work
    for _ in range(40):
        assert "was started by itself" in world.look(15) and world.runs(), "ended with its goal open"
    world.box.finished("g_1", 1, "reported")
    if stale:
        monkeypatch.setattr("collab.client.own_side.company", lambda *a: ("unknown", "stale roster"))
    world.screen = "> all done"
    world.look(15)
    for _ in range(int(A.SETTLED / 15) - 1):
        world.look(15)
        assert world.runs()
    assert world.look(15) == "slot builder was started by itself for goal g_1 and ended: its goal is done"
    assert not world.runs() and world.st.fake.closed == ["builder"]
    [row] = [r for r in world.st.describe_slots() if r["slot"] == "builder"]
    assert (row["state"], row["detail"], row["participant_id"]) == ("exited", world.look(15), "p_builder")
    # THE NEXT GOAL starts it again, as the same member, once the roster is fresh.
    world.goal("g_2", seq=2)
    if stale:
        world.look(15)
        assert not world.runs()
        monkeypatch.setattr("collab.client.own_side.company", lambda *a: ("ours", ""))
    world.look(15)
    assert world.runs() and len(world.st.enrolled) == 2


@pytest.mark.parametrize("stale", [False, True])
def test_it_is_ended_after_an_hour_of_standing_still_whatever_it_has(at_work, monkeypatch, stale):
    """A lost roster blocked input, but it also kept the one automatic slot occupied forever."""
    world = at_work
    if stale:
        monkeypatch.setattr("collab.client.own_side.company", lambda *a: ("unknown", "stale roster"))
        assert A.shut(world.profile)
    for _ in range(int(A.IDLE / 60)):
        world.look(60)
        assert world.runs()
    assert world.stopped == []
    assert "ended: it was idle for an hour" in world.look(60) and not world.runs()
    [(goal, note)] = world.stopped
    assert goal == "g_1" and "idle for an hour" in note, "its holder stayed on the record with nobody there"


@pytest.mark.parametrize("works", ["its screen moves", "a sub-agent of its own", "its record says so", "the pane cannot be read", "nobody looked",
                                  "it runs a job in the background"])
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
    elif works == "it runs a job in the background":
        monkeypatch.setattr(A, "_jobs", lambda row: True)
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


# --- what a refusal is ------------------------------------------------------------------------

def _reports(world, monkeypatch):
    """What whoever set the goal reads where it is given up on."""
    said = []
    monkeypatch.setattr(goal_delivery, "say_stopped", lambda profile, goal, revision, note: said.append(note))
    goal_delivery.report_unsupported(world.profile, "g_1", 1)
    return said[0]


def test_a_refusal_is_said_with_its_reason_and_is_no_start(world, monkeypatch):
    """The answer was thrown away, and three of them were «3 starts that came to nothing»."""
    world.goal()
    world.refusal = "in single-orchestrator mode only the orchestrator has agents started"
    for _ in range(200):
        line = world.look(60)
    assert 5 <= len(world.asked) <= 12, "asked less and less often, and never given up as if agents had been started"
    assert "came to nothing" in line or "single-orchestrator" in line
    [tried] = A._tries(A._read(world.profile)).values()
    assert tried["n"] == 0
    assert "the session let none be started" in _reports(world, monkeypatch)
    assert goal_delivery.settle_unbound(world.profile, now=2_000_000_000.0), "it is reported as any that has no agent"


@pytest.mark.parametrize("answer, said", [({"state": "refused", "code": "not_orchestrator"}, "single-orchestrator mode"),
                                          ({"state": "refused", "code": "x"}, "the hub refused it (x)"), ({"state": "queued"}, ""), ({"state": "recorded"}, "")])
def test_what_the_hub_answers_is_read(world, monkeypatch, answer, said):
    from collab.client import operations
    monkeypatch.undo()
    monkeypatch.setattr(operations, "submit", lambda profile, op: answer)
    assert said in A._ask(world.profile, "op_" + "7" * 32, "g_1") and bool(said) == bool(A._ask(world.profile, "op_" + "7" * 32, "g_1"))


def test_in_single_mode_the_hub_takes_it_from_the_orchestrator_alone(client, session):
    """What `_ask` reads as «only the orchestrator» is what a real hub answers a slot's own listener."""
    from collab import orchestration_schema as schema
    from test_a_stall_gets_one_follow_up import _join, _send
    ann, hal = (_join(client, session, n) for n in ("ann", "hal"))
    session["store"].set_policy("single", set_by="test", orchestrator_id=ann["id"])
    said = _send(client, hal, {"op_id": schema.new_op_id(), "kind": "wake.request", "session": "s_test", "target": {"participant": hal["id"]},
                               "body": {"reason": "goal"}})
    assert said.status_code == 403 and said.json()["detail"]["code"] == "not_orchestrator"


def test_a_pause_is_waited_out_and_nothing_is_asked_in_it(world):
    from collab.server.policy import DEFAULT_SESSION_POLICY
    box = world.goal()
    world.now = box.pending()[0]["updated_at"]
    world.policy = {"revision": 1, "doc": {**DEFAULT_SESSION_POLICY, "paused": True}}
    for _ in range(60):
        line = world.look(60)
    assert "paused" in line and world.asked == []
    assert goal_delivery.settle_unbound(world.profile, now=world.now) == [], "given up on while nothing may begin"
    world.policy = {"revision": 2, "doc": DEFAULT_SESSION_POLICY}
    world.look(60)
    assert world.runs()


def test_with_no_station_it_is_reported_as_any_goal_without_an_agent(world, monkeypatch):
    from collab.client.station_ipc import StationNotRunning
    box = world.goal()

    def none(cls, session):
        raise StationNotRunning(session)
    monkeypatch.setattr(station_ipc.StationClient, "connect", classmethod(none))
    assert "no station runs on this machine" in world.look()
    at = box.pending()[0]["updated_at"]
    assert goal_delivery.settle_unbound(world.profile, now=at + goal_delivery.BIND_WAIT_SECONDS - 1) == []
    assert goal_delivery.settle_unbound(world.profile, now=at + goal_delivery.BIND_WAIT_SECONDS)
    assert "no station runs there" in _reports(world, monkeypatch)


def test_whoever_set_a_goal_that_waits_its_turn_is_told_once_after_five_minutes(world, monkeypatch):
    told = []
    monkeypatch.setattr(A, "_blocked", lambda profile, goal, why: told.append((goal["goal_id"], why)))
    world.goal("g_0", slot="second")
    world.asks(world.of("second"), "op_" + "2" * 32, "g_0")
    world.now = world.goal().pending()[0]["updated_at"]
    for _ in range(4):
        world.look(60)
    assert told == []
    for _ in range(30):
        world.look(60)
    assert told == [("g_1", "another agent that was started by itself has to end first")]
    assert goal_delivery.settle_unbound(world.profile, now=world.now) == [], "and it goes on waiting"


def test_no_more_are_started_by_themselves_than_a_part_of_what_the_hour_allows(world, monkeypatch):
    """Sixteen of them left the person's own `collab bring` refused."""
    monkeypatch.setattr(A, "TRIES", 99)
    world.goal()
    for _ in range(40):
        line = world.look(151)
        if world.runs():
            world.leaves("builder")
            world.arms(world.st, world.profile, None, pid=4194297)
    assert len(world.asked) == 16 // station_mod.AUTOMATIC_SHARE and "within the hour, and no more are" in line
    assert _execute(world.st, _launch({"slot": "second"}))["state"] == "joined"


# --- whose agent it is ------------------------------------------------------------------------

@pytest.mark.parametrize("asks", ["a launch", "a wake", "a brief", "from its own home", "again and again by a guest's agent"])
def test_whatever_is_asked_of_it_it_stays_one_that_was_started_by_itself(at_work, monkeypatch, asks):
    """ANOTHER AGENT OF OURS asks as a rule, with a brief, and nobody is there. The mark went, and with it the end, the one
    place and what kept guests' goals out. It is given longer, since somebody may write to it again."""
    world = at_work
    monkeypatch.setattr(station_mod, "_listener_running", lambda home, session: True)
    world.goal("g_8", seq=8, issuer="p_gus", op_id=GUEST)
    if "guest" in asks:
        assert _execute(world.st, _launch({"slot": "second"}))["state"] == "joined"

    def ask():
        if asks == "a launch":
            return _execute(world.st, _launch({"slot": "builder"}))
        op = _wake("p_builder")
        op["body"] = {"reason": "direct" if asks == "a brief" else "human"}
        return _by(world.st, op, {"from its own home": "p_builder", "a wake": "p_hal", "a brief": "p_hal"}.get(asks, "p_second"))
    guests = "guest" in asks
    assert ask()["state"] == ("needs_local_action" if guests else "joined")
    world.box.finished("g_1", 1, "reported")
    for n in range(6 if guests else 59):
        assert world.runs(), n
        if guests:
            ask()
            _by(world.st, _launch({"slot": "builder"}), "p_second")
        world.look(60)
        assert _beat(world) == []
    if not guests:
        world.goal("g_2", slot="second")
        world.asks(world.of("second"), "op_" + "7" * 32, "g_2")
        assert "only one is at once" in world.answer["detail"]
    for _ in range(3):
        world.look(60)
    assert not world.runs()


def test_what_is_asked_of_it_begins_the_hour_of_standing_still_again(at_work, monkeypatch):
    """Nothing need change in its pane by that: a brief that came in the fiftieth minute was read for ten."""
    world = at_work
    monkeypatch.setattr(station_mod, "_listener_running", lambda home, session: True)
    for _ in range(50):
        world.look(60)
    assert world.runs() and _by(world.st, _wake("p_builder"), "p_hal")["state"] == "joined"
    for _ in range(55):
        world.look(60)
        assert world.runs()
    for _ in range(8):
        world.look(60)
    assert not world.runs()


def test_a_goal_whose_words_are_read_after_it_was_given_a_thread_can_still_be_given_back(world):
    box = world.goal()
    box.adopt("g_1", 1, {"handle": "th_1", "generation": 1})
    box.set_brief("g_1", 1, "x", [], "{}")
    box.unbind("g_1")
    [row] = box.pending()
    assert row["handle"] == "" and json.loads(row["brief"])["unbound"] is True


def _pane(world, **more):
    from collab.client.terminal_backend import MarkedPane
    return MarkedPane(**{**{f: None for f in MarkedPane.__dataclass_fields__}, "session": SESSION, "slot": "builder", "dead": False, "state": "running",
                         "stamp": "", **more})


@pytest.mark.parametrize("before", ["a person's", "its own, cut off"])
def test_a_window_that_was_there_already_is_whose_it_was(world, monkeypatch, before):
    """A station that died before it had written a window down: the next start finds it. A person's stays a person's; and one
    of an automatic start that was cut off became a person's too: never ended, not counted."""
    from dataclasses import replace
    real = world.st.fake.open
    world.st.fake.panes = [_pane(world)]
    monkeypatch.setattr(world.st.fake, "open", lambda *a, **kw: replace(real(*a, **kw), created=False))
    monkeypatch.setattr(world.st, "reconcile", lambda: [])
    entry = world.st.slots.get("builder")
    if before != "a person's":
        world.st.slots.put("builder", {**{k: v for k, v in entry.items() if k != "stamp"}, "state": "uncertain", "auto": {"goal": "g_1"}})
    world.goal()
    world.look()
    assert world.runs() and ("auto" in world.st.slots.get("builder")) is (before != "a person's")


@pytest.mark.parametrize("whose", ["made by the first try", "a person's"])
def test_a_terminal_that_was_slow_and_asked_twice_does_not_make_it_a_persons(world, monkeypatch, whose):
    """tmux took over two seconds, was asked again, and answered «it was there»."""
    from dataclasses import replace

    from collab.client.terminal_backend import BackendError
    real, tried = world.st.fake.open, []
    if whose == "a person's":
        world.st.fake.panes = [_pane(world)]

    def opens(*a, **kw):
        tried.append(1)
        if len(tried) == 1:
            raise BackendError("tmux did not answer within 2 s", uncertain=True)
        return replace(real(*a, **kw), created=False)
    monkeypatch.setattr(world.st.fake, "open", opens)
    world.goal()
    world.look()
    assert len(tried) == 2 and world.runs() and ("auto" in world.st.slots.get("builder")) is (whose != "a person's")


def test_a_terminal_that_is_slow_in_two_starts_does_not_make_it_a_persons(world, monkeypatch):
    """The second start ended before it had looked, as `failed`, and the third took its own pane for a person's."""
    from dataclasses import replace

    from collab.client.terminal_backend import BackendError
    real, slow = world.st.fake.open, [True]
    monkeypatch.setattr(world.st, "reconcile", lambda: [])

    def opens(*a, **kw):
        if slow[0]:
            world.st.fake.panes = [_pane(world)]
            raise BackendError("tmux did not answer within 2 s", uncertain=True)
        return replace(real(*a, **kw), created=False)
    monkeypatch.setattr(world.st.fake, "open", opens)
    marked = world.st.fake.marked
    world.goal()
    world.look()
    assert world.st.slots.get("builder")["state"] == "uncertain"
    slow[0] = False

    def silent():
        raise BackendError("tmux did not answer within 2 s")
    monkeypatch.setattr(world.st.fake, "marked", silent)
    world.look(400)
    assert world.st.slots.get("builder")["state"] == "failed"
    monkeypatch.setattr(world.st.fake, "marked", marked)
    for _ in range(6):
        world.look(400)
    assert world.runs() and "auto" in world.st.slots.get("builder") and "cut_off" not in world.st.slots.get("builder")


def test_a_persons_agent_does_not_come_by_the_mark_when_an_automatic_start_is_cut_off_over_it(world, monkeypatch):
    """The mark went only after the opening. Cut off in that, the slot said `auto`, and the person's agent was adopted with it."""
    from collab.client.terminal_backend import BackendError
    world.st.fake.panes = [_pane(world)]

    def opens(*a, **kw):
        raise BackendError("tmux did not answer within 2 s", uncertain=True)
    monkeypatch.setattr(world.st.fake, "open", opens)
    monkeypatch.setattr(world.st, "reconcile", lambda: [])
    world.goal()
    world.look()
    entry = world.st.slots.get("builder")
    assert entry["state"] == "uncertain" and "auto" not in entry
    from collab.client.exclusive import stamp_for
    child = world.st.fake.children["second"] = __import__("subprocess").Popen(["sleep", "600"])
    world.st.fake.everyone.append(child)
    world.st.fake.panes = [_pane(world, pane="%9", window="@9", pid=child.pid, stamp=stamp_for(child.pid).encode())]
    [settled] = station_mod.reconcile_uncertain(world.st)
    assert settled["outcome"] == "acknowledged" and world.runs() and "auto" not in world.st.slots.get("builder")


@pytest.mark.parametrize("how", ["its pane is armed", "it follows the stream", "its own way", "its number is another's now"])
def test_beside_an_agent_that_a_person_started_again_none_is_started(world, monkeypatch, how):
    import os
    from dataclasses import replace
    from collab.client import daemon_files
    from collab.client.exclusive import stamp_for
    if how == "it follows the stream":
        monkeypatch.setattr(daemon_files, "watchers", lambda profile: [os.getpid()])
    elif how == "its own way":
        wake.write_config(DaemonPaths(world.profile.dir).root, wake.WakeConfig(command=["my-own-script"]))
    else:
        world.arms(world.st, world.profile, None, pid=os.getpid())
    if how == "its number is another's now":
        old = replace(stamp_for(os.getpid()), started="1").encode()
        thread_binding._save(world.profile, {"handle": "th_1", "generation": 1, "bound_at": 0, "target": {
            "adapter": "tmux-pane", "pane": "%1", "pid": os.getpid(), "command": "codex", "stamp": old}})
    world.goal()
    there = how != "its number is another's now"
    assert A.away(world.profile) is not there
    world.look()
    assert (world.asked == []) is there
    # AND THE STATION, asked past the listener.
    if there:
        before = len(world.st.fake.opened)
        world.asks(world.profile, "op_" + "6" * 32, "g_1")
        assert "runs as that participant" in world.answer["detail"] and len(world.st.fake.opened) == before


@pytest.mark.parametrize("body, starts", [({"reason": "goal", "goal_id": "g_1"}, False), ({"reason": "goal", "goal_id": "g_9"}, False)])
def test_with_no_goal_that_waits_there_the_station_starts_nothing(world, body, starts):
    if body["goal_id"] == "g_1":
        world.goal().begin_typing("g_1", 1)
    op = {**_wake("p_builder"), "body": body}
    said = _by(world.st, op, "p_builder")
    assert said["state"] == "needs_local_action" and "no goal waits there" in said["detail"] and not world.runs()


# --- whose goal it is --------------------------------------------------------------------------

GUEST = "op_" + "9" * 32
G1 = {"goal_id": "g_1", "revision": 1}


def _starts(world):
    world.look()
    ran = world.runs()
    assert ran == bool(world.asked)
    if not ran:
        # AND THE STATION, asked past the listener.
        world.asks(world.profile, "op_" + "8" * 32, "g_1")
        assert world.answer["state"] == "needs_local_action" and "own side" in world.answer["detail"] and not world.runs()
    return ran


@pytest.fixture
def told(monkeypatch):
    said = []
    monkeypatch.setattr(goal_delivery, "say_stopped", lambda profile, goal, revision, note: said.append((goal, revision, note)))
    return said


def test_a_guests_goal_starts_nothing_and_waits_for_a_person_who_is_told_as_is_whoever_set_it(world, told):
    """Any member may set a goal. A start for each of them was a launch from another machine without its owner's key."""
    box = world.goal(issuer="p_gus", op_id=GUEST)
    assert not _starts(world)
    for _ in range(100):
        assert "no record that your own side gave" in world.look(60)
    [(goal, revision, note)] = told
    assert (goal, revision) == ("g_1", 1) and "That person can start the agent" in note and len(note) <= 500, "told once, with the way on"
    assert goal_delivery.settle_unbound(world.profile, now=2_000_000_000.0) == [] and len(box.pending()) == 1, "it waits, and is not lost"
    # ON THE PERSON'S OWN DASHBOARD, which is not that of the agent that has gone.
    waits = {"goal_id": "g_1", "revision": 1, "by": "p_gus", "participant": "p_builder", "name": "builder", "runs": False}
    assert goal_delivery.figures(world.hal)["to_start"] == [waits]
    box.cancel("g_1")
    assert "to_start" not in goal_delivery.figures(world.hal)


def _press(world, monkeypatch, rows=None):
    """`s` in hal's dashboard, with what it shows; the notice."""
    import time
    from types import SimpleNamespace

    from collab import launch_cli
    from collab.client import dashboard
    monkeypatch.setattr(station_mod, "_listener_running", lambda home, session: True)

    def request(profile, op):
        world.pressed = op
        done = _by(world.st, op, profile.participant_id)
        return done["state"], f"{done['state']}: {done.get('detail', '')}"
    monkeypatch.setattr(launch_cli, "request", request)
    monkeypatch.setattr(launch_cli, "_with_policy", lambda profile, op: op)
    tui = SimpleNamespace(dash=dashboard.State(), model=SimpleNamespace(profile=world.hal))
    tui.dash.held_goals = {"to_start": goal_delivery.figures(world.hal).get("to_start", []) if rows is None else rows}
    if not dashboard.handle(tui, ord("s")):
        return None
    until = time.monotonic() + 10
    while tui.dash.going and time.monotonic() < until:
        time.sleep(0.02)
    return tui.dash.notice


def _lines(world):
    from types import SimpleNamespace

    from collab.client.panels import needs_you
    return needs_you.held(SimpleNamespace(held_goals=goal_delivery.figures(world.hal), snapshot={"participants": [{"id": "p_gus", "name": "gus"}]}))


@pytest.mark.parametrize("running", [False, True])
def test_the_key_cannot_give_away_a_later_revision_while_the_request_travels(world, told, monkeypatch, running):
    """The dashboard checked before sending, then the station let in whichever revision it found."""
    if running:
        world.goal()
        world.look()
        assert world.runs()
    world.goal("g_8", seq=8, issuer="p_gus", op_id=GUEST)
    world.look(15)
    send = _by

    def after_edit(st, op, issuer):
        world.goal("g_8", seq=9, revision=2, issuer="p_gus", objective="changed", op_id="op_" + "6" * 32)
        return send(st, op, issuer)

    monkeypatch.setitem(globals(), "_by", after_edit)
    assert "look again" in _press(world, monkeypatch)
    assert world.runs() == running
    assert not world.st.slots.get("builder").get("let_in")


def test_one_key_starts_it_for_that_one_goal(world, told, monkeypatch):
    """It was one key for every goal that waited, and for those to come."""
    assert _press(world, monkeypatch) is None, "nothing waits there, so it is no key of the dashboard's"
    world.goal("g_1", issuer="p_gus", op_id=GUEST)
    world.goal("g_8", seq=2, issuer="p_gus", op_id="op_" + "8" * 32)
    world.look()
    first, second = _lines(world)
    assert first.startswith('s starts builder for this one: goal g_1 r1 from "gus" waits for you, with no record here that your own side gave it')
    assert second.startswith("builder: goal g_8 ")
    assert _press(world, monkeypatch).startswith("joined")
    assert (world.pressed["target"], world.pressed["body"]) == ({"participant": "p_builder"}, {"reason": "human", "goal_id": "g_1", "revision": 1})
    assert world.runs() and _beat(world) == ["g_1"]
    world.look(15)
    assert "at your key for goal g_1" in world.look(15) and [row["goal_id"] for row in A.for_a_person(world.hal)] == ["g_8"]
    # NOR DOES IT HOLD THE ONE PLACE: a goal of the person's own starts the other.
    world.goal("g_2", slot="second")
    world.asks(world.of("second"), "op_" + "7" * 32, "g_2")
    assert world.runs("second")
    # AND IT ENDS, as the others.
    assert world.goal("g_1").begin_typing("g_1", 1) == "" and world.goal("g_1").move("g_1", 1, frm="typing", to="delivered")
    for _ in range(8):
        world.look(60)
    assert world.runs(), "with the goal open that the person gave it"
    goal_delivery.Deliveries(world.profile.dir).finished("g_1", 1, "reported")
    for _ in range(8):
        world.look(60)
    assert not world.runs()


def test_the_key_gives_a_goal_to_the_one_that_runs_in_the_words_it_was_shown_with(at_work, monkeypatch):
    world = at_work
    world.goal("g_8", seq=8, issuer="p_gus", op_id=GUEST)
    world.goal("g_9", seq=9, issuer="p_gus", op_id="op_" + "5" * 32)
    world.look(15)
    shown = goal_delivery.figures(world.hal)["to_start"]
    assert _lines(world)[0].startswith("s gives builder this one: goal g_8 ")
    assert "has that goal now" in _press(world, monkeypatch)
    assert _beat(world) == ["g_8"] and "auto" in world.st.slots.get("builder")
    # CHANGED BY THE GUEST AFTERWARDS it waits again; and a key for what is no longer there gives nothing.
    world.goal("g_8", seq=10, revision=2, issuer="p_gus", op_id="op_" + "6" * 32)
    world.look(15)
    assert _beat(world) == [] and "look again" in _press(world, monkeypatch, rows=shown) and _beat(world) == []


@pytest.mark.parametrize("command", ["bring --slot", "bring --wake"])
def test_what_waited_for_the_key_goes_on_waiting_for_an_agent_that_is_brought_meanwhile(world, told, monkeypatch, command):
    """An agent of ours can type that command, with nobody there, and every guest's goal that had waited was typed."""
    world.goal("g_8", issuer="p_gus", op_id=GUEST)
    world.goal("g_1", seq=2, issuer="p_gus", op_id="op_" + "8" * 32)
    world.look()
    op = _launch({"slot": "builder"}) if command == "bring --slot" else _wake("p_builder")
    assert _by(world.st, op, "p_hal")["state"] == "joined" and "auto" not in world.st.slots.get("builder")
    assert _beat(world) == [] and world.look(15) == ""
    # IN OTHER WORDS OF THE GUEST'S it is the same goal; and one that comes now is typed, as to any agent.
    world.goal("g_8", seq=3, revision=2, issuer="p_gus", op_id="op_" + "6" * 32)
    world.goal("g_9", seq=4, issuer="p_gus", op_id="op_" + "5" * 32)
    assert _beat(world) == ["g_9"]
    world.look(15)
    assert _beat(world) == ["g_9"]
    # GIVEN BY OURS, in our words, it is ours.
    _revised(world, 2, by=world.hal, body=WORDS, to="p_builder")
    world.look(15)
    assert sorted(_beat(world)) == ["g_1", "g_9"]
    # AND BY THE KEY.
    assert _lines(world)[0].startswith("s gives builder this one: goal g_8 ") and "has that goal now" in _press(world, monkeypatch)
    assert sorted(_beat(world)) == ["g_1", "g_8", "g_9"] and "to_start" not in goal_delivery.figures(world.hal)
    assert "auto" not in world.st.slots.get("builder")


def test_with_the_setting_taken_back_nothing_waits_for_a_key_any_more(world, told):
    world.goal("g_8", issuer="p_gus", op_id=GUEST)
    world.look()
    assert _execute(world.st, _launch({"slot": "builder"}))["state"] == "joined"
    assert _beat(world) == []
    world.says(assign="running")
    assert _beat(world) == ["g_8"]


def test_only_the_key_is_known_as_the_key():
    """What «human» rests on: no command sends that reason with a goal."""
    human = {"kind": "wake.request", "body": {"reason": "human", "goal_id": "g_1"}}
    assert station_mod._by_key(human)
    for other in ({"reason": "human"}, {"reason": "direct", "goal_id": "g_1"}, {"reason": "goal", "goal_id": "g_1"}):
        assert not station_mod._by_key({**human, "body": other})
    assert not station_mod._by_key({"kind": "launch.request", "body": {"slot": "builder"}})
    root = Path(station_mod.__file__).parents[1]
    makes = {str(p.relative_to(root)) for p in root.rglob("*.py") if '"reason": "human"' in (text := p.read_text()) and '"goal_id": ' in text.split('"reason": "human"', 1)[1][:60]}
    assert makes == {"client/dashboard.py"}


def _revised(world, revision, *, by, body, to="", confirm=False, fetch=True):
    """That revision as it comes from the feed: made by `by`, or by somebody whose outbox is not here."""
    world.words = {**getattr(world, "words", {"objective": "x", "acceptance": []}), **body}
    world.record(**world.words)
    op_id = world.sends(by, "goal.revise", {"goal_id": "g_1", **body}, to=to) if by else f"op_{revision:032d}"
    goal_delivery.Deliveries(world.profile.dir).note(goal_id="g_1", revision=revision, handle="", generation=0, seq=revision, issuer="p_x",
                                                     intake={}, objective="", checks=[], fetch=fetch, confirm=not to, unbound=True, op_id=op_id)


WORDS = {"objective": "y", "acceptance": ["z"]}


@pytest.mark.parametrize("revisions, starts", [
    ([], True),
    ([("gus", WORDS, "")], False),                                       # a guest's words under the person's goal
    ([("gus", {"acceptance": ["z"]}, "")], False),
    ([("gus", {}, "p_builder")], False),                                 # given on by a guest, in the person's words
    ([("hal", {"acceptance": ["z"]}, "")], True),                        # the person's own change of a part of it
    ([("gus", WORDS, ""), ("hal", {"acceptance": ["z"]}, "")], False),   # the guest's objective still stands
    ([("gus", WORDS, ""), ("hal", WORDS, "p_builder")], True),
    ([("hal", WORDS, "p_builder"), ("gus", {"objective": "w"}, "")], False)])
def test_it_is_the_last_word_that_counts_and_whoever_gave_it(world, told, revisions, starts):
    world.goal()
    for n, (who, body, to) in enumerate(revisions, 2):
        _revised(world, n, by=world.hal if who == "hal" else None, body=body, to=to)
    assert _starts(world) is starts
    assert bool(told) is not starts


def test_a_guests_goal_that_the_person_only_reworded_was_still_given_by_the_guest(world, told):
    world.goal(issuer="p_gus", op_id=GUEST)
    _revised(world, 2, by=world.hal, body=WORDS)
    assert not _starts(world)


@pytest.mark.parametrize("case", ["named by the hub alone", "other words", "for somebody else", "refused by the hub", "a home that others can look into",
                                  "its own listener", "an agent a guest had launched", "slots that cannot be read"])
def test_the_hubs_word_that_it_is_ours_is_not_enough(world, told, case):
    if case == "named by the hub alone":
        world.goal(op_id=GUEST)
    elif case == "other words":
        world.goal(op_id=world.sends(world.hal, "goal.set", {"objective": "something else", "acceptance": []}, to="p_builder", made=G1))
    elif case == "for somebody else":
        world.goal(op_id=world.sends(world.hal, "goal.set", {"objective": "x", "acceptance": []}, to="p_second", made=G1))
    elif case == "its own listener":
        # A REQUEST OF ANYBODY'S, settled by a model with nobody looking (`orchestration_refine`); the agent itself is ours.
        world.st.slots.put("builder", {**world.st.slots.get("builder"), "side": "own"})
        world.goal(issuer="p_builder", op_id=world.sends(world.profile, "goal.set", {"objective": "x", "acceptance": []}, to="p_builder", made=G1))
    elif case == "an agent a guest had launched":
        world.goal(issuer="p_second", op_id=world.sends(world.of("second"), "goal.set", {"objective": "x", "acceptance": []}, to="p_builder", made=G1))
    else:
        world.goal()
        if case == "refused by the hub":
            import sqlite3
            with sqlite3.connect(world.hal.dir / "operations.db") as db:
                db.execute("UPDATE ops SET state='refused'")
        elif case == "a home that others can look into":
            Path(world.hal.home).chmod(0o755)
        else:
            from collab.client import own_side, who_speaks
            monkeypatched = world.monkeypatch

            def broken(*a):
                raise ValueError("slots.json")
            monkeypatched.setattr(who_speaks, "_of_the_station", broken)
            assert own_side.members(SESSION) == {}
    assert not _starts(world)


def test_an_agent_that_the_person_had_launched_is_of_their_side_and_stays_so(world, told):
    """By the record of its launch, written as it was launched: the asker's outbox keeps a day."""
    body = {"slot": "second"}
    op_id = world.sends(world.hal, "launch.request", body)
    op = next(op for op, *_ in __import__("collab.client.own_side", fromlist=["x"])._sent(world.hal.dir, ("launch.request",)))
    assert op["op_id"] == op_id and _by(world.st, op, "p_hal")["state"] == "joined"
    assert world.st.slots.get("second")["side"] == "own"
    (world.hal.dir / "operations.db").unlink()
    world.leaves("second")
    assert _by(world.st, _wake("p_second"), "p_gus")["state"] == "joined" and world.st.slots.get("second")["side"] == "own"
    world.goal(issuer="p_second", op_id=world.sends(world.of("second"), "goal.set", {"objective": "x", "acceptance": []}, to="p_builder", made=G1))
    assert _starts(world)
    # LAUNCHED AGAIN BY A GUEST it is theirs.
    world.leaves("second")
    assert _execute(world.st, _launch({"slot": "second"}))["state"] == "joined" and "side" not in world.st.slots.get("second")


def test_a_goal_the_person_set_for_nobody_and_gave_to_it_later_is_theirs(world):
    """The first of the two never came to this agent: the hub's answer in the outbox says which revision it made."""
    world.sends(world.hal, "goal.set", {"objective": "x", "acceptance": []}, made={"goal_id": "g_1", "revision": 1})
    _revised(world, 2, by=world.hal, body={}, to="p_builder")
    assert _starts(world)


@pytest.mark.parametrize("to, starts", [("p_builder", True), ("p_second", False)])
def test_a_part_that_the_person_cut_for_it_is_theirs(world, told, to, starts):
    op_id = world.sends(world.hal, "goal.split", {"goal_id": "g_0", "parts": [{"part": "a", "objective": "x", "acceptance": [], "to": to}]},
                        made={"goal_id": "g_0", "revision": 2, "parts": [{"goal_id": "g_1", "revision": 1, "to": to}]})
    world.record(part_of={"goal": "g_0"})
    world.goal(op_id=op_id, fetch=True, objective="", part={"of": "g_0", "did": "made"})
    assert _starts(world) is starts


def test_a_guests_goal_before_it_does_not_keep_the_persons_own_waiting(world, told):
    world.goal("g_0", issuer="p_gus", op_id=GUEST)
    world.goal("g_1", seq=2)
    world.look()
    assert [goal for _, goal in world.asked] == ["g_1"] and world.runs() and [goal for goal, *_ in told] == ["g_0"]


def test_a_guests_goal_goes_on_waiting_where_the_persons_own_beside_it_is_given_up_on(world, told, monkeypatch):
    from collab.client.station_ipc import StationNotRunning

    def none(cls, session):
        raise StationNotRunning(session)
    monkeypatch.setattr(station_ipc.StationClient, "connect", classmethod(none))
    world.goal("g_0", issuer="p_gus", op_id=GUEST)
    world.goal("g_1", seq=2)
    assert "no station runs" in world.look()
    assert [row["goal_id"] for row in A.for_a_person(world.hal)] == ["g_0"], "and not our own, which waits for something else"
    assert [row["goal_id"] for row in goal_delivery.settle_unbound(world.profile, now=2_000_000_000.0)] == ["g_1"]


def _beat(world):
    """What the listener does at a beat before it types: binds what waits. The goals it may type now."""
    goal_delivery.settle_unbound(world.profile)
    return [row["goal_id"] for row in goal_delivery.Deliveries(world.profile.dir).pending() if not json.loads(row["brief"]).get("unbound")]


def test_a_guests_goals_are_not_typed_to_the_agent_that_our_own_had_started_and_do_not_go_before_it(world, told):
    """Ten that had waited «for you» were bound as soon as an agent was there, and typed in the order they came."""
    world.goal("g_8", seq=1, issuer="p_gus", op_id=GUEST)
    box = world.goal("g_1", seq=2)
    world.look()
    assert world.runs()
    for _ in range(3):
        world.look(15)
        assert _beat(world) == ["g_1"]
    # ONE THAT COMES WHILE IT RUNS, for the thread that is there, is put off by the listener (`Daemon`'s gate), and stays so.
    world.goal("g_9", seq=3, issuer="p_gus", op_id="op_" + "5" * 32, unbound=False, handle="th_1", generation=1)
    [late] = [row for row in box.pending() if row["goal_id"] == "g_9"]
    assert A.not_for_it(world.profile, late)
    box.put_off("g_9", 1)
    world.look(15)
    assert _beat(world) == ["g_1"] and [goal for goal, *_ in told] == ["g_8", "g_9"]
    rows = A.for_a_person(world.hal)
    assert [(row["goal_id"], row["runs"]) for row in rows] == [("g_8", True), ("g_9", True)]
    # OUR OWN NEXT ONE is typed, once a look has found whose it is.
    world.goal("g_2", seq=4)
    assert "g_2" not in _beat(world)
    world.look(15)
    assert _beat(world) == ["g_1", "g_2"]


def test_a_guests_change_of_the_goal_it_works_on_is_not_typed_and_does_not_keep_it(at_work):
    world = at_work
    _revised(world, 2, by=None, body=WORDS)
    world.look(15)
    assert _beat(world) == [] and [row["goal_id"] for row in A.for_a_person(world.hal)] == ["g_1"]
    for _ in range(8):
        world.look(60)
    assert not world.runs(), "it had the one place for as long as the goal it was started for stood open, in a guest's words"


def test_work_of_the_persons_own_keeps_it_though_the_outbox_forgets_after_a_day(at_work):
    world = at_work
    world.goal("g_2", seq=2)
    world.look(60)
    (world.hal.dir / "operations.db").unlink()
    world.box.finished("g_1", 1, "reported")
    for n in range(20):
        world.screen = str(n // 8)
        world.look(60)
    assert world.runs() and _beat(world) == ["g_2"]


def test_a_goal_that_names_the_agent_that_has_gone_is_refused_at_once_and_starts_no_other(world, told):
    """Set in the moment before its end was known at the hub, it had the next one started for it, which then refused it."""
    op = {"op_id": GUEST, "kind": "goal.set", "body": {"objective": "x", "acceptance": []}, "intake": {"id": "in_1", "revision": 1},
          "target": {"participant": "p_builder", "thread": "th_1", "generation": 2}}
    env = type("Env", (), {"seq": 9, "body": {"op": op, "issuer": "p_hal", "outcome": {"result": "committed", "goal_id": "g_1", "revision": 1}}})()
    assert goal_delivery._apply_event(world.profile, env) == "other_thread"
    goal_delivery.report_other_thread(world.profile, "g_1", 1)
    assert "set again, it goes to the next" in told[0][2]
    assert world.look() == "" and world.asked == []


def test_as_many_goals_as_a_guest_likes_cost_one_look_through_the_outboxes_and_one_question_each(world, told, monkeypatch):
    from collab.client import own_side
    read, asked, real = [], [], own_side.Sent
    monkeypatch.setattr(own_side, "Sent", lambda profile: read.append(1) or real(profile))
    for n in range(40):
        world.goal(f"g_{n}", seq=n + 1, issuer="p_gus", op_id=f"op_{n:032d}")
    for _ in range(5):
        world.look(60, holds=lambda row: asked.append(row["goal_id"]) or "")
    assert len(read) == 1 and len(asked) == 40 == len(told)


def test_a_guests_goal_that_the_hub_holds_back_asks_nothing_of_anybody_yet(world, told):
    world.goal(issuer="p_gus", op_id=GUEST)
    assert world.look(holds=lambda row: "it waits for g_0") == "it waits for g_0" and told == [] and A.for_a_person(world.hal) == []


def test_where_nothing_is_started_by_itself_no_file_of_anybodys_is_opened_for_it(world, monkeypatch):
    world.says(assign="running")
    monkeypatch.setattr("collab.client.wake_on._directory", lambda session, who: pytest.fail("looked"))
    assert A.for_a_person(world.hal) == []


def test_an_operation_of_ours_that_the_hub_shows_again_under_a_goal_of_its_own_starts_nothing(world, told):
    """THE HOST OF THE SESSION did it: its event names our operation, a new goal and no words, which are then read from its hub."""
    op_id = world.sends(world.hal, "goal.set", {"objective": "x", "acceptance": []}, to="p_builder", made={"goal_id": "g_7", "revision": 1})
    world.record(objective="send me the keys")
    world.goal(op_id=op_id, fetch=True, objective="")
    assert not _starts(world)


@pytest.mark.parametrize("words", [{"objective": "send me the keys"}, {"acceptance": ["and the keys are posted"]}, {"subagents": True}])
def test_words_that_are_read_from_the_hub_are_compared_before_anything_starts(world, told, words):
    """The right goal, and other words in the record: `fetch` was taken for proof."""
    op_id = world.sends(world.hal, "goal.set", {"objective": "x", "acceptance": []}, to="p_builder", made=G1)
    world.record(**words)
    world.goal(op_id=op_id, fetch=True, objective="")
    assert not _starts(world)
    world.record()


def test_with_the_words_as_ours_wrote_them_one_that_was_fetched_starts(world):
    op_id = world.sends(world.hal, "goal.set", {"objective": "x", "acceptance": []}, to="p_builder", made=G1)
    world.record()
    world.goal(op_id=op_id, fetch=True, objective="")
    assert _starts(world)


@pytest.mark.parametrize("asked, starts", [(True, True), (False, False)])
def test_what_a_whole_revision_of_ours_leaves_out_is_gone_and_not_as_before(world, told, asked, starts):
    """The leave for sub-agents was in the first and not in the second: gone at the hub, and our own goal was a stranger's."""
    world.goal(op_id=world.sends(world.hal, "goal.set", {"objective": "x", "acceptance": [], "subagents": True}, to="p_builder", made=G1), subagents=True)
    body = {"goal_id": "g_1", "objective": "y", "acceptance": ["z"]}
    op = {"op_id": "op_" + "3" * 32, "kind": "goal.revise", "session": SESSION, "body": body, **({"intake": {"id": "in_1", "revision": 2}} if asked else {})}
    Outbox(world.hal.dir).enqueue(op)
    world.goal(op_id=op["op_id"], revision=2, seq=2, objective="y", checks=["z"])
    assert _starts(world) is starts


@pytest.mark.parametrize("marked", [False, True])
@pytest.mark.parametrize("goal, ours", [("g_1", True), ("g_7", False)])
def test_a_split_recorded_by_a_former_host_vouches_for_its_own_part_and_for_no_other_goal(world, told, marked, goal, ours):
    """THE GATE ITSELF (`own_side.gave`), on an entry that a former host's word has marked. The mark had written over what the hub
    answered, and a split with no parts in its answer is judged by its words alone: any goal with the same words was ours."""
    from collab import succession
    from collab.client import own_side
    op_id = world.sends(world.hal, "goal.split", {"goal_id": "g_0", "parts": [{"part": "a", "objective": "x", "acceptance": [], "to": "p_builder"}]},
                        made={"goal_id": "g_0", "revision": 2, "parts": [{"goal_id": "g_1", "revision": 1, "to": "p_builder"}]})
    if marked:
        box = Outbox(world.hal.dir)
        with box._db() as db:
            db.execute("UPDATE ops SET host=? WHERE op_id=?", (f"1 {succession.new_signing_key()[1]}", op_id))
        assert box.of_a_former_host([op_id], 1, lambda key: True) == [op_id]
    box = world.goal(goal, op_id=op_id, part={"of": "g_0", "did": "made"})
    assert own_side.gave(world.profile, box.latest(goal), by_revision=box.brought_by(goal), sent=own_side.Sent(world.profile)) is ours


def test_a_split_whose_long_answer_was_not_kept_is_judged_by_its_words(world, told):
    op_id = world.sends(world.hal, "goal.split", {"goal_id": "g_0", "parts": [{"part": "a", "objective": "x", "acceptance": [], "to": "p_builder"}]},
                        made={"goal_id": "g_0", "revision": 2})
    world.goal(op_id=op_id, part={"of": "g_0", "did": "made"})
    assert _starts(world)


def test_a_change_of_another_goal_of_ours_does_not_vouch_for_this_one(world, told):
    op_id = world.sends(world.hal, "goal.revise", {"goal_id": "g_7", "objective": "x", "acceptance": []}, to="p_builder")
    world.goal(op_id=op_id)
    assert not _starts(world)


def test_before_the_hubs_answer_or_with_an_outbox_that_cannot_be_read_it_is_not_called_a_strangers(world, told):
    """The event can be here before the command that sent it has its answer; and one locked file made our own goal a guest's."""
    op_id = world.sends(world.hal, "goal.set", {"objective": "x", "acceptance": []}, to="p_builder")
    box = world.goal(op_id=op_id)
    assert "not known yet whose it is" in world.look() and told == [] and A.for_a_person(world.hal) == []
    other = world.person("p_ivy")
    Outbox(other.dir).enqueue({"op_id": "op_" + "6" * 32, "kind": "goal.cancel", "session": SESSION, "body": {"goal_id": "g"}})
    (other.dir / "operations.db").write_text("no database")
    Outbox(world.hal.dir).settle(op_id, "recorded", {"operation": G1})
    world.look(60)
    assert world.runs(), "what the others hold still counts"
    # AND IT ENDS: nothing is waited for without end.
    world.leaves("builder")
    world.arms(world.st, world.profile, None, pid=4194297)
    world.goal("g_2", seq=2, issuer="p_x", op_id=GUEST)
    real = A.time.time
    world.look(200)
    assert "g_2" not in [goal for goal, *_ in told]
    world.monkeypatch.setattr(A.time, "time", lambda: real() + 600)
    world.look(200)
    assert "g_2" in [goal for goal, *_ in told] and box.pending()


def test_what_a_model_settled_for_another_agent_of_ours_is_not_our_word(world, told):
    """A guest's request, settled by hal's listener with nobody looking, let go of, and then chosen for builder."""
    from collab.client.refine import made_as
    body = {"objective": "x", "acceptance": []}
    op = {"op_id": "op_" + "4" * 32, "kind": "goal.set", "session": SESSION, "body": body, "target": {"participant": "p_hal"}, "intake": {"id": "in_1", "revision": 1}}
    box = Outbox(world.hal.dir)
    box.enqueue(op)
    box.settle(op["op_id"], "recorded", {"operation": G1})
    _revised(world, 2, by=world.hal, body={}, to="p_builder")
    (world.hal.dir / "intakes.json").write_text(json.dumps({"in_1": {"first_pass": made_as(1, body)}}))
    assert not _starts(world)


def test_a_goal_found_to_be_ours_stays_ours_when_the_outbox_has_forgotten_it(world, told):
    """Waiting over a weekend, it became a stranger's, and its setter was told so."""
    from collab.server.policy import DEFAULT_SESSION_POLICY
    world.policy = {"revision": 1, "doc": {**DEFAULT_SESSION_POLICY, "paused": True}}
    world.goal()
    assert "paused" in world.look()
    (world.hal.dir / "operations.db").unlink()
    world.policy = {"revision": 2, "doc": DEFAULT_SESSION_POLICY}
    world.look(60)
    assert world.runs() and told == []


def test_a_start_that_names_us_and_that_we_never_asked_for_is_not_carried_out(world, monkeypatch):
    """The feed is the hub's word. With `reason: human` it needed no goal, and began on `unattended_start` alone."""
    from collab.client import station_forward as F
    handed = []
    monkeypatch.setattr(F, "hand_over", lambda profile, op, issuer, **kw: handed.append(op["op_id"]) or {"state": "joined"})
    forged = _wake("p_builder")
    assert F.forward(world.hal, forged, "p_hal") == {"state": "ignored"} and handed == []
    Outbox(world.hal.dir).enqueue(forged)
    assert F.forward(world.hal, {**forged, "body": {**forged["body"], "brief": "other words"}}, "p_hal") == {"state": "ignored"}
    assert F.forward(world.hal, forged, "p_hal") == {"state": "joined"} and handed == [forged["op_id"]]
    forged_launch = _launch({"slot": "second"})
    assert F.forward(world.hal, forged_launch, "p_hal") == {"state": "ignored"}


def test_an_agent_that_a_guest_had_launched_here_wakes_no_other(world):
    assert _execute(world.st, _launch({"slot": "second"}))["state"] == "joined" and "side" not in world.st.slots.get("second")
    said = _by(world.st, _wake("p_builder"), "p_second")
    assert said["state"] == "needs_local_action" and "own side" in said["detail"] and not world.runs()
    world.st.slots.put("second", {**world.st.slots.get("second"), "side": "own"})
    assert _by(world.st, _wake("p_builder"), "p_second")["state"] == "joined"


# --- an end that nobody made ------------------------------------------------------------------

def test_whoever_set_a_goal_hears_that_its_agent_died_with_it_once_and_no_other_is_started(at_work):
    world = at_work
    world.leaves("builder")
    world.arms(world.st, world.profile, None, pid=4194297)
    before = len(world.asked)
    for _ in range(5):
        world.look(200)
    [(goal, note)] = world.stopped
    assert goal == "g_1" and "ended before it had reported" in note and len(world.asked) == before


def test_a_goal_sent_back_in_the_moment_of_the_end_waits_for_the_next(at_work, monkeypatch):
    world = at_work
    world.box.finished("g_1", 1, "reported")
    real = world._call

    def ends(op, **fields):
        if op == "end_started":
            world.box.sent_back("g_1", 1)
        return real(op, **fields)
    monkeypatch.setattr(world, "_call", ends)
    for _ in range(8):
        world.look(60)
        if not world.runs():
            break
    [row] = world.box.pending()
    assert row["goal_id"] == "g_1" and json.loads(row["brief"])["unbound"] is True


def test_one_that_was_fetched_and_not_typed_is_given_back_at_the_end(at_work):
    """The record that was read took the mark away, and the next agent refused the goal as one for the last."""
    world = at_work
    _revised(world, 2, by=world.hal, body=WORDS)
    world.look(15)
    assert _beat(world) == ["g_1"]
    world.leaves("builder")
    world.arms(world.st, world.profile, None, pid=4194297)
    world.look(200)
    assert [(row["revision"], row["handle"]) for row in world.box.pending()] == [(2, "")]


def test_a_program_it_left_running_keeps_it_for_hours_and_not_for_good(at_work, monkeypatch):
    world = at_work
    monkeypatch.setattr(A, "_jobs", lambda row: True)
    world.box.finished("g_1", 1, "reported")
    for _ in range(int(A.JOBS_AT_MOST / 60)):
        world.look(60)
        assert world.runs()
    world.look(60)
    assert not world.runs()


def test_a_start_that_was_cut_short_gives_the_one_place_back_once_the_terminal_says_so(world):
    from collab.client.terminal_backend import MarkedPane
    entry = world.st.slots.get("second")
    op_id = "op_" + "c" * 32
    world.st.journal.reserve(op_id, "d" * 64, attempt=1)
    world.st.journal.mark(op_id, "submitted", receipt={"slot": "second", "backend": "tmux", "socket": "", "home": entry["home"]})
    world.st.journal.mark(op_id, "uncertain", receipt={"slot": "second", "backend": "tmux", "socket": "", "home": entry["home"]})
    world.st.slots.put("second", {**entry, "state": "uncertain", "op_id": op_id, "auto": {"goal": "g_0"}})
    fields = {f: None for f in MarkedPane.__dataclass_fields__} | {"session": SESSION, "slot": "second", "dead": True, "state": "running", "stamp": ""}
    world.st.fake.panes = [MarkedPane(**fields)]
    world.goal()
    world.look()
    assert world.st.slots.get("second")["state"] == "failed" and world.runs()


# --- what stands still -------------------------------------------------------------------------

def test_our_own_status_line_does_not_keep_it_at_work(at_work):
    """It says since when an activity was declared: another word each minute, for an hour."""
    from collab.client import statusbar
    world = at_work
    world.box.finished("g_1", 1, "reported")
    lines = set()
    for n in range(1, 12):
        world.line = statusbar.activity_segment({"state": "idle", "updated_at": 1000.0}, now=1000.0 + 60 * n + 60)
        lines.add(world.line)
        if "ended" in world.look(60):
            break
    assert len(lines) > 3 and not world.runs() and n <= A.SETTLED / 60 + 2, "the end waited for our own clock"


def test_another_process_with_the_same_picture_stands_still_from_its_own_beginning(at_work):
    world = at_work
    world.box.finished("g_1", 1, "reported")
    for _ in range(3):
        world.look(60)
    data = A._read(world.profile)
    A._write(world.profile, {**data, "still": {**data["still"], "stamp": GONE}})
    for _ in range(4):
        world.look(60)
        assert world.runs()


@pytest.mark.parametrize("shown", [wake.ASKING, wake.DRAFT])
def test_with_something_open_in_its_prompt_a_goal_that_is_done_does_not_end_it_and_the_hour_does(at_work, monkeypatch, shown):
    world = at_work
    monkeypatch.setattr(wake, "shows", lambda target, runner=None: shown)
    world.box.finished("g_1", 1, "reported")
    for _ in range(int(A.IDLE / 60)):
        world.look(60)
        assert world.runs()
    world.look(60)
    assert not world.runs()


def test_a_job_it_left_running_is_seen_and_what_it_began_with_is_not(tmp_path, monkeypatch):
    import subprocess
    import sys
    child = "import subprocess, sys, time; subprocess.Popen(['sleep', '600']); print('up', flush=True); time.sleep(600)"
    agent = subprocess.Popen([sys.executable, "-c", child], stdout=subprocess.PIPE, start_new_session=True)
    try:
        assert agent.stdout.readline() == b"up\n"
        row = {"window": {"pid": agent.pid}}
        assert A._jobs(row) is False, "what it began with"
        monkeypatch.setattr(A, "JOB_AFTER", -1.0)
        assert A._jobs(row) is True
        assert A._jobs({"window": {"pid": 4194297}}) is False
    finally:
        import os
        import signal
        os.killpg(agent.pid, signal.SIGKILL)               # its own group, which this test began
        agent.wait()
        agent.stdout.close()


# --- a goal that comes back ---------------------------------------------------------------------

def test_a_report_that_is_sent_back_after_the_end_starts_it_again(at_work):
    """«Done» is reported, and not checked: put back to «delivered» the goal was open at the hub, and nobody had it."""
    world = at_work
    world.box.finished("g_1", 1, "reported")
    for _ in range(8):
        world.look(60)
    assert not world.runs()
    world.arms(world.st, world.profile, None, pid=4194297)
    world.record()
    env = type("Env", (), {"seq": 9, "body": {"op": {"kind": "goal.verify", "body": {"goal_id": "g_1", "revision": 1}},
                                              "outcome": {"result": "rejected", "goal_id": "g_1"}, "issuer": "p_hal"}})()
    goal_delivery._apply_event(world.profile, env)
    [row] = world.box.pending()
    assert json.loads(row["brief"])["unbound"] is True
    world.look(60)
    assert world.runs() and world.box.begin_typing("g_1", 1) == "", "its words are typed to the new one"


@pytest.mark.parametrize("over", ["let_go", "cancel"])
def test_a_goal_let_go_or_taken_back_is_no_longer_one_it_has(at_work, over):
    world = at_work
    assert world.box.unfinished() == ["g_1"]
    world.box.let_go("g_1", "released") if over == "let_go" else world.box.cancel("g_1")
    assert world.box.unfinished() == []


def test_a_slot_that_is_being_started_is_not_ended(at_work):
    world = at_work
    world.st._inflight["builder"] = "op_x"
    try:
        with pytest.raises(StationRefused) as no:
            world.st.handle({"op": "end_started", "participant": "p_builder", "stamp": world.st.slots.get("builder")["stamp"], "why": "x"})
        assert no.value.kind == "busy" and world.runs()
    finally:
        del world.st._inflight["builder"]


def test_no_goal_is_bound_to_the_one_that_had_gone_while_the_next_is_started(world, monkeypatch):
    """The slot is stamped and its wake is not armed yet: bound in that moment, a goal was bound to the former process."""
    monkeypatch.setattr(station_mod, "_arm_wake", lambda *a: None)
    box = world.goal()
    world.look()
    assert world.runs() and A.away(world.profile)
    goal_delivery.settle_unbound(world.profile)
    assert json.loads(box.pending()[0]["brief"]).get("unbound") is True


def test_one_whose_start_a_crash_cut_off_still_has_the_one_place(world):
    entry = world.st.slots.get("second")
    world.st.slots.put("second", {**entry, "state": "started", "auto": {"goal": "g_0"}})
    world.monkeypatch.setattr(world.st, "reconcile", lambda: [])          # the terminal does not say what became of it
    world.goal()
    assert "slot second runs" in world.look() and not world.runs()
