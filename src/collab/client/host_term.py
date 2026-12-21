"""The highest host term this participant has seen its session served under (H6.1).

When a session moves to another host its TERM goes up, and the old host's file
keeps the lower one. The old machine may come back, on the old address, still
answering for the right session: the id alone cannot tell it from the current
host. The remembered term can, so it is kept on disk beside the profile, where
the next command and the next start of the daemon read it.

REMEMBERED ONLY AFTER THE HOST ACCEPTED OUR TOKEN, never from the public answer
alone. `/identity` is not authenticated, and a remembered term is never lowered:
taking a stranger's word for a huge one would shut this participant out of its
own session for good.
"""
from __future__ import annotations

import contextlib
import json
import os
from pathlib import Path

FILE = "host-term.json"


def known(directory: Path | str | None) -> int:
    """The remembered term; 0 where there is no file, or none that can be read."""
    from ..compatibility import named_term
    if not directory:
        return 0
    try:
        with (Path(directory) / FILE).open("rb") as fh:
            return named_term(json.loads(fh.read(4096))) or 0
    except (OSError, ValueError, RecursionError):
        return 0


def remember(directory: Path | str | None, term: int | None) -> None:
    """Keep `term` if it is higher than the one on file. Never raises.

    Under a lock, because a command and the daemon may both have just seen a
    new host: read and replace apart, the slower one could put back a lower
    term over a higher. A directory that does not exist is not made here – the
    profile's own save makes it."""
    if not directory or not term or term <= known(directory):
        return
    path = Path(directory) / FILE
    tmp = path.with_name(f"{FILE}.{os.getpid()}.{os.urandom(4).hex()}.tmp")
    with contextlib.suppress(OSError), (path.with_name(FILE + ".lock")).open("a") as lock:
        with contextlib.suppress(ImportError, OSError):   # a share that cannot lock still remembers
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX)
        if term <= known(directory):
            return
        try:
            tmp.write_text(json.dumps({"term": term}))
            os.replace(tmp, path)
        finally:
            with contextlib.suppress(OSError):
                tmp.unlink()
