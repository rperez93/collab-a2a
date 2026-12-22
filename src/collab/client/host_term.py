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

THAT IS NOT PROOF, AND IT IS SAID (review R7C-16). A host that lies about whose
it is can accept any token, and its term is then believed over the real hub's.
Until a hub can prove itself, what can be done is to let a person see it and
undo it: the file keeps where and when the term was heard, and `said` puts that,
the file's own path and the way out in the message that refuses the hub.
"""
from __future__ import annotations

import contextlib
import json
import os
import time
from pathlib import Path
from typing import Any

FILE = "host-term.json"


def _read(directory: Path | str | None) -> dict[str, Any]:
    if not directory:
        return {}
    try:
        with (Path(directory) / FILE).open("rb") as fh:
            found = json.loads(fh.read(4096))
    except (OSError, ValueError, RecursionError):
        return {}
    return found if isinstance(found, dict) else {}


def known(directory: Path | str | None) -> int:
    """The remembered term; 0 where there is no file, or none that can be read."""
    from ..compatibility import named_term
    return named_term(_read(directory)) or 0


def said(directory: Path | str | None) -> str:
    """Why a host is refused as a former one, and how to undo it if it is not."""
    from ..compatibility import STALE_HOST
    from ..terminal_text import display_line
    term = known(directory)
    if not term:
        return STALE_HOST
    record = _read(directory)
    where = record.get("url") if isinstance(record.get("url"), str) else ""
    at = record.get("at")
    try:
        when = time.strftime(" on %Y-%m-%d %H:%M", time.localtime(at)) if type(at) in (int, float) else ""
    except (OverflowError, OSError, ValueError):
        when = ""
    host = f"the host at {display_line(where)[:200]}" if where else "a host"
    return (f"{STALE_HOST}. This machine heard term {term}{when} from {host}, which had accepted your token, "
            f"and keeps it in {Path(directory) / FILE}. If this session never changed hosts, that was not its "
            "hub and it has your token: delete that file, then join again with a fresh link for a new token")


def remember(directory: Path | str | None, term: int | None, url: str = "") -> None:
    """Keep `term` if it is higher than the one on file, with the address that
    named it. Never raises.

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
            tmp.write_text(json.dumps({"term": term, "at": int(time.time()), "url": str(url or "")[:500]}))
            os.replace(tmp, path)
        finally:
            with contextlib.suppress(OSError):
                tmp.unlink()
