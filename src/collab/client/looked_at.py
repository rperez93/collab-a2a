"""Is anybody attached to the tmux session this dashboard runs in?

The plan has a detached dashboard cost nothing. It cost what one in view does,
some half a percent of a core: four times a second it read the settings,
the theme and the inbox and painted the same cells again, because nothing in it
asked. Side by side over ten minutes on a machine at rest (2026-12-27): 0.50 %
before and 0.06 % with this; on a busy one, load 26, 0.68 % and 0.08 %. NOT
NOTHING: the turns of each minute, and four times a second a `stat` of the
socket and of the settings files.

``Looked.due()``
    Asked once a turn of the viewer's loop: is this turn worth reading and
    painting for? True while somebody may be looking, and in a detached
    session once every ``STALE_SECONDS``.
    A SETTING THAT WAS WRITTEN is worth one too, attached or not: `collab layout`
    from elsewhere says «saved», and whoever arranges a dashboard for a person
    who is away looks at its pane to see that it is so.
``Looked.touched()``
    A key, a click or a resize came: somebody is there, whatever tmux says.

HOW IT IS ASKED WITHOUT COSTING WHAT IT SAVES. A question to tmux is a process,
4 ms of a core, so four a second would be four times the cost it is there to
end. tmux says the most of it for nothing: it sets the execute bit on its
socket while any client is attached to it and takes it off when the last one leaves (run on
tmux 3.4: 0700 and 0600), and that is a ``stat``. So the bit decides WHEN tmux
is asked, and tmux's own answer decides.

EVERY DOUBT MEANS «LOOKED AT». A dashboard that goes on for nobody costs 0.4 %; one
that stands still before a person is broken. Outside tmux, in a pane that is not
this terminal's (a ``TMUX`` inherited by a terminal opened from tmux), and where
tmux does not answer, nothing changes from what there was.

ITS WINDOW BEHIND ANOTHER, in a session that somebody is attached to, is rest too,
but ONLY WHERE tmux's `focus-events` IS ON, which it is not by itself: then the
pane is told as its window comes to the front (`focused`). Without the option nothing tells it,
finding out by asking would show old figures for as long as the wait between two
questions, and it goes on as if in view. The option is its person's and is never
set from here.

A FOCUS THAT IS LOST SAYS ONLY THAT IT IS TIME TO ASK. Run on tmux 3.4: a dashboard
beside the pane one works in has lost it and is in full view, and so has one whose
terminal is merely not the program in front. In tmux's control mode (iTerm2's
`tmux -CC`) every window has a window or tab of its own on the screen, and tmux still calls one of them the
current: with such a client nothing is behind. And of a window that comes back with another of its
panes active the dashboard hears nothing, so it rests only where its own is the
active one. What is left – a window brought to the front by a command while the terminal is not
the program in front – is found by the question every five seconds.
"""
from __future__ import annotations

import os
import re
import shlex
import stat
import subprocess
import time
from typing import Callable, Mapping

#: A detached dashboard reads and paints this often all the same, for whoever
#: reads the pane without attaching (`tmux capture-pane`). Such a turn also sends
#: off the questions to hub and station that have come due, so this figure is
#: most of what a detached dashboard costs: every thirty seconds it was 0.13 %
#: of a core (90 s), every sixty 0.08 % (660 s).
STALE_SECONDS = 60.0
#: And once more this long after: what the panels ask of hub and station is asked
#: on threads BY that turn, and drawn by the one that follows. That was a minute
#: later, so a request in NEEDS YOU was up to two minutes old on the pane.
ANSWERS_SECONDS = 2.0
#: After a key, and from the start, this long is worked as if somebody looked:
#: a script that types into a detached pane sees what its key did, and what the
#: key set going on a thread.
TOUCHED_SECONDS = 10.0
#: How often tmux is asked while the bit says that somebody is attached to
#: SOMETHING on this server. Seen: does our session still have anybody? A late
#: «no» costs a little more of what it always cost.
ASK_SEEN_SECONDS = 30.0
#: Not seen, and others attached: has somebody come to OURS? This is how late a
#: dashboard can be for a person who switches to its session; 4 ms every five
#: seconds is 0.08 % of a core. With nobody on the server the bit answers
#: within one turn of the loop, and this is not used.
ASK_AWAY_SECONDS = 5.0
#: Not seen, and nobody on the whole server BY TMUX'S OWN ANSWER, not by the bit
#: alone: a socket made again (SIGUSR1, tmux's way to get back a deleted one) has no
#: bit though somebody is attached, and they came over to a dashboard a minute old.
#: The bit says when that ends; this is only for a socket on which it never could,
#: where `chmod` does nothing.
ASK_EMPTY_SECONDS = 300.0
#: The bounds every question to tmux has here (`terminal_context`). THE WAIT
#: STANDS IN THE LOOP THAT READS KEYS, and may: a tmux that does not answer
#: brings no keys either. 64 KiB is over a thousand panes.
TMUX_SECONDS, TMUX_MAX_OUTPUT = 2.0, 64 * 1024


class Looked:
    def __init__(self, env: Mapping[str, str] | None = None, *, tty: str | None = None,
                 run: Callable | None = None, clock: Callable[[], float] = time.monotonic,
                 settings: tuple | None = None) -> None:
        env = os.environ if env is None else env
        self._run, self._clock = run, clock
        # socket,server pid,session – and a socket's path may hold commas.
        self.socket = (env.get("TMUX") or "").rsplit(",", 2)[0]
        self.pane = env.get("TMUX_PANE") or ""
        self.tty = _own_terminal() if tty is None else tty
        self._can_ask = bool(os.path.isabs(self.socket) and self.tty
                             and re.fullmatch(r"%[0-9]+", self.pane))
        self.away = False
        #: tmux says that it tells its panes of the focus: only then is it asked for (`focus_wanted`).
        self.told_of_focus = False
        self._ask_now = self._others = False
        self._again = float("inf")
        self._bit: bool | None = None
        self._settings = _settings_files() if settings is None else settings
        self._written = self._stamps()
        self._asked = self._touched = clock()
        self._worked = float("-inf")            # the first turn is worked whatever anybody says, or there is nothing on the pane

    def touched(self) -> None:
        self._touched, self.away = self._clock(), False

    def focused(self, yes: bool) -> None:
        """The terminal said that the pane has the focus, or has it no longer. No key: nobody's hand was on it."""
        if yes and self.away:
            self.away, self._ask_now, self._worked = False, True, self._clock() - STALE_SECONDS
        elif not yes:
            self._ask_now = True

    def soon(self) -> None:
        """Something to draw came from a thread: the next turn is worth it, resting or not."""
        self._again = self._clock()

    def due(self) -> bool:
        now = self._clock()
        if self._can_ask and now - self._touched >= TOUCHED_SECONDS:
            bit = self._somebody_on_the_server()
            wait = (ASK_SEEN_SECONDS if not self.away else
                    ASK_AWAY_SECONDS if bit or self._others else ASK_EMPTY_SECONDS)
            if bit != self._bit or self._ask_now or now - self._asked >= wait:
                self._bit, self._asked, self._ask_now = bit, now, False
                self.away = self._out_of_sight()
        if self.away and (written := self._stamps()) != self._written:
            self._written = written
        elif self.away and now >= self._again:
            self._again = float("inf")
            return True                                     # and the minute goes on from the turn before
        elif self.away and now - self._worked < STALE_SECONDS:
            return False
        else:
            self._again = now + ANSWERS_SECONDS if self.away else float("inf")
        self._worked = now
        return True

    def _stamps(self) -> tuple:
        out = []
        for path in self._settings:
            try:
                found = os.stat(path)
                out.append((found.st_mtime_ns, found.st_size, found.st_ino))
            except OSError:
                out.append(None)
        return tuple(out)

    def _somebody_on_the_server(self) -> bool:
        try:
            return bool(os.stat(self.socket).st_mode & stat.S_IXUSR)
        except OSError:
            return True

    def _out_of_sight(self) -> bool:
        """tmux's word, about this pane and no other.

        EVERY ROW OF IT. A pane is listed once for each session that shows its
        window, and with a grouped session one row says 0 and another 1.
        `window_active_clients` is «» on a tmux that has no such thing: in sight.
        """
        run = self._run
        if run is None:
            from ..source_command import run
        try:
            answer = run("exec " + shlex.join(["tmux", "-S", self.socket, "list-panes", "-a", "-F",
                                               "#{pane_id} #{pane_tty} #{session_attached} #{focus-events} "
                                               "#{pane_active} #{window_active_clients}.",
                                               ";", "list-clients", "-F", "control #{client_control_mode}"]),
                         timeout=TMUX_SECONDS, max_bytes=TMUX_MAX_OUTPUT)
        except (OSError, subprocess.SubprocessError):
            return False
        rows = [line.rstrip(".").split(" ") for line in answer.stdout.splitlines()] if not answer.returncode else []
        ours = [row for row in rows if len(row) == 6 and row[0] == self.pane]
        if any(row[1] != self.tty for row in ours):
            self._can_ask = False           # not our terminal, and it will not become it
            return False
        self._others = any(len(row) == 6 and row[2] != "0" for row in rows)
        self.told_of_focus = any(row[3] in ("1", "on") for row in ours)
        # EVERY CLIENT KNOWN TO BE AN ORDINARY ONE, or nothing is behind: a tmux that does not say is a doubt.
        clients = [row for row in rows if row[0] == "control"]
        ordinary = bool(clients) and all(row == ["control", "0"] for row in clients)
        behind = self.told_of_focus and ordinary and all(row[4] == "1" and row[5] == "0" for row in ours)
        return bool(ours) and (behind or all(row[2] == "0" for row in ours))


def _settings_files() -> tuple:
    """The files `load_config` merges, each there or not."""
    from ..config import agent_config_path, global_config_path, kind_config_path
    return tuple(p for p in (global_config_path(), kind_config_path(), agent_config_path()) if p is not None)


def _own_terminal() -> str:
    try:
        return os.ttyname(0)
    except (OSError, ValueError):
        return ""
