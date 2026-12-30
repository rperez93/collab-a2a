"""Ctrl-Z in a program of ours that paints: it stops, each time, and goes on by `fg`.

The terminal made a signal of the key, and ncurses has that one ignored while it writes the screen. MEASURED HERE, 2026-12-27, with a dashboard
that paints without pause: 192, 196 and 200 of 200 presses lost as a signal, 0 of 200 as a key. One that is used paints a few times a second:
there it was one press of some two hundred, and nothing said so.

A SIGNAL FROM SOMEBODY ELSE (`kill -TSTP`) fell into the same moment still: 44 of 45 with that dashboard, 15 of 15 in 2.5.1 (2026-12-30)."""
from __future__ import annotations

import curses
import json
import os
import pty
import shlex
import signal
import sys
import termios
import threading
import time
import warnings
from pathlib import Path

import pytest

from collab.client import tui as T
from test_a_dashboard_without_keys_costs_no_core import DASHBOARD, DEMO, DEMO_BOTH, SETTINGS, Screen, child_of, end, own, stat, until

pytestmark = pytest.mark.skipif(not Path("/proc/self/stat").exists(), reason="reads /proc")

#: The screen is written all the time: nothing changes on it by itself, and ncurses writes nothing then.
PAINTS = ("import collab.client.tui as t\nt.POLL_SECONDS = 0.002\nreal = t.Tui.draw\n"
          "def draw(self, win):\n    real(self, win)\n    for _ in range(20):\n        win.redrawwin()\n        win.refresh()\nt.Tui.draw = draw\n" + DASHBOARD)

#: What a shell does, and no more: a group of its own for the program, which gets the terminal; each stop written down; and on again when
#: there is a word for it. With `PARENT` the program is started by one that waits for it, in the same group.
SHELL = """
import json, os, select, signal, sys, termios, time
signal.signal(signal.SIGTTOU, signal.SIG_IGN)
modes = termios.tcgetattr(0)
def as_it_was():
    now = termios.tcgetattr(0)
    return f"{now[3] == modes[3]} {now[6][termios.VSUSP] == modes[6][termios.VSUSP]} {bool(now[0] & termios.IXON)}"
def written(name, what):
    open(name + ".new", "w").write(what); os.rename(name + ".new", name)
def program(turn):
    pid = os.fork()
    if not pid:
        os.setpgid(0, 0); os.tcsetpgrp(0, os.getpid())
        for number in (signal.SIGTTOU, signal.SIGHUP, signal.SIGQUIT): signal.signal(number, signal.SIG_DFL)   # whoever runs the tests may ignore them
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
        if os.environ.get("ITS_OWN"): termios.tcsetattr(0, termios.TCSANOW, modes)      # as bash: its own modes, whatever it finds
        n += 1
        was, now = as_it_was(), termios.tcgetattr(0)
        raw = termios.tcgetattr(0); raw[3] &= ~(termios.ICANON | termios.ECHO); termios.tcsetattr(0, termios.TCSANOW, raw)
        typed = os.read(0, 99) if select.select([0], [], [], 0)[0] else b""     # which is the shell's by now
        if os.environ.get("STTY"): now[0] &= ~termios.IXON                       # as somebody's own `stty -ixon`, given here
        termios.tcsetattr(0, termios.TCSANOW, now)
        written("stopped", f"{n} {was} {typed}")
        while not os.path.exists("fg"): time.sleep(.002)
        os.unlink("fg")
        os.tcsetpgrp(0, pid)
        os.killpg(pid, signal.SIGCONT)
    os.tcsetpgrp(0, os.getpgrp())
    written(f"ended{turn}", f"{os.waitstatus_to_exitcode(status)} {as_it_was()}")
program("")
while not os.path.exists("again"): time.sleep(.01)
program("2")
time.sleep(60)
"""


def told(pid: int) -> str:
    """What the kernel says of this process and of the signal that stops it."""
    try:
        lines = dict(line.split(":", 1) for line in Path(f"/proc/{pid}/status").read_text().splitlines())
    except OSError:
        return "it has ended"
    bit = 1 << (signal.SIGTSTP - 1)
    has = [word for name, word in (("SigIgn", "ignored"), ("SigCgt", "caught"), ("SigBlk", "blocked"), ("SigPnd", "waiting"), ("ShdPnd", "waiting"))
           if int(lines.get(name, "0"), 16) & bit]
    return f"{lines['State'].strip()}, the signal {' and '.join(has) or 'by default'}"


def writes_to_a_terminal(pid: int) -> bool | None:
    """Does it stand in a write to a terminal? None where the kernel does not say: of a program that runs, to somebody who may not ask, on another machine."""
    number = {"x86_64": 1, "aarch64": 64}.get(os.uname().machine)
    try:
        call = Path(f"/proc/{pid}/syscall").read_text().split()
        if number is None or not call[0].isdigit():
            return None
        return int(call[0]) == number and os.readlink(f"/proc/{pid}/fd/{int(call[1], 16)}").startswith("/dev/pts/")
    except (OSError, IndexError):
        return None


class Desk(Screen):
    def __init__(self, root: Path, code: str, **env: str) -> None:
        self.root = root
        super().__init__(root, code, own, through=["env", *(f"{k}={v}" for k, v in env.items()), sys.executable, "-c", SHELL])
        self.begun(1)

    def begun(self, turn: int) -> None:
        assert until(lambda: self.drawn.count(b"PID ") == turn and b"\n" in self.drawn.split(b"PID ")[turn], 10), self.drawn[-300:]
        self.pid, before = int(self.drawn.split(b"PID ")[turn].split()[0]), self.drawn.index(b"PID ")
        assert until(lambda: b"\x1b[?1049h" in self.drawn.split(b"PID ")[turn], 20), self.drawn[before:][-300:]
        self.up()

    def again(self) -> None:
        """The next program of the same shell in the same terminal."""
        self.seen = 0
        (self.root / "stopped").unlink(missing_ok=True)
        (self.root / "again").touch()
        self.begun(2)

    def ended(self, turn: str = "", seconds: float = 6) -> str:
        """(its exit, are the terminal's own modes back, is the key that stops, does Ctrl-S hold the output)"""
        assert until(lambda: (self.root / f"ended{turn}").exists(), seconds), "it goes on"
        return (self.root / f"ended{turn}").read_text()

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

    def stop_from_outside(self, turn, seconds: float = 5, whom=os.kill) -> None:
        """AND IF IT DOES NOT STOP, what there is to know of it: GitHub's red of 2026-12-30 said neither the turn nor the state, and its cause stayed open."""
        before = told(self.pid)
        whom(self.pid, signal.SIGTSTP)
        after = told(self.pid)
        assert self.stops(seconds), f"turn {turn}: not stopped within {seconds:g} s. Before the signal: {before}. Right after: {after}. Now: {told(self.pid)}"

    def goes_on(self) -> None:
        (self.root / "fg").touch()
        assert until(lambda: not (self.root / "fg").exists() and stat(self.pid)[0] != "T", 5)

    def close(self) -> None:
        end(self.pid, self.began, by=os.killpg)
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
    assert one.ended() == "0 True True True"


@pytest.mark.parametrize("code", [DASHBOARD, SETTINGS, DEMO, DEMO_BOTH], ids=["dashboard", "settings", "demo", "demo-both"])
def test_each_of_our_screens_stops_and_goes_on(desk, code):
    """With the key no signal any more, a loop that did not know it had taken Ctrl-Z for a letter. The shell has its terminal as it was, and
    what is typed behind the key is the shell's."""
    one = desk(code)
    for _ in range(2):
        one.type(b"\x1als")
        assert one.stops(5), "Ctrl-Z did not stop it"
        assert one.stopped()[1:] == ["True", "True", "True", "b'ls'"], "the shell reads as the dashboard did, or what was typed is gone"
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


def _stopped_with_its_group(one: Desk, tries: int) -> list[str]:
    """`kill -TSTP %1` and `fg`, so many times. Those after which it did not go on, or had other modes in its terminal than before."""
    screen, wrong = child_of(one.pid), []
    ours = termios.tcgetattr(one.fd)
    for n in range(tries):
        os.killpg(one.pid, signal.SIGTSTP)
        assert one.stops(5), f"try {n}: the shell goes on waiting"
        assert until(lambda: stat(screen)[0] == "T", 5), f"try {n}: {told(screen)}"
        time.sleep(0.05)
        drawn = len(one.drawn)
        one.goes_on()
        if not until(lambda: stat(screen)[0] != "T" and len(one.drawn) > drawn + 200, 1.5):
            wrong.append(f"try {n}, after `fg`: {told(screen)}")
            os.kill(screen, signal.SIGCONT)                 # nobody else would
            time.sleep(0.3)
        elif not until(lambda: termios.tcgetattr(one.fd) == ours, 1):
            wrong.append(f"try {n}: the shell's modes")
        time.sleep(0.1)
    return wrong


@pytest.mark.parametrize("code", [DASHBOARD, SETTINGS, DEMO, DEMO_BOTH], ids=["dashboard", "settings", "demo", "demo-both"])
def test_with_who_started_it_and_waits_it_goes_on_after_a_stop_of_the_group(desk, code):
    """The one that waits stood at once and the shell had the terminal back, while the screen was still being left. Brought back in the middle of that, it
    stopped itself once more, with nobody to know of it."""
    one = desk(code, PARENT="1", ITS_OWN="1")
    wrong = _stopped_with_its_group(one, 20)
    assert not wrong, f"{len(wrong)} of 20: {wrong}"
    one.type(b"q")
    assert one.ended()[0] == "0"


#: Whatever is asked or kept while the screen is left takes 4 ms: the shell has set its own modes meanwhile.
SLOWLY = """
import curses, os, time
def slow(module, name, before):
    real = getattr(module, name)
    def runs(*a):
        if before: time.sleep(.004)
        found = real(*a)
        if not before: time.sleep(.004)
        return found
    setattr(module, name, runs)
import collab.client.tui as t
ready = t.StopKey.__init__
def made(*a, **k):
    ready(*a, **k)
    slow(os, "tcgetpgrp", False); slow(curses, "def_prog_mode", True)
t.StopKey.__init__ = made
"""


@pytest.mark.parametrize("code", [DASHBOARD, SETTINGS, DEMO, DEMO_BOTH], ids=["dashboard", "settings", "demo", "demo-both"])
def test_the_shells_modes_are_never_kept_for_its_own(desk, code):
    """By the ordinary clock once in some 900 stops of the group; with the gap held open 20 of 20 on each of them."""
    one = desk(SLOWLY + code, PARENT="1", ITS_OWN="1")
    wrong = _stopped_with_its_group(one, 10)
    assert not wrong, f"{len(wrong)} of 10: {wrong}"


def test_a_stop_that_somebody_else_asks_for_is_carried_out_as_before(desk):
    one = desk(DASHBOARD)
    for turn in (1, 2):
        one.stop_from_outside(turn)
        assert one.stopped()[1:3] == ["True", "True"]
        one.goes_on()
        time.sleep(0.5)
    one.type(b"\x1a")
    assert one.stops(5)


def test_thirty_stops_from_outside_while_it_paints_and_not_one_is_lost(desk):
    """Without a handler that stands before the screen all thirty were lost."""
    one, lost = desk(PAINTS), []
    for n in range(30):
        time.sleep(0.005 + n % 10 * 0.003)
        before = told(one.pid)
        os.kill(one.pid, signal.SIGTSTP)
        if one.stops(1.0):
            assert one.stopped()[1:4] == ["True"] * 3, "the shell has its terminal as it was"
            one.goes_on()
        else:
            lost.append(before)
    assert not lost, f"{len(lost)} of 30 were lost; before them: {sorted(set(lost))}"
    one.type(b"q")
    assert one.ended() == "0 True True True"


@pytest.mark.parametrize("code", [DASHBOARD, SETTINGS, DEMO, DEMO_BOTH], ids=["dashboard", "settings", "demo", "demo-both"])
def test_each_of_our_screens_is_stopped_from_outside_as_by_its_key(desk, code):
    one = desk(code)
    for turn in (1, 2):
        one.stop_from_outside(turn)
        assert one.stopped()[1:4] == ["True"] * 3
        time.sleep(0.2)
        drawn = len(one.drawn)
        assert not one.stops(0.2) and one.drawn[drawn:] == b""
        one.goes_on()
        assert until(lambda: len(one.drawn) > drawn + 200, 5), "nothing is on the screen after `fg`"
        if code is DASHBOARD:
            assert until(lambda: b"\x1b[?25l" in one.drawn[drawn:] and b"\x1b[?1006;1000h" in one.drawn[drawn:], 3), "its cursor is seen, or it hears no click"
        time.sleep(0.3)
    one.type(b"\x1a")
    assert one.stops(5), "the key after it"


#: Our four screens, each held at one place until there is a file `go`. It says by a file `held` that it is there.
HELD = """
import curses, os, time
import collab.client.tui as t
def hold():
    open("held", "w").close()
    while not os.path.exists("go"): time.sleep(.01)
def before(real):
    def runs(*a, **k):
        hold()
        return real(*a, **k)
    return runs
def after(real):
    def runs(*a, **k):
        real(*a, **k)
        hold()
    return runs
if PLACE == "before the screen": curses.initscr = before(curses.initscr)
elif PLACE == "before its key": t.StopKey.__init__ = before(t.StopKey.__init__)
else: t.StopKey.end = after(t.StopKey.end)
"""


class HeldDesk(Desk):
    def __init__(self, root: Path, place: str, code: str, **env: str) -> None:
        self.place = place
        super().__init__(root, f"PLACE = {place!r}\n{HELD}{code}", **env)

    def begun(self, turn: int) -> None:
        assert until(lambda: b"PID " in self.drawn and b"\n" in self.drawn.split(b"PID ")[1], 10), self.drawn[-300:]
        self.pid = int(self.drawn.split(b"PID ")[1].split()[0])
        if self.place == "after its end":
            assert until(lambda: b"\x1b[?1049h" in self.drawn, 20)
            self.up()
            self.type(b"q")
        assert until(lambda: (self.root / "held").exists(), 20), self.drawn[-300:]


@pytest.mark.parametrize("code", [DASHBOARD, SETTINGS, DEMO, DEMO_BOTH], ids=["dashboard", "settings", "demo", "demo-both"])
@pytest.mark.parametrize("place", ["before the screen", "before its key", "after its end"])
def test_there_is_no_moment_in_which_a_stop_is_only_caught(tmp_path, place, code):
    """ncurses does not stop it any more. Before there is a key, and after it, a handler that only stood there would have been worse than none."""
    one = HeldDesk(tmp_path, place, code)
    try:
        for turn in (1, 2):
            one.stop_from_outside(f"{turn}, {place}")
            assert one.stopped()[1:4] == ["True"] * 3, "the shell has its terminal as it was"
            time.sleep(0.1)
            drawn = len(one.drawn)
            one.goes_on()
            time.sleep(0.2)
            if place != "before its key":
                assert one.drawn[drawn:] == b"", "it painted on the shell's own screen"
        (tmp_path / "go").touch()
        if place == "after its end":
            assert one.ended().split()[1:] == ["True"] * 3
            return
        assert until(lambda: b"\x1b[?1049h" in one.drawn and len(one.drawn) > 400, 10), "it did not go on"
        time.sleep(1)
        one.type(b"\x1a")
        assert one.stops(5) and one.stopped()[1:4] == ["True"] * 3, "and its key is its key"
    finally:
        one.close()


def test_before_its_key_it_goes_on_as_well_after_a_stop_of_the_group(tmp_path):
    """The other handler. It has painted nothing yet, so what is asked is whether it goes on."""
    one = HeldDesk(tmp_path, "before its key", DASHBOARD, PARENT="1", ITS_OWN="1")
    try:
        screen, stands = child_of(one.pid), []
        for n in range(20):
            os.killpg(one.pid, signal.SIGTSTP)
            assert one.stops(5) and until(lambda: stat(screen)[0] == "T", 5)
            time.sleep(0.05)
            one.goes_on()
            time.sleep(0.2)
            if stat(screen)[0] == "T":
                stands.append(n)
                os.kill(screen, signal.SIGCONT)
        assert not stands, f"{len(stands)} of 20 stood after `fg`: {stands}"
    finally:
        one.close()


@pytest.mark.parametrize("blocked", [False, True])
def test_what_stops_a_program_in_the_background_does_so_again_once_the_screen_is_left(monkeypatch, blocked):
    """Blocked for that moment and no longer; and one that was blocked before stays so."""
    seen, now = [], lambda: signal.SIGTTOU in signal.pthread_sigmask(signal.SIG_BLOCK, [])
    before = signal.pthread_sigmask(signal.SIG_BLOCK if blocked else signal.SIG_UNBLOCK, {signal.SIGTTOU})
    try:
        def ends():
            seen.append(now())
            raise curses.error("endwin() returned ERR")
        monkeypatch.setattr(curses, "endwin", ends)
        monkeypatch.setattr(curses, "def_prog_mode", lambda: pytest.fail("the shell may have the terminal by now, and its modes would be kept for ours"))
        with pytest.raises(curses.error):
            T._leave_the_screen()
        assert seen == [True] and now() is blocked
    finally:
        signal.pthread_sigmask(signal.SIG_SETMASK, before)


def test_what_somebody_set_at_a_stop_before_its_key_stays_set(tmp_path):
    one = HeldDesk(tmp_path, "before its key", DASHBOARD, STTY="1")
    try:
        one.stop_from_outside(1)
        one.goes_on()
        (tmp_path / "go").touch()
        one.up()
        one.type(b"q")
        assert one.ended() == "0 True True False"
    finally:
        one.close()


def test_a_terminal_that_takes_nothing_does_not_lose_a_stop(desk):
    """Its window hangs, and the painting waits for it. Python hears of the signal behind the write; ncurses had it ignored, and it was gone.

    CARRIED OUT AS SOON AS SOMEBODY READS, OR AT ONCE: the kernel wakes the write for the signal, and where ncurses stood at its last few bytes they still
    find room. That it had to be held back was asked here too, and was wrong in 7 of 76 (2026-12-30)."""
    from test_a_dashboard_without_keys_costs_no_core import spent
    one = desk(PAINTS)
    one.reading = False                                     # nobody reads what it paints
    one.thread.join(2)

    def stands(seconds: float = 0.3) -> bool:
        """IN ITS WRITE, AND NOT ONLY LATE: this one paints without pause, so asleep at every look and with no tick of a processor for so long it waits for
        the terminal. One that a busy machine keeps waiting is ready to run all that time (`R`), and not asleep."""
        used, end = spent(one.pid), time.monotonic() + seconds
        while time.monotonic() < end:
            if stat(one.pid)[0] != "S" or spent(one.pid) != used:
                return False
            time.sleep(0.005)
        return True
    assert until(stands, 20), f"it goes on painting: {told(one.pid)}"
    # AND WHERE IT SLEEPS: one that waits for a key sleeps as well, and with less to paint this would be green and ask nothing.
    where = writes_to_a_terminal(one.pid)
    assert where is not False, "it sleeps, and not in a write to its terminal"
    if where is None:
        # A WARNING, which a run names at its end: printed in a test that passes it was seen by nobody.
        warnings.warn("the kernel does not say here in which call the dashboard stands: that it is its write is taken from its standing still", stacklevel=1)
    os.kill(one.pid, signal.SIGTSTP)
    if not one.stops(0.5):
        one.reading = True
        one.thread = threading.Thread(target=one._read, daemon=True)
        one.thread.start()
        assert one.stops(5), told(one.pid)
    assert one.stopped()[1:4] == ["True"] * 3


def test_where_the_signal_was_ignored_from_the_start_the_key_stops_nothing(desk):
    """Whoever started it so has no way to bring it back."""
    one = desk(DASHBOARD, IGNORED="1")
    one.type(b"\x1a")
    assert not one.stops(1.5) and stat(one.pid)[0] in "SR"
    one.type(b"q")
    assert one.ended()


def test_where_the_signal_was_ignored_from_the_start_nobody_else_stops_it_either(desk):
    one = desk(DASHBOARD, IGNORED="1")
    os.kill(one.pid, signal.SIGTSTP)
    assert not one.stops(1.5) and stat(one.pid)[0] in "SR" and "ignored" in told(one.pid)
    one.type(b"q")
    assert one.ended()


#: An editor that keeps what is typed to itself until it is told to save, and has the terminal as an editor has it.
EDITOR = """#!{python}
import sys, termios, tty
before = termios.tcgetattr(0); tty.setcbreak(0)             # Ctrl-Z stays the terminal's, which signals everybody in front
print("THE EDITOR IS UP", flush=True); words = ""
while (key := sys.stdin.read(1)) != "!": words += key
open(sys.argv[-1], "a").write(words); termios.tcsetattr(0, termios.TCSANOW, before)
"""


def test_an_editor_opened_from_the_settings_is_stopped_and_brought_back_with_its_words(tmp_path, desk):
    """The settings had given the screen up to it, gave it up again at the signal, and died of that («endwin() returned ERR»): the editor
    went too, and the words that were not saved yet with the folder of the draft."""
    editor = tmp_path / "editor"
    editor.write_text(EDITOR.format(python=sys.executable))
    editor.chmod(0o755)
    one = desk(SETTINGS, VISUAL=str(editor))
    for key in (b"\r", b"\r", b"y"):                         # the first setting is a text; edit it; outside
        one.type(key)
        time.sleep(0.6)
    assert until(lambda: b"THE EDITOR IS UP" in one.drawn, 10), one.drawn[-600:]
    one.type(b"not saved ")
    for _ in range(2):
        time.sleep(0.3)
        one.type(b"\x1a")
        assert one.stops(5), one.drawn[-1500:].decode(errors="replace")
        one.goes_on()
    drawn = len(one.drawn)
    one.type(b"yet!")
    assert until(lambda: b"not saved yet" in one.drawn[drawn:], 10), "the words are not in the settings"
    time.sleep(0.5)
    one.type(b"\x1a")
    assert one.stops(5) and one.stopped()[1:4] == ["True"] * 3, "and the screen after it stops as any other"


def test_a_stop_of_the_group_while_the_editor_has_the_screen_leaves_both_as_they_were(tmp_path, desk):
    """THE ONE PLACE THAT KEEPS THE MODES ANEW, before the editor has the terminal. Its words come into the settings, and those have their own modes again."""
    editor = tmp_path / "editor"
    editor.write_text(EDITOR.format(python=sys.executable))
    editor.chmod(0o755)
    one = desk(SETTINGS, VISUAL=str(editor), PARENT="1", ITS_OWN="1")
    ours = termios.tcgetattr(one.fd)
    for key in (b"\r", b"\r", b"y"):
        one.type(key)
        time.sleep(0.6)
    assert until(lambda: b"THE EDITOR IS UP" in one.drawn, 10), one.drawn[-600:]
    its = termios.tcgetattr(one.fd)
    assert its != ours
    one.type(b"kept ")
    for turn in (1, 2):
        time.sleep(0.3)
        one.stop_from_outside(turn, whom=os.killpg)
        one.goes_on()
        termios.tcsetattr(one.fd, termios.TCSANOW, its)     # as an editor does itself when it is back; this one is too small for that
    drawn = len(one.drawn)
    one.type(b"so far!")
    assert until(lambda: b"kept so far" in one.drawn[drawn:], 10), "the words are not in the settings"
    assert until(lambda: termios.tcgetattr(one.fd) == ours, 2), "the settings have other modes than before"
    wrong = _stopped_with_its_group(one, 5)
    assert not wrong, f"{len(wrong)} of 5: {wrong}"


def test_after_ctrl_s_the_key_stops_it_as_before(desk):
    """Ctrl-S held the output back, the painting waited for it, and the key waited for the painting: nothing until Ctrl-Q, and no word of it."""
    one = desk(PAINTS)
    for hold in (b"\x13", b"\x13\x11"):
        drawn = len(one.drawn)
        one.type(hold)
        time.sleep(1)
        assert len(one.drawn) > drawn + 1000, "it stands still"
        one.type(b"\x1a")
        assert one.stops(3)
        assert one.stopped()[1:4] == ["True"] * 3, "the shell's Ctrl-S is the shell's"
        one.goes_on()


#: NO CRASH DUMP OF OURS on a machine that keeps them: signal 3 writes one of every process that may be dumped, and pushes older ones out.
NO_DUMP = "import ctypes, resource\nctypes.CDLL(None).prctl(4, 0)\nresource.setrlimit(resource.RLIMIT_CORE, (1, 1))\n"


@pytest.mark.parametrize("number", [signal.SIGHUP, signal.SIGQUIT, signal.SIGTERM])
def test_whoever_ends_it_finds_the_terminal_as_it_was(desk, number):
    """zsh and dash take a terminal as a program leaves it: Ctrl-Z was dead there in the next program as well."""
    one = desk(NO_DUMP + DASHBOARD)
    os.kill(one.pid, number)
    said = one.ended(seconds=2).split()
    assert said[1:] == ["True"] * 3 and (said[0] == str(-number) or number == signal.SIGTERM)
    # At SIGTERM ncurses does it and we are not asked: the record stays, and says nothing of a terminal that is as it was.
    assert number == signal.SIGTERM or not list((one.root / "state" / "terminals").iterdir())


def test_with_a_painting_on_its_way_it_ends_within_a_second_when_its_window_is_closed(desk):
    one = desk(PAINTS)
    began, pid = time.monotonic(), one.pid
    one.hang_up()
    assert until(lambda: stat(pid)[0] in "ZX", 1), "it goes on in a terminal that is gone"
    print(f"\nended {time.monotonic() - began:.2f} s after its window")


def test_after_a_kill_that_nobody_can_catch_the_next_one_puts_the_terminal_back(desk):
    """It found «no key stops anything» and took that for the person's wish."""
    one = desk(DASHBOARD)
    os.kill(one.pid, signal.SIGKILL)
    assert one.ended().split()[2:] == ["False", "False"], "there is nothing to put back"
    one.again()
    one.type(b"\x1a")
    assert one.stops(5) and one.stopped()[2:4] == ["True", "True"]
    one.goes_on()
    time.sleep(0.5)
    one.type(b"q")
    assert one.ended("2").split()[2:] == ["True", "True"] and not list((one.root / "state" / "terminals").iterdir())


@pytest.mark.parametrize("when", ["while it is stopped", "while it runs"])
def test_what_somebody_sets_in_its_terminal_does_not_become_its_own(desk, when):
    """`stty` between the stop and the `fg`, or from another window. Kept as its own at the next stop, `stty sane` left it deaf after `fg`: no key, no «q»."""
    one = desk(DASHBOARD)
    ours = termios.tcgetattr(one.fd)

    def somebody() -> list:
        modes = termios.tcgetattr(one.fd)
        if when == "while it runs":                         # `stty sane`
            modes[0] |= termios.IXON | termios.ICRNL
            modes[1] |= termios.ONLCR
            modes[3] |= termios.ECHO | termios.ICANON
            modes[6][termios.VSUSP] = b"\x1a"
        else:                                               # `stty -echo intr ^X`
            modes[3] &= ~termios.ECHO
            modes[6][termios.VINTR] = b"\x18"
        termios.tcsetattr(one.fd, termios.TCSANOW, modes)
        return modes
    if when == "while it runs":
        somebody()
    one.stop_from_outside(1)
    theirs = somebody() if when != "while it runs" else termios.tcgetattr(one.fd)
    one.goes_on()
    assert until(lambda: termios.tcgetattr(one.fd) == ours, 2), "it goes on with somebody else's modes"
    time.sleep(0.3)
    one.type(b"q")
    assert one.ended()[0] == "0" and termios.tcgetattr(one.fd) == theirs, "and what was set in the shell is the shell's"


def test_what_somebody_set_while_it_was_stopped_stays_set(desk):
    """`stty -ixon` between a Ctrl-Z and the `fg` was undone at the end: ncurses put back what it had found at the start."""
    one = desk(DASHBOARD, STTY="1")
    one.type(b"\x1a")
    assert one.stops(5) and one.stopped()[3] == "True"
    one.goes_on()
    time.sleep(0.5)
    one.type(b"q")
    assert one.ended() == "0 True True False"


# --- which key, and what is behind it -----------------------------------------------------------------

@pytest.fixture
def terminal(monkeypatch):
    near, far = pty.openpty()
    said: list = []
    for name in ("def_prog_mode", "reset_prog_mode", "def_shell_mode", "endwin"):
        monkeypatch.setattr(curses, name, lambda name=name: said.append(name))
    monkeypatch.setattr(curses, "isendwin", lambda: False)
    monkeypatch.setattr(os, "kill", lambda whom, number: said.append((whom, number, signal.getsignal(number))))
    before = {n: signal.getsignal(n) for n in (signal.SIGTSTP, signal.SIGHUP, signal.SIGQUIT)}

    class Win:
        redrawwin = staticmethod(lambda: said.append("all of it"))
        refresh = staticmethod(lambda: said.append("painted"))
    yield far, said, Win()
    T.StopKey._now = None
    for number, handler in before.items():
        signal.signal(number, handler)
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
        assert said == ["endwin", (0, signal.SIGTSTP, signal.SIG_DFL), "def_shell_mode", "reset_prog_mode", "all of it", "painted"]
    assert signal.getsignal(signal.SIGTSTP) == stop._told


def test_with_no_such_key_there_is_none(terminal):
    fd, said, win = terminal
    _susp(fd, b"\0")                                        # `stty susp undef`
    stop = T.StopKey(win, fd=fd)
    assert not stop.pressed(0) and not stop.pressed(26) and not stop.pressed(-1) and said == []
    assert signal.getsignal(signal.SIGTSTP) == stop._told, "a stop by somebody else (`kill -TSTP`) is ours all the same"
    assert termios.tcgetattr(fd)[0] & termios.IXON, "nothing of it is changed"


def test_ctrl_s_and_ctrl_q_are_keys_that_nobody_acts_on(terminal):
    """Neither a letter in an open line nor more of one behind a «q»; and whoever had none of the two has their keys as they were."""
    fd, said, win = terminal
    stop = T.StopKey(win, fd=fd)
    said.clear()
    assert all(stop.pressed(key) for key in (17, 19, "\x11", "\x13")) and said == [] and stop.flow == (17, 19)
    assert not termios.tcgetattr(fd)[0] & termios.IXON
    stop.end()
    modes = termios.tcgetattr(fd)
    modes[0] &= ~termios.IXON
    modes[6][termios.VSUSP] = b"\x1a"
    termios.tcsetattr(fd, termios.TCSANOW, modes)
    assert not T.StopKey(win, fd=fd).pressed(19)


def test_the_end_of_every_screen_is_the_end_of_its_key(terminal, monkeypatch):
    """ONE PLACE FOR ALL FOUR (`on_screen`): a stop after it went to a handler that paints, over the shell's own screen."""
    fd, _said, win = terminal
    before = [signal.getsignal(n) for n in (signal.SIGTSTP, signal.SIGHUP, signal.SIGQUIT)]
    monkeypatch.setattr(curses, "wrapper", lambda run: run(win))

    def loop(win):
        T.StopKey(win, fd=fd)
        assert T._left(fd).exists() and signal.getsignal(signal.SIGTSTP) != before[0]
        return 0
    assert T.on_screen(loop) == 0
    assert [signal.getsignal(n) for n in (signal.SIGTSTP, signal.SIGHUP, signal.SIGQUIT)] == before and not T._left(fd).exists()

    _susp(fd, b"\x1a")                                      # which ncurses puts back where it is a real one

    def raises(win):
        loop(win)
        raise KeyboardInterrupt
    with pytest.raises(KeyboardInterrupt):
        T.on_screen(raises)
    assert signal.getsignal(signal.SIGTSTP) == before[0] and not T._left(fd).exists()


def test_where_no_screen_can_be_opened_the_signal_is_as_it_was(monkeypatch):
    """A terminal that ncurses does not know; and a thread that may set no handler gets its screen all the same."""
    before, seen = signal.getsignal(signal.SIGTSTP), []

    def none(_run):
        seen.append(signal.getsignal(signal.SIGTSTP))
        raise curses.error("setupterm: could not find terminal")
    monkeypatch.setattr(curses, "wrapper", none)
    monkeypatch.setattr(T, "put_back", lambda: None)
    with pytest.raises(curses.error):
        T.on_screen(lambda win: 0)
    assert seen == [T._told_without_a_key] and signal.getsignal(signal.SIGTSTP) == before
    monkeypatch.setattr(curses, "wrapper", lambda run: run(None))
    elsewhere = threading.Thread(target=lambda: seen.append(T.on_screen(lambda win: 7)))
    elsewhere.start()
    elsewhere.join()
    assert seen[1:] == [7] and signal.getsignal(signal.SIGTSTP) == before


@pytest.mark.parametrize("whose", ["another shell's", "set again since", "no record of ours"])
def test_only_what_we_left_of_a_terminal_is_put_back(terminal, whose):
    """The number of a closed window's terminal is given to the next, and there «no key» is that person's wish."""
    fd, _said, win = terminal
    T.StopKey(win, fd=fd)
    path = T._left(fd)
    if whose == "another shell's":
        path.write_text(json.dumps({**json.loads(path.read_text()), "session": "1:1:x"}))
    elif whose == "set again since":
        _susp(fd, b"\x19")
    else:
        path.write_text("[]")
    had = _susp(fd)
    T.put_back(fd)
    assert _susp(fd) == had and not path.exists()


def test_a_terminal_that_ncurses_has_no_screen_on_is_left_as_it_was(terminal, monkeypatch):
    fd, _said, win = terminal

    def none():
        raise curses.error("must call initscr() first")
    monkeypatch.setattr(curses, "def_prog_mode", none)
    assert not T.StopKey(win, fd=fd).pressed(26) and _susp(fd) == b"\x1a"


@pytest.mark.parametrize("typed, presses", [(b"\x1b\x1a", 1), (b"q\x1a", 0), (b"q\x13", 0), (b"zz\x1azz", 1), (b"\x1b[B\x1a", 1)],
                         ids=["behind an Esc", "behind a q", "a Ctrl-S behind a q", "among letters", "behind an arrow"])
def test_the_key_is_heard_behind_another_one(desk, typed, presses):
    """An Esc took what stood behind it for the tail of a sequence, and a key behind «q» made a line of it, which is a key for nothing."""
    one = desk(DASHBOARD)
    one.type(typed)
    if presses:
        assert one.stops(5)
    else:
        assert one.ended(), "the q was dropped"
