"""A dashboard in a tmux session that nobody is attached to reads and paints next to nothing, and has the news when somebody comes.

It went on as if it were watched: 240 paints a minute of cells that had not changed, some 0.4 % of a core on a quiet machine, where the plan
says that a detached dashboard costs nothing. MEASURED SIDE BY SIDE, one of each on the same session of eight participants, over eleven minutes
(660 s) on a busy machine (load 26), 2026-12-27: 0.68 % of a core before, 0.08 % after, threads and children counted; its main thread 0.56 % and
0.04 %. ON A MACHINE AT REST, load 0.1 to 0.5, five at once over 610 s: 0.50 % before and 0.06 % after; behind another window 0.13 % with tmux's
`focus-events` on and 0.51 % with it off; in view 0.50 %. Its wakes stay at four a second (5.0 and 4.2): each is a look at the socket's mode and the settings files, and is how it knows at once that somebody came.

What is dangerous here is the other mistake – a dashboard that stands still before somebody – so most of these are about that one."""
from __future__ import annotations

import fcntl
import json
import os
import pty
import shutil
import signal
import struct
import subprocess
import sys
import termios
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from collab.client import looked_at
from collab.client.looked_at import Looked
from test_a_dashboard_without_keys_costs_no_core import DASHBOARD, stat, world


class Tmux:
    """A server of this test's own words: its socket's bit, its rows, and how often it was asked."""

    def __init__(self, tmp_path) -> None:
        self.path, self.now, self.asked = tmp_path / "a,b.sock", 1000.0, 0
        self.path.write_text("")
        self.rows, self.clients, self.fails, self.code = "%7 /dev/pts/3 0 0 1 0.\n", "control 0\n", None, 0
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
        return SimpleNamespace(returncode=self.code, stdout=self.rows + self.clients)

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
    assert 18 <= tmux.turns(600) <= 20, "a turn, and one for what it had asked"
    assert tmux.asked <= 2, "asking is what costs: the socket's bit already says that nobody is there"


def test_the_first_turn_is_worked_however_late_it_comes(tmux):
    """A machine that took longer over the start than the first seconds: with nobody attached the pane stayed empty for a minute. Found
    by a run in which there were no first seconds."""
    tmux.now += looked_at.TOUCHED_SECONDS + 1
    assert tmux.looked.due() and tmux.looked.away
    assert tmux.turns(1) == 0


def test_what_a_resting_turn_asks_is_drawn_two_seconds_later(tmux):
    """The panels ask hub and station on threads, by the turn itself, and what came was drawn a minute later: up to two minutes old."""
    tmux.turns(100)
    while not tmux.turns(0.25):                             # to a turn of the minute, or the one after it
        pass
    worked = [tmux.turns(0.25) for _ in range(int(looked_at.STALE_SECONDS) * 4)]
    first, second = (i for i, w in enumerate(worked) if w)
    assert {second - first, len(worked) - (second - first)} & {int(looked_at.ANSWERS_SECONDS * 4)}


def test_news_from_a_thread_is_worth_one_turn(tmux):
    tmux.turns(100)
    tmux.turns(3)
    tmux.looked.soon()
    assert tmux.turns(1) == 1 and tmux.looked.away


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


@pytest.mark.parametrize("clients", ["control 1\n", "control 0\ncontrol 1\n", "control \n", ""],
                         ids=["a control client", "one beside an ordinary", "a tmux that does not say", "none listed"])
def test_with_a_client_in_control_mode_no_window_is_behind(tmux, clients):
    """iTerm2's `tmux -CC` shows every window at once, and tmux calls one of them the current."""
    tmux.attached(True)
    tmux.rows, tmux.clients = "%7 /dev/pts/3 1 1 1 0.\n", clients
    assert tmux.turns(100) == 400


def test_a_socket_without_its_bit_and_somebody_attached_is_asked_every_five_seconds(tmux):
    """Made again after it was deleted, it has none, and was taken for a server that nobody is on."""
    tmux.rows = "%7 /dev/pts/3 0 0 1 0.\n%8 /dev/pts/4 1 0 1 1.\n"
    tmux.turns(100)
    assert tmux.looked.away
    tmux.rows = "%7 /dev/pts/3 1 0 1 1.\n"
    tmux.turns(looked_at.ASK_AWAY_SECONDS)
    assert not tmux.looked.away


def test_a_socket_that_cannot_be_looked_at_is_asked_as_if_somebody_were_there(tmux):
    tmux.turns(100)
    tmux.path.unlink()
    tmux.turns(1)
    assert tmux.looked.away, "tmux still says nobody"
    tmux.rows = "%7 /dev/pts/3 1 0 1 1.\n"
    tmux.turns(looked_at.ASK_AWAY_SECONDS)
    assert not tmux.looked.away


def test_where_the_bit_never_comes_tmux_is_still_asked(tmux):
    """A file system on which `chmod` does nothing."""
    tmux.turns(100)
    tmux.rows = "%7 /dev/pts/3 1 0 1 1.\n"
    tmux.turns(looked_at.ASK_EMPTY_SECONDS)
    assert not tmux.looked.away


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


@pytest.mark.parametrize("what", ["refuses", "hangs", "floods", "no longer has the pane", "ends with an error"])
def test_a_tmux_that_does_not_say_leaves_it_awake(tmux, what):
    if what == "ends with an error":
        tmux.code = 1                                       # whatever it wrote before that
    elif what == "no longer has the pane":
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


def test_a_panel_added_while_it_rests_runs_once(monkeypatch):
    """An agent places it for a person who is away, and read «running for the first time …» until they came."""
    from collab.client import script_panels
    ran = []
    monkeypatch.setattr(script_panels, "draw", lambda name, *_a, **_k: (
        ran.append(name) or script_panels.read('{"collab_panel": 1, "every": 5, "body": []}'), "", 0.0))
    now = [100.0]
    runner = script_panels.Runner(None, lambda: b"", clock=lambda: now[0])

    def until(what) -> bool:
        end = time.monotonic() + 3
        while not what() and time.monotonic() < end:
            time.sleep(0.01)
        return what()
    try:
        runner.show({"my:a": (20, 5)})
        assert until(lambda: runner.revision == 1)
        runner.rest(True)
        now[0] += 600
        runner.show({"my:a": (20, 5), "my:b": (20, 5)})
        assert until(lambda: ran == ["a", "b"]) and until(lambda: runner.revision == 2)
        now[0] += 600
        time.sleep(0.2)
        assert ran == ["a", "b"], "and no more"
    finally:
        runner.stop()


# --- the loop, and what it tells whom ----------------------------------------------------------------

class Loop:
    """`tui.run` with a window that gives the keys of a script, one wait each, and everything beside it a stand-in."""

    def __init__(self, monkeypatch, keys, *, view="dashboard", told=False, news_at=0, open_there=False):
        import curses
        from collab.client import tui
        from collab.client.panels import since
        self.said, self.worked, self.handled, loop = [], 0, [], self
        self.scripts = SimpleNamespace(revision=0, stop=lambda: None)

        def rest(yes) -> None:
            self.said.append(("rest", yes))
            if self.times("rest", True) == news_at:         # a panel that had never run did
                self.scripts.revision += 1
        self.scripts.rest = rest

        class Window:
            def __init__(self): self.keys, self.wait, self.now = [list(k) for k in keys], 250, []
            def timeout(self, ms): self.wait = ms
            def getch(self):
                # A TURN'S OWN WAIT, and not the 20 ms for another key behind one that acts (`tui.more_behind`): none comes.
                if self.wait >= 250 and not self.now:
                    self.now = self.keys.pop(0) if self.keys else [ord("q")]
                return self.now.pop(0) if self.now else -1
            def __getattr__(self, _name): return lambda *_: None

        class Watcher:
            away, told_of_focus = True, told
            def __init__(self): loop.said.append(("made",))
            def due(self): return False
            def touched(self): loop.said.append(("touched",))
            def focused(self, yes): loop.said.append(("focused", yes))
            def soon(self): loop.said.append(("soon",))

        class Screen:
            def __init__(self, *_a, **_k):
                self.chat, self.composer = SimpleNamespace(follow=True), None
                self.dash = SimpleNamespace(scripts=loop.scripts, recap=None, has_open=lambda: open_there,
                                            dropping=False, prompt="" if open_there else None, prompt_kind=":", undo_open=None, key_at=0.0) if view == "dashboard" else None
            def draw(self, _win): loop.worked += 1
            def handle(self, key):
                loop.handled.append(key)
                return key != ord("q")
        window = Window()
        monkeypatch.setattr(tui, "Tui", Screen)
        monkeypatch.setattr(looked_at, "Looked", Watcher)
        monkeypatch.setattr(tui, "_init_colors", lambda: None)
        monkeypatch.setattr(tui, "_dashboard_recap", lambda _m: None)
        monkeypatch.setattr(tui, "_dashboard_closed", lambda *_: None)
        monkeypatch.setattr(since, "start_hub_fetch", lambda _t: None)
        monkeypatch.setattr(tui.KeyWait, "none_came", lambda _s: False)
        monkeypatch.setattr(tui.FocusReports, "_say", lambda _s, what: loop.said.append(("terminal", what)))
        for name in ("curs_set", "mousemask", "mouseinterval", "set_escdelay"):
            monkeypatch.setattr(curses, name, lambda *_: None)
        monkeypatch.setattr(curses, "ungetch", lambda key: window.now.insert(0, key))
        monkeypatch.setattr(curses, "wrapper", lambda run: run(window))
        before = signal.getsignal(signal.SIGTSTP)
        model = SimpleNamespace(load_initial=lambda **_k: None, refresh_side=lambda: None, poll_events=lambda _f: 0)
        try:
            self.code = tui.run(SimpleNamespace(name="me", session_id="s_test"), view=view, model=model)
        finally:
            signal.signal(signal.SIGTSTP, before)

    def times(self, *what): return self.said.count(what)


NONE, OUT, IN = [], [27, 91, 79], [27, 91, 73]


def test_a_key_in_the_loop_is_somebody(monkeypatch):
    """The page says «or a key»: a script that types into a pane it is not attached to."""
    assert Loop(monkeypatch, [NONE, NONE]).times("touched") == 1, "the q alone"
    assert Loop(monkeypatch, [NONE, [ord("j")], NONE]).times("touched") == 2


def test_the_terminals_word_on_the_focus_is_no_key(monkeypatch):
    """Taken for one, it kept a dashboard awake for ten seconds each time its window went behind."""
    loop = Loop(monkeypatch, [NONE, OUT, IN], told=True)
    assert loop.times("focused", False) == loop.times("focused", True) == 1 and loop.times("touched") == 1
    assert loop.said[-1] == ("terminal", b"\x1b[?1004l") and loop.times("terminal", b"\x1b[?1004h") == 1
    mixed = Loop(monkeypatch, [NONE, [*OUT, ord("j")], [27]], told=True)
    assert mixed.times("focused", False) == 1 and mixed.times("touched") == 3, "a key behind it, and a bare Esc, are a person's"


def test_a_report_of_the_focus_closes_nothing_and_a_bare_esc_does(monkeypatch):
    """BOTH BEGIN WITH THE SAME BYTE. Esc closes what the dashboard has open (`State.has_open`), and a report taken for one would throw a
    line half written away with each change of window."""
    there = Loop(monkeypatch, [NONE, OUT, IN, [*OUT, *IN]], told=True, open_there=True)
    assert there.handled == [ord("q")] and there.times("focused", False) == there.times("focused", True) == 2
    assert Loop(monkeypatch, [NONE, OUT, [27], IN], told=True, open_there=True).handled == [27, ord("q")], "the key alone"
    assert Loop(monkeypatch, [NONE, [27]], told=True).handled == [ord("q")], "with nothing open there is nothing to close"
    assert Loop(monkeypatch, [NONE, OUT, [27]], open_there=True).handled == [27, ord("q")], "and where no report was asked for, none is an Esc"


def test_the_loop_tells_the_panels_to_rest_and_draws_what_came_of_a_first_run(monkeypatch):
    loop = Loop(monkeypatch, [NONE, NONE])
    assert loop.times("rest", True) == 3 and loop.times("soon") == 0 and loop.worked == 0
    assert Loop(monkeypatch, [NONE, NONE, NONE], news_at=2).times("soon") == 1, "once for one piece of news"


def test_who_stops_it_and_brings_it_back_is_somebody(monkeypatch):
    from collab.client import tui
    monkeypatch.setattr(tui.StopKey, "pressed", lambda _s, key: key == 26)
    loop = Loop(monkeypatch, [NONE, [26], [26, ord("j")]])
    assert loop.times("touched") == 3 and loop.handled == [ord("j"), ord("q")]


def test_collab_watch_never_rests(monkeypatch):
    """It is opened beside what one works in."""
    loop = Loop(monkeypatch, [NONE, NONE], view="both")
    assert loop.times("made") == 0 and loop.worked == 3


def test_the_reports_of_the_focus_are_asked_for_again_after_a_ctrl_z(monkeypatch):
    """Without it a window that comes back is found five seconds late, for as long as the dashboard runs on."""
    import curses
    from collab.client.tui import FocusReports, StopKey
    said = []
    monkeypatch.setattr(FocusReports, "_say", lambda _s, what: said.append(what))
    monkeypatch.setattr(curses, "isendwin", lambda: False)
    for name in ("def_prog_mode", "endwin", "def_shell_mode", "reset_prog_mode"):
        monkeypatch.setattr(curses, name, lambda name=name: said.append(name))
    monkeypatch.setattr(os, "kill", lambda pid, number: said.append((pid == os.getpid(), number, signal.getsignal(signal.SIGTSTP))))
    monkeypatch.setattr(os, "tcgetpgrp", lambda fd: os.getpgrp())       # it is in front there
    before = signal.getsignal(signal.SIGTSTP)
    try:
        win = SimpleNamespace(redrawwin=lambda: None, refresh=lambda: None)
        reports = FocusReports(win)
        reports.ask()
        stop = StopKey(win, reports, fd=-1)
        stop._told(signal.SIGTSTP, None)
        assert signal.getsignal(signal.SIGTSTP) == stop._told
    finally:
        signal.signal(signal.SIGTSTP, before)
    assert said == [b"\x1b[?1004h", b"\x1b[?1004l", "def_prog_mode", "endwin", (True, signal.SIGTSTP, signal.SIG_DFL), "def_shell_mode", "reset_prog_mode",
                    b"\x1b[?1004h"]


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
        time.sleep(3)                                       # it hears of it, asks, and rests: 1.5 s were too few once in some fourteen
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
        # NEVER RESTING HERE, so within some 1.1 s in 120 runs at a load of 37 (2026-12-27). Not there after 3 s once in about 150, and those
        # words alone did not say whether it came with the next question to tmux, with the next minute, or not at all.
        late = shown("zq-again", 70)
        assert late is not None and late < 3, (late, tmux("list-panes", "-a", "-F", "#{pane_id} #{pane_active} #{window_active}"),
                                               tmux("capture-pane", "-p", "-t", dash))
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
            left = tmux("capture-pane", "-p", "-t", dash)
            assert "[I" not in left and "[O" not in left, left
            tmux("send-keys", "-t", dash, "C-c")
            assert shown("ready$", 5) is not None           # typed before it, the next words are lost, one time in sixty
        for _ in range(5):
            # PRESSED AGAIN WHERE IT WAS LOST, as a person would: ncurses ignores the signal while it writes the screen, four times a
            # second and for longest just after a resize, and closing the pane beside was one. Once in some 200 presses.
            tmux("send-keys", "-t", dash, "C-z")
            if shown("Stopped", 2) is not None:
                break
        else:
            raise AssertionError(tmux("capture-pane", "-p", "-t", dash))
        quiet()
        tmux("send-keys", "-t", dash, "fg", "Enter")
        assert shown("NEEDS YOU", 5) is not None, tmux("capture-pane", "-p", "-t", dash)
        rename("zq-resumed")
        assert shown("zq-resumed", 5) is not None
        # SOMETHING OPEN, and a line half written in it: it stays through the reports, the news comes, and Esc alone closes it.
        for opened, words, still in (([":"], "hide ", ":hide ▏"), (["m", "Tab"], "a draft", "a draft▏")):
            for key in opened:
                tmux("send-keys", "-t", dash, key)
                time.sleep(0.3)
            tmux("send-keys", "-t", dash, "-l", words)
            assert shown(still, 5) is not None, tmux("capture-pane", "-p", "-t", dash)
            for _ in range(2):
                tmux("select-window", "-t", ":1")
                time.sleep(0.3)
                tmux("select-window", "-t", ":0")
                time.sleep(0.3)
            rename(f"zq-open-{len(opened)}")
            assert shown(f"zq-open-{len(opened)}", 5) is not None, "in view, and it stands still"
            left = tmux("capture-pane", "-p", "-t", dash)
            assert still in left and "[I" not in left and "[O" not in left, left
            tmux("send-keys", "-t", dash, "Escape")
            end = time.monotonic() + 5
            while still in tmux("capture-pane", "-p", "-t", dash) and time.monotonic() < end:
                time.sleep(0.05)
            assert still not in tmux("capture-pane", "-p", "-t", dash), "Esc closes it no more"
        tmux("send-keys", "-t", dash, "q")
        assert shown("press q again", 5) is not None, "the draft was thrown away by a report"
        time.sleep(0.1)                                     # as a hand: within 20 ms the two are a line that was typed in
        tmux("send-keys", "-t", dash, "q")
        # NOT ITS PROMPT, which stands on the shell's screen from before («ready$ fg») as soon as the dashboard has left its own: what was typed then went to one that
        # was still ending, and its reports were on (once, 2026-12-30; the end took 84 ms at the most in 110 others). The shell is back when it is in front,
        # AND NOTHING OF ITS OWN IS LEFT: with a dashboard that only stops at its «q» it is in front as well.
        def left() -> list[str]:                            # its children, each with its state; none is seen where there is no /proc
            seen = {p.name: stat(int(p.name)) for p in Path("/proc").glob("[0-9]*")}
            return [f"{number} {what[0]}" for number, what in seen.items() if what[1:2] == [shell] and what[0] not in "ZX"]
        began, shell = time.monotonic(), tmux("display-message", "-p", "-t", dash, "#{pane_pid}").strip()
        while (front := tmux("display-message", "-p", "-t", dash, "#{pane_current_command}").strip()) != "bash" or left():
            assert time.monotonic() - began < 10, f"{front} is in front, and of the shell's there is still {left()}: " + tmux("capture-pane", "-p", "-t", dash)
            time.sleep(0.02)
        print(f"ended {time.monotonic() - began:.2f} s after its «q»")
        quiet()
    finally:
        tmux("kill-server")
        if client:
            os.waitpid(client, 0)


class Real:
    """A tmux of the test's own with the dashboard in session `a`, windows of one size and no status line, so that no resize wakes it."""

    def __init__(self, tmp_path, focus: str) -> None:
        self.env, seen = world(tmp_path)
        self.env = {**self.env, "TERM": "xterm-256color"}
        self.env.pop("TMUX", None)
        (tmp_path / "t").mkdir()
        self.tmp, self.socket, self.snapshot = tmp_path, str(tmp_path / "t" / "s"), seen.with_name("snapshot.json")
        self.clients: list[subprocess.Popen] = []
        soon = "import collab.client.looked_at as l\nl.TOUCHED_SECONDS = 0.5\nl.ASK_SEEN_SECONDS = 1.0\n" + DASHBOARD
        self("new-session", "-d", "-s", "a", "-x", "120", "-y", "40", sys.executable, "-c", soon)
        self("set-option", "-g", "status", "off")
        self("set-option", "-g", "focus-events", focus)
        assert self.shown("NEEDS YOU", 20) is not None

    def __call__(self, *args: str) -> str:
        return subprocess.run(["tmux", "-S", self.socket, "-f", "/dev/null", *args], env=self.env, cwd=self.tmp,
                              capture_output=True, text=True, timeout=15, check=True).stdout.strip()

    def attach(self, session: str, *mode: str) -> None:
        near, far = pty.openpty()
        fcntl.ioctl(far, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 120, 0, 0))
        self.clients.append(subprocess.Popen(["tmux", "-S", self.socket, *mode, "attach", "-t", session], env=self.env, stdin=far, stdout=far,
                                             stderr=far, start_new_session=True, preexec_fn=lambda: fcntl.ioctl(0, termios.TIOCSCTTY, 0)))
        os.close(far)
        threading.Thread(target=_drain, args=(near,), daemon=True).start()
        end = time.monotonic() + 10
        while self("display-message", "-p", "-t", session, "#{session_attached}") != "1":
            assert time.monotonic() < end
            time.sleep(0.02)

    def rename(self, name: str) -> None:
        held = json.loads(self.snapshot.read_text())
        held["participants"][1]["name"] = name
        self.snapshot.with_suffix(".new").write_text(json.dumps(held))
        os.replace(self.snapshot.with_suffix(".new"), self.snapshot)

    def shown(self, text: str, seconds: float) -> float | None:
        began = time.monotonic()
        while time.monotonic() - began < seconds:
            if text in self("capture-pane", "-p", "-t", "a:0"):
                return time.monotonic() - began
            time.sleep(0.02)
        return None

    def end(self) -> None:
        self("kill-server")
        for client in self.clients:
            client.wait(10)


@pytest.mark.skipif(not shutil.which("tmux"), reason="needs tmux")
def test_in_a_real_tmux_a_client_in_control_mode_sees_every_window(tmp_path):
    """`tmux -C attach`, as iTerm2 does it: with the option on the dashboard stood still in full view, its news not there after 25 s."""
    tmux = Real(tmp_path, "on")
    try:
        tmux.attach("a", "-C")
        tmux("new-window", "-t", "a", "sleep", "300")
        time.sleep(3)
        assert tmux("display-message", "-p", "-t", "a:0", "#{window_active_clients}") == "0", "what tmux says of it"
        tmux.rename("zq-control")
        late = tmux.shown("zq-control", 5)
        assert late is not None, "in full view, and it stands still"
        print(f"\ncontrol mode: {late:.2f} s")
    finally:
        tmux.end()


@pytest.mark.skipif(not shutil.which("tmux"), reason="needs tmux")
def test_in_a_real_tmux_whose_socket_was_made_again_who_comes_over_has_the_news(tmp_path):
    """SIGUSR1 is tmux's way to get a deleted socket back. The new one has no execute bit though somebody is attached to another session, and
    when they came over they saw news up to a minute old."""
    tmux = Real(tmp_path, "off")
    try:
        tmux("new-session", "-d", "-s", "b", "-x", "120", "-y", "40", "sleep", "300")
        tmux.attach("b")
        time.sleep(2)
        before = now = os.stat(tmux.socket)
        os.kill(int(tmux("display-message", "-p", "#{pid}")), signal.SIGUSR1)       # this test's own server
        end = time.monotonic() + 5
        made = lambda it: (it.st_ino, it.st_ctime_ns)  # noqa: E731 – a file system may give the new one the old one's number
        while (now is None or made(now) == made(before)) and time.monotonic() < end:
            time.sleep(0.02)
            try:
                now = os.stat(tmux.socket)
            except FileNotFoundError:
                now = None                  # the old one is taken away before the new one is made: looked at just then, 12 of 60 runs failed
        assert now is not None and made(now) != made(before), "it was not made again"
        assert before.st_mode & 0o100 and not now.st_mode & 0o100, (oct(before.st_mode), oct(now.st_mode))
        time.sleep(2)
        tmux.rename("zq-again")
        assert tmux.shown("zq-again", 2) is None, "nobody is attached to its session, and it goes on painting"
        tmux("switch-client", "-t", "a")
        late = tmux.shown("zq-again", 12)
        assert late is not None and late < looked_at.ASK_AWAY_SECONDS + 2, late
        print(f"\na socket made again: {late:.2f} s after they came over")
    finally:
        tmux.end()


def _drain(fd: int) -> None:
    try:
        while os.read(fd, 65536):
            pass
    except OSError:
        pass
