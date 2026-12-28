"""An agent whose program refuses to start is not «joined».

The station looked once whether the program lives, as its window opened, then waited up to three seconds for it to take the
launch shell's place, and said `joined` without another look. Measured, 2026-12-28, fifteen launches each of a program that
ends after 0.1, 0.3 and 1 s: «joined» every time under tmux 3.4, two seconds after it had gone. Where systemd takes 50 ms to
answer tmux for the new pane, one that ends at once was too: so it was on GitHub's machines. A CLI ends like that over a
setting that it does not know.
Whoever had asked was told that an agent is there, and its listener went on, so the roster showed it present.

Real tmux servers, each on a socket of its own, and the station's own wait; the enrolment and the listener are stand-ins.
"""
from __future__ import annotations

import os
import json
import shutil
import socket
import subprocess
import threading
import time

import pytest

from collab import runtime_settings, wake
from collab.client import station as station_mod, tmux_backend
from collab.client.daemon_files import DaemonPaths
from collab.config import SessionProfile
from test_a_launch_finds_a_window_or_says_there_is_none import (ARM_WAKE, _ask, _terminal, given, pytestmark, station,  # noqa: F401
                                                                tmux)

#: A wrapper that is no shell, and starts the agent in its own place after so long.
WRAPPER = "exec python3 -c 'import os, time; time.sleep({}); os.execvp(\"sleep\", [\"sleep\", \"{}\"])'\n"


@pytest.fixture
def real(given, monkeypatch, tmp_path):  # noqa: F811
    """`given`, with the station's own wait; `program(…)` writes the program; `ended()` are the listeners that were ended."""
    monkeypatch.setattr(station_mod, "_arm_wake", ARM_WAKE)
    given.stopped = []
    monkeypatch.setattr(station_mod, "_stop_listener", lambda home, session: given.stopped.append(home) or True)
    monkeypatch.setattr("collab.client.daemon_files.is_running", lambda profile: False)

    def ended():
        """Which listeners were ended. The launch is read as failed a moment before that is done."""
        until = time.monotonic() + 5
        while not given.stopped and time.monotonic() < until:
            time.sleep(0.01)
        return given.stopped
    given.ended = ended
    given.program = lambda text: (tmp_path / "bin" / "fake-codex").write_text("#!/bin/sh\n" + text)
    return given


# `exec`: a real CLI is no shell, so nothing but the second it must stand there finds its end. AFTER A WRAPPER too: counted
# from the window's opening, or from the wrapper, the second was over before the agent began («joined» 15 of 15 each).
@pytest.mark.parametrize("program", ["exit 3\n", "sleep 0.4\nexit 3\n", "exec sleep 0.4\n", "exec sleep 0.8\n",
                                     "sleep 1\nexec sleep 0.3\n", WRAPPER.format(1.3, 0.05)],
                         ids=["at-once", "a-shell", "no-shell", "nearly-a-second", "after-a-shell", "after-another-program"])
def test_a_program_that_ends_in_its_first_moments_is_a_failed_launch(real, program):
    """And its listener is ended with it: left running, the member stands on the roster as present."""
    real.program(program)
    _, result = _ask(real.station)
    assert result["state"] == "failed" and "exited" in result["detail"], result
    assert real.ended() == [str(real.station.enrolled[0]["home"])]
    assert real.station.describe_slots()[0]["state"] == "failed"


def test_the_answer_does_not_wait_out_the_time_for_a_program_that_has_gone(real, monkeypatch):
    """It asked the pane that was no longer there until the whole time was over."""
    monkeypatch.setattr(station_mod, "SETTLE_SECONDS", 12.0)
    real.program("sleep 0.4\nexit 3\n")
    began = time.monotonic()
    assert _ask(real.station)[1]["state"] == "failed"
    assert time.monotonic() - began < 8


def test_a_member_from_before_has_the_listener_ended_that_this_launch_began(real, monkeypatch):
    """Of the second launch of a slot nothing was noted as begun, since nobody was enrolled: its listener went on alone."""
    real.program("exit 3\n")
    assert _ask(real.station)[1]["state"] == "failed"
    home = str(real.station.enrolled[0]["home"])
    assert real.ended() == [home]
    real.stopped.clear()
    begun = []
    monkeypatch.setattr("collab.client.onboard.spawn_daemon", lambda profile, follow: begun.append(profile))
    real.program("sleep 0.4\nexit 3\n")
    assert _ask(real.station)[1]["state"] == "failed" and begun == [], "none is begun for a program that has gone already"
    real.program("exec sleep 600\n")

    def and_then_it_ends(profile, follow):
        pane = next(row.split()[1] for row in real.tmux("list-panes", "-a", "-F", "#{@collab_slot}: #{pane_id}").splitlines()
                    if row.startswith("builder: "))
        real.tmux("kill-pane", "-t", pane)
        end = time.monotonic() + 5
        while station_mod.SlotBook.alive(real.station.slots.get("builder")) and time.monotonic() < end:
            time.sleep(0.02)
    monkeypatch.setattr("collab.client.onboard.spawn_daemon", and_then_it_ends)
    _, result = _ask(real.station)
    assert result["state"] == "failed", result
    assert real.ended() == [home] and len(real.station.enrolled) == 1


def test_the_answer_for_one_that_ends_within_its_second_does_not_wait_for_the_rest_of_it(real, monkeypatch):
    """«Failed» comes when it has gone. Waited out, whoever asked sat before a window that had closed."""
    monkeypatch.setattr(station_mod, "LIVED_SECONDS", 8.0)
    real.program("exec sleep 0.4\n")
    began = time.monotonic()
    assert _ask(real.station)[1]["state"] == "failed"
    assert time.monotonic() - began < 5


def test_the_agent_runs_is_not_said_of_one_that_went_while_its_listener_failed_to_start(real, monkeypatch):
    """That path answered by itself, without a look: `started`, «the agent runs», and nobody was there."""
    real.program("exit 3\n")
    assert _ask(real.station)[1]["state"] == "failed" and real.ended()

    def ends_and_raises(profile, follow):
        pane = next(row.split()[1] for row in real.tmux("list-panes", "-a", "-F", "#{@collab_slot}: #{pane_id}").splitlines()
                    if row.startswith("builder: "))
        real.tmux("kill-pane", "-t", pane)
        end = time.monotonic() + 5
        while station_mod.SlotBook.alive(real.station.slots.get("builder")) and time.monotonic() < end:
            time.sleep(0.02)
        raise OSError("no more processes")
    monkeypatch.setattr("collab.client.onboard.spawn_daemon", ends_and_raises)
    real.program("exec sleep 600\n")
    assert _ask(real.station)[1]["state"] == "failed"


@pytest.mark.parametrize("program", ["sleep 600\n", "exec sleep 600\n"], ids=["a-shell", "no-shell"])
def test_a_program_that_stays_is_joined_and_its_listener_is_left_alone(real, program):
    """The control. A wrapper that stays a shell is waited for as long as before, and is no failure."""
    real.program(program)
    assert _ask(real.station)[1]["state"] == "joined"
    assert real.stopped == [] and real.station.describe_slots()[0]["state"] == "joined"


# -- a tmux that is late, or silent ----------------------------------------------------------

@pytest.fixture
def late(real, monkeypatch, tmp_path):
    """A tmux that is built with systemd, as Ubuntu's is, before systemd has answered: while the file stands the program
    has not begun, and its pane is called «tmux». Measured with one that answers after 50 ms and more, tmux 3.6a."""
    mark, front = tmp_path / "late", tmp_path / "bin" / "tmux"
    front.write_text(f"""#!/bin/bash
if [ -e {mark} ]; then case "$*" in *pane_current_command*) echo tmux; exit 0;; esac; fi
exec {shutil.which("tmux")} "$@"
""")
    front.chmod(0o755)
    monkeypatch.setattr(tmux_backend, "TRAMPOLINE", f"while [ -e {mark} ]; do sleep 0.02; done; " + tmux_backend.TRAMPOLINE)
    mark.touch()
    real.begins = lambda: mark.unlink(missing_ok=True)      # by the test's own word: by a clock, a busy machine was too late
    yield real
    real.begins()


def test_a_program_that_tmux_begins_late_has_its_second_from_there(late, monkeypatch):
    """Counted from the window's opening it was over while tmux still waited for systemd, and the program ended after it."""
    late.program("exec sleep 0.4\n")
    asked, look = [], station_mod._lives

    def looked_at(identity):
        asked.append(time.monotonic())
        if asked[-1] - asked[0] > 1.2:
            late.begins()
        return look(identity)
    monkeypatch.setattr(station_mod, "_lives", looked_at)
    assert _ask(late.station)[1]["state"] == "failed"


def test_a_window_whose_program_tmux_never_began_is_uncertain_and_keeps_its_listener(late, monkeypatch):
    """Nobody knows whether it will come: neither «joined» with nobody there, nor a listener ended under one that comes."""
    monkeypatch.setattr(station_mod, "SETTLE_SECONDS", 0.6)
    late.program("exec sleep 600\n")
    assert _ask(late.station)[1]["state"] == "uncertain"
    assert late.stopped == []


def test_a_tmux_that_asks_a_slow_systemd_first_has_no_ended_program_joined(real, monkeypatch, tmp_path):
    """THE REAL THING: the tmux here asks the user's systemd for a scope before it starts a pane's program. A bus that takes
    a third of a second to say no holds the program back for as long, as GitHub's did."""
    asked, bus = [], socket.socket(socket.AF_UNIX)
    path = f"/tmp/collab-bus-{os.getpid()}-{time.monotonic_ns()}"            # short: a socket's path has a limit
    bus.bind(path)
    bus.listen(16)

    def answers():
        while True:
            try:
                one, _ = bus.accept()
            except OSError:
                return
            asked.append(time.monotonic())
            time.sleep(0.35)
            one.close()
    threading.Thread(target=answers, daemon=True).start()
    try:
        real.tmux("kill-server")
        monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", f"unix:path={path}")
        pane = real.tmux.session("slow")
        real.station.handle({"op": "set_terminal", "terminal": _terminal(real.tmux, pane)})
        if not asked:
            pytest.skip("this tmux asks no systemd before it starts a program")
        real.program("exit 3\n")
        _, result = _ask(real.station)
        assert result["state"] == "failed", result
    finally:
        bus.shutdown(socket.SHUT_RDWR)
        bus.close()
        os.unlink(path)


# -- what the wake is armed on ----------------------------------------------------------------

def _armed(real):
    """The command that types a line for this agent, as the launch left it; and its pane."""
    entry = real.station.slots.get("builder")
    profile = SessionProfile.load_from(station_mod.Path(entry["home"]) / "sessions" / real.station.session_id)
    return list(wake.read_config(DaemonPaths(profile.dir).root).command), entry["window"]["pane"]


@pytest.mark.parametrize("program", ["sleep 0.5\nexec sleep 600\n", WRAPPER.format(0.5, 600), WRAPPER.format(1.4, 600)],
                         ids=["a-shell-first", "python-first", "python-for-longer"])
def test_the_wake_is_armed_on_the_agent_and_not_on_what_started_it(real, program):
    """Armed on `python3`, it refused every line for the agent: «running sleep, not the python3 this was armed against».
    The station does not arm it again, so the member was joined and could not be woken."""
    real.program(program)
    assert _ask(real.station)[1]["state"] == "joined"
    argv, pane = _armed(real)
    assert argv[argv.index("--expect-command") + 1] == real.tmux("display-message", "-p", "-t", pane, "#{pane_current_command}") == "sleep"


def test_nothing_is_typed_where_another_program_stands_than_the_one_that_was_armed(real, monkeypatch, tmp_path):
    """The other side of it. The wake is armed on what has stood there, and is held against that name at every line: waiting
    longer for the agent must not end in a person's words typed into whatever took its place, a shell above all. By the
    station's own command, and in the SAME process, so that only the name tells the two apart."""
    agent = tmp_path / "bin" / "my-agent"
    shutil.copy(shutil.which("bash"), agent)
    ends = tmp_path / "ends"
    real.program(f"exec {agent} -c 'while [ ! -e {ends} ]; do read -t 0.1 _; done; exec cat'\n")
    assert _ask(real.station)[1]["state"] == "joined"
    argv, pane = _armed(real)
    assert argv[argv.index("--expect-command") + 1] == "my-agent"
    monkeypatch.setenv("TMUX", f"{real.tmux.sock},0,0")
    ends.touch()
    until = time.monotonic() + 5
    while (now := real.tmux("display-message", "-p", "-t", pane, "#{pane_current_command}")) != "cat" and time.monotonic() < until:
        time.sleep(0.05)
    assert now == "cat"
    done = subprocess.run(argv, input=json.dumps({"text": "words-for-the-agent"}), capture_output=True, text=True, timeout=60)
    assert done.returncode == wake.TRY_AGAIN and "running cat, not the my-agent" in done.stdout + done.stderr, done
    assert "words-for-the-agent" not in real.tmux("capture-pane", "-p", "-t", pane)


def test_the_agents_that_ran_through_a_crash_are_settled_in_one_request_and_not_a_second_each(real, monkeypatch):
    """The second that a new program must live was spent on each of them too, inside the request that settles them: six took
    6.2 s, and from five on whoever asked got a timeout. They have run since before the restart."""
    slots = [f"b{n}" for n in range(6)]
    runtime_settings.set_value("team", [{"slot": slot, "agent": "codex"} for slot in slots])
    real.program("exec sleep 600\n")

    def cut_off(*_):
        raise RuntimeError("the station died here")
    monkeypatch.setattr(station_mod, "_arm_wake", cut_off)
    for slot in slots:
        assert _ask(real.station, slot)[1]["state"] == "uncertain"
    monkeypatch.setattr(station_mod, "_arm_wake", ARM_WAKE)
    began = time.monotonic()
    said = real.station.handle({"op": "set_terminal", "terminal": _terminal(real.tmux, real.pane)})
    took = time.monotonic() - began
    assert [one["outcome"] for one in said["reconciled"]] == ["acknowledged"] * 6
    assert took < 3, f"{took:.1f} s of the five that a request has"


def test_a_tmux_that_does_not_answer_is_no_evidence_that_the_program_has_gone(real, tmp_path):
    """Whether it lives is asked of its process, by number, start and boot, and not of tmux: an agent at work whose tmux
    is silent for a moment keeps its listener and is there; one that has ended is known to have, whatever tmux says."""
    front = tmp_path / "bin" / "tmux"
    front.write_text(f"""#!/bin/bash
case "$*" in *pane_current_command*) sleep 30; exit 1;; esac
exec {shutil.which("tmux")} "$@"
""")
    front.chmod(0o755)
    real.program("exec sleep 600\n")
    assert _ask(real.station)[1]["state"] == "joined"
    assert real.stopped == []
