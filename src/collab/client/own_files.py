"""Whether the files of the collab that this program runs are others now, and the next version in its own place.

A PROGRAM HAS EVERYTHING FROM ONE VERSION UNTIL IT NEEDS ONE MORE MODULE. That one comes from the disk, from the next version, asks
the old modules in memory for a name that they do not have, and a listener ended by it at its next lost connection, with an
ImportError in its log (4 of 4, 2026-12-27). `pip`, `git pull` and `collab update` do it to every listener of an installation at once.

TWO WAYS LEAD ON, and nothing here is imported late, for the same reason:

* THE LOOK, at each beat: another VERSION is there, by what the files call themselves. Not each change of them: in a checkout that
  somebody works in, every save would be an event in every other agent's listener, and one that is broken for ten seconds took a
  listener down for good. By the folders, whose time a file that is replaced changes; the files are read only then.
* THE NET, after a fault that ended the work (`others`): the files are not those of the start, whatever they call themselves and
  however they were written. This reads all of them, once.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import time
from typing import Any

from .. import __version__, diagnostics, logcap, own_python
from . import daemon_files

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

#: What a new process is asked before this one goes: whether all that a listener needs loads, and which it is.
ASK = ("import json, collab, collab.daemon_main, collab.compatibility as c; "
       "print(json.dumps([collab.__version__, c.PROTOCOL_MAJOR]))")

#: Seconds that files may go on changing before the work goes on beside that: an installer takes a few.
MOVES_FOR = 60.0


def _folders() -> list[str]:
    return [where for where, _inside, _files in os.walk(HERE) if "__pycache__" not in where]


def _times(folders: list[str]) -> tuple[int, ...]:
    return tuple(os.stat(f).st_mtime_ns for f in folders)


def _listing(folders: list[str]) -> bytes:
    """Of every file of ours: its name, time, size and number. OSError where one goes away meanwhile, or none is there."""
    said, any_ = hashlib.blake2b(digest_size=16), False
    for folder in folders:
        with os.scandir(folder) as found:
            for one in sorted((e for e in found if e.name.endswith(".py")), key=lambda e: e.name):
                at, any_ = one.stat(), True
                said.update(f"{one.path}\0{at.st_mtime_ns}\0{at.st_size}\0{at.st_ino}\n".encode())
    if not any_:
        raise FileNotFoundError(HERE)
    return said.digest()


def _version_there() -> str:
    """What the files call themselves, read and not run; "" where they do not say."""
    try:
        with open(os.path.join(HERE, "__init__.py"), encoding="utf-8") as file:
            found = re.search(r'^__version__ = "([^"]+)"', file.read(), re.M)
    except (OSError, ValueError):
        return ""
    return found[1] if found else ""


class Files:
    def __init__(self) -> None:
        self.folders = _folders()
        self.times = _times(self.folders)
        self.at_start = self.were = _listing(self.folders)
        self.seen, self.at, self.since, self.last = b"", self.times, 0.0, b""

    def look(self) -> str:
        """"" for the same; "moving" while they are being replaced; and once they have stood still for a look: "new" for another
        version, at each look until `leave`, or once "same" for others under the same version. "unsettled", once, where they
        went on moving for `MOVES_FOR`."""
        try:
            times = _times(self.folders)
            if times == self.times and not self.seen:
                return ""
        except OSError:
            pass                                            # ONE FOLDER LESS is a change like another: read anew which there are
        try:
            folders = _folders()
            now, times = _listing(folders), _times(folders)
        except OSError:                                     # in the middle of it
            return self._moves(b"?")
        if now == self.were:
            self.folders, self.times, self.seen, self.since = folders, times, b"", 0.0
            return ""
        self.folders = folders
        if now != self.seen or not (there := _version_there()):
            self.at = times
            return self._moves(now)
        self.since = 0.0
        if there != __version__:
            return "new"
        self.leave()
        return "same"

    def _moves(self, now: bytes) -> str:
        self.seen, self.since = now, self.since or time.monotonic()
        if time.monotonic() - self.since < MOVES_FOR:
            return "moving"
        self.leave()
        return "unsettled"

    def leave(self) -> None:
        """Nothing is made of these: look again when they have changed once more. AS THEY WERE WHEN LOOKED AT, and not as they are now:
        what came while they were being tried is a change."""
        self.were, self.times, self.seen, self.since = self.seen, self.at, b"", 0.0

    def others(self) -> bool:
        """Are they not those of the start? Written over in place counts, and what `look` has left does too."""
        try:
            return _listing(_folders()) != self.at_start
        except OSError:
            return True

    def stand_still(self) -> bytes:
        """What they are, if they were the same when this was last asked; else b""."""
        try:
            now = _listing(_folders())
        except OSError:
            now = b""
        still, self.last = now == self.last, now
        return now if still else b""


class NoAnswer(Exception):
    """The process that was asked did not answer in time: that says nothing about the files."""


def there_now() -> tuple[str, int] | None:
    """(version, protocol) of what is on the disk, by a process that loads it all; None where it does not load."""
    try:
        # IN PYTHON'S OWN FOLDER, since `-c` looks in the one it stands in first. Not by `own_python.argv`, which starts a module
        # of ours: what is there now may be an older collab, that has none by this name.
        done = subprocess.run([sys.executable, "-c", ASK],
                              env=own_python.environment(), cwd=os.path.dirname(sys.executable), capture_output=True, text=True, timeout=60)
        version, protocol = json.loads(done.stdout.strip().splitlines()[-1])
        return (str(version), int(protocol)) if done.returncode == 0 else None
    except subprocess.TimeoutExpired:
        raise NoAnswer from None
    except (OSError, ValueError, IndexError, subprocess.SubprocessError):
        return None


def stand_somewhere() -> None:
    """A WORKTREE THAT WAS DONE WITH is removed under its listener, which stands in it. Whoever asks for a setting asks where it
    stands, and raises: that listener wrote no status any more, at any beat, and a program that began there would end at once. From a
    folder that is gone it goes to one that is not; nothing relative could be found from there anyway."""
    try:
        os.getcwd()
    except OSError:
        os.chdir(os.sep)


def again(session: str, module: str = "collab.daemon_main", lock: Any = None) -> None:
    """What is on the disk now, in the place of this program: the same process number, the same moment it began, and the same `lock`,
    which nobody else can take in between."""
    diagnostics.flush()
    if (rounds := sys.modules.get("collab.standby_round")) is not None:
        rounds.end_all()                                    # else at the end of a program, which this is not to the system
    # WHAT IS SAID LAST IS WHY IT GOES, and nothing that runs at an ordinary end runs here: the line stood in the queue of the thread that writes
    # the log, and was gone with it, in 2 of 9 runs on a busy machine.
    daemon_files.end_logging()
    stand_somewhere()
    argv, env = own_python.detached("-m", module, session, env={**os.environ, **(lock.hand_on() if lock is not None else {})})
    os.execve(sys.executable, argv, env)


__all__ = ["Files", "HERE", "NoAnswer", "again", "stand_somewhere", "there_now"]
