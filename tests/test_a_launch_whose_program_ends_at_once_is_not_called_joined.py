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

import shutil
import threading
import time

import pytest

from collab.client import station as station_mod, tmux_backend
from test_a_launch_finds_a_window_or_says_there_is_none import ARM_WAKE, _ask, given, pytestmark, station, tmux  # noqa: F401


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


# `exec`: a real CLI is no shell, so the wait for one is over as soon as it runs, and `LIVED_SECONDS` alone finds its end.
@pytest.mark.parametrize("program", ["exit 3\n", "sleep 0.4\nexit 3\n", "exec sleep 0.4\n"], ids=["at-once", "a-shell", "no-shell"])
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
    ends = threading.Timer(1.3, mark.unlink)
    ends.start()
    yield real
    ends.join()


def test_the_second_that_it_must_live_does_not_begin_before_the_program_does(late):
    """Counted from the window's opening it was over while tmux still waited for systemd, and the program ended after it."""
    late.program("exec sleep 0.4\n")
    assert _ask(late.station)[1]["state"] == "failed"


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
