"""A dashboard in a tmux session that nobody is attached to reads and paints next to nothing, and has the news when somebody comes.

It went on as if it were watched: 240 paints a minute of cells that had not changed, some 0.4 % of a core on a quiet machine, where the plan
says that a detached dashboard costs nothing. MEASURED SIDE BY SIDE, one of each on the same session of eight participants, over eleven minutes
(660 s) on a busy machine (load 26), 2026-12-27: 0.68 % of a core before, 0.08 % after, threads and children counted; its main thread 0.56 % and
0.04 %. ON A MACHINE AT REST, load 0.1 to 0.5, five at once over 610 s: 0.50 % before and 0.06 % after; behind another window 0.13 % with tmux's
`focus-events` on and 0.51 % with it off; in view 0.50 %. Its wakes stay at four a second (5.0 and 4.2): each is a look at one file's mode, and is how it knows at once that somebody came.

What is dangerous here is the other mistake – a dashboard that stands still before somebody – so most of these are about that one."""
from __future__ import annotations

import fcntl
import json
import os
import pty
import shutil
import struct
import subprocess
import sys
import termios
import threading
import time
from types import SimpleNamespace

import pytest

from collab.client import looked_at
from collab.client.looked_at import Looked
from test_a_dashboard_without_keys_costs_no_core import DASHBOARD, world


class Tmux:
    """A server of this test's own words: its socket's bit, its rows, and how often it was asked."""

    def __init__(self, tmp_path) -> None:
        self.path, self.now, self.asked = tmp_path / "a,b.sock", 1000.0, 0
        self.path.write_text("")
        self.rows, self.fails = "%7 /dev/pts/3 0 0 1 0.\n", None
        self.attached(False)
        self.looked = Looked({"TMUX": f"{self.path},4242,0", "TMUX_PANE": "%7"}, tty="/dev/pts/3", run=self.run,
                             clock=lambda: self.now)

    def attached(self, yes: bool) -> None:
        self.path.chmod(0o700 if yes else 0o600)

    def run(self, command, *, timeout, max_bytes):
        assert str(self.path) in command and timeout <= 2 and max_bytes <= 64 * 1024
        self.asked += 1
        if self.fails is not None:
            raise self.fails
        return SimpleNamespace(returncode=0, stdout=self.rows)

    def turns(self, seconds: float) -> int:
        """How many turns of the loop, four a second, were worked."""
        worked = 0
        for _ in range(int(seconds * 4)):
            self.now += 0.25
            worked += self.looked.due()
        return worked


@pytest.fixture
def tmux(tmp_path):
    return Tmux(tmp_path)


def test_with_nobody_attached_it_works_once_a_minute(tmux):
    assert tmux.turns(looked_at.TOUCHED_SECONDS - 1) == (looked_at.TOUCHED_SECONDS - 1) * 4, "its first seconds are worked in full"
    tmux.turns(2)
    tmux.asked = 0
    assert 9 <= tmux.turns(600) <= 10
    assert tmux.asked <= 2, "asking is what costs: the socket's bit already says that nobody is there"


def test_the_first_turn_is_worked_however_late_it_comes(tmux):
    """A machine that took longer over the start than the first seconds: with nobody attached the pane stayed empty for a minute. Found
    by a run in which there were no first seconds."""
    tmux.now += looked_at.TOUCHED_SECONDS + 1
    assert tmux.looked.due() and tmux.looked.away
    assert tmux.turns(2) == 0


def test_a_dashboard_that_somebody_watches_works_every_turn(tmux):
    tmux.rows = "%7 /dev/pts/3 1 0 1 1.\n"
    tmux.attached(True)
    assert tmux.turns(600) == 2400
    assert tmux.asked <= 21


def test_who_attaches_has_it_awake_within_one_turn(tmux):
    """No later than it ever was: the bit is looked at each quarter of a second."""
    tmux.turns(100)
    tmux.rows = "%7 /dev/pts/3 1 0 1 1.\n"
    tmux.attached(True)
    assert tmux.turns(1) == 4


def test_a_client_that_moves_over_from_another_session_is_seen_in_five_seconds(tmux):
    """Somebody is attached to this server and not to us, so the bit says nothing more when they come."""
    tmux.attached(True)
    tmux.turns(100)
    assert tmux.looked.away
    tmux.rows = "%7 /dev/pts/3 1 0 1 1.\n"
    tmux.turns(looked_at.ASK_AWAY_SECONDS)
    assert not tmux.looked.away


def test_a_pane_shown_by_two_sessions_is_watched_when_one_of_them_is(tmux):
    """tmux 3.4 lists it once for each, and the first row says 0 of a dashboard that somebody looks at (`new-session -t`)."""
    tmux.attached(True)
    tmux.rows = "%7 /dev/pts/3 0 0 1 1.\n%8 /dev/pts/4 0 0 1 0.\n%7 /dev/pts/3 1 0 1 1.\n"
    assert tmux.turns(100) == 400


def test_what_arranges_it_from_elsewhere_is_drawn_at_once(tmux, tmp_path):
    """`collab layout` says «saved» of a dashboard whose person is away, and whoever arranged it looks at its pane."""
    config = tmp_path / "config.json"
    tmux.looked._settings = (config, tmp_path / "none.json")
    tmux.looked._written = tmux.looked._stamps()
    tmux.turns(100)
    config.write_text("{}")
    assert tmux.turns(1) == 1 and tmux.looked.away, "one turn for one change"
    config.write_text('{"a": 1}')
    assert tmux.turns(1) == 1 and tmux.turns(10) == 0


@pytest.mark.parametrize("row, rests", [
    ("1 1 1 0", True), ("1 on 1 0", True), ("1 0 1 0", False), ("1 off 1 0", False), ("1 1 0 0", False), ("1 1 1 1", False), ("1 1 1 ", False),
    ("0 0 1 0", True)], ids=["behind another window", "the option by its word", "not told of the focus", "nor by its word", "another pane active there",
                             "in view", "a tmux that does not say", "nobody attached"])
def test_a_window_behind_another_rests_only_where_its_return_is_told(tmux, row, rests):
    """With the option off a return is not told, and with another pane active in the window neither: old figures in full view."""
    tmux.attached(True)
    tmux.rows = f"%7 /dev/pts/3 {row}.\n"
    tmux.turns(looked_at.TOUCHED_SECONDS + 1)
    assert tmux.looked.away is rests


def test_a_lost_focus_only_asks_and_a_focus_wakes_at_once(tmux):
    """A dashboard beside the pane one works in has lost the focus, and is in full view."""
    tmux.attached(True)
    tmux.rows = "%7 /dev/pts/3 1 1 0 1.\n"
    tmux.turns(looked_at.TOUCHED_SECONDS + 1)
    tmux.looked.focused(False)
    assert tmux.turns(2) == 8 and not tmux.looked.away
    tmux.rows = "%7 /dev/pts/3 1 1 1 0.\n"
    tmux.looked.focused(False)
    assert tmux.turns(2) < 8 and tmux.looked.away, "it is asked now, and not in half a minute"
    tmux.rows = "%7 /dev/pts/3 1 1 1 1.\n"
    tmux.looked.focused(True)
    assert tmux.turns(1) == 4


def test_a_tmux_named_by_an_inherited_variable_decides_nothing(tmux):
    """A terminal opened out of tmux carries its TMUX and TMUX_PANE. The pane has another terminal than ours: we are not in it, and somebody
    may well be looking. Asked once, and not again."""
    tmux.rows = "%7 /dev/pts/99 0 0 1 0.\n"
    assert tmux.turns(600) == 2400 and tmux.asked == 1


@pytest.mark.parametrize("what", ["refuses", "hangs", "floods", "no longer has the pane"])
def test_a_tmux_that_does_not_say_leaves_it_awake(tmux, what):
    if what == "no longer has the pane":
        tmux.rows = "%70 /dev/pts/3 0 0 1 0.\nrubbish\n\n"
    else:
        tmux.fails = {"refuses": OSError("no tmux"), "hangs": subprocess.TimeoutExpired("tmux", 2),
                      "floods": subprocess.SubprocessError("too much")}[what]
    assert tmux.turns(100) == 400


def test_outside_tmux_nothing_is_asked(tmp_path):
    def run(*_a, **_k):
        raise AssertionError("asked")
    now = [0.0]
    looked = Looked({}, tty="/dev/pts/3", run=run, clock=lambda: now[0])
    for _ in range(400):
        now[0] += 0.25
        assert looked.due()


def test_a_key_wakes_it_whatever_tmux_says(tmux):
    """A script types into a pane that it is not attached to, and what the key set going on a thread is painted too."""
    tmux.turns(100)
    assert tmux.looked.away
    tmux.looked.touched()
    assert tmux.turns(looked_at.TOUCHED_SECONDS - 1) == (looked_at.TOUCHED_SECONDS - 1) * 4
    tmux.turns(2 + looked_at.ASK_SEEN_SECONDS)
    assert tmux.looked.away


def test_a_panel_of_ones_own_is_not_run_for_nobody(monkeypatch):
    """The scripts have a thread and a clock of their own, and went on under a dashboard that rested."""
    from collab.client import script_panels
    ran, clock = [], [100.0]
    monkeypatch.setattr(script_panels, "draw", lambda name, *_a, **_k: (
        ran.append(name) or script_panels.read('{"collab_panel": 1, "every": 5, "body": []}'), "", 0.0))
    runner = script_panels.Runner(None, lambda: b"", clock=lambda: clock[0])

    def soon(times: int) -> bool:
        until = time.monotonic() + 3
        while len(ran) < times and time.monotonic() < until:
            time.sleep(0.01)
        return len(ran) == times
    try:
        runner.show({"my:a": (20, 5)})
        assert soon(1)
        runner.rest(True)
        clock[0] += 600
        runner.again("my:a")                                # wakes its thread, which has to find that it rests
        time.sleep(0.2)
        assert len(ran) == 1, "it ran, and nobody is there"
        runner.rest(False)                                  # and no `show`: the frame is the one it had
        assert soon(2), "somebody came, and it stands still"
    finally:
        runner.stop()


@pytest.mark.skipif(not shutil.which("tmux"), reason="needs tmux")
def test_in_a_real_tmux_the_news_waits_for_who_attaches_and_is_there_at_once(tmp_path):
    """The dashboard itself: what comes while nobody is there is not painted, and is on the screen of the one who attaches at the same size –
    so that no resize tells of them – in under two seconds. Measured, 2026-12-27, six runs at load 30: 0.03 to 0.28 s after the client
    was started."""
    env, seen = world(tmp_path)
    env = {**env, "TERM": "xterm-256color"}
    env.pop("TMUX", None)
    (tmp_path / "t").mkdir()
    socket = str(tmp_path / "t" / "s")
    snapshot = seen.with_name("snapshot.json")

    def tmux(*args: str) -> str:
        return subprocess.run(["tmux", "-S", socket, "-f", "/dev/null", *args], env=env, cwd=tmp_path,
                              capture_output=True, text=True, timeout=15, check=True).stdout

    def rename(name: str) -> None:
        held = json.loads(snapshot.read_text())
        held["participants"][1]["name"] = name
        fresh = snapshot.with_suffix(".new")
        fresh.write_text(json.dumps(held))
        os.replace(fresh, snapshot)

    def shown(name: str, seconds: float) -> float | None:
        began = time.monotonic()
        while time.monotonic() - began < seconds:
            if name in tmux("capture-pane", "-p"):
                return time.monotonic() - began
            time.sleep(0.02)
        return None

    soon = "import collab.client.looked_at as l\nl.TOUCHED_SECONDS = 0.5\n" + DASHBOARD
    tmux("new-session", "-d", "-x", "120", "-y", "40", sys.executable, "-c", soon)
    client = None
    try:
        tmux("set-option", "-g", "status", "off")               # the client's whole size is the window's
        assert shown("NEEDS YOU", 20) is not None
        time.sleep(3)
        rename("zq-while-away")
        assert shown("zq-while-away", 4) is None, "nobody is attached, and it went on painting"
        client, fd = pty.fork()
        if not client:
            fcntl.ioctl(0, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 120, 0, 0))
            os.execvpe("tmux", ["tmux", "-S", socket, "attach"], env)
        threading.Thread(target=_drain, args=(fd,), daemon=True).start()
        late = shown("zq-while-away", 10)
        assert late is not None and late < 2, late
        rename("zq-in-view")
        assert shown("zq-in-view", 5) is not None, "somebody is attached, and it stands still"
        print(f"\non the screen {late:.2f} s after the client was started")
        tmux("detach-client", "-s", tmux("display-message", "-p", "#{session_id}").strip())
        time.sleep(2)
        rename("zq-gone-again")
        assert shown("zq-gone-again", 4) is None, "they left, and it did not notice"
    finally:
        tmux("kill-server")
        if client:
            os.waitpid(client, 0)


@pytest.mark.skipif(not shutil.which("tmux"), reason="needs tmux")
def test_in_a_real_tmux_a_layout_said_elsewhere_is_drawn_with_nobody_attached(tmp_path):
    """An agent arranges the dashboard of a person who is away: `collab layout` answers without waiting for it, and its «saved» is on the
    pane right after. It took up to a minute. Measured, 2026-12-27, two runs: answered in 0.14 to 0.21 s, drawn
    0.05 to 0.14 s after that."""
    env, _ = world(tmp_path)
    env = {**env, "TERM": "xterm-256color"}
    env.pop("TMUX", None)
    (tmp_path / "t").mkdir()

    def tmux(*args: str) -> str:
        return subprocess.run(["tmux", "-S", str(tmp_path / "t" / "s"), "-f", "/dev/null", *args], env=env, cwd=tmp_path,
                              capture_output=True, text=True, timeout=15, check=True).stdout

    def until(what, seconds: float) -> float | None:
        began = time.monotonic()
        while time.monotonic() - began < seconds:
            if what(tmux("capture-pane", "-p")):
                return time.monotonic() - began
            time.sleep(0.02)
        return None
    soon = "import collab.client.looked_at as l\nl.TOUCHED_SECONDS = 0.5\n" + DASHBOARD
    tmux("new-session", "-d", "-x", "120", "-y", "40", sys.executable, "-c", soon)
    try:
        assert until(lambda screen: "HEALTH" in screen, 20) is not None
        time.sleep(3)
        for words, there in (("hide health", False), ("restore health", True)):
            began = time.monotonic()
            done = subprocess.run([sys.executable, "-m", "collab.cli", "layout", words], env=env, cwd=tmp_path,
                                  capture_output=True, text=True, timeout=20)
            took = time.monotonic() - began
            assert done.returncode == 0 and "saved" in done.stdout + done.stderr or "restored" in done.stdout + done.stderr, done
            drawn = until(lambda screen: ("HEALTH" in screen) is there, 5)
            assert drawn is not None, f"«{words}» was said to be saved, and the pane shows the old layout"
            print(f"\n{words}: answered in {took:.2f} s, drawn {drawn:.2f} s after that")
    finally:
        tmux("kill-server")


@pytest.mark.skipif(not shutil.which("tmux"), reason="needs tmux")
@pytest.mark.parametrize("option", ["on", "off"])
def test_in_a_real_tmux_a_window_behind_another(tmp_path, option):
    """With `focus-events` on it rests behind another window, is there at once when its window is chosen, goes on beside the pane one works in,
    and takes its request back for a Ctrl-Z and at its end, so that no `^[[I` is typed into the shell. With it off nothing is asked of the
    terminal and it goes on as it did. Measured, 2026-12-27, two runs at load 22: on the screen 0.03 s
    after its window was chosen."""
    env, seen = world(tmp_path)
    env = {**env, "TERM": "xterm-256color", "PS1": "ready$ "}
    env.pop("TMUX", None)
    (tmp_path / "t").mkdir()
    socket, snapshot, client = str(tmp_path / "t" / "s"), seen.with_name("snapshot.json"), None

    def tmux(*args: str) -> str:
        return subprocess.run(["tmux", "-S", socket, "-f", "/dev/null", *args], env=env, cwd=tmp_path,
                              capture_output=True, text=True, timeout=15, check=True).stdout

    def rename(name: str) -> None:
        held = json.loads(snapshot.read_text())
        held["participants"][1]["name"] = name
        snapshot.with_suffix(".new").write_text(json.dumps(held))
        os.replace(snapshot.with_suffix(".new"), snapshot)

    def shown(text: str, seconds: float) -> float | None:
        began = time.monotonic()
        while time.monotonic() - began < seconds:
            if text in tmux("capture-pane", "-p", "-t", dash):
                return time.monotonic() - began
            time.sleep(0.02)
        return None
    code = "import collab.client.looked_at as l\nl.TOUCHED_SECONDS = 0.5\nl.ASK_SEEN_SECONDS = 1.0\n" + DASHBOARD
    (tmp_path / "dash.py").write_text(code)
    tmux("new-session", "-d", "-x", "120", "-y", "40", "bash", "--norc", "--noprofile", "-i")
    try:
        tmux("set-option", "-g", "focus-events", option)
        dash = tmux("display-message", "-p", "#{pane_id}").strip()
        client, fd = pty.fork()
        if not client:
            fcntl.ioctl(0, termios.TIOCSWINSZ, struct.pack("HHHH", 41, 120, 0, 0))
            os.execvpe("tmux", ["tmux", "-S", socket, "attach"], env)
        threading.Thread(target=_drain, args=(fd,), daemon=True).start()
        tmux("send-keys", "-t", dash, f"{sys.executable} dash.py", "Enter")
        assert shown("NEEDS YOU", 20) is not None
        time.sleep(3)
        tmux("new-window", "sleep", "300")
        time.sleep(1.5)
        rename("zq-behind")
        assert (shown("zq-behind", 3) is None) is (option == "on")
        tmux("select-window", "-t", ":0")
        late = shown("zq-behind", 5)
        assert late is not None and late < 1, late
        print(f"\nfocus-events {option}: there {late:.2f} s after its window was chosen")
        beside = tmux("split-window", "-P", "-F", "#{pane_id}", "-t", dash, "sleep", "300").strip()
        time.sleep(2)
        rename("zq-beside")
        assert shown("zq-beside", 3) is not None, "in full view beside another pane, and it stands still"
        tmux("select-window", "-t", ":1")
        time.sleep(2)
        tmux("select-window", "-t", ":0")                   # the other pane is the active one: this one is told nothing
        rename("zq-again")
        assert shown("zq-again", 3) is not None
        tmux("kill-pane", "-t", beside)

        def quiet() -> None:
            # `cat -v` SHOWS IT. The shell's own line editor swallows what it does not know, and with it this passed whatever was left on.
            tmux("send-keys", "-t", dash, "clear; echo heard:; cat -v", "Enter")
            assert shown("heard:", 5) is not None
            for _ in range(2):
                tmux("select-window", "-t", ":1")
                time.sleep(0.3)
                tmux("select-window", "-t", ":0")
                time.sleep(0.3)
            tmux("send-keys", "-t", dash, "Enter")
            time.sleep(0.2)
            assert "[I" not in (left := tmux("capture-pane", "-p", "-t", dash)) and "[O" not in left, left
            tmux("send-keys", "-t", dash, "C-c")
            assert shown("ready$", 5) is not None           # typed before it, the next words are lost, one time in sixty
        tmux("send-keys", "-t", dash, "C-z")
        assert shown("Stopped", 5) is not None
        quiet()
        tmux("send-keys", "-t", dash, "fg", "Enter")
        assert shown("NEEDS YOU", 5) is not None, tmux("capture-pane", "-p", "-t", dash)
        rename("zq-resumed")
        assert shown("zq-resumed", 5) is not None
        tmux("send-keys", "-t", dash, "q")
        assert shown("ready$", 10) is not None
        quiet()
    finally:
        tmux("kill-server")
        if client:
            os.waitpid(client, 0)


def _drain(fd: int) -> None:
    try:
        while os.read(fd, 65536):
            pass
    except OSError:
        pass
