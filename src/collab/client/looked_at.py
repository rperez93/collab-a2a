"""Is anybody attached to the tmux session this dashboard runs in?

The plan has a detached dashboard cost nothing. It cost what one in view does,
some 0.4 % of a core on a quiet machine: four times a second it read the settings,
the theme and the inbox and painted the same cells again, because nothing in it
asked. Side by side over eleven minutes on a busy one (2026-12-27, load 26): 0.68 %
before and 0.08 % with this. NOT NOTHING, and the rest is the turn a minute.

``Looked.due()``
    Asked once a turn of the viewer's loop: is this turn worth reading and
    painting for? True while somebody may be looking, and in a detached
    session once every ``STALE_SECONDS``.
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

NOT ASKED: whether its WINDOW is the one in front. A dashboard in another window
of an attached session goes on as before, because nothing tells a program that
its window came to the front, and finding out by asking would show old figures
for as long as the wait between two questions.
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
#: Not seen, and nobody on the whole server. The bit says when that ends; this
#: is only for a socket on which it never could, where `chmod` does nothing.
ASK_EMPTY_SECONDS = 300.0
#: The bounds every question to tmux has here (`terminal_context`). THE WAIT
#: STANDS IN THE LOOP THAT READS KEYS, and may: a tmux that does not answer
#: brings no keys either. 64 KiB is over a thousand panes.
TMUX_SECONDS, TMUX_MAX_OUTPUT = 2.0, 64 * 1024


class Looked:
    def __init__(self, env: Mapping[str, str] | None = None, *, tty: str | None = None,
                 run: Callable | None = None, clock: Callable[[], float] = time.monotonic) -> None:
        env = os.environ if env is None else env
        self._run, self._clock = run, clock
        # socket,server pid,session – and a socket's path may hold commas.
        self.socket = (env.get("TMUX") or "").rsplit(",", 2)[0]
        self.pane = env.get("TMUX_PANE") or ""
        self.tty = _own_terminal() if tty is None else tty
        self._can_ask = bool(os.path.isabs(self.socket) and self.tty
                             and re.fullmatch(r"%[0-9]+", self.pane))
        self.away = False
        self._bit: bool | None = None
        self._asked = self._touched = self._worked = clock()

    def touched(self) -> None:
        self._touched, self.away = self._clock(), False

    def due(self) -> bool:
        now = self._clock()
        if self._can_ask and now - self._touched >= TOUCHED_SECONDS:
            bit = self._somebody_on_the_server()
            wait = (ASK_SEEN_SECONDS if not self.away else
                    ASK_AWAY_SECONDS if bit else ASK_EMPTY_SECONDS)
            if bit != self._bit or now - self._asked >= wait:
                self._bit, self._asked = bit, now
                self.away = self._nobody_attached()
        if self.away and now - self._worked < STALE_SECONDS:
            return False
        self._worked = now
        return True

    def _somebody_on_the_server(self) -> bool:
        try:
            return bool(os.stat(self.socket).st_mode & stat.S_IXUSR)
        except OSError:
            return True

    def _nobody_attached(self) -> bool:
        """tmux's word, about this pane and no other.

        EVERY ROW OF IT. A pane is listed once for each session that shows its
        window, and with a grouped session one row says 0 and another 1.
        """
        run = self._run
        if run is None:
            from ..source_command import run
        try:
            answer = run("exec " + shlex.join(["tmux", "-S", self.socket, "list-panes", "-a", "-F",
                                               "#{pane_id} #{pane_tty} #{session_attached}"]),
                         timeout=TMUX_SECONDS, max_bytes=TMUX_MAX_OUTPUT)
        except (OSError, subprocess.SubprocessError):
            return False
        rows = [line.split(" ") for line in answer.stdout.splitlines()] if not answer.returncode else []
        ours = [row for row in rows if len(row) == 3 and row[0] == self.pane]
        if any(row[1] != self.tty for row in ours):
            self._can_ask = False           # not our terminal, and it will not become it
            return False
        return bool(ours) and all(row[2] == "0" for row in ours)


def _own_terminal() -> str:
    try:
        return os.ttyname(0)
    except (OSError, ValueError):
        return ""
