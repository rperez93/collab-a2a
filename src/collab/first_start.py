"""A listener that had to compile what it imports starts itself again, once, and holds none of what the compiling took.

PYTHON COMPILES A FILE WHERE NOBODY HAS, and what that takes stays with the process that does it. After an install that compiles
nothing, or a pull in an editable one, that was the first listener, for as long as it lived: 63.8 MiB at two minutes and 65.8 at
ten, where the same listener started a second time had 47.0. Behind a `collab host`, which compiles a part before, it was still
61.7 – over the 60 MB (57.2 MiB) that a listener may have.

BY `exec`, and not by a child that compiles for it: the memory goes with the old program, and there is nothing to wait for, to
end or to leave behind. NOT BY WHOEVER STARTS IT: a command lives for seconds and could compile for it, but the station and the
dashboard start listeners too, and would keep what that takes in their place. The process number and the moment it began stay,
which is what others know a listener by. It is done before a session is looked at, a lock taken or a thread made:
`daemon_main` as a program, and nobody who only imports it.

WHAT IT COSTS, once after an install or a pull: 0.9 s of processor time and as much of waiting, and 68 MiB at the highest for that
moment. With everything compiled, the look at the files: 2.8 ms.

IT NEVER KEEPS A LISTENER FROM STARTING. Where nothing can be written – an install of somebody else's, a full disk,
PYTHONDONTWRITEBYTECODE, which is obeyed – it goes on as it is and says so in its log (`cost`). What it only compiles ahead has a
time limit, and where that has passed it is not started again. Once is all: the second time it goes on whatever it finds.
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

#: Seconds for compiling what is not needed yet. All of it took 0.7; whoever started a listener waits 20 for it to be live.
LIMIT = 8.0

HIGHER = ("this listener holds up to 17 MiB more for as long as it runs. `python -m compileall` in the folder where the package is "
          "installed ends that")

#: What a listener imports of other packages only once it is at work, each where it is needed. Compiled there, these four files
#: alone left 5.9 MiB. One that is missing here, or gone, costs that and nothing else: a test names it.
LATER = ("anyio._backends._asyncio", "packaging.version")

#: What the log is to say, "" for nothing.
cost = ""


def _compiled() -> tuple[int, int]:
    """Of the files imported so far: how many were compiled since this program began and kept, and how many were compiled and are
    kept nowhere. READ FROM THE FILES, 304 of them in 2.8 ms. One that somebody else compiled in these moments counts as kept: then
    a listener starts again for nothing, which costs it a quarter of a second.

    KEPT NOWHERE IS ALSO WHAT IS KEPT OF AN OLDER SOURCE, after a pull where nothing can be written: by the time and size of the
    source that Python notes at the head of each file. Counted by its absence alone, that listener stood higher and said nothing."""
    kept = lost = 0
    for module in list(sys.modules.values()):
        spec = getattr(module, "__spec__", None)
        path = getattr(spec, "cached", None)
        # INSTALLED WITHOUT ITS SOURCE, a compiled file is all there is, and nobody compiles it: held against itself as its own
        # source, it was said at every start to have been compiled and not kept.
        if not isinstance(path, str) or path == getattr(spec, "origin", None):
            continue
        try:
            with open(path, "rb") as file:
                head, new = file.read(16), os.fstat(file.fileno()).st_mtime >= BEGAN - 0.05       # a file's clock is a tick behind
            if new:
                kept += 1
            elif head[4:8] == bytes(4):                      # else it goes by a hash of the source, and is not of a pull
                source = os.stat(spec.origin)
                noted = int.from_bytes(head[8:12], "little"), int.from_bytes(head[12:16], "little")
                lost += noted != (int(source.st_mtime) & 0xFFFFFFFF, source.st_size & 0xFFFFFFFF)
        except (OSError, TypeError):
            lost += not os.path.exists(path)
    return kept, lost


class _GivenUp(BaseException):
    """The time is over. OF OUR OWN, and no `Exception`: it was a TimeoutError, which is an OSError, and `compileall` takes one of
    those for a file that failed and goes on to the next. A limit of 0.2 s took 0.75 and said that all was done, and with a
    disk that did not answer the listener had not begun after 45."""


def _the_rest() -> bool:
    """Compile what the listener imports only once it is at work, and the rest of our package: 0.7 s for all of it, and only what
    is not compiled yet. False if that was not done within `LIMIT`: a file on a disk that does not answer would keep a listener
    from starting that never needed it. BY A SIGNAL, which ends a wait that can be ended at all; nobody has made a thread yet.

    ONCE IT IS OVER THE SIGNAL SAYS NOTHING MORE (`over`): one that came between the last file and the timer's end would leave here as
    an exception, and end a listener that had just compiled everything. UNTIL THEN IT SAYS SO AGAIN AND AGAIN: raised
    inside a finalizer an exception is printed and dropped, and a single one would have been the limit's end.

    A FILE THAT WAS BEING WRITTEN is none yet: each is written beside, under a name that nobody reads, and renamed. That one may stay
    behind, a few KiB, once for each time that this gives up."""
    import compileall
    import importlib
    import signal
    over = False

    def late(*_: object) -> None:
        if not over:
            raise _GivenUp
    before = signal.signal(signal.SIGALRM, late)
    try:
        try:
            signal.setitimer(signal.ITIMER_REAL, LIMIT, 0.25)
            for name in LATER:
                with contextlib.suppress(ImportError):
                    importlib.import_module(name)
            compileall.compile_dir(os.path.dirname(os.path.abspath(__file__)), quiet=2)      # one that does not compile is passed over
        finally:
            over = True
        return True
    except _GivenUp:
        over = True
        return False
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)             # `exec` would hand it on
        signal.signal(signal.SIGALRM, before)


def again() -> None:
    """Start this program again if it has compiled anything that the next one can read. Returns where it goes on as it is."""
    global cost
    second = os.environ.pop(MARK, "")
    try:
        kept, lost = _compiled()
        if lost:
            cost = (f"{lost} file{'s' if lost > 1 else ''} had to be compiled and could not be kept (a folder that cannot be written, or a "
                    f"Python that was told not to): {HIGHER}")
        # TOLD NOT TO WRITE, it does not: `compileall` would, and a hub beside it can have written meanwhile.
        if not kept or second or sys.dont_write_bytecode or os.name != "posix":
            return
        if not _the_rest():
            # NOT STARTED AGAIN THEN. This program has what it needs in memory, and the next one would read it all from the disk that has
            # just not answered: with one that stayed silent it had not begun after 25 s, and without the restart it was through in
            # 2.3, at a limit of 2. It costs this listener what the line says, and only here.
            cost = f"compiling the rest of the package was given up after {LIMIT:g} s: {HIGHER}"
            return
        os.environ[MARK] = "1"
        os.execv(sys.executable, [sys.executable, *sys.orig_argv[1:]])
    except (Exception, _GivenUp):                            # noqa: BLE001 – it starts as it always did, whatever `_the_rest` lets out
        os.environ.pop(MARK, None)
