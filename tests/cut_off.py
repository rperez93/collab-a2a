"""A test run that is ended from outside takes down what its fixtures started, as at Ctrl-C (used by `conftest.py`).

`timeout`, a closed terminal and whoever stops a run send SIGTERM or SIGHUP, and Python's answer to those is to end on the
spot: no `finally`, no fixture's second half. On 2026-12-27 a run cut off at 02:56 left a tmux server, a hub, three
listeners, a station and a stand-in agent, found two hours later beside other people's measurements.

NOT COVERED, and nothing in this process could: SIGKILL. A process group ended by a fixture would not help there either, since
the fixture does not run; and a hub, a listener and a tmux server leave the group they are started in, on purpose. It
would take a second process that outlives the run and ends what belongs to it.
"""

from __future__ import annotations

import os
import signal

# Taken before any test: several put an `os.kill` or a `signal.signal` of their own in the place of these.
_kill, _pid, _set, _set_to = os.kill, os.getpid, signal.signal, signal.getsignal

SIGNALS = tuple(getattr(signal, name) for name in ("SIGTERM", "SIGHUP") if hasattr(signal, name))

_run = 0            # the pid of the run itself, once it is known
_said = False


def _ended(number, _frame):
    global _said
    if _pid() != _run:
        # A FORK OF THE RUN has this function too, and is no run: it ends as it would have.
        _set(number, signal.SIG_DFL)
        _kill(_pid(), number)
        return
    if _said:
        # ONCE. `timeout` sends its signal to the process and then to the whole group, which is it again: a
        # second interrupt would come down in the middle of the cleaning that the first one began.
        return
    _said = True
    raise KeyboardInterrupt(signal.Signals(number).name)          # pytest's last lines name it


def watch() -> None:
    """In the run's own process, and again before each test: asyncio puts the default back when a loop that listened for
    SIGTERM ends. ONLY OVER THE DEFAULT: a signal that is ignored (`nohup`) or that a test has taken stays as it is."""
    global _run
    _run = _run or _pid()
    if _pid() != _run:
        return
    for number in SIGNALS:
        if _set_to(number) is signal.SIG_DFL:
            _set(number, _ended)
