"""A command that began as 2.x and finds 3.x on the disk: it is stopped, and typed again it is 3.x.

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

#: The first package that is this side of the break. Written here and not taken from `compatibility`, which
#: the old process may have in memory as its own; a test holds the two together.
FIRST = (3, 0, 0)


def said() -> str:
    """The sentence, or "" where the running code and the files are of one side."""
    from . import __version__                           # the RUNNING one: the package itself was loaded first of all
    found = re.match(r"(\d+)\.(\d+)\.(\d+)", str(__version__))
    if found is None or tuple(map(int, found.groups())) >= FIRST:
        return ""
    return (f"collab was updated while this command ran: it began as {__version__}, and what is installed now is "
            f"{FIRST[0]}.x. Run the same command again")


def stop_the_command() -> None:
    """End `collab host` or `collab join` here, with the sentence and no traceback.

    NOTHING ELSE. A hub and a listener of 2.x that run while their files are replaced load ours late too, and go
    on for as long as their session does: ended here, an update would take a session down.
    """
    began_with = getattr(getattr(sys.modules.get("__main__"), "__spec__", None), "name", None)
    if (began_with not in (None, "collab.cli", "collab.__main__") or not {"host", "join"} & set(sys.argv[1:])
            or threading.current_thread() is not threading.main_thread()):
        return
    if sentence := said():
        raise SystemExit(f"[fail] {sentence}: nothing was started, and nothing was sent.")


__all__ = ["FIRST", "said", "stop_the_command"]
