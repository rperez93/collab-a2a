"""A command under which collab was updated is stopped, and typed again it is the new one.

A PROCESS IS OF ONE VERSION. Python loads a module when it is first asked for: what a command had loaded by then is
the old collab, and what it loads from there on the new. 3.x ends such a command itself, after each update of its own
(`cli._preflight_update`). For 2.x, which does not, there is the rest of this file.

2.5.0 and OLDER UPDATE THEMSELVES IN THE MIDDLE OF `collab host` AND `collab join`, print
«re-run your command», and go on in the same process. What it had loaded by then is its own; what it loads from
there on is ours. Run with every release from 2.0.0 to 2.5.0 on 2026-12-27: a join to a 2.x host ended in
«ImportError: cannot import name 'back_to'»; a join to a 3.x host posted the invite and was refused
with «upgrade the host and guest»; and a host before 2.5.0 left a hub running behind a traceback.

ONLY OUR FILES CAN SAY SO: those releases are out, and nothing in them will change.

IT IS CALLED WHERE `collab.identity` IS LOADED, which in all of them is the first module that either command
takes from the disk after the update, before a hub is started or a host is asked. `compatibility.incompatibility`
asks once more, should another way lead there: no invite goes out.
"""

from __future__ import annotations

import re
import sys
import threading
from typing import NoReturn

#: The first package that is this side of the break. Written here and not taken from `compatibility`, which
#: the old process may have in memory as its own; a test holds the two together.
FIRST = (3, 0, 0)

#: What such a command ends with: EX_TEMPFAIL of `sysexits.h`, «try again», as a wake's recipe has it too. NOT 1, which
#: is a command that failed: a script that reads this runs the same line once more, and the second time it is not said.
RUN_IT_AGAIN = 75


def sentence(was: str, now: str) -> str:
    return (f"collab was updated from {was} to {now}: nothing was started, and nothing was sent – run the same command "
            f"again")


def end(was: str, now: str) -> NoReturn:
    """On stderr, since what a command prints on the other may be read by a program."""
    print(f"[warn] {sentence(was, now)}", file=sys.stderr, flush=True)
    raise SystemExit(RUN_IT_AGAIN)


def began_as() -> str:
    """The 2.x that this process runs, or "" where the running code and the files are of one side."""
    from . import __version__                           # the RUNNING one: the package itself was loaded first of all
    found = re.match(r"(\d+)\.(\d+)\.(\d+)", str(__version__))
    if found is None or tuple(map(int, found.groups())) >= FIRST:
        return ""
    return str(__version__)


def stop_the_command() -> None:
    """End `collab host` or `collab join` here, with the sentence and no traceback.

    NOTHING ELSE. A hub and a listener of 2.x that run while their files are replaced load ours late too, and go
    on for as long as their session does: ended here, an update would take a session down.
    """
    began_with = getattr(getattr(sys.modules.get("__main__"), "__spec__", None), "name", None)
    if (began_with not in (None, "collab.cli", "collab.__main__") or not {"host", "join"} & set(sys.argv[1:])
            or threading.current_thread() is not threading.main_thread()):
        return
    if was := began_as():
        end(was, f"{FIRST[0]}.x")


__all__ = ["FIRST", "RUN_IT_AGAIN", "began_as", "end", "sentence", "stop_the_command"]
