"""A command under which collab was updated goes on as the new version, or ends and says so. It never goes on as both.

A PROCESS IS OF ONE VERSION. Python loads a module when it is first asked for: what a command had loaded by then is the old
collab, and what it loads from there on the new. `collab host` and `collab join` update collab at their start, and up to 2.5.1
they printed «re-run your command» and went on. The first `collab host` after an update, from 2.5.0 to 2.5.1, ended in
«ImportError: cannot import name 'is_sound' from 'collab.protocol'»; from 2.4.4 the same with another name, after it had started a hub,
which then ran with nobody behind it (played with the released packages, 2026-12-27).

IT STARTS AGAIN IN ITS OWN PLACE, with the words that were typed: a new program under the same process number, which loads all of
itself from the new files. That is safe at one moment only, before anything is made, started or sent, and that is where it is
asked. ONCE: the second start does not look for an update, and tells of itself by `MARK`.

WHERE IT CANNOT, IT ENDS with a sentence and `RUN_IT_AGAIN`: a bare `collab`, whose person has answered what was on the screen
and is asked again only when they come back; and a start that fails.

FROM 2.5.2 ON the updater leads here itself (`cli._preflight_update`). A RELEASE BEFORE THAT CANNOT, and nothing in it will change; only
our files can do it, where they are loaded first: `collab.identity`, for `host` and `join` in each of 2.4.4, 2.5.0 and 2.5.1;
and for a bare `collab`, which has that one from its start, `collab.server.goal_parts` for a new session and `collab.server.host_role`
for a kept one, both before a hub is started. 2.4.4 asks nothing at a bare `collab`.
"""

from __future__ import annotations

import os
import re
import sys
import threading
from typing import NoReturn

#: What a command ends with that has to be typed again: EX_TEMPFAIL of `sysexits.h`, «try again». NOT 1, which is a command that failed.
RUN_IT_AGAIN = 75

#: In the environment of a second start, and there only: which version began it. Taken out at once, or the hub and the
#: listener that it starts would have it as well.
MARK = "COLLAB_WAS_UPDATED_FROM"

#: The version that began this command, where this is its second start; else "".
began_as = os.environ.pop(MARK, "")


def typed() -> str | None:
    """The command that a person or an agent typed: "host", …, "" for `collab` alone; None where this is another program of
    collab's, or not one of its commands at all. A hub and a listener load our files late too, and go on."""
    main = getattr(getattr(sys.modules.get("__main__"), "__spec__", None), "name", None)
    if main not in (None, "collab.cli", "collab.__main__") or threading.current_thread() is not threading.main_thread():
        return None
    words = iter(sys.argv[1:])
    for word in words:
        if word == "--terminal":
            next(words, None)
        elif not word.startswith("-"):
            return word
    return ""


def there() -> str:
    """What the files call themselves now, read and not run; "" where they do not say."""
    try:
        with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "__init__.py"), encoding="utf-8") as file:
            found = re.search(r'^__version__ = "([^"]+)"', file.read(), re.M)
    except (OSError, ValueError):
        return ""
    return found[1] if found else ""


def end(was: str, now: str, *, begun: bool = False) -> NoReturn:
    """On stderr, since what a command prints on the other may be read by a program. `begun`: the old code has written a new session's record
    already, and the next start finishes it (`server.session.finish_making`)."""
    _say(f"collab was updated from {was} to {now}: " + ("no session runs yet" if begun else "nothing was started") + ", and nothing was sent – run the same command again")
    raise SystemExit(RUN_IT_AGAIN)


def _say(words: str) -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            if stream is sys.stderr:
                print(f"[warn] {words}", file=stream)
            stream.flush()                                      # nothing that waits here outlives the process
        except (OSError, ValueError):
            pass


def go_on(was: str, now: str, *, known: bool = True, begun: bool = False) -> NoReturn:
    """The rest of a command whose collab is another one by now: by a new process, or typed again. `known`: the new one was asked, and answered."""
    if typed() in ("host", "join") and known and not began_as and sys.platform != "win32":
        _say(f"collab was updated from {was} to {now}: the command starts again as {now}")
        try:
            os.execve(sys.executable, [sys.executable, *sys.orig_argv[1:]], {**os.environ, MARK: was})
        except (OSError, ValueError):
            pass
    end(was, now, begun=begun)


def look(*, begun: bool = False) -> None:
    """Called where a released 2.x loads its first new file after it has updated itself. Whoever else loads it goes on."""
    if typed() not in ("host", "join", ""):
        return
    from . import __version__                                   # the RUNNING one: the package itself was loaded first of all
    if (now := there()) and now != __version__:
        go_on(str(__version__), now, begun=begun)


__all__ = ["MARK", "RUN_IT_AGAIN", "began_as", "end", "go_on", "look", "there", "typed"]
