"""A command under which collab was updated goes on as the new version, or ends and says so. It never goes on as both.

A PROCESS IS OF ONE VERSION. Python loads a module when it is first asked for: what a command had loaded by then is the old
collab, and what it loads from there on the new. `collab host` and `collab join` update collab at their start, and up to 2.5.1
they printed «re-run your command» and went on. The first `collab host` after an update, from 2.5.0 to 2.5.1, ended in
«ImportError: cannot import name 'is_sound' from 'collab.protocol'»; from 2.4.4 the same with another name, after it had started a hub,
which then ran with nobody behind it (played with the released packages, 2026-12-27).

IT STARTS AGAIN IN ITS OWN PLACE, with the words that were typed: a new program under the same process number, which loads all of
itself from the new files. That is safe at one moment only, before anything is made, started or sent, and that is where it is
asked. ONCE: the second start does not look for an update, and tells of itself by `MARK`.

WHERE IT DOES NOT, IT ENDS with a sentence and `RUN_IT_AGAIN`:
* ACROSS A MAJOR. 2.5.0 and older take 3.0 without having asked anybody, and it works with no session of theirs. Whoever typed that
  reads it before they host or join as 3.x, and typed again it does so.
* a bare `collab`, whose person has answered what was on the screen and is asked again only when they come back;
* a start that fails, an installer that did, and a version that nobody can read.

FROM 3.0 ON the updater leads here itself (`cli._preflight_update`). A RELEASE BEFORE THAT CANNOT, and nothing in it will change; only
our files can do it, where they are loaded first: `collab.identity`, for `host` and `join` in every release from 2.0.0 to 2.5.1, and for
whatever joins by the same way: `start`, and a bare `collab`. A bare `collab` that HOSTS has that one from its start, so for it
`collab.server.goal_parts` for a new session and `collab.server.host_role` for a kept one, both before a hub is started. Releases before
2.5.0 have no `start`, and ask nothing at a bare `collab`. `compatibility.incompatibility` asks once more, should another way lead to a
host: no invite goes out.

THE WAYS TO THE UPDATE, all there are: `cmd_host` and `cmd_join`, typed or called by a bare `collab` (`launch_cli.run_bare`), and `cmd_join`
called by `start` (`launch_cli.enter_existing`). `resume` and `start` host with `--no-update-check`. A TEST FINDS THE NEXT ONE.
"""

from __future__ import annotations

import os
import re
import sys
import threading
from typing import Any, NoReturn

#: The first package that is this side of the break. Written here and not taken from `compatibility`, which
#: the old process may have in memory as its own; a test holds the two together.
FIRST = (3, 0, 0)

#: What a command ends with that has to be typed again: EX_TEMPFAIL of `sysexits.h`, «try again». NOT 1, which is a command that failed.
RUN_IT_AGAIN = 75

#: In the environment of a second start, and there only: which version began it. Taken out at once, or the hub and the
#: listener that it starts would have it as well.
MARK = "COLLAB_WAS_UPDATED_FROM"

#: The commands that start again: until they are here they have made nothing, sent nothing and asked nobody. `start` joins a running session in its own process.
STARTS_AGAIN = ("host", "join", "start")

#: The version that began this command, where this is its second start; else "".
second_start_of = os.environ.pop(MARK, "")
if second_start_of:
    # IT WAS STARTED WITHOUT THE FOLDER IT STANDS IN, and what it starts for its person is not (`own_python.restore`).
    from . import own_python
    own_python.restore()


def began_as() -> str:
    """The 2.x that this process runs, or "" where the running code and the files are of one side."""
    from . import __version__                           # the RUNNING one: the package itself was loaded first of all
    found = re.match(r"(\d+)\.(\d+)\.(\d+)", str(__version__))
    if found is None or tuple(map(int, found.groups())) >= FIRST:
        return ""
    return str(__version__)


def typed() -> str | None:
    """The command that a person or an agent typed: "host", …, "" for `collab` alone; None where this is another program of
    collab's, or not one of its commands at all. A hub and a listener load our files late too, and go on."""
    main = getattr(getattr(sys.modules.get("__main__"), "__spec__", None), "name", None)
    if main not in (None, "collab.cli") or threading.current_thread() is not threading.main_thread():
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


def sentence(was: str, now: str, *, begun: bool = False) -> str:
    return (f"collab was updated from {was} to {now}: " + ("no session runs yet" if begun else "nothing was started")
            + ", and nothing was sent – run the same command again")


def end(was: str, now: str, *, begun: bool = False, why: str = "") -> NoReturn:
    """On stderr, since what a command prints on the other may be read by a program. `begun`: the old code has written a new session's record
    already, and the next start finishes it (`server.session.finish_making`). `why` it could not start again by itself, by the fault's name: whoever
    reads this a second time has something broken, and not something that is not there yet."""
    _say(sentence(was, now, begun=begun) + (f" (it could not start again by itself: {why})" if why else ""))
    raise SystemExit(RUN_IT_AGAIN)


def _say(words: str) -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            if stream is sys.stderr:
                print(f"[warn] {words}", file=stream)
            stream.flush()                                      # nothing that waits here outlives the process
        except (OSError, ValueError):
            pass


def _the_same_words(own_python: Any) -> list[str]:
    """The command line that starts what was typed once more, by the one place that starts our Python (`own_python`): WITHOUT THE FOLDER ONE
    STANDS IN, where a `collab` of somebody else's may lie. A script by its own path, since collab names itself by that to its reader; and
    with the options that this Python was given, `-I` in the first line of one for example, which says where it may look at all."""
    script = sys.argv[0]
    words = [os.path.abspath(script)] if os.path.isfile(script) and typed_by_a_script() else ["-m", "collab.cli"]
    first = script if words[0] != "-m" else "-m"
    given = sys.orig_argv[1:sys.orig_argv.index(first)] if first in sys.orig_argv else []
    argv = own_python.argv(*words, *sys.argv[1:])
    return [argv[0], *(one for one in given if one != "-P"), *argv[1:]]


def typed_by_a_script() -> bool:
    return getattr(sys.modules.get("__main__"), "__spec__", None) is None


def go_on(was: str, now: str, *, known: bool = True, begun: bool = False) -> NoReturn:
    """The rest of a command whose collab is another one by now: by a new process, or typed again. `known`: the new one was asked, and answered, and
    its installer did not fail: what it says of that is to be read, and not to scroll away under a session."""
    if typed() in STARTS_AGAIN and known and not second_start_of and was.partition(".")[0] == now.partition(".")[0] and sys.platform != "win32":
        _say(f"collab was updated from {was} to {now}: the command starts again as {now}")
        try:
            from . import own_python
            os.execve(sys.executable, _the_same_words(own_python), {**own_python.environment(), MARK: was})
        except Exception as exc:                                # noqa: BLE001
            # NOT OSError ALONE: `own_python` is the old version's, loaded long ago, and may not have what this file asks of it by then.
            # Then it is typed again, as where it cannot be started, and is no traceback.
            end(was, now, begun=begun, why=type(exc).__name__)
    end(was, now, begun=begun)


def look(*, begun: bool = False) -> None:
    """Called where a released 2.x loads its first new file after it has updated itself. Whoever else loads it goes on."""
    if typed() not in (*STARTS_AGAIN, ""):
        return
    from . import __version__                                   # the RUNNING one: the package itself was loaded first of all
    if (now := there()) and now != __version__:
        go_on(str(__version__), now, begun=begun)


__all__ = ["FIRST", "MARK", "RUN_IT_AGAIN", "STARTS_AGAIN", "began_as", "end", "go_on", "look", "second_start_of", "sentence", "there", "typed"]
