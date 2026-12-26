"""A dashboard that nobody can type to any more ends, and does not burn a core until somebody finds it.

`getch` answers -1 for «no key came in time», and the same -1 at once where its input is at an end. The loop took the second for the first and
asked again without a pause. MEASURED WITHOUT THE GUARD (2026-12-25, over 30 s, one run): 0.4 % of a core before, and after its terminal had gone 99.8 %
where that was not its controlling one and 99.9 % with SIGHUP ignored; 99.8 % from the start with its input from /dev/null. Closing a window was
never such a case: the hangup ends it. With the guard each ends
within 0.2 s and 0.2 s of a processor, its closing part included.

And what must NOT end it: silence, however long; being stopped and going on; being dragged about; a mouse; the background."""
from __future__ import annotations

import fcntl
import os
import pty
import select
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

DASHBOARD = ("import sys\nfrom collab.config import SessionProfile\nfrom collab.launch_cli import open_dashboard\n"
             "sys.exit(open_dashboard(SessionProfile.load('s_test')))")
SETTINGS = "import sys\nfrom collab.client.settings_tui import run\nsys.exit(run())"
DEMO = "import sys\nfrom collab.client import demo_agent\nsys.exit(demo_agent.run())"
DEMO_BOTH = "import sys\nfrom collab.client import demo_agent\nsys.exit(demo_agent.run_together())"


def _own() -> None:
    fcntl.ioctl(1, termios.TIOCSCTTY, 0)


def _own_and_deaf() -> None:
    signal.signal(signal.SIGHUP, signal.SIG_IGN)            # as `nohup` leaves it
    _own()


class Screen:
    def __init__(self, root: Path, code: str, before=None, *, no_input: bool = False, through=()) -> None:
        home = root / "collab"
        if not home.exists():
            home.mkdir()
            _session(home)
        self.seen_file = home / "sessions" / "s_test" / "dashboard-seen.json"
        env = {"PATH": "/usr/bin:/bin", "HOME": str(root), "LANG": "C.UTF-8", "TERM": "xterm-256color", "COLLAB_HOME": str(home),
               "COLLAB_CONFIG": str(root / "config.json"), "COLLAB_STATE_DIR": str(root / "state"),
               "COLLAB_PEERS_DIR": str(root / "peers"), "PYTHONPATH": str(SRC)}
        self.fd, theirs = pty.openpty()
        self.size(40, 120)
        self.proc = subprocess.Popen([*through, sys.executable, "-c", code], env=env, cwd=root, start_new_session=True, preexec_fn=before,
                                     stdin=subprocess.DEVNULL if no_input else theirs, stdout=theirs, stderr=theirs)
        os.close(theirs)
        self.drawn, self.reading = b"", True
        self.thread = threading.Thread(target=self._read, daemon=True)
        self.thread.start()

    def size(self, rows: int, cols: int) -> None:
        fcntl.ioctl(self.fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))

    def _read(self) -> None:
        while self.reading:
            if select.select([self.fd], [], [], 0.1)[0]:
                try:
                    self.drawn += os.read(self.fd, 65536)
                except OSError:
                    return

    def up(self) -> None:
        """It has drawn, and is past its start."""
        until = time.monotonic() + 20
        while len(self.drawn) < 400 and time.monotonic() < until:
            time.sleep(0.05)
        assert len(self.drawn) >= 400 and self.proc.poll() is None, self.drawn[-300:]
        time.sleep(1.5)

    def spent(self, pid: int | None = None) -> float:
        return sum(map(int, Path(f"/proc/{pid or self.proc.pid}/stat").read_text().rsplit(")", 1)[1].split()[11:13])) / TICK

    def hang_up(self) -> None:
        self.reading = False
        self.thread.join(2)
        os.close(self.fd)
        self.fd = -1

    def ends(self, seconds: float) -> tuple[int, float, float]:
        """(its exit, after how long, the processor time it had used in all). With its closing part, which may take a second or two."""
        began = time.monotonic()
        while time.monotonic() - began < seconds:
            pid, status, used = os.wait4(self.proc.pid, os.WNOHANG)
            if pid:
                self.proc.returncode = os.waitstatus_to_exitcode(status)
                return self.proc.returncode, time.monotonic() - began, used.ru_utime + used.ru_stime
            time.sleep(0.02)
        raise AssertionError(f"still there after {seconds} s, with {self.spent():.2f} s of a processor used")

    def close(self) -> None:
        if self.proc.returncode is None:
            with_group = os.getpgid(self.proc.pid)
            os.killpg(with_group, signal.SIGKILL)
            self.proc.wait(10)
        self.reading = False
        self.thread.join(2)
        if self.fd >= 0:
            os.close(self.fd)


@pytest.fixture
def screen(tmp_path):
    opened = []

    def make(*args, **more) -> Screen:
        opened.append(Screen(tmp_path, *args, **more))
        return opened[-1]
    yield make
    for one in opened:
        one.close()


@pytest.mark.parametrize("before", [None, _own_and_deaf], ids=["not-its-controlling-terminal", "hangup-ignored"])
@pytest.mark.parametrize("code", [DASHBOARD, SETTINGS, DEMO, DEMO_BOTH], ids=["dashboard", "settings", "demo", "demo-both"])
def test_it_ends_when_its_terminal_goes_and_no_hangup_comes(screen, code, before):
    one = screen(code, before)
    one.up()
    used = one.spent()
    one.hang_up()
    exit_, after, all_of_it = one.ends(8)
    print(f"\nended with {exit_} after {after:.2f} s, {all_of_it - used:.2f} s of a processor")
    # 120 is Python's own word for «my last words could not be written», which is so here: there is nothing to write to.
    assert exit_ in (1, 120) and all_of_it - used < 0.6
    if code == DASHBOARD:
        assert one.seen_file.exists(), "its closing part did not run: what was seen is not marked"


@pytest.mark.parametrize("code", [DASHBOARD, DEMO], ids=["dashboard", "demo"])
def test_it_ends_when_its_input_never_was_one(screen, code):
    """From /dev/null, with a terminal to draw on that lives: and it says why."""
    one = screen(code, no_input=True)
    exit_, after, used = one.ends(12)
    time.sleep(0.3)
    print(f"\nended with {exit_} after {after:.2f} s, {used:.2f} s of a processor with its start")
    assert exit_ == 1 and b"its input has ended" in one.drawn and used < 3


def test_silence_and_whatever_else_a_living_terminal_does_leaves_it_open(screen):
    """THE FALSE ALARM TO FEAR. Twenty-odd waits with no key; stopped and going on; dragged; a mouse whose reports it cannot use, which
    ncurses answers with the same early -1. Then a key still closes it, by its own way."""
    one = screen(DASHBOARD, _own)
    one.up()
    used, began = one.spent(), time.monotonic()
    time.sleep(6)
    share = (one.spent() - used) / (time.monotonic() - began)
    print(f"\nin silence: {share:.1%} of a core")
    assert one.proc.poll() is None and share < 0.05
    for _ in range(3):
        os.kill(one.proc.pid, signal.SIGSTOP)
        time.sleep(0.6)
        os.kill(one.proc.pid, signal.SIGCONT)
        time.sleep(0.2)
    for rows, cols in ((30, 90), (3, 20), (1, 1), (40, 120)) * 3:
        one.size(rows, cols)
        time.sleep(0.05)
    for _ in range(60):
        os.write(one.fd, b"\x1b[<35;10;10M\x1b[<99;999;999m")
        time.sleep(0.01)
    time.sleep(1.5)
    assert one.proc.poll() is None, one.drawn[-300:]
    os.write(one.fd, b"q")
    assert one.ends(5)[0] == 0


def test_in_the_background_it_waits_and_costs_little(screen):
    """A living terminal that it may not read: every read fails at once, and words lie there for somebody else. It is not gone; and an early -1
    is no reason to use a core either."""
    one = screen(DASHBOARD, _own, through=("bash", "-c", "set -m; trap '' TTIN TTOU; \"$@\" & wait", "x"))
    one.up()
    (pid,) = [int(p.name) for p in Path("/proc").iterdir() if p.name.isdigit() and (p / "stat").exists()
              and (p / "stat").read_text().rsplit(")", 1)[1].split()[1] == str(one.proc.pid)]
    try:
        assert os.getpgid(pid) != one.proc.pid
        os.write(one.fd, b"for the shell\n")
        used, began = one.spent(pid), time.monotonic()
        time.sleep(4)
        share = (one.spent(pid) - used) / (time.monotonic() - began)
        print(f"\nin the background, with words waiting: {share:.1%} of a core")
        assert share < 0.15 and one.proc.poll() is None
    finally:
        os.kill(pid, signal.SIGKILL)


def test_a_key_between_two_early_answers_begins_the_count_again(monkeypatch):
    """Of the guard alone: four in a row, on an input that has ended, and not one before."""
    from collab.client.tui import InputWatch
    reading, writing = os.pipe()
    try:
        there = InputWatch(0.25, reading)
        there.ask()
        began = time.monotonic()
        assert not there.gone() and time.monotonic() - began > 0.2       # open and silent: the rest of the time is waited out
        os.close(writing)
        said = []
        for turn in range(7):
            there.ask()
            said.append(there.gone())
            if turn == 2:
                there.came()
        assert said == [False] * 6 + [True]
    finally:
        os.close(reading)
