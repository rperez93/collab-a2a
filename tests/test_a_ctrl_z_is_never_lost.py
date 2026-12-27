"""Ctrl-Z in a program of ours that paints: it stops, each time, and goes on by `fg`.

The terminal made a signal of the key, and ncurses has that one ignored while it writes the screen. MEASURED HERE, 2026-12-27, with a dashboard
that paints without pause: 192, 196 and 200 of 200 presses lost as a signal, 0 of 200 as a key. One that is used paints a few times a second:
there it was one press of some two hundred, and nothing said so."""
from __future__ import annotations

import curses
import os
import pty
import shlex
import signal
import sys
import termios
import time
from pathlib import Path

import pytest

from collab.client import tui as T
from test_a_dashboard_without_keys_costs_no_core import DASHBOARD, DEMO, DEMO_BOTH, SETTINGS, Screen, own, stat, until

pytestmark = pytest.mark.skipif(not Path("/proc/self/stat").exists(), reason="reads /proc")

#: The screen is written all the time: nothing changes on it by itself, and ncurses writes nothing then.
PAINTS = ("import collab.client.tui as t\nt.POLL_SECONDS = 0.002\nreal = t.Tui.draw\n"
          "def draw(self, win):\n    real(self, win)\n    for _ in range(20):\n        win.redrawwin()\n        win.refresh()\nt.Tui.draw = draw\n" + DASHBOARD)

#: What a shell does, and no more: a group of its own for the program, which gets the terminal; each stop written down; and on again when
#: there is a word for it. With `PARENT` the program is started by one that waits for it, in the same group.
SHELL = """
import os, select, signal, sys, termios, time
signal.signal(signal.SIGTTOU, signal.SIG_IGN)
modes = termios.tcgetattr(0)
pid = os.fork()
if not pid:
    os.setpgid(0, 0); os.tcsetpgrp(0, os.getpid())
    signal.signal(signal.SIGTTOU, signal.SIG_DFL)
    if os.environ.get("IGNORED"): signal.signal(signal.SIGTSTP, signal.SIG_IGN)
    if os.environ.get("PARENT") and (child := os.fork()):
        os.waitpid(child, 0); os._exit(0)
    os.execv(sys.executable, [sys.executable, "-c", os.environ["CODE"]])
try: os.setpgid(pid, pid)
except OSError: pass                    # it has done it itself, and is the program by now
print("PID", pid, flush=True)
n = 0
while True:
    _, status = os.waitpid(pid, os.WUNTRACED)
    if not os.WIFSTOPPED(status): break
    os.tcsetpgrp(0, os.getpgrp())
    n += 1
    now = termios.tcgetattr(0)
    raw = termios.tcgetattr(0); raw[3] &= ~(termios.ICANON | termios.ECHO); termios.tcsetattr(0, termios.TCSANOW, raw)
    typed = os.read(0, 99) if select.select([0], [], [], 0)[0] else b""     # which is the shell's by now
    termios.tcsetattr(0, termios.TCSANOW, now)
    open("stopped.new", "w").write(f"{n} {now[3] == modes[3]} {now[6][termios.VSUSP] == modes[6][termios.VSUSP]} {typed}"); os.rename("stopped.new", "stopped")
    while not os.path.exists("fg"): time.sleep(.002)
    os.unlink("fg")
    os.tcsetpgrp(0, pid)
    os.killpg(pid, signal.SIGCONT)
now = termios.tcgetattr(0)
open("ended", "w").write(f"{os.waitstatus_to_exitcode(status)} {now[3] == modes[3]} {now[6][termios.VSUSP] == modes[6][termios.VSUSP]}")
"""


class Desk(Screen):
    def __init__(self, root: Path, code: str, **env: str) -> None:
        self.root = root
        super().__init__(root, code, own, through=["env", *(f"{k}={v}" for k, v in env.items()), sys.executable, "-c", SHELL])
        assert until(lambda: b"PID " in self.drawn and b"\n" in self.drawn.split(b"PID ")[1], 10), self.drawn
        self.pid = int(self.drawn.split(b"PID ")[1].split()[0])
        self.up()

    def stopped(self) -> list[str]:
        try:
            return (self.root / "stopped").read_text().split()
        except OSError:
            return ["0"]

    def stops(self, seconds: float) -> bool:
        """Another time than the last one that was seen? AT ONCE, and not by looking twenty times a second."""
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if int(self.stopped()[0]) > self.seen:
                self.seen += 1
                return True
            time.sleep(0.002)
        return False
    seen = 0

    def goes_on(self) -> None:
        (self.root / "fg").touch()
        assert until(lambda: not (self.root / "fg").exists() and stat(self.pid)[0] != "T", 5)

    def close(self) -> None:
        if stat(self.pid)[0] not in "ZX":
            os.killpg(self.pid, signal.SIGKILL)
        super().close()


@pytest.fixture
def desk(tmp_path):
    opened = []

    def make(*args, **env) -> Desk:
        opened.append(Desk(tmp_path, *args, **env))
        return opened[-1]
    yield make
    for one in opened:
        one.close()


def test_two_hundred_presses_while_it_paints_and_not_one_is_lost(desk):
    one = desk(PAINTS)
    lost = 0
    for n in range(200):
        time.sleep(0.005 + n % 10 * 0.003)
        one.type(b"\x1a")
        if one.stops(1.0):
            one.goes_on()
        else:
            lost += 1
    print(f"\n{lost} of 200 presses were lost")
    assert lost == 0
    one.type(b"q")
    assert until(lambda: (one.root / "ended").exists(), 6) and (one.root / "ended").read_text() == "0 True True"


@pytest.mark.parametrize("code", [DASHBOARD, SETTINGS, DEMO, DEMO_BOTH], ids=["dashboard", "settings", "demo", "demo-both"])
def test_each_of_our_screens_stops_and_goes_on(desk, code):
    """With the key no signal any more, a loop that did not know it had taken Ctrl-Z for a letter. The shell has its terminal as it was, and
    what is typed behind the key is the shell's."""
    one = desk(code)
    for _ in range(2):
        one.type(b"\x1als")
        assert one.stops(5), "Ctrl-Z did not stop it"
        assert one.stopped()[1:] == ["True", "True", "b'ls'"], "the shell reads as the dashboard did, or what was typed is gone"
        time.sleep(0.2)
        drawn = len(one.drawn)
        assert not one.stops(0.2) and one.drawn[drawn:] == b""
        one.goes_on()
        assert until(lambda: len(one.drawn) > drawn + 200, 5), "nothing is on the screen after `fg`"
        if code is DASHBOARD:
            assert until(lambda: b"\x1b[?25l" in one.drawn[drawn:] and b"\x1b[?1006;1000h" in one.drawn[drawn:], 3), \
                ("its cursor is seen, or it hears no click", one.drawn[drawn:][:300])
        time.sleep(0.3)


def test_who_started_it_and_waits_is_stopped_with_it(desk):
    """The terminal sends its signal to the whole group. With the one process stopped alone the shell waited for the other, and gave no prompt."""
    one = desk(DASHBOARD, PARENT="1")
    one.type(b"\x1a")
    assert one.stops(5), "the shell goes on waiting"


def test_a_stop_that_somebody_else_asks_for_is_carried_out_as_before(desk):
    one = desk(DASHBOARD)
    for _ in range(2):
        os.kill(one.pid, signal.SIGTSTP)
        assert one.stops(5) and one.stopped()[1:3] == ["True", "True"]
        one.goes_on()
        time.sleep(0.5)
    one.type(b"\x1a")
    assert one.stops(5)


def test_where_the_signal_was_ignored_from_the_start_the_key_stops_nothing(desk):
    """Whoever started it so has no way to bring it back."""
    one = desk(DASHBOARD, IGNORED="1")
    one.type(b"\x1a")
    assert not one.stops(1.5) and stat(one.pid)[0] in "SR"
    one.type(b"q")
    assert until(lambda: (one.root / "ended").exists(), 6)


# --- which key, and what is behind it -----------------------------------------------------------------

@pytest.fixture
def terminal(monkeypatch):
    near, far = pty.openpty()
    said: list = []
    for name in ("def_prog_mode", "reset_prog_mode", "endwin"):
        monkeypatch.setattr(curses, name, lambda name=name: said.append(name))
    monkeypatch.setattr(os, "kill", lambda whom, number: said.append((whom, number, signal.getsignal(number))))
    before = signal.getsignal(signal.SIGTSTP)

    class Win:
        redrawwin = staticmethod(lambda: said.append("all of it"))
        refresh = staticmethod(lambda: said.append("painted"))
    yield far, said, Win()
    signal.signal(signal.SIGTSTP, before)
    os.close(near)
    os.close(far)


def _susp(fd: int, to: bytes | None = None) -> bytes:
    modes = termios.tcgetattr(fd)
    if to is not None:
        modes[6][termios.VSUSP] = to
        termios.tcsetattr(fd, termios.TCSANOW, modes)
    return modes[6][termios.VSUSP]


def test_the_key_is_the_one_that_the_person_set(terminal):
    fd, said, win = terminal
    _susp(fd, b"\x1d")                                      # `stty susp ^]`
    stop = T.StopKey(win, fd=fd)
    assert _susp(fd) == b"\0" and said == ["def_prog_mode"], "a signal still, or ncurses puts it back after the next stop"
    assert not stop.pressed(26) and not stop.pressed("\x1a") and not stop.pressed(-1) and len(said) == 1
    for key in (29, "\x1d"):                                # `getch` has a number, and `get_wch` a letter
        said.clear()
        assert stop.pressed(key)
        assert said == ["def_prog_mode", "endwin", (0, signal.SIGTSTP, signal.SIG_DFL), "reset_prog_mode", "all of it", "painted"]
    assert signal.getsignal(signal.SIGTSTP) == stop._told
    before = stop._before
    stop.end()
    assert signal.getsignal(signal.SIGTSTP) == before, "a stop after the screen's end paints on the shell's"


def test_with_no_such_key_there_is_none(terminal):
    fd, said, win = terminal
    _susp(fd, b"\0")                                        # `stty susp undef`
    stop = T.StopKey(win, fd=fd)
    assert not stop.pressed(0) and not stop.pressed(26) and not stop.pressed(-1) and said == []


def test_a_terminal_that_ncurses_has_no_screen_on_is_left_as_it_was(terminal, monkeypatch):
    fd, _said, win = terminal

    def none():
        raise curses.error("must call initscr() first")
    monkeypatch.setattr(curses, "def_prog_mode", none)
    assert not T.StopKey(win, fd=fd).pressed(26) and _susp(fd) == b"\x1a"


@pytest.mark.parametrize("typed, presses", [(b"\x1b\x1a", 1), (b"q\x1a", 0), (b"zz\x1azz", 1), (b"\x1b[B\x1a", 1)],
                         ids=["behind an Esc", "behind a q", "among letters", "behind an arrow"])
def test_the_key_is_heard_behind_another_one(desk, typed, presses):
    """An Esc took what stood behind it for the tail of a sequence, and a key behind «q» made a line of it, which is a key for nothing."""
    one = desk(DASHBOARD)
    one.type(typed)
    if presses:
        assert one.stops(5)
    else:
        assert until(lambda: (one.root / "ended").exists(), 6), "the q was dropped"
