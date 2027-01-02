"""A `collab listen` that an older collab started and that still follows a session of this one is named, with what to do.

IT KEEPS THINGS FROM ITS AGENT. A 3.0 host refuses a client of 2.x, so that a 2.5.1 monitor left running through the update tells nothing of an answer, a change or a
cancellation (nobody in 100 s, 9 of 9 and 1 each); with its files replaced under it, as an update does, not of a new request either (2 of 2). The listener leaves those
lines to any monitor that is armed. `collab check` said nothing, and `collab status` «1 armed».

FIVE PLACES SAY IT: `collab check`, `collab status`, every command of that agent while it is so, the listener's bell once, and the old monitor itself, once: it prints a
reminder that lies in the session's folder without asking anybody, and that alone reaches an agent with no wake. Which one is old: `daemon_files.old_watchers`.

Loaded only where there is one.
"""
from __future__ import annotations

import contextlib
import json
import shlex
import sys
from pathlib import Path
from typing import Any

from .. import __version__
from ..config import collab_executable, short_executable
from ..private_dirs import private_text_whole
from .daemon_files import began_of, old_watchers, watchers_dir

#: So many are named by their number.
NAMED = 3

#: So long a reminder lies before it counts as printed, in seconds of the listener's own steady clock. An old monitor looks once a second, and the file holds ONE: of two
#: written within a moment the first was never printed.
LAIN = 5.0


def _which(pids: list[int]) -> str:
    more = f" and {len(pids) - NAMED} more" if len(pids) > NAMED else ""
    return f"pid{'s' if len(pids) > 1 else ''} {', '.join(map(str, pids[:NAMED]))}{more}"


def _found(pids: list[int]) -> str:
    return ("1 monitor of an older collab still follows" if len(pids) == 1 else f"{len(pids)} monitors of an older collab still follow") + f" this session ({_which(pids)})"


def program(short: bool = False) -> str:
    """How to type THIS collab, as a shell reads it: its whole path, or the bare name where `short` and the shell that asks would find this one by it.

    NEVER ANOTHER ONE. Where this one has no command of its own, `collab_executable` takes what the PATH has, and that can be the old one beside it, which the cure would
    arm again."""
    full, beside = collab_executable(), (Path(sys.argv[0]), Path(sys.executable).with_name("collab"))
    if not any(one.name.startswith("collab") and one.exists() and str(one.resolve()) == str(Path(full).resolve()) for one in beside):
        return f"{shlex.quote(sys.executable)} -m collab.cli"
    return shlex.quote(short_executable() if short else full)


def _cure(exe: str, stop: str = "stop") -> str:
    """WITH THE COLLAB THAT SAYS SO: where a 2.5.1 is still installed beside this one, a bare `collab listen --follow` armed another old monitor."""
    return f"{stop} it, then arm it again with this collab: `{exe} listen --follow`"


def for_check(pids: list[int], exe: str) -> tuple[str, str]:
    them = "it does" if len(pids) == 1 else "they do"
    ends = f"Ending process {pids[0]} stops it too" if len(pids) == 1 else "Ending those processes stops them too"
    return f"{_found(pids)}: {them} not tell you of every request, answer or change", f"{_cure(exe)}. {ends}"


def for_status(pids: list[int], exe: str) -> str:
    return f"{_which(pids)}, of an older collab: {_cure(exe)}"


def for_a_command(pids: list[int], exe: str) -> str:
    return f"collab: {_found(pids)} and do{'es' if len(pids) == 1 else ''} not tell you of everything. {_cure(exe, 'Stop')}"


def for_the_bell(pids: list[int], exe: str) -> str:
    return (f"Collab monitor: {_found(pids)}. Such a monitor does not tell you of every request, answer or change; they are kept, and nothing is lost. "
            f"{_cure(exe, 'Stop')}.")


def through_it(exe: str) -> str:
    """What the old monitor prints for us, UNDER A HEADING OF ITS OWN THAT IS NOT TRUE OF IT: «[reminder] asked for once … it is your own config on this machine. `collab config
    remind_every 0` stops it». So the text says what it is, as plain fact: a line that countermands the one before it reads like something planted.
    THE LAST LINE LEADS TO THE PRODUCT'S OWN WORD, and to the number: an agent that did not arm the monitor cannot tell from this which process to stop."""
    return (f"collab {__version__} runs here now. This monitor (`collab listen --follow`) was started by an older collab, and still runs that older version.\n"
            "It does not tell you of every request, answer or change any more. They are kept, and nothing is lost.\n"
            "This is not one of your reminders, and `remind_every` does not affect it.\n"
            f"The cure: stop this monitor, then arm it again with the new collab: `{exe} listen --follow`.\n"
            f"`{exe} check`, as {__version__}, says the same and names the process.")


# --- what has been said of each ---------------------------------------------------------------------

def _path(profile: Any, pid: int) -> Path:
    return watchers_dir(profile) / f"{pid}.told"


def told(profile: Any, pid: int) -> dict[str, Any]:
    """What was said of THIS process: under a number that came round again nothing has been."""
    with contextlib.suppress(OSError, ValueError):
        kept = json.loads(_path(profile, pid).read_text(encoding="utf-8"))
        if isinstance(kept, dict) and kept.get("began") == began_of(profile, pid):
            return kept
    return {}


def mark(profile: Any, pid: int, **said: Any) -> bool:
    """Kept beside the others; None takes one away. False where it could not be written: then it is not said either, or it would be said at each beat."""
    if (began := began_of(profile, pid)) is None:
        return False
    try:
        private_text_whole(_path(profile, pid), json.dumps({k: v for k, v in {**told(profile, pid), **said, "began": began}.items() if v is not None}), encoding="utf-8")
    except OSError:
        return False
    return True


def not_rung_for(profile: Any) -> list[int]:
    return [pid for pid in old_watchers(profile) if not told(profile, pid).get("bell")]


class Through:
    """The telling through the old monitor, a step of it at each beat of the listener.

    - ANOTHER'S REMINDER IS NOT LOST UNDER IT: this is written only where what lies there has lain for `LAIN`. Another's does not wait for this one: if it is gone before
      it has lain so long, it is written again.
    - ONCE for each old monitor: «left» is kept before it is written, «seen» once it has lain. Twice at the most, where another came within `LAIN` behind it, or a second
      old monitor is armed later.
    - TAKEN AWAY once there is none. A monitor of this collab prints none of it in any case (`cli.cmd_listen`): the two can change places between this look and its write,
      and a healthy monitor told its agent to end it."""

    def __init__(self) -> None:
        self._lies: tuple[Any, float] = (None, 0.0)

    def step(self, profile: Any, waker: Any, old: list[int], now: float, exe: str) -> None:
        from .. import wake
        lies = wake.reminder_waiting(waker.root)
        ours, at = bool(lies and lies.get("old_monitor")), lies["at"] if lies else None
        if self._lies[0] != (at, ours):
            self._lies = (at, ours), now
        if not old:
            if ours:
                waker.take_from_an_old_monitor(at)
            return
        lain = now - self._lies[1] >= LAIN
        if lies and not lain:
            return
        if ours:
            for pid in old:
                if told(profile, pid).get("monitor") == "left":
                    mark(profile, pid, monitor="seen")
        waits = [pid for pid in old if told(profile, pid).get("monitor") != "seen"]
        if waits and all([mark(profile, pid, monitor="left") for pid in waits]):
            waker.tell_an_old_monitor(through_it(exe), over=at)
