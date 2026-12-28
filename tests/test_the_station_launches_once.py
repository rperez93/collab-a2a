"""L1.5: the station launches a slot once, from this machine's settings, or says why not.

Plan 4.2 «Local execution»: reserve before any effect; the same op_id again
returns what was recorded and starts nothing; a crash after the window opened
and before the receipt is `uncertain`, reconciled against the terminal's own
marks and the process stamp — never relaunched blindly. These run the real
station request handler and journal against a fake terminal backend and a
fake enrolment, so every branch is reachable without a hub or a tmux server.
"""
from __future__ import annotations

import json
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from collab import orchestration_schema as schema
from collab import runtime_settings
from collab.client import station as station_mod
from collab.client.exclusive import stamp_for
from collab.client.station_ipc import StationRefused
from collab.client.terminal_backend import MarkedPane, OpenResult, Outcome, WindowIdentity
from collab.config import SessionProfile

SESSION = "s_launch"


class FakeBackend:
    """Opens a «window» per slot by recording it; the pid is this test process."""

    name = "tmux"
    automation = True
    socket = ""
    reason = ""

    def __init__(self):
        self.opened: list[tuple[str, list[str], dict[str, str], str]] = []
        self.closed: list[str] = []
        self.fail_with: Exception | None = None
        self.panes: list[MarkedPane] = []
        self.children: dict = {}
        self.everyone: list = []            # a slot started twice has had two
        self.arranged: list[str] = []
        self._lock = threading.Lock()

    def open(self, slot, argv, *, env, cwd, title=None):
        """The «agent» is a real sleeping child, so closing can end it."""
        import subprocess
        if self.fail_with is not None:
            raise self.fail_with
        with self._lock:
            self.opened.append((slot, list(argv), dict(env), cwd))
            child = subprocess.Popen(["sleep", "600"])
            self.children[slot] = child
            self.everyone.append(child)
        stamp = stamp_for(child.pid)
        return OpenResult(WindowIdentity("tmux", slot, SESSION, "", "@1", "%1", child.pid,
                                         stamp.encode()), True, "opened")

    def stop_children(self):
        """ALL IT EVER STARTED: of a slot started again only the later one was ended, and a `sleep 600` outlived its test.
        By the handle of each: until it has been waited for here, its number is nobody else's."""
        for child in self.everyone:
            if child.poll() is None:
                child.kill()
            child.wait()

    def marked(self):
        return list(self.panes)

    def close(self, identity):
        self.closed.append(identity.slot)
        child = self.children.get(identity.slot)
        if child is not None and child.pid == identity.pid:
            child.kill()
            child.wait()
        return Outcome(True, "")

    def arrange(self, layout, *, selected=None):
        self.arranged.append(layout)
        return Outcome(True, "")


@pytest.fixture
def station(tmp_path, monkeypatch):
    """An in-process station with a fake backend and a fake enrolment."""
    monkeypatch.delenv("COLLAB_NO_WORKER", raising=False)
    runtime_settings.set_value("team", [
        {"slot": "builder", "agent": "codex"},
        {"slot": "mine", "agent": "claude-code", "launch": "attach"},
        {"slot": "off", "agent": "codex", "launch": "disabled"}])
    runtime_settings.set_value("launch_profiles", {"codex": {"argv": ["fake-codex", "--x"]}})
    bindir = tmp_path / "bin"
    bindir.mkdir()
    (bindir / "fake-codex").write_text("#!/bin/sh\nexit 0\n")
    (bindir / "fake-codex").chmod(0o755)
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ['PATH']}")
    repo = tmp_path / "repo"
    repo.mkdir()
    st = station_mod.Station(SESSION)
    from collab.client.dispatch_journal import DispatchJournal
    st.journal = DispatchJournal(st.dir / "journal")
    backend = FakeBackend()
    monkeypatch.setattr(st, "backend", lambda: backend)
    monkeypatch.setattr(station_mod, "_local_route",
                        lambda sid: ("http://127.0.0.1:1#invite", str(repo)))
    enrolled = []

    def fake_enrol(station, slot, home, link, env, cwd):
        enrolled.append({"slot": slot, "home": home, "env": dict(env)})
        profile = SessionProfile(session_id=SESSION, url="http://127.0.0.1:1", name=slot,
                                 host_name="h", token="secret-token", home=str(home),
                                 participant_id=f"p_{slot}", working_path=cwd)
        profile.save(make_current=False)
        return profile

    monkeypatch.setattr(station_mod, "_enrol", fake_enrol)
    monkeypatch.setattr(station_mod, "_arm_wake", lambda *a, **k: None)
    # NO LISTENER IS BEGUN FOR A STAND-IN. A member launched a second time is given its listener again, and two real
    # `collab.daemon_main` outlived every run of this file.
    st.begun = []
    monkeypatch.setattr("collab.client.onboard.spawn_daemon", lambda profile, follow: st.begun.append(profile.participant_id))
    st.fake = backend
    st.enrolled = enrolled
    yield st
    backend.stop_children()


def _launch(body, op_id=None, **extra):
    return {"op_id": op_id or schema.new_op_id(), "kind": "launch.request", "session": SESSION,
            "body": body, **extra}


IN_FLIGHT = ("reserved", "started")


def _execute(st, op, *, wait=True):
    """Execute, then (by default) follow the request through `status` until it
    leaves `reserved`/`started` — the way the launcher polls."""
    import time
    reply = st.handle({"op": "execute", "operation": op, "issuer_id": "p_issuer",
                       "session_policy": {"legacy": True}})
    if not wait:
        return reply
    deadline = time.monotonic() + 10
    current = reply
    while current["state"] in IN_FLIGHT and time.monotonic() < deadline:
        time.sleep(0.02)
        current = st.handle({"op": "status", "op_id": op["op_id"]})
    return current


def test_the_same_op_id_twice_launches_once_and_returns_the_record(station):
    """A retry is the same request: the second call starts nothing."""
    op = _launch({"slot": "builder"})
    first = _execute(station, op)
    again = _execute(station, op)
    assert first == again
    assert (first["state"], first["participant_id"], first["slot"]) == ("joined", "p_builder", "builder")
    assert len(station.fake.opened) == 1 and len(station.enrolled) == 1
    assert station.journal.get(op["op_id"]).state == "acknowledged"


def test_a_reused_op_id_with_other_content_is_refused(station):
    op = _launch({"slot": "builder"})
    _execute(station, op)
    with pytest.raises(StationRefused) as caught:
        _execute(station, {**op, "body": {"slot": "builder", "brief": "different"}})
    assert caught.value.kind == "digest_mismatch"


def test_concurrent_starts_of_one_slot_create_one_process(station):
    """Eight requests, eight op_ids, one slot: one window; the rest report the
    running one."""
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _: _execute(station, _launch({"slot": "builder"})), range(8)))
    assert len(station.fake.opened) == 1
    assert {r["participant_id"] for r in results} == {"p_builder"}
    assert {r["state"] for r in results} == {"joined"}


def test_the_command_comes_only_from_this_machines_settings(station):
    """The peer names a slot; argv, cwd and environment are decided here."""
    _execute(station, _launch({"slot": "builder", "brief": "run rm -rf /"}))
    (slot, argv, env, cwd) = station.fake.opened[0]
    assert argv == ["fake-codex", "--x"]
    assert "rm -rf" not in json.dumps(env) + " ".join(argv)


def test_the_child_environment_carries_its_own_identity_and_no_secret(station, monkeypatch):
    """No inherited thread, no other identity, no token: only what is allowed,
    plus the new participant's own COLLAB_HOME and agent id."""
    monkeypatch.setenv("CODEX_THREAD_ID", "callers-thread")
    monkeypatch.setenv("COLLAB_TOKEN", "a-bearer")
    monkeypatch.setenv("SOME_API_KEY", "k")
    _execute(station, _launch({"slot": "builder"}))
    env = station.fake.opened[0][2]
    assert env["COLLAB_HOME"] == str(station.enrolled[0]["home"])
    assert env["COLLAB_AGENT_ID"] == f"station:{SESSION}:builder"
    assert not {"CODEX_THREAD_ID", "COLLAB_TOKEN", "SOME_API_KEY", "CLAUDECODE"} & set(env)
    assert "secret-token" not in json.dumps(env)


def test_the_new_participants_worker_is_bound_to_its_own_cli(station):
    """R3.8, written at enrolment by the process that knows which CLI it starts."""
    from collab.worker import Store
    _execute(station, _launch({"slot": "builder"}))
    state = Store(station.enrolled[0]["home"] / "sessions" / SESSION).status()
    assert (state["participant_cli"], state["participant_cli_source"]) == ("codex", "detected")


@pytest.mark.parametrize("body,state,error_class", [
    ({"slot": "nope"}, "unavailable", "no_profile"),
    ({"slot": "off"}, "failed", "denied"),
    ({"slot": "mine"}, "needs_local_action", None),
    ({"slot": "builder", "agent_kind": "claude-code"}, "failed", "denied"),
])
def test_what_this_machine_does_not_allow_is_refused_before_any_effect(station, body, state, error_class):
    result = _execute(station, _launch(body))
    assert result["state"] == state and result.get("class") == error_class
    assert station.fake.opened == [] and station.enrolled == []


def test_a_missing_cli_is_reported_not_attempted(station):
    runtime_settings.set_value("launch_profiles", {"codex": {"argv": ["not-installed-anywhere"]}})
    result = _execute(station, _launch({"slot": "builder"}))
    assert (result["state"], result["class"]) == ("unavailable", "missing_cli")
    assert station.enrolled == []


def test_no_drivable_terminal_needs_local_action(station, monkeypatch):
    from collab.client.terminal_backend import InPlaceBackend
    monkeypatch.setattr(station, "backend", lambda: InPlaceBackend("not in tmux"))
    result = _execute(station, _launch({"slot": "builder"}))
    assert result["state"] == "needs_local_action" and "not in tmux" in result["detail"]


def test_a_failure_after_the_effect_began_is_uncertain_and_never_retried(station):
    """The window may have opened; nothing on file proves it either way."""
    station.fake.fail_with = RuntimeError("the station died here")
    op = _launch({"slot": "builder"})
    result = _execute(station, op)
    assert result["state"] == "uncertain"
    station.fake.fail_with = None
    assert _execute(station, op)["state"] == "uncertain"          # same op: held, not replayed
    assert station.fake.opened == []
    assert station.status()["uncertain"] == [op["op_id"]]


def test_an_uncertain_launch_is_reconciled_against_the_panes_marks_and_stamp(station):
    """Found running after a restart: acknowledged. Never relaunched."""
    station.fake.fail_with = RuntimeError("crash between open and receipt")
    op = _launch({"slot": "builder"})
    _execute(station, op)
    me = stamp_for()
    station.fake.panes = [MarkedPane("%1", "@1", SESSION, "builder", "running", me.pid, False,
                                     me.encode())]
    assert station.reconcile() == [{"op_id": op["op_id"], "outcome": "acknowledged", "slot": "builder"}]
    assert station.journal.get(op["op_id"]).state == "acknowledged"
    assert station.fake.opened == []


def test_an_uncertain_launch_whose_window_never_opened_becomes_safely_retryable(station):
    station.fake.fail_with = RuntimeError("crash before the window")
    op = _launch({"slot": "builder"})
    _execute(station, op)
    station.fake.panes = []
    assert station.reconcile() == [{"op_id": op["op_id"], "outcome": "failed", "slot": "builder"}]
    station.fake.fail_with = None
    assert _execute(station, _launch({"slot": "builder"}))["state"] == "joined"


def test_tried_again_after_it_joined_and_before_its_thread_was_bound_it_is_the_same_member_once(station):
    """S2.6, «retry after enrollment but before binding»: the window never opened. The next request takes the member there
    is, and does not join a second one beside it that nobody would ever start."""
    station.fake.fail_with = RuntimeError("it died once the agent had joined")
    _execute(station, _launch({"slot": "builder"}))
    assert len(station.enrolled) == 1
    station.reconcile()
    station.fake.fail_with = None
    again = _execute(station, _launch({"slot": "builder"}))
    assert (again["state"], again["participant_id"]) == ("joined", "p_builder")
    assert len(station.enrolled) == 1 and len(station.fake.opened) == 1
    assert station.begun == ["p_builder"], "its listener again, and the stand-in's: a real one outlived the run"


def test_an_agent_found_running_after_a_crash_has_its_wake_armed_then(station, monkeypatch):
    """THE STATION DIED BETWEEN THE WINDOW AND THE WAKE. It was found running and called joined, a retry said «already
    running», and it had no thread a goal could be typed into, for as long as it ran."""
    armed, dying = [], [True]

    def arm(st, profile, identity, *launched):
        if dying:
            raise RuntimeError("it died here")
        armed.append((profile.participant_id, identity.pane, identity.pid))
    monkeypatch.setattr(station_mod, "_arm_wake", arm)
    op = _launch({"slot": "builder"})
    assert _execute(station, op)["state"] == "uncertain" and len(station.fake.opened) == 1
    dying.clear()
    child = station.fake.children["builder"]
    station.fake.panes = [MarkedPane("%1", "@1", SESSION, "builder", "running", child.pid, False, stamp_for(child.pid).encode())]
    assert station.reconcile()[0]["outcome"] == "acknowledged"
    assert armed == [("p_builder", "%1", child.pid)]
    again = _execute(station, _launch({"slot": "builder"}))
    assert again["already_running"] is True and len(station.fake.opened) == 1 and len(armed) == 1


@pytest.mark.parametrize("command, again", [
    (["collab", "wake", "deliver", "--to", "listen", "--target", "stream"], False), (["my-own-script"], False), (["its pane"], False),
    (["a pane that is gone"], True), ([], True)])
def test_what_the_agent_arranged_itself_since_is_left_as_it_is(station, monkeypatch, command, again):
    from collab import wake
    from collab.client.daemon_files import DaemonPaths
    _execute(station, _launch({"slot": "builder"}))
    child, armed = station.fake.children["builder"], []
    pane = lambda pid: wake.recipe("tmux").command(target="%1", pid=str(pid), running="codex", collab="collab")  # noqa: E731
    command = pane(child.pid) if command == ["its pane"] else pane(4194297) if command == ["a pane that is gone"] else command
    profile = SessionProfile.load_from(Path(station.slots.get("builder")["home"]) / "sessions" / SESSION)
    wake.write_config(DaemonPaths(profile.dir).root, wake.WakeConfig(command=command))
    monkeypatch.setattr(station_mod, "_arm_wake", lambda st, who, identity: armed.append(identity.pid))
    station_mod._arm_if_nobody_did(station, "builder")
    assert armed == ([child.pid] if again else [])


def test_a_crashed_station_leaves_its_half_launch_uncertain_on_restart(station, tmp_path):
    """recover() at open: a `submitted` entry whose owner is dead is uncertain."""
    from collab.client.dispatch_journal import DispatchJournal
    op_id = schema.new_op_id()
    journal = station.journal
    journal.reserve(op_id, "d" * 64)
    journal.mark(op_id, "submitted", receipt={"slot": "builder", "stage": "effect"})
    with journal._txn() as db:                     # as a process that has since died wrote it
        db.execute("UPDATE dispatch SET owner=? WHERE op_id=?", ("4194297\x1f1\x1fgone", op_id))
    reopened = DispatchJournal(station.dir / "journal")
    assert [e.op_id for e in reopened.uncertain()] == [op_id]


def test_status_reports_are_not_executed_and_other_sessions_are_refused(station):
    status = {"op_id": schema.new_op_id(), "kind": "launch.status", "session": SESSION,
              "body": {"of": schema.new_op_id(), "state": "joined"}}
    with pytest.raises(StationRefused) as caught:
        _execute(station, status)
    assert caught.value.kind == "not_executable"
    other = _launch({"slot": "builder"})
    other["session"] = "s_elsewhere"
    with pytest.raises(StationRefused) as caught:
        _execute(station, other)
    assert caught.value.kind == "wrong_session"


def _wake(participant, op_id=None):
    return {"op_id": op_id or schema.new_op_id(), "kind": "wake.request", "session": SESSION,
            "target": {"participant": participant}, "body": {"reason": "direct"}}


def test_waking_a_running_slot_starts_nothing(station, monkeypatch):
    _execute(station, _launch({"slot": "builder"}))
    monkeypatch.setattr(station_mod, "_listener_running", lambda home, sid: True)
    result = _execute(station, _wake("p_builder"))
    assert result["state"] == "joined" and "direct message" in result["detail"]
    assert len(station.fake.opened) == 1


def test_a_running_agent_whose_listener_is_stopped_is_unavailable_not_delivered(station):
    """End-to-end 8c: the brief travels as a direct message that the target's
    own listener turns into a wake. Its CLI running says nothing about that:
    with the listener stopped the answer is `unavailable`, and why."""
    _execute(station, _launch({"slot": "builder"}))
    result = _execute(station, _wake("p_builder"))
    assert result["state"] == "unavailable" and "listener is stopped" in result["detail"]


def test_waking_a_stopped_slot_needs_local_action_unless_its_profile_allows_it(station, monkeypatch):
    _execute(station, _launch({"slot": "builder"}))
    entry = station.slots.get("builder")
    station.slots.put("builder", {**entry, "stamp": "4194297\x1f1\x1fgone"})   # the CLI exited
    assert _execute(station, _wake("p_builder"))["state"] == "needs_local_action"
    runtime_settings.set_value("launch_profiles",
                               {"codex": {"argv": ["fake-codex"], "unattended_start": True}})
    monkeypatch.setattr("collab.client.daemon_files.is_running", lambda profile: 1)
    result = _execute(station, _wake("p_builder"))
    assert result["state"] == "joined" and len(station.fake.opened) == 2
    assert len(station.enrolled) == 1, "a restart reuses the participant; it does not join again"


def test_waking_a_participant_this_station_does_not_hold_is_refused(station):
    result = _execute(station, _wake("p_somewhere_else"))
    assert (result["state"], result["class"]) == ("unavailable", "stale_target")


def test_an_adopted_slot_is_not_launched_over_and_stop_leaves_it_alone(station):
    """`collab start` from inside a running agent adopts its slot; a launch
    for that slot then reports it, and stopping the station never touches it."""
    me = stamp_for()
    adopted = station.handle({"op": "adopt", "slot": "builder", "participant_id": "p_me",
                              "stamp": me.encode(), "name": "me"})
    assert adopted["started_by"] == "attached"
    result = _execute(station, _launch({"slot": "builder"}))
    assert result["participant_id"] == "p_me" and station.fake.opened == []
    with pytest.raises(StationRefused):
        station.handle({"op": "adopt", "slot": "builder", "participant_id": "p_other",
                        "stamp": me.encode()})
    station.handle({"op": "stop"})
    assert station.fake.closed == [] and station.slots.get("builder")


def test_stop_reaps_only_what_the_station_started(station):
    _execute(station, _launch({"slot": "builder"}))
    me = stamp_for()
    station.handle({"op": "adopt", "slot": "mine", "participant_id": "p_me",
                    "stamp": me.encode()})
    reaped = station.handle({"op": "stop"})["reaped"]
    assert reaped == ["builder"] and station.fake.closed == ["builder"]
    assert station.slots.get("mine") and station.slots.get("builder") is None


def test_an_agent_kind_without_a_free_slot_gets_a_distinct_new_identity(station):
    """A deliberate request for another one of a kind is another participant."""
    first = _execute(station, _launch({"agent_kind": "codex"}))
    second = _execute(station, _launch({"agent_kind": "codex"}))
    assert first["slot"] == "builder" and second["slot"] == "codex-1"
    assert first["participant_id"] != second["participant_id"]


# --- the one child the station reads from: the enrolling join -----------------------

def _cpu():
    import resource
    used = resource.getrusage(resource.RUSAGE_SELF)
    return used.ru_utime + used.ru_stime


def waited_ok(began):
    """Ended by the exchange cap, long before the 30 s deadline."""
    import time as clock
    return clock.monotonic() - began < 10


def test_a_flooding_child_costs_the_station_a_bounded_buffer(tmp_path):
    """The station reads the enrolling `collab join` (to log why it failed).
    A child that writes without end: at most OUTPUT_CAP is kept, the read
    ends the child once it has written EXCHANGE_CAP. Measured here (WSL2):
    three runs, 0.001–0.002 s of CPU, 0.02 s wall, resident size up at most
    0.25 MiB. Before the exchange cap, draining a 2 s flood until the deadline
    cost 1.78 s of CPU. A silent child measured 0.002 s of CPU over its 1 s
    deadline."""
    import resource
    import sys
    before_rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    import time as clock
    before, began = _cpu(), clock.monotonic()
    code, said = station_mod.run_bounded(
        [sys.executable, "-c", "import sys\nwhile True: sys.stdout.buffer.write(b'x' * 65536)"],
        env=dict(os.environ), cwd=str(tmp_path), timeout=30.0)
    spent = _cpu() - before
    grew = (resource.getrusage(resource.RUSAGE_SELF).ru_maxrss - before_rss) / 1024
    assert code is None and len(said) == station_mod.OUTPUT_CAP
    assert grew < 16, f"held {grew:.1f} MiB of a child's output"
    assert spent < 0.5, f"reading the flood cost {spent:.2f}s of CPU"
    assert waited_ok(began)


def test_a_silent_child_is_ended_at_the_deadline_with_its_whole_group(tmp_path):
    """Silent, and with a grandchild of its own: the deadline holds while
    nothing arrives, waiting costs almost nothing, and the whole group goes."""
    import sys
    import time as clock
    marker = tmp_path / "grandchild.pid"
    before, began = _cpu(), clock.monotonic()
    code, said = station_mod.run_bounded(
        ["/bin/sh", "-c", f"sleep 300 & echo $! > {marker}; wait"],
        env=dict(os.environ), cwd=str(tmp_path), timeout=1.0)
    waited, spent = clock.monotonic() - began, _cpu() - before
    assert code is None and 0.9 <= waited < 8
    assert spent < 0.3, f"waiting cost {spent:.2f}s of CPU"
    grandchild = int(marker.read_text())
    deadline = clock.monotonic() + 5
    while clock.monotonic() < deadline:
        try:
            os.kill(grandchild, 0)
        except ProcessLookupError:
            break
        clock.sleep(0.05)
    else:
        from collab.client.exclusive import is_zombie
        assert is_zombie(grandchild), "the child's own child outlived the deadline"


# --- asynchronous execution and the review's findings ------------------------------

def test_execute_replies_reserved_at_once_while_the_slow_part_runs_on_a_worker(station, monkeypatch):
    """Review finding 1: a real join takes longer than the 5 s exchange. The
    reply is `reserved` at once; progress is read through status, and the same
    op_id mid-flight answers its current state and starts nothing."""
    import time
    gate = threading.Event()
    real = station_mod._enrol

    def slow_enrol(*args, **kwargs):
        gate.wait(10)
        return real(*args, **kwargs)

    monkeypatch.setattr(station_mod, "_enrol", slow_enrol)
    op = _launch({"slot": "builder"})
    began = time.monotonic()
    reply = _execute(station, op, wait=False)
    assert reply["state"] == "reserved" and time.monotonic() - began < 1.0
    assert _execute(station, op, wait=False)["state"] == "reserved"
    (row,) = station.status()["slots"]
    assert (row["state"], row["op_id"]) == ("reserved", op["op_id"])
    gate.set()
    assert _execute(station, op)["state"] == "joined"
    assert len(station.fake.opened) == 1 and len(station.enrolled) == 1


def test_stop_cannot_forget_a_slot_while_its_window_is_being_opened(station, monkeypatch):
    """Reaping a reservation before the worker opened its window left an agent behind a stopped station."""
    entered, resume = threading.Event(), threading.Event()
    opening = station.fake.open

    def delayed(*args, **kwargs):
        entered.set()
        assert resume.wait(10)
        return opening(*args, **kwargs)

    monkeypatch.setattr(station.fake, "open", delayed)
    op = _launch({"slot": "builder"})
    try:
        assert _execute(station, op, wait=False)["state"] == "reserved"
        assert entered.wait(5)
        with pytest.raises(StationRefused) as refused:
            station.handle({"op": "stop"})
        assert refused.value.kind == "busy" and not station._stopping.is_set()
        assert station.slots.get("builder")["op_id"] == op["op_id"]
    finally:
        resume.set()
        # The receipt can be visible one scheduling step before the worker
        # gives up its slot. Wait for the worker even when the assertion fails.
        import time
        until = time.monotonic() + 10
        while station._inflight and time.monotonic() < until:
            time.sleep(0.01)
    assert station.handle({"op": "stop"})["reaped"] == ["builder"]
    assert station.fake.closed == ["builder"] and station.fake.children["builder"].poll() is not None
    with pytest.raises(StationRefused) as refused:
        _execute(station, _launch({"slot": "builder"}))
    assert refused.value.kind == "stopping"


def test_the_slot_limit_is_checked_before_any_effect(station, monkeypatch):
    """Review finding 3: the limit used to be met at `slots.put`, after the CLI
    had started — an untracked agent nobody would ever stop."""
    monkeypatch.setattr(station_mod.SlotBook, "MAX_SLOTS", 1)
    assert _execute(station, _launch({"slot": "builder"}))["state"] == "joined"
    result = _execute(station, _launch({"agent_kind": "codex"}))
    assert (result["state"], result["class"]) == ("failed", "capacity")
    assert len(station.fake.opened) == 1 and len(station.enrolled) == 1


def test_stop_without_a_terminal_keeps_the_running_agent_as_orphaned(station, monkeypatch):
    """Review finding 4: with nothing able to close its window, stop used to
    forget the slot, and the next launch started a second agent beside it."""
    from collab.client.terminal_backend import InPlaceBackend
    _execute(station, _launch({"slot": "builder"}))
    fake = station.fake
    monkeypatch.setattr(station, "backend", lambda: InPlaceBackend("detached"))
    stopped = station.handle({"op": "stop"})
    assert stopped["reaped"] == [] and stopped["orphaned"] == ["builder"]
    (row,) = station.status()["slots"]
    assert row["state"] == "orphaned" and "still running" in row["detail"]
    monkeypatch.setattr(station, "backend", lambda: fake)
    # The NEXT station: the one that was stopped takes no launch any more.
    after = station_mod.Station(SESSION)
    after.journal = station.journal
    monkeypatch.setattr(after, "backend", lambda: fake)
    again = _execute(after, _launch({"slot": "builder"}))
    assert again["detail"] == "already running" and len(fake.opened) == 1


def test_an_uncertain_launch_on_another_terminal_server_is_left_uncertain(station):
    """Review finding 5, CONFIRMED: reconciliation read the panes of whichever
    tmux server the last CLI handed over, so a launch opened on another server
    showed «no pane» and was resolved `failed` — retry-safe, and wrong. The
    receipt now names its server; another server's panes prove nothing."""
    station.fake.socket = "/tmp/server-a"
    station.fake.fail_with = RuntimeError("crash between open and receipt")
    op = _launch({"slot": "builder"})
    _execute(station, op)
    station.fake.socket = "/tmp/server-b"
    station.fake.panes = []
    assert station.reconcile() == []
    assert station.journal.get(op["op_id"]).state == "uncertain"


def test_status_gives_the_dashboard_and_the_launcher_what_they_read(station):
    """`{slot, participant_id, name, state, op_id, identity, started_by}` per
    slot, the terminal as handed over, and the last layout outcome."""
    op = _launch({"slot": "builder"})
    _execute(station, op)
    status = station.status()
    (row,) = status["slots"]
    assert {k: row[k] for k in ("slot", "participant_id", "name", "state", "op_id", "started_by")} == {
        "slot": "builder", "participant_id": "p_builder", "name": "builder", "state": "joined",
        "op_id": op["op_id"], "started_by": "station"}
    assert row["identity"]["pane"] == "%1" and row["identity"]["slot"] == "builder"
    assert station.fake.arranged == ["windows"], "the layout is applied after a launch"
    assert status["layout"]["layout"] == "windows" and status["layout"]["done"] is True


def test_a_station_killed_mid_launch_restarts_with_the_launch_uncertain(station):
    """What L1.11 relies on: SIGKILL between the reservation and the receipt.
    The journal's recover() makes it `uncertain`; the slot reads `uncertain`;
    the same op_id answers `uncertain` and starts nothing."""
    from collab.client.dispatch_journal import DispatchJournal
    op = _launch({"slot": "builder"})
    digest = schema.digest(schema.validate(op, enabled_only=True))
    station.journal.reserve(op["op_id"], digest)
    station.journal.mark(op["op_id"], "submitted", receipt={"slot": "builder", "socket": ""})
    with station.journal._txn() as db:                # owned by a process now dead
        db.execute("UPDATE dispatch SET owner=? WHERE op_id=?", ("4194297\x1f1\x1fgone", op["op_id"]))
    station.slots.put("builder", {"state": "reserved", "op_id": op["op_id"], "agent": "codex",
                                  "started_by": "station"})
    restarted = station_mod.Station(SESSION)
    restarted.journal = DispatchJournal(restarted.dir / "journal")
    restarted.backend = lambda: station.fake
    assert [r["state"] for r in restarted.status()["slots"]] == ["uncertain"]
    assert _execute(restarted, op)["state"] == "uncertain"
    assert station.fake.opened == [] and station.enrolled == []


# --- S2.9: every layer again, at dispatch -------------------------------------------

def _execute_with(st, op, policy):
    import time
    reply = st.handle({"op": "execute", "operation": op, "issuer_id": "p_issuer",
                       "session_policy": policy})
    deadline = time.monotonic() + 10
    while reply["state"] in IN_FLIGHT and time.monotonic() < deadline:
        time.sleep(0.02)
        reply = st.handle({"op": "status", "op_id": op["op_id"]})
    return reply


def test_a_paused_session_refuses_queued_work_and_the_same_request_runs_once_resumed(station):
    """The hub recorded the launch; the session was paused before it ran. The
    station refuses it then — and reserves nothing, so once resumed the same
    request runs."""
    op = _launch({"slot": "builder"})
    paused = {"revision": 4, "doc": {"paused": True}}
    refused = _execute_with(station, op, paused)
    assert (refused["state"], refused["class"]) == ("failed", "denied")
    assert refused["detail"].startswith("paused:") and "session policy" in refused["detail"]
    assert station.journal.get(op["op_id"]) is None and station.fake.opened == []
    assert _execute_with(station, op, {"revision": 5, "doc": {"paused": False}})["state"] == "joined"


def test_work_decided_under_an_older_policy_is_checked_again_not_run(station):
    op = _launch({"slot": "builder"}, policy_revision=3)
    result = _execute_with(station, op, {"revision": 4, "doc": {}})
    assert result["detail"].startswith("stale_policy:") and station.fake.opened == []


def test_a_narrower_local_limit_wins_over_the_sessions(station):
    """The session allows 16 launches an hour; this machine allows one."""
    from collab.client import execution_policy
    execution_policy.set_local(station.dir, {"limits": {"launches_per_hour": 1}})
    session = {"revision": 1, "doc": {"limits": {"launches_per_hour": 16}}}
    assert _execute_with(station, _launch({"slot": "builder"}), session)["state"] == "joined"
    second = _execute_with(station, _launch({"agent_kind": "codex"}), session)
    assert second["detail"].startswith("limit_reached:") and "local authority" in second["detail"]
    assert len(station.fake.opened) == 1


def test_withdrawn_consent_refuses_a_wake_of_that_participant(station):
    from collab.client import execution_policy
    _execute(station, _launch({"slot": "builder"}))
    profile_dir = station.enrolled[0]["home"] / "sessions" / SESSION
    execution_policy.set_consent(profile_dir, {"kinds": []})
    wake = {"op_id": schema.new_op_id(), "kind": "wake.request", "session": SESSION,
            "target": {"participant": "p_builder"}, "body": {"reason": "direct"}}
    refused = _execute(station, wake)
    assert refused["detail"].startswith("kind_not_permitted:") and "participant consent" in refused["detail"]


def test_an_unreadable_layer_is_a_refusal_never_an_open_door(station):
    """A local policy a person wrote and this code cannot parse is not consent
    to everything."""
    (station.dir / "policy-local.json").write_text('{"kinds": "everything"}')
    result = _execute(station, _launch({"slot": "builder"}))
    assert result["detail"].startswith("layer_unreadable:") and station.fake.opened == []


# --- the end-to-end faults and L6–L8 -------------------------------------------------

TMUX_A = {"backend": "tmux", "decision": "tmux", "reason": "a", "automation": True, "stop": False,
          "socket": "/tmp/collab-test-server-a", "pane": "%1"}
TMUX_B = {**TMUX_A, "reason": "b", "socket": "/tmp/collab-test-server-b"}
NONE = {"backend": "none", "decision": "unknown", "reason": "no terminal", "automation": False,
        "stop": False, "socket": None, "pane": None}


def test_the_terminal_is_remembered_across_a_restart_and_never_replaced_by_none(tmp_path):
    """C: a station restarted by a daemon or a terminal-less caller is not
    blind; a «none» verdict never replaces a drivable terminal."""
    st = station_mod.Station("s_term")
    assert st.set_terminal(TMUX_A)[1] == "recorded"
    assert st.set_terminal(NONE)[0].items() >= TMUX_A.items()
    assert st.set_terminal(None)[0].items() >= TMUX_A.items()
    again = station_mod.Station("s_term")
    assert again._load_terminal() == st.terminal


def test_a_second_terminal_does_not_take_over_while_the_first_holds_live_slots(station):
    """L8: a `collab bring` typed in another tmux server must not become the
    terminal the station's existing windows are reaped and arranged through."""
    import subprocess as sp
    child = sp.Popen(["sleep", "60"])
    try:
        station.set_terminal(TMUX_A)
        station.slots.put("builder", {"started_by": "station", "stamp": stamp_for(child.pid).encode(),
                                      "window": {"backend": "tmux", "socket": TMUX_A["socket"]}})
        kept, why = station.set_terminal(TMUX_B)
        assert kept.items() >= TMUX_A.items() and "builder" in why
        child.kill(); child.wait()
        assert station.set_terminal(TMUX_B)[0].items() >= TMUX_B.items()
    finally:
        if child.poll() is None:
            child.kill(); child.wait()


def test_status_degrades_when_the_journal_cannot_be_read(station, monkeypatch):
    """Observation 5: a read-only journal made `status()` itself fail, at the
    one moment a person most needs to read it."""
    def broken():
        raise OSError("read-only file system")
    monkeypatch.setattr(station.journal, "uncertain", broken)
    status = station.status()
    assert status["journal_error"] == "OSError" and status["state"] == "live"


def test_a_refusal_is_answered_at_once_and_shown_on_the_slot(station):
    """Observation 4: a disabled slot is refused definitively, not `reserved`,
    and the refusal is where the launcher and the dashboard look."""
    op = _launch({"slot": "off"})
    reply = _execute(station, op, wait=False)
    assert (reply["state"], reply["class"]) == ("failed", "denied")
    (row,) = [r for r in station.status()["slots"] if r["slot"] == "off"]
    assert (row["state"], row["class"], row["op_id"]) == ("failed", "denied", op["op_id"])


def test_an_already_running_answer_says_so(station):
    """L7: the immediate answer for a filled slot is marked, so the forwarder
    does not hand this request's brief to the agent already there."""
    _execute(station, _launch({"slot": "builder"}))
    again = _execute(station, _launch({"slot": "builder", "brief": "do X"}))
    assert again["already_running"] is True and again["state"] == "joined"


def _fake_listener(home, session_id):
    """A process that looks like a participant daemon for `home`, with its pid file."""
    import subprocess as sp
    import sys
    from collab.client.daemon_files import DaemonPaths
    child = sp.Popen([sys.executable, "-c", "import time; time.sleep(120)", "collab.daemon_main",
                      session_id], env={**os.environ, "COLLAB_HOME": str(home)})
    paths = DaemonPaths(Path(home) / "sessions" / session_id)
    paths.root.mkdir(parents=True, exist_ok=True)
    import time as clock
    deadline = clock.monotonic() + 5
    # STARTED IS NOT EXEC'D. The start time exists from the fork, while the
    # child still runs the parent's image and /proc/<pid>/cmdline shows the
    # PARENT's argv — so a test that read the pid as soon as it had a start
    # time sometimes asked the station about a process whose command line did
    # not yet say `collab.daemon_main`, and the station rightly left it alone
    # (1 in 3 alone, under load more). Wait for the exec as well.
    def execd() -> bool:
        try:
            return b"collab.daemon_main" in Path(f"/proc/{child.pid}/cmdline").read_bytes()
        except OSError:
            return not Path("/proc/self").exists()      # no /proc: the start time is all there is
    while not (stamp_for(child.pid).started and execd()) and clock.monotonic() < deadline:
        clock.sleep(0.02)
    paths.pid.write_text(stamp_for(child.pid).text())
    return child


def _station_home(name):
    """A home where the station makes them: <state>/repositories/<repo>/agents/station-<key>/.collab."""
    from collab.config import state_root
    return state_root() / "repositories" / "r0" / "agents" / f"station-{name}" / ".collab"


def _uncertain_launch(station, home, *, socket=""):
    op = _launch({"slot": "builder"})
    digest = schema.digest(schema.validate(op, enabled_only=True))
    station.journal.reserve(op["op_id"], digest)
    station.journal.mark(op["op_id"], "submitted",
                         receipt={"slot": "builder", "home": str(home), "backend": "tmux", "socket": socket})
    station.journal.mark(op["op_id"], "uncertain")
    station.slots.put("builder", {"state": "reserved", "op_id": op["op_id"], "started_by": "station",
                                  "home": str(home), "stage": "enrolling"})
    return op


def _signals(monkeypatch):
    """os.kill recorded — the liveness questions (signal 0) filtered out, as CLAUDE.md says."""
    import signal
    sent = []
    real = os.kill

    def kill(pid, sig):
        if sig == signal.SIGTERM:        # the station's signal; the test's own cleanup is not
            sent.append((pid, sig))
        return real(pid, sig)

    monkeypatch.setattr(station_mod.os, "kill", kill)
    if hasattr(signal, "pidfd_send_signal"):
        real_fd = signal.pidfd_send_signal

        def by_fd(fd, sig, *args):
            sent.append(("pidfd", sig))
            return real_fd(fd, sig, *args)

        monkeypatch.setattr(signal, "pidfd_send_signal", by_fd)
    return sent


def test_a_listener_whose_window_never_opened_is_stopped_at_start(station, monkeypatch):
    """End-to-end 5d: the enrolling join survived the SIGKILLed station and left
    a kept listener; reconciliation finds NO pane for the slot (the window
    never opened), so there is no agent, and the start stops the listener."""
    home = _station_home("x")
    child = _fake_listener(home, SESSION)
    try:
        _uncertain_launch(station, home)
        station.fake.panes = []
        station.recover_after_restart()
        child.wait(timeout=5)
        assert station.status()["listener_left"] == []
    finally:
        if child.poll() is None:
            child.kill(); child.wait()


def test_a_listener_whose_pane_runs_unstamped_is_left_at_start_and_named(station, monkeypatch):
    """(a) A pane marked for the slot, running, never stamped: reconciliation
    leaves it for a person — and its agent may be at work. Its listener stays."""
    home = _station_home("y")
    child = _fake_listener(home, SESSION)
    sent = _signals(monkeypatch)
    try:
        _uncertain_launch(station, home)
        station.fake.panes = [MarkedPane("%1", "@1", SESSION, "builder", "running", child.pid, False, "")]
        station.recover_after_restart()
        assert child.poll() is None and sent == []
        assert station.status()["listener_left"] == ["builder"]
    finally:
        child.kill(); child.wait()


def test_with_no_terminal_to_see_by_the_listener_is_left_at_start(station, monkeypatch):
    """(a) No drivable terminal: reconciliation cannot look, nothing is settled,
    and nothing is signalled on a guess."""
    from collab.client.terminal_backend import InPlaceBackend
    home = _station_home("z")
    child = _fake_listener(home, SESSION)
    sent = _signals(monkeypatch)
    monkeypatch.setattr(station, "backend", lambda: InPlaceBackend("no terminal"))
    try:
        _uncertain_launch(station, home)
        station.recover_after_restart()
        assert child.poll() is None and sent == []
        assert station.status()["listener_left"] == ["builder"]
    finally:
        child.kill(); child.wait()


def test_a_request_that_reconciles_before_the_recovery_thread_still_stops_the_listener(station):
    """End-to-end 5d, under load: the first request after a restart
    (`set_terminal`) reconciled on its own thread BEFORE the start-up
    recovery, settled the launch `failed`, and recovery then found nothing
    uncertain — so nobody stopped the listener. The stop now follows the
    settlement, whichever thread makes it."""
    home = _station_home("race")
    child = _fake_listener(home, SESSION)
    try:
        _uncertain_launch(station, home)
        station.fake.panes = []
        assert [row["outcome"] for row in station.reconcile()] == ["failed"]   # the request's
        child.wait(timeout=5)
        station.recover_after_restart()                                        # recovery, late
        assert station.status()["listener_left"] == []
    finally:
        if child.poll() is None:
            child.kill(); child.wait()


def test_a_terminal_handed_over_after_a_blind_start_stops_the_listener_it_proves_alone(station, monkeypatch):
    """A station restarted with no terminal leaves the listener and names it;
    once a terminal shows the window never opened, that reconcile stops it."""
    from collab.client.terminal_backend import InPlaceBackend
    home = _station_home("blind")
    child = _fake_listener(home, SESSION)
    try:
        _uncertain_launch(station, home)
        with monkeypatch.context() as m:
            m.setattr(station, "backend", lambda: InPlaceBackend("no terminal"))
            station.recover_after_restart()
        assert child.poll() is None and station.status()["listener_left"] == ["builder"]
        station.fake.panes = []
        station.reconcile()
        child.wait(timeout=5)
        assert station.status()["listener_left"] == []
    finally:
        if child.poll() is None:
            child.kill(); child.wait()


def test_two_reconciliations_at_once_settle_each_launch_once(station):
    """Concurrent, one `resolve` used to raise BadMove and drop its whole pass."""
    home = _station_home("twice")
    child = _fake_listener(home, SESSION)
    try:
        _uncertain_launch(station, home)
        station.fake.panes = []
        results = []
        threads = [threading.Thread(target=lambda: results.append(station.reconcile())) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert sorted(len(r) for r in results) == [0, 0, 0, 1]
        child.wait(timeout=5)
    finally:
        if child.poll() is None:
            child.kill(); child.wait()


def test_on_an_explicit_stop_every_station_listener_without_an_agent_goes(station):
    home = _station_home("s")
    child = _fake_listener(home, SESSION)
    try:
        _uncertain_launch(station, home)
        assert station_mod.stop_orphan_listeners(station) == (["builder"], [])
        child.wait(timeout=5)
    finally:
        if child.poll() is None:
            child.kill(); child.wait()


def test_a_listener_whose_agent_runs_is_not_an_orphan(station):
    import subprocess as sp
    home = _station_home("a")
    child = _fake_listener(home, SESSION)
    agent = sp.Popen(["sleep", "60"])
    try:
        station.slots.put("builder", {"state": "joined", "started_by": "station", "home": str(home),
                                      "stamp": stamp_for(agent.pid).encode()})
        assert station_mod.stop_orphan_listeners(station) == ([], [])
        assert child.poll() is None
    finally:
        for proc in (child, agent):
            proc.kill(); proc.wait()


def test_a_home_the_station_did_not_make_is_never_signalled(station, tmp_path, monkeypatch):
    """(b) The second lock: a slot record naming a home outside
    `<state>/repositories/*/agents/station-*` is never signalled, whatever runs there."""
    sent = _signals(monkeypatch)
    for home in (tmp_path / "elsewhere" / ".collab",
                 _station_home("q").parent.parent / "not-a-station" / ".collab"):
        child = _fake_listener(home, SESSION)
        try:
            station.slots.put("builder", {"state": "failed", "started_by": "station", "home": str(home)})
            assert station_mod.stop_orphan_listeners(station) == ([], [])
            assert child.poll() is None
        finally:
            child.kill(); child.wait()
    assert sent == []


def test_an_unreadable_environment_is_never_signalled(station, monkeypatch):
    """(c) COLLAB_HOME could not be read: not verified, so not signalled."""
    home = _station_home("e")
    child = _fake_listener(home, SESSION)
    sent = _signals(monkeypatch)
    monkeypatch.setattr("collab.client.exclusive.environ", lambda pid: {})
    try:
        station.slots.put("builder", {"state": "failed", "started_by": "station", "home": str(home)})
        assert station_mod.stop_orphan_listeners(station) == ([], [])
        assert child.poll() is None and sent == []
    finally:
        child.kill(); child.wait()


def test_a_listener_that_outlives_its_signal_is_reported_not_claimed(station, monkeypatch):
    """(d) A refused signal is not «stopped»: it is reported as left."""
    home = _station_home("d")
    child = _fake_listener(home, SESSION)

    def refuse(pid, sig):
        if sig:
            raise PermissionError(1, "Operation not permitted")

    try:
        station.slots.put("builder", {"state": "failed", "started_by": "station", "home": str(home)})
        with monkeypatch.context() as m:
            m.setattr(station_mod.os, "kill", refuse)
            import signal as signals
            if hasattr(signals, "pidfd_send_signal"):
                m.setattr(signals, "pidfd_send_signal", lambda fd, sig, *a: refuse(0, sig))
            assert station_mod.stop_orphan_listeners(station) == ([], ["builder"])
        assert child.poll() is None
    finally:
        child.kill(); child.wait()


def test_a_refused_request_is_checked_again_when_retried(station, monkeypatch):
    """8c's retry: the refusal started nothing, so the SAME request asked again
    after the listener is back is checked again — and runs. A request whose
    effect began is never re-run this way."""
    _execute(station, _launch({"slot": "builder"}))
    wake = _wake("p_builder")
    assert _execute(station, wake)["state"] == "unavailable"
    monkeypatch.setattr(station_mod, "_listener_running", lambda home, sid: True)
    assert _execute(station, wake)["state"] == "joined"


# --- second review: F1, F2, F5 --------------------------------------------------------

def test_an_unreadable_session_policy_refuses_and_is_not_taken_for_legacy(station):
    """F1: «could not find out» used to read as «no envelope», so one slow
    request to the hub removed the session layer from the station's check."""
    result = _execute_with(station, _launch({"slot": "builder"}),
                           {"unreadable": "the session policy could not be read (HubError)"})
    assert result["detail"].startswith("layer_unreadable:") and station.fake.opened == []


def test_concurrent_requests_cannot_overshoot_the_hourly_launch_limit(station):
    """F2: the count and the reservation are one critical section, and a launch
    in flight counts. Limit 2, six at once (each a distinct new participant):
    exactly two start."""
    from collab.client import execution_policy
    execution_policy.set_local(station.dir, {"limits": {"launches_per_hour": 2}})
    with ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(lambda _: _execute(station, _launch({"agent_kind": "codex"})), range(6)))
    launched = {r["participant_id"] for r in results if r["state"] == "joined"}
    refused = [r for r in results if r.get("detail", "").startswith("limit_reached:")]
    assert len(station.fake.opened) == 2 and len(launched) == 2, results
    assert len(refused) == 4, results


def test_a_failure_after_the_reservation_settles_the_request_instead_of_holding_it(station, monkeypatch):
    """F5: an OSError from `slots.put` (a full disk) after the reserve left the
    entry `reserved` under the live station's own stamp — recover() skips live
    owners — and every retry answered «reserved» for the station's life."""
    real = station.slots.put

    def full_disk(*args, **kwargs):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(station.slots, "put", full_disk)
    op = _launch({"slot": "builder"})
    reply = _execute(station, op, wait=False)
    assert (reply["state"], reply["class"]) == ("failed", "other")
    assert station.journal.get(op["op_id"]).state == "failed"
    monkeypatch.setattr(station.slots, "put", real)
    assert _execute(station, op)["state"] == "joined", "the same request, checked again, runs"


def test_an_ending_the_journal_will_not_take_is_still_the_answer(station, monkeypatch):
    """F5, the disk refusing the ending itself: the answer is kept in memory
    rather than the request reading «reserved» for ever."""
    def broken(*args, **kwargs):
        raise OSError(30, "Read-only file system")

    real_put = station.slots.put
    monkeypatch.setattr(station.slots, "put", broken)
    monkeypatch.setattr(station.journal, "mark", broken)
    op = _launch({"slot": "builder"})
    assert _execute(station, op, wait=False)["state"] == "failed"
    assert station.handle({"op": "status", "op_id": op["op_id"]})["state"] == "failed"


# --- G7.2: one operation is one thread of records -------------------------------------

def test_one_launch_is_one_thread_of_records_the_report_reads_in_causal_order(
        station, tmp_path, monkeypatch):
    """Scenario 16, first half, on the REAL station path: the CLI's
    intent.received and op.submitted, the station's op.received, thread.bound,
    a provider wait and launch.started; then a repeat answered from the record
    as suppressed_duplicate. `log_report.report` over the files must see ONE
    successful operation, its stages in causal order, and one duplicate."""
    from collab import diagnostics, log_report
    from collab.client import op_trace
    monkeypatch.setattr(diagnostics, "tracing_enabled", lambda: True)
    diagnostics._record_read = (False, -1e9)
    record_dir = tmp_path / "trace"
    op = _launch({"slot": "builder"})
    try:
        diagnostics.begin(record_dir, "dashboard")
        began = time.monotonic()
        op_trace.diagnostics.trace("intent.received", op=op["op_id"], stage="intent",
                                   trigger="human_request", kind=op["kind"])
        op_trace.submitted(op, began, "ok")
        diagnostics.begin(record_dir, "station")
        assert _execute(station, op)["state"] == "joined"
        # UNTIL ITS WORKER IS DONE, not only until it reads `joined`: `launch.started` is written after the journal has it, on
        # purpose, and at a load of 25 the repeat was received between the two (2026-12-27).
        end = time.monotonic() + 10
        while station._inflight and time.monotonic() < end:
            time.sleep(0.005)
        assert not station._inflight
        _execute(station, op)                                  # a repeat: answered from the record
        diagnostics.flush()
        result = log_report.report([record_dir])
    finally:
        diagnostics.flush()
        diagnostics._root, diagnostics._proc = None, ""
    assert result.data["operations"]["total"] == 1, result.text
    assert result.data["operations"]["success"] == 1, result.text
    assert len(result.data["duplicates"]) == 1 and result.data["duplicates"][0]["of"] == op["op_id"]
    events = [r["event"] for r in log_report.causal_order(
        [r for r in diagnostics.records(record_dir) if r.get("op") == op["op_id"]])]
    # The repeat is received too — and answered from the record, which is the
    # suppressed_duplicate (its own id, `of` this operation).
    # No `wait`: this harness arms no wake (`_arm_wake` is stubbed), so nothing
    # was waited for, and none is recorded (review f).
    assert events == ["intent.received", "op.submitted", "op.received", "thread.bound",
                      "launch.started", "op.received"], events
    assert all(r.get("event") != "other" for r in diagnostics.records(record_dir))


# --- review of G7.2, a: a failure is traced only after the journal holds it ------------

def _tracing(monkeypatch, tmp_path):
    from collab import diagnostics
    monkeypatch.setattr(diagnostics, "tracing_enabled", lambda: True)
    diagnostics._record_read = (False, -1e9)
    diagnostics.begin(tmp_path / "trace", "station")
    return tmp_path / "trace"


def _failures(where):
    from collab import diagnostics
    diagnostics.flush()
    return [r for r in diagnostics.records(where) if r.get("event") == "launch.failed"]


class _Killed(BaseException):
    """Stands for the process dying: nothing after it runs."""


def test_a_refusal_whose_journal_write_dies_leaves_no_failure_record(station, monkeypatch, tmp_path):
    from collab import diagnostics
    where = _tracing(monkeypatch, tmp_path)
    try:
        def dies(*args, **kwargs):
            raise _Killed()
        monkeypatch.setattr(station_mod, "_settle", dies)
        with pytest.raises(_Killed):
            _execute(station, _launch({"slot": "off"}), wait=False)
        assert _failures(where) == []
    finally:
        diagnostics.flush()
        diagnostics._root, diagnostics._proc = None, ""


@pytest.mark.filterwarnings("ignore::pytest.PytestUnhandledThreadExceptionWarning")
def test_a_failed_launch_whose_ending_dies_on_its_way_to_the_journal_leaves_no_failure_record(
        station, monkeypatch, tmp_path):
    from collab import diagnostics
    where = _tracing(monkeypatch, tmp_path)
    try:
        station.fake.fail_with = RuntimeError("the window would not open")
        died = threading.Event()

        def dies(*args, **kwargs):
            died.set()
            raise _Killed()

        monkeypatch.setattr(station_mod, "_record_end", dies)
        op = _launch({"slot": "builder"})
        _execute(station, op, wait=False)
        assert died.wait(5)
        time.sleep(0.2)
        assert _failures(where) == []
    finally:
        diagnostics.flush()
        diagnostics._root, diagnostics._proc = None, ""


def test_a_failure_the_journal_holds_is_traced(station, monkeypatch, tmp_path):
    from collab import diagnostics
    where = _tracing(monkeypatch, tmp_path)
    try:
        station.fake.fail_with = RuntimeError("the window would not open")
        op = _launch({"slot": "builder"})
        _execute(station, op)
        # THE JOURNAL FIRST, then the trace, on the launch's own thread: with
        # every core busy the request read as ended before it was written.
        deadline = time.monotonic() + 5
        while not _failures(where) and time.monotonic() < deadline:
            time.sleep(0.02)
        (row,) = _failures(where)
        assert row["op"] == op["op_id"] and station.journal.get(op["op_id"]).state in ("failed", "uncertain")
    finally:
        diagnostics.flush()
        diagnostics._root, diagnostics._proc = None, ""


def test_the_cli_and_the_station_are_ordered_through_the_hubs_record(station, monkeypatch, tmp_path):
    """Review c: the CLI and the station are TWO instances; their records share
    an op id and nothing else, so on their own they stay unordered. The hub's
    sequence number is the edge: `op.recorded` (the hub's, `seq` S) before
    the CLI's `op.submitted` and the station's `op.received`, both carrying
    `hub_seq` S — the CLI from `submit_op`'s answer, the station from the
    caller that handed it over."""
    from collab import diagnostics, log_report
    from collab.client import op_trace
    where = _tracing(monkeypatch, tmp_path)
    op = _launch({"slot": "builder"})
    seq = 1902
    try:
        diagnostics._forget_instance()
        diagnostics.begin(where, "dashboard")
        began = time.monotonic()
        diagnostics.trace("intent.received", op=op["op_id"], stage="intent", trigger="human_request")
        answer = {"operation": {"op_id": op["op_id"], "seq": seq, "state": "recorded"}, "replayed": False}
        op_trace.submitted(op, began, "ok", hub_seq=op_trace.hub_seq_of(answer))
        diagnostics._forget_instance()                      # another process: the hub
        diagnostics.begin(where, "hub")
        diagnostics.trace("op.recorded", op=op["op_id"], stage="op", seq=seq)
        diagnostics._forget_instance()                      # and the station
        diagnostics.begin(where, "station")
        reply = station.handle({"op": "execute", "operation": op, "issuer_id": "p", "hub_seq": seq,
                                "session_policy": {"legacy": True}})
        deadline = time.monotonic() + 10
        while reply["state"] in IN_FLIGHT and time.monotonic() < deadline:
            time.sleep(0.02)
            reply = station.handle({"op": "status", "op_id": op["op_id"]})
        diagnostics.flush()
        rows = [r for r in diagnostics.records(where) if r.get("op") == op["op_id"]]
    finally:
        diagnostics.flush()
        diagnostics._root, diagnostics._proc = None, ""
    assert len({r["inst"] for r in rows}) == 3, "three instances"
    order = [(r["proc"], r["event"]) for r in log_report.causal_order(rows)]
    hub = order.index(("hub", "op.recorded"))
    assert hub < order.index(("dashboard", "op.submitted"))
    assert hub < order.index(("station", "op.received")) < order.index(("station", "launch.started"))
    station_rows = [r for r in rows if r["proc"] == "station"]
    assert next(r for r in station_rows if r["event"] == "op.received")["hub_seq"] == seq


def test_the_provider_wait_is_the_wait_alone(station, monkeypatch, tmp_path):
    """Review f: the recorded `wait` (provider) is what `_arm_wake` reports it
    waited for the CLI to settle — not the time it took to write the wake."""
    from collab import diagnostics
    where = _tracing(monkeypatch, tmp_path)
    monkeypatch.setattr(station_mod, "_arm_wake", lambda *a, **k: 1234)
    try:
        _execute(station, _launch({"slot": "builder"}))
        diagnostics.flush()
        waits = [r for r in diagnostics.records(where) if r.get("event") == "wait"]
    finally:
        diagnostics.flush()
        diagnostics._root, diagnostics._proc = None, ""
    assert [(r["wait"], r["dur_ms"]) for r in waits] == [("provider", 1234)]


def test_a_worker_that_cannot_start_settles_the_request_and_frees_the_slot(station, monkeypatch):
    """S1: `Thread.start` raising (pid or thread exhaustion) used to leave the
    entry `reserved` for the station's life and the slot answering `same_as`
    a launch that would never run."""
    real_start = threading.Thread.start

    def no_threads(self):
        if self.name.startswith("collab-station-builder"):
            raise RuntimeError("can't start new thread")
        return real_start(self)

    monkeypatch.setattr(threading.Thread, "start", no_threads)
    op = _launch({"slot": "builder"})
    reply = _execute(station, op, wait=False)
    assert (reply["state"], reply["class"]) == ("failed", "other")
    assert station.journal.get(op["op_id"]).state == "failed"
    assert "builder" not in station._inflight and station.slots.get("builder") is None
    monkeypatch.setattr(threading.Thread, "start", real_start)
    assert _execute(station, _launch({"slot": "builder"}))["state"] == "joined"


def test_a_request_without_a_session_policy_is_refused_never_taken_for_legacy(station):
    """P1: legacy is SAID ({"legacy": true}, by the function that established
    it). A caller that drops the field gets a refusal, not a session layer
    silently switched off."""
    op = _launch({"slot": "builder"})
    reply = station.handle({"op": "execute", "operation": op, "issuer_id": "p"})
    assert reply["detail"].startswith("layer_unreadable:") and station.fake.opened == []
    assert station.journal.get(op["op_id"]) is None
    reply = station.handle({"op": "execute", "operation": op, "issuer_id": "p", "session_policy": None})
    assert reply["detail"].startswith("layer_unreadable:")


def test_another_sessions_daemon_under_this_pid_file_is_never_signalled(station, monkeypatch):
    """S2: the pid file sits under sessions/<this>/, but the live daemon it
    names was started for ANOTHER session in the same home."""
    home = _station_home("other")
    child = _fake_listener(home, "s_somebody_else")
    from collab.client.daemon_files import DaemonPaths
    mine = DaemonPaths(Path(home) / "sessions" / SESSION)
    mine.root.mkdir(parents=True, exist_ok=True)
    mine.pid.write_text(stamp_for(child.pid).text())
    sent = _signals(monkeypatch)
    try:
        station.slots.put("builder", {"state": "failed", "started_by": "station", "home": str(home)})
        assert station_mod.stop_orphan_listeners(station) == ([], [])
        assert child.poll() is None and sent == []
    finally:
        child.kill(); child.wait()


def test_a_symlink_named_like_a_station_home_that_resolves_elsewhere_is_never_signalled(
        station, tmp_path, monkeypatch):
    """S4: the name is checked on the RESOLVED path, and the pid file is read
    through it: `station-x` pointing outside the state tree is not a home."""
    real = tmp_path / "outside" / ".collab"
    child = _fake_listener(real, SESSION)
    link = _station_home("link")
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(real, target_is_directory=True)
    sent = _signals(monkeypatch)
    try:
        station.slots.put("builder", {"state": "failed", "started_by": "station", "home": str(link)})
        assert station_mod.stop_orphan_listeners(station) == ([], [])
        assert child.poll() is None and sent == []
    finally:
        child.kill(); child.wait()


@pytest.mark.skipif(not hasattr(os, "pidfd_open"), reason="no pidfd on this platform")
def test_the_signal_goes_through_a_pidfd_held_on_the_verified_process(station, monkeypatch):
    """S3: where the platform has pidfds, the signal is sent through one opened
    on the verified process, never by number."""
    home = _station_home("fd")
    child = _fake_listener(home, SESSION)
    sent = _signals(monkeypatch)
    try:
        station.slots.put("builder", {"state": "failed", "started_by": "station", "home": str(home)})
        assert station_mod.stop_orphan_listeners(station) == (["builder"], [])
        import signal as signals
        assert sent == [("pidfd", signals.SIGTERM)]
        child.wait(timeout=5)
    finally:
        if child.poll() is None:
            child.kill(); child.wait()


def test_a_slow_trace_setting_read_does_not_hold_the_station_lock(station, monkeypatch):
    """E1: a trace inside `_acting` could refresh its setting cache — a layered
    config read — while every other request waited. Here the read takes
    300 ms (a slow filesystem): the lock is held while a repeat is answered,
    and a second thread must not wait for the read. Measured: the lock was
    held 301 ms before (the read inside it), 0.9–1.1 ms after."""
    from collab import diagnostics
    op = _launch({"slot": "builder"})
    _execute(station, op)
    calls = {"n": 0}

    def slow_setting():
        calls["n"] += 1
        if calls["n"] > 1:              # the read the duplicate's record would make
            time.sleep(0.3)
        return False

    monkeypatch.setattr(diagnostics, "tracing_enabled", slow_setting)
    holds = []
    real_lock = station._acting

    class Timed:
        def __enter__(self):
            real_lock.acquire()
            self.at = time.monotonic()
            return self

        def __exit__(self, *exc):
            holds.append(time.monotonic() - self.at)
            real_lock.release()
            return False

        def acquire(self, *a, **k):
            return real_lock.acquire(*a, **k)

        def release(self):
            return real_lock.release()

    station._acting = Timed()
    try:
        assert _execute(station, op, wait=False)["state"] == "joined"   # answered from the record
    finally:
        station._acting = real_lock
    assert calls["n"] >= 2, "the duplicate's record never asked for the setting"
    assert max(holds) < 0.1, f"the station lock was held {max(holds) * 1000:.0f} ms"


@pytest.mark.parametrize("malformed", [{}, {"legacy": 1}, {"legacy": True, "doc": {}},
                                       {"revision": 3}, {"doc": {}}, "legacy", []])
def test_a_malformed_session_policy_is_refused_not_read_as_an_empty_one(station, malformed):
    """P1: only exact `{"legacy": true}` means «no envelope». Anything else that
    is not a whole record was read as an empty document at revision 0."""
    op = _launch({"slot": "builder"})
    reply = station.handle({"op": "execute", "operation": op, "issuer_id": "p",
                            "session_policy": malformed})
    assert reply["detail"].startswith("layer_unreadable:") and station.fake.opened == []


def test_the_stations_own_log_is_capped_where_it_is_written(tmp_path, monkeypatch):
    """station.log was uncapped: the station's `logging` went to the stderr it
    was handed and no watcher covered the file. Its records now go through
    the write-time cap, and a watcher covers what is written directly."""
    import logging
    from collab import logcap
    root = logging.getLogger()
    saved = list(root.handlers)
    seen = {}

    class Stand:
        def __init__(self, session_id):
            self.dir = tmp_path

        def run(self):
            logging.getLogger("collab.client.station").warning("reaping failed (Probe)")
            seen["handlers"] = [type(h).__name__ for h in root.handlers]
            return 0

    watched = []
    real_watch = logcap.watch
    monkeypatch.setattr(logcap, "watch", lambda *p: watched.append(p) or real_watch(*p))
    monkeypatch.setattr(station_mod, "Station", Stand)
    for handler in list(root.handlers):
        root.removeHandler(handler)
    root.addHandler(logging.StreamHandler())
    try:
        assert station_mod.main(SESSION) == 0
    finally:
        for handler in list(root.handlers):
            root.removeHandler(handler)
            if handler not in saved:
                handler.close()
        for handler in saved:
            root.addHandler(handler)
    assert "StreamHandler" not in seen["handlers"] and "CappedHandler" in seen["handlers"]
    assert b"reaping failed (Probe)" in (tmp_path / "station.log").read_bytes()
    assert watched == [(tmp_path / "station.log",)]


@pytest.mark.parametrize("first", ["command", "feed", "together"])
def test_an_op_handed_over_by_the_command_and_by_the_feed_runs_once(station, first):
    """S2.10: an op in the outbox reaches the station two ways — the command
    that queued it hands it over after its own send, and the issuer's daemon
    forwards it from the feed once the hub has recorded it (after the
    command's send, or after the daemon's own resend). THE CLAIM IS THE
    STATION JOURNAL'S, in every ordering: whichever `execute` reserves the
    op_id first launches; the other is answered from the journal's record.
      command first  → the command's execute reserves; the feed's is a repeat.
      feed first     → the feed's execute reserves; the command's is a repeat.
      together       → one reserve wins under `_acting`; the other waits on it.
    """
    op = _launch({"slot": "builder"})
    if first == "together":
        with ThreadPoolExecutor(max_workers=2) as pool:
            replies = list(pool.map(lambda _: _execute(station, op), range(2)))
    else:
        replies = [_execute(station, op), _execute(station, op)]
    assert replies[0] == replies[1] and replies[0]["state"] == "joined"
    assert len(station.fake.opened) == 1 and len(station.enrolled) == 1
    assert station.journal.get(op["op_id"]).state == "acknowledged"


@pytest.mark.parametrize("why", ["another machine", "this one's id cannot be read"])
def test_the_station_starts_nothing_for_another_machine(station, monkeypatch, why):
    """S2.6, the last word: an older daemon, or the command itself, may still hand
    it one. A machine that cannot say which it is refuses too."""
    from collab import peers
    mine = peers.machine_id()
    if why != "another machine":
        def unreadable():
            raise OSError("no such file")
        monkeypatch.setattr(peers, "machine_id", unreadable)
    op = _launch({"slot": "builder"}, target={"machine": "m_00000000000000ff" if why == "another machine" else mine})
    with pytest.raises(StationRefused) as refused:
        _execute(station, op)
    assert "names another machine" in str(refused.value)
    assert station.fake.opened == [] and station.journal.get(op["op_id"]) is None


def test_a_launch_that_names_this_machine_starts_here(station):
    from collab import peers
    done = _execute(station, _launch({"slot": "builder"}, target={"machine": peers.machine_id()}))
    assert done["state"] == "joined" and len(station.fake.opened) == 1
