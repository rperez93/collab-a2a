"""One lock for a pane, for the two that type into it: a listener's own lines (`wake.send_keys`) and a person's words from
the dashboard (its composer). Without it, both in the same moment stood in one prompt, mixed, and were sent as one.

ONE FUNCTION MAKES THE NAME, and both sides call it: under two names there would be no lock. It is made of the tmux
server's socket AS A FILE (device and inode) and the pane's id. Not of the socket's path, which one side has from tmux and
the other from a record, and which a link or `/tmp` for `/private/tmp` spells two ways; and not of the pane alone, since
each server counts its panes from %0.

IN THE FOLDER OF THIS USER'S OWN SETTINGS, private, and not under XDG_RUNTIME_DIR: a listener that was started without
that variable would look elsewhere than the dashboard in a terminal that has it.
ONE LIMIT: it follows COLLAB_CONFIG, so a listener and a dashboard that were started with different ones have no lock in
common. Whoever sets that asks for a profile of its own.

HELD FOR THE TYPING ALONE, by the system's own lock (`flock`): a process that dies lets go of it. WHOEVER WAITS GIVES UP.
The listener does not wait (`wait=0`) and says «not now», which is tried again anyway. The dashboard waits a second, and
then types all the same: that is the person's to decide, and they decided it.

FILES files and never more, by the name's hash: none is ever removed, since removing one that somebody has just opened
gives the next a lock of its own. Two panes that share one only wait for each other.
"""
from __future__ import annotations

import contextlib
import hashlib
import os
import re
import time
from pathlib import Path
from typing import Iterator

FILES = 256
LOOK_EVERY = 0.05


def path(socket: str, pane: str) -> Path:
    """The lock's file. Raises OSError where the socket is gone, ValueError for what is no pane's id."""
    if re.fullmatch(r"%[0-9]+", pane) is None:
        raise ValueError(f"not a pane's id: {pane[:20]!r}")
    server = os.stat(socket)
    digest = hashlib.sha256(f"{server.st_dev}:{server.st_ino}:{pane}".encode()).digest()
    from ..config import global_config_path
    return global_config_path().parent / "pane-locks" / f"{int.from_bytes(digest[:8], 'big') % FILES:03d}"


@contextlib.contextmanager
def typing(socket: str, pane: str, *, wait: float = 0.0) -> Iterator[bool | None]:
    """True: it is ours until the end of the block. False: somebody else types there, and `wait` seconds did not
    change it. None: no lock could be had at all (no `flock`, a folder that cannot be written), and nobody has one."""
    held = None
    try:
        import fcntl

        from .station_ipc import StationError, private_dir
        try:
            file = path(socket, pane)
            private_dir(file.parent)
            held = os.open(file, os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0), 0o600)
        except (OSError, ValueError, StationError):
            got = None
        else:
            got, until = False, time.monotonic() + wait
            while True:
                try:
                    fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    got = True
                    break
                except BlockingIOError:
                    if time.monotonic() >= until:
                        break
                    time.sleep(LOOK_EVERY)
                except OSError:                             # a file system without it
                    got = None
                    break
    except ImportError:
        got = None
    try:
        yield got
    finally:
        if held is not None:
            os.close(held)                                  # and the lock goes with it


__all__ = ["path", "typing"]
