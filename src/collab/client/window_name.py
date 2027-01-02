"""The dashboard's tmux window is called `collab` while the dashboard is what it shows.

tmux names a window after its program's first argument, and that of every Python command is the interpreter: beside
`claude-1` and `codex-1` stood `0:python`, the one window a person has to find again.

THE FORMAT AND NOT THE NAME. `rename-window` would turn tmux's own naming off for that window, and a dashboard that is
killed could not turn it on again. This says what tmux is to call a python there, and leaves the naming to it: a window
its person has named keeps that name, a shell that comes back is called by its own, and where the dashboard was killed
nothing false stays. A window that has a format of its own already is left alone.
"""
from __future__ import annotations

import os
import subprocess
import sys

OPTION = "automatic-rename-format"
FORMAT = "#{?pane_in_mode,[tmux],#{?#{m:python*,#{pane_current_command}},collab,#{pane_current_command}}}"
#: For each of three calls to a server on this machine, which answers in milliseconds. One that hangs costs the
#: person this much before the first frame, once, and the window its name.
SECONDS = 1.0


def _tmux(*args: str) -> str | None:
    """What it printed; None where it did not do it."""
    try:
        done = subprocess.run(["tmux", *args], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=SECONDS)
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return None
    return done.stdout.strip() if done.returncode == 0 else None


def call_it() -> str:
    """The pane whose window was given the format, for `give_back`; "" where there is none to name."""
    pane = os.environ.get("TMUX_PANE", "")
    # ONLY A SCREEN: whatever else opens a viewer inside somebody's tmux, a test for one, has no window of its own.
    if not os.environ.get("TMUX") or not pane or not sys.stdout.isatty():
        return ""
    if _tmux("show-options", "-wv", "-t", pane, OPTION) != "":
        return ""
    return pane if _tmux("set-option", "-w", "-t", pane, OPTION, FORMAT) is not None else ""


def give_back(pane: str) -> None:
    if pane and _tmux("show-options", "-wv", "-t", pane, OPTION) == FORMAT:
        _tmux("set-option", "-wu", "-t", pane, OPTION)
