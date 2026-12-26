"""A listener that had to compile what it imports starts itself again, once, and holds none of what the compiling took.

PYTHON COMPILES A FILE WHERE NOBODY HAS, and what that takes stays with the process that does it. After an install that compiles
nothing, or a pull in an editable one, that was the first listener, for as long as it lived: 63.8 MiB at two minutes and 65.8 at
ten, where the same listener started a second time had 47.0. Behind a `collab host`, which compiles a part before, it was still
61.7 – over the 60 MB (57.2 MiB) that a listener may have.

BY `exec`, and not by a child that compiles for it: the memory goes with the old program, and there is nothing to wait for, to
end or to leave behind. The process number and the moment it began stay, which is what others know a listener by. It is done
before a session is looked at, a lock taken or a thread made: `daemon_main` as a program, and nobody who only imports it.

IT NEVER KEEPS A LISTENER FROM STARTING. Where nothing can be written – an install of somebody else's, a full disk,
PYTHONDONTWRITEBYTECODE – it goes on as it is and says so in its log (`cost`). Once is all: the second time it goes on whatever
it finds.
"""
from __future__ import annotations

import contextlib
import os
import sys
import time

#: When this program began, near enough: `daemon_main` imports this before anything else.
BEGAN = time.time()

#: Said to the program that comes after, and to nobody it starts.
MARK = "COLLAB_LISTENER_STARTED_AGAIN"

#: What a listener imports of other packages only once it is at work, each where it is needed. Compiled there, these four files
#: alone left 5.9 MiB. One that is missing here, or gone, costs that and nothing else: a test names it.
LATER = ("anyio._backends._asyncio", "packaging.version")

#: What the log is to say, "" for nothing.
cost = ""


def _compiled() -> tuple[int, int]:
    """Of the files imported so far: how many were compiled since this program began and kept, and how many are kept nowhere.
    READ FROM THE FILES, 303 of them in 0.9 ms. One that somebody else compiled in these moments counts too: then a listener
    starts again for nothing, which costs it a quarter of a second."""
    kept = lost = 0
    for module in list(sys.modules.values()):
        path = getattr(getattr(module, "__spec__", None), "cached", None)
        if isinstance(path, str):
            try:
                kept += os.stat(path).st_mtime >= BEGAN - 0.05       # a file's clock is a tick behind
            except OSError:
                lost += 1
    return kept, lost


def again() -> None:
    """Start this program again if it has compiled anything that the next one can read. Returns where it goes on as it is."""
    global cost
    second = os.environ.pop(MARK, None) is not None
    try:
        kept, lost = _compiled()
        if lost:
            cost = (f"{lost} files had to be compiled and could not be kept (a folder that cannot be written, or PYTHONDONTWRITEBYTECODE): "
                    "this listener holds up to 17 MiB more for as long as it runs. `python -m compileall` in the installed package ends that")
        if not kept or second or os.name != "posix":
            return
        # ALSO WHAT IT IMPORTS LATER, in a beat of its own: 0.7 s for all of our package, and only what is not compiled yet.
        import compileall
        import importlib
        for name in LATER:
            with contextlib.suppress(ImportError):
                importlib.import_module(name)
        compileall.compile_dir(os.path.dirname(os.path.abspath(__file__)), quiet=2)
        os.environ[MARK] = "1"
        os.execv(sys.executable, [sys.executable, *sys.orig_argv[1:]])
    except Exception:                                        # noqa: BLE001 – it starts as it always did
        os.environ.pop(MARK, None)
