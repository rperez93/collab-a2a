"""A dashboard that can hear no key does not use a core for it, and one that somebody uses is left alone.

`getch` answers -1 for «no key came in time», and the same -1 at once where its input is at an end or may not be read. The loop asked again
without a pause. MEASURED WITHOUT THE PAUSE (2026-12-25, over 30 s, one run each): 0.4 % of a core before; after its terminal had gone 99.8 %
where that was not its controlling one, 99.9 % with SIGHUP ignored; 99.8 % from the start with its input from /dev/null; 98.2 % in the background
with words waiting in the terminal. WITH IT: 0.01 to 0.08 s of a processor in 4 s, in every one of them.

The figures are the process's own, from its /proc/PID/stat or what the kernel tells its parent when it ends."""
from __future__ import annotations

import contextlib
import fcntl
import os
import pty
import select
import shlex
import shutil
import signal
import struct
import subprocess
import sys
import termios
import threading
import time
from pathlib import Path

import pytest

from test_watch_pane_survives import _session

pytestmark = pytest.mark.skipif(not Path("/proc/self/stat").exists(), reason="reads /proc")
SRC, TICK = Path(__file__).resolve().parents[1] / "src", os.sysconf("SC_CLK_TCK")
#: Of a core. An ordinary dashboard takes 0.4 %; a loaded machine may triple that, and a spin is at 100.
LITTLE = 0.10

DASHBOARD = ("import sys\nfrom collab.config import SessionProfile\nfrom collab.launch_cli import open_dashboard\n"
             "sys.exit(open_dashboard(SessionProfile.load('s_test')))\n")
SETTINGS = "import sys\nfrom collab.client.settings_tui import run\nsys.exit(run())\n"
DEMO = "import sys\nfrom collab.client import demo_agent\nsys.exit(demo_agent.run())\n"
DEMO_BOTH = "import sys\nfrom collab.client import demo_agent\nsys.exit(demo_agent.run_together())\n"
#: Its waits a tenth as long: two minutes of silence in twelve seconds.
HASTY = "import collab.client.tui as t\nt.POLL_SECONDS = 0.025\n" + DASHBOARD


def own() -> None:
    fcntl.ioctl(1, termios.TIOCSCTTY, 0)


def own_and_deaf() -> None:
    signal.signal(signal.SIGHUP, signal.SIG_IGN)            # as `nohup` leaves it
    own()


def stat(pid: int) -> list[str]:
    try:
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
    except OSError:
        return ["X"]


def born(pid: int) -> str:
    """When it began, in the kernel's ticks: with its number, which one process it is. "" for none."""
    return "".join(stat(pid)[19:20])


def end(pid: int, began: str, by=os.kill) -> None:
    """Kill the process that began then, if it still lives. BETWEEN THE LOOK AND THE KILL IT CAN GO BY ITSELF, and that is as good: in the second
    whole run on Python 3.10.14, 2026-12-28, two tests of Ctrl-Z passed and were errors in clearing away, by the `ProcessLookupError` of their
    kill. That one error passes and no other; and a number that somebody else has by now is let be."""
    if stat(pid)[0] not in "ZX" and born(pid) == began:
        with contextlib.suppress(ProcessLookupError):
            by(pid, signal.SIGKILL)


def spent(pid: int) -> float:
    return sum(map(int, stat(pid)[11:13])) / TICK


def child_of(pid: int, seconds: float = 10, screen=None) -> int:
    until = time.monotonic() + seconds
    while time.monotonic() < until:
        for one in Path("/proc").iterdir():
            if one.name.isdigit() and stat(int(one.name))[1:2] == [str(pid)]:
                return int(one.name)
        time.sleep(0.05)
    # WITH WHAT ITS TERMINAL SHOWED: failed once in some twenty runs, on 2026-12-27 at a load of 20, and those words alone did not
    # say whether the shell had the line, had refused it, or had seen what it started end.
    raise AssertionError(f"process {pid} ({stat(pid)[0]}) started nothing", screen and screen.drawn[-2000:])


def until(check, seconds: float) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if check():
            return True
        time.sleep(0.05)
    return False


class Screen:
    def __init__(self, root: Path, code: str, before=None, *, no_input: bool = False, through=()) -> None:
        self.env, self.seen_file = world(root)
        self.fd, theirs = pty.openpty()
        self.size(40, 120)
        self.proc = subprocess.Popen(through or [sys.executable, "-c", code], env={**self.env, "CODE": code}, cwd=root, start_new_session=True,
                                     preexec_fn=before, stdin=subprocess.DEVNULL if no_input else theirs, stdout=theirs, stderr=theirs)
        os.close(theirs)
        self.pid, self.drawn, self.reading = self.proc.pid, b"", True
        self.thread = threading.Thread(target=self._read, daemon=True)
        self.thread.start()

    @property
    def pid(self) -> int:
        return self._pid

    @pid.setter
    def pid(self, number: int) -> None:
        """Whoever names another process to look at names the one that has the number now."""
        self._pid, self.began = number, born(number)

    def size(self, rows: int, cols: int) -> None:
        fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))

    def _read(self) -> None:
        while self.reading:
            if select.select([self.fd], [], [], 0.1)[0]:
                try:
                    self.drawn += os.read(self.fd, 65536)
                except OSError:
                    return

    def type(self, words: bytes) -> None:
        os.write(self.fd, words)

    def up(self) -> None:
        """It has drawn, and is past its start."""
        assert until(lambda: len(self.drawn) >= 400, 20) and self.proc.poll() is None, self.drawn[-300:]
        time.sleep(1.5)

    def hang_up(self) -> None:
        self.reading = False
        self.thread.join(2)
        os.close(self.fd)
        self.fd = -1

    def used_in(self, seconds: float) -> float:
        """The processor time it uses in that long, or up to its end if it ends before."""
        before, end = spent(self.pid), time.monotonic() + seconds
        while time.monotonic() < end:
            if self.pid == self.proc.pid:
                pid, status, used = os.wait4(self.pid, os.WNOHANG)
                if pid:
                    self.proc.returncode = os.waitstatus_to_exitcode(status)
                    return used.ru_utime + used.ru_stime - before
            time.sleep(0.02)
        return spent(self.pid) - before

    def close(self) -> None:
        # ONLY WHAT THIS STARTED: the child of the shell first, by its number, then the process itself.
        if self.pid != self.proc.pid:
            end(self.pid, self.began)
        if self.proc.returncode is None:
            self.proc.kill()
            self.proc.wait(10)
        self.reading = False
        self.thread.join(2)
        if self.fd >= 0:
            os.close(self.fd)


def world(root: Path) -> tuple[dict[str, str], Path]:
    home = root / "collab"
    if not home.exists():
        home.mkdir()
        _session(home)
    return ({"PATH": "/usr/bin:/bin", "HOME": str(root), "LANG": "C.UTF-8", "TERM": "xterm-256color", "COLLAB_HOME": str(home),
             "COLLAB_CONFIG": str(root / "config.json"), "COLLAB_STATE_DIR": str(root / "state"), "COLLAB_PEERS_DIR": str(root / "peers"),
             "PYTHONPATH": str(SRC)}, home / "sessions" / "s_test" / "dashboard-seen.json")


@pytest.fixture
def screen(tmp_path):
    opened = []

    def make(*args, **more) -> Screen:
        opened.append(Screen(tmp_path, *args, **more))
        return opened[-1]
    yield make
    for one in opened:
        one.close()


def test_what_is_gone_when_it_is_killed_is_no_error_and_who_has_its_number_now_is_let_be():
    asked = []

    def by(error=None):
        def kill(pid, number):
            asked.append((pid, number))
            if error is not None:
                raise error
        return kill
    me = os.getpid()
    end(me, born(me), by(ProcessLookupError()))
    with pytest.raises(PermissionError):
        end(me, born(me), by(PermissionError()))
    assert asked == [(me, signal.SIGKILL)] * 2
    end(me, "1", by())
    end(me, "", by())
    gone = subprocess.Popen(["true"])
    gone.wait(10)
    end(gone.pid, "", by())
    assert len(asked) == 2, "one that began at another time, or is not there, was signalled"


# --- nothing can be heard ------------------------------------------------------------------------


@pytest.mark.parametrize("before", [None, own_and_deaf], ids=["not-its-controlling-terminal", "hangup-ignored"])
@pytest.mark.parametrize("code", [DASHBOARD, SETTINGS, DEMO, DEMO_BOTH], ids=["dashboard", "settings", "demo", "demo-both"])
def test_its_terminal_goes_and_no_hangup_comes(screen, code, before):
    one = screen(code, before)
    one.up()
    one.hang_up()
    used = one.used_in(4)
    print(f"\n{used:.2f} s of a processor in the 4 s after")
    assert used < 4 * LITTLE


@pytest.mark.parametrize("code", [DASHBOARD, DEMO], ids=["dashboard", "demo"])
def test_its_input_is_from_nowhere(screen, code):
    """And it STAYS: its screen lives, and who watches it is using it, though no key can come."""
    one = screen(code, no_input=True)
    assert until(lambda: len(one.drawn) >= 400, 20)
    used = one.used_in(10)
    print(f"\n{used:.2f} s of a processor in 10 s")
    assert used < 10 * LITTLE and one.proc.returncode is None and stat(one.pid)[0] not in "ZX"


SHELL = ("bash", "-c", "set -m; trap '' TTIN TTOU; " + shlex.quote(sys.executable) + ' -c "$CODE" & wait')


def test_it_may_not_read_a_terminal_that_lives(screen):
    """In the background, with words waiting there for the shell: every read fails at once. It stays, and rests."""
    one = screen(DASHBOARD, own, through=SHELL)
    one.up()
    one.pid = child_of(one.proc.pid)
    assert os.getpgid(one.pid) != one.proc.pid
    one.type(b"for the shell\n")
    used = one.used_in(4)
    print(f"\n{used:.2f} s of a processor in 4 s")
    assert used < 4 * LITTLE and stat(one.pid)[0] not in "ZX"


# --- somebody uses it: it stays ------------------------------------------------------------------

def still_answers(one: Screen) -> None:
    assert one.proc.poll() is None, one.drawn[-300:]
    one.type(b"q")
    assert until(lambda: one.proc.poll() is not None, 6) and one.proc.returncode == 0


def test_two_minutes_of_silence(screen):
    """Nearly five hundred waits without a key, made short so that they take twelve seconds. By hand, with the waits as they are: five minutes, 0.26 % of a core, and `q` closed it."""
    one = screen(HASTY, own)
    one.up()
    time.sleep(12)
    still_answers(one)


def test_dragged_about_and_a_mouse_and_a_paste(screen):
    one = screen(DASHBOARD, own)
    one.up()
    for rows, cols in ((30, 90), (3, 20), (1, 1), (50, 200), (40, 120)) * 6:
        one.size(rows, cols)
        time.sleep(0.02)
    for _ in range(100):                                    # reports that ncurses cannot use, which it answers with an early -1
        one.type(b"\x1b[<35;10;10M\x1b[<99;999;999m")
    time.sleep(1)
    one.type("zz éé ✓ ".encode() * 400)
    time.sleep(1.5)
    still_answers(one)


def test_suspended_and_brought_back(screen):
    """By Ctrl-Z and `fg` in a shell, as a person does it."""
    one = screen(DASHBOARD, own, through=("bash", "--norc", "--noprofile", "-i"))
    time.sleep(0.5)
    one.type(shlex.quote(sys.executable).encode() + b' -c "$CODE"\n')
    one.pid = child_of(one.proc.pid, screen=one)
    one.up()
    for _ in range(3):
        one.type(b"\x1a")
        assert until(lambda: stat(one.pid)[0] == "T", 5), "Ctrl-Z did not stop it"
        time.sleep(1)
        one.type(b"fg\n")
        assert until(lambda: stat(one.pid)[0] in "SR", 5)
        time.sleep(1.5)
        assert stat(one.pid)[0] not in "ZXT"
    one.type(b"q")
    assert until(lambda: stat(one.pid)[0] in "ZX", 6)
    assert one.proc.poll() is None, "the shell went with it"


@pytest.mark.skipif(not shutil.which("tmux"), reason="needs tmux")
def test_a_tmux_pane_that_nobody_is_attached_to(tmp_path):
    env, _ = world(tmp_path)
    (tmp_path / "t").mkdir()

    def tmux(*args: str) -> str:
        return subprocess.run(["tmux", "-S", str(tmp_path / "t" / "s"), "-f", "/dev/null", *args], env={**env, "TERM": "xterm-256color"},
                              cwd=tmp_path, capture_output=True, text=True, timeout=15, check=True).stdout.strip()
    tmux("new-session", "-d", "-x", "120", "-y", "40", sys.executable, "-c", HASTY)
    try:
        pid = int(tmux("display-message", "-p", "#{pane_pid}"))
        time.sleep(8)
        assert tmux("display-message", "-p", "#{session_attached}") == "0" and stat(pid)[0] not in "ZX"
        used, began = spent(pid), time.monotonic()
        time.sleep(2)
        assert (spent(pid) - used) / (time.monotonic() - began) < 0.3       # its waits are a tenth as long
    finally:
        tmux("kill-server")
    assert until(lambda: stat(pid)[0] in "ZX", 5), "its pane went, and it did not"


# --- the ordinary end ----------------------------------------------------------------------------

def test_a_closed_window_ends_it_as_before(screen):
    """By the kernel's hangup, which no part of this has a hand in."""
    one = screen(DASHBOARD, own)
    one.up()
    one.hang_up()
    assert until(lambda: one.proc.poll() is not None, 5) and one.proc.returncode == -signal.SIGHUP


def test_a_key_between_two_early_answers_begins_the_count_again():
    """Of the wait alone: the fourth early answer in a row is waited out, and none before it, so that no key has to wait for it."""
    from collab.client.tui import KeyWait
    reading, writing = os.pipe()
    try:
        keys, took = KeyWait(0.2, reading), []

        def turn() -> None:
            keys.ask()
            began = time.monotonic()
            keys.none_came()
            took.append(time.monotonic() - began > 0.15)
        turn()                                              # open and silent: the rest of the time is spent watching
        assert took == [True]
        os.write(writing, b"k")                             # and now there is always something to read
        for n in range(7):
            turn()
            if n == 2:
                keys.came()
        assert took[1:] == [False] * 6 + [True]
    finally:
        os.close(reading), os.close(writing)
