"""The highest host term this participant has seen its session served under (H6.1).

When a session moves to another host its TERM goes up, and the old host's file
keeps the lower one. The old machine may come back, on the old address, still
answering for the right session: the id alone cannot tell it from the current
host. The remembered term can, so it is kept on disk beside the profile, where
the next command and the next start of the daemon read it.

REMEMBERED ONLY WHEN PROVED (`collab.succession`), and with the signing key of
the host that proved it: the next term is believed only from a chain that starts
at that key. A remembered term is never lowered, so one that was only claimed
would shut this participant out of its own session for good (review R7C-16) –
and until hubs could prove themselves, a program that accepted any token could
do that. A file from then has no key and counts as nothing remembered.

STILL SAID TO A PERSON, who can undo it: the file keeps where and when the term
was heard, and `said` puts that, the file's own path and the way out in the
message that refuses a host.
"""
from __future__ import annotations

import contextlib
import json
import os
import time
from pathlib import Path
from typing import Any

from ..private_dirs import private_open, private_text
from ..succession import Term, entrance_named, key_bytes

FILE = "host-term.json"
DAMAGED = "it is damaged"
#: The protected entrance of the session's host on the network, `{"port", "pin", "at", "joined_by"}`: THE SECOND PLACE THAT KNOWS OF IT. `routes.json` alone did, and with
#: that file deleted, cut off or without its certificate the member was one that had never had an entrance: its token and its words went to the plain address again.
ENTRANCE = "entrance"


def _looked(directory: Path | str | None) -> tuple[dict[str, Any] | None, str]:
    """(the record or None, why it could not be read). For no file None, and no reason."""
    if not directory:
        return None, ""
    try:
        with (Path(directory) / FILE).open("rb") as fh:
            found = json.loads(fh.read(4096))
    except FileNotFoundError:
        return None, ""
    except OSError as exc:
        return None, exc.strerror or type(exc).__name__
    except (ValueError, RecursionError):
        return None, DAMAGED
    if isinstance(found, dict) and "term" not in found and "key" not in found and entrance_named(found.get(ENTRANCE)):
        return None, ""                             # the entrance was heard of before any term was proved
    return (found, "") if isinstance(found, dict) else (None, DAMAGED)


def _read(directory: Path | str | None) -> dict[str, Any]:
    return _looked(directory)[0] or {}


def known(directory: Path | str | None) -> Term:
    """The remembered term, its host's key with it; 0 where there is no file, or one from before keys, which names a term alone.

    A FILE THAT IS THERE AND CANNOT BE USED IS NO «NO FILE»: 0 too, with the reason in `unread`. A plain address of the network is then
    sent nothing (`compatibility.HostProof`). Taken for «no key kept», an empty file, one nobody may read, or a moment with too
    many files open had the member's token go to whoever had the host's address."""
    from ..compatibility import named_term
    record, why = _looked(directory)
    term, key = named_term(record), (record or {}).get("key")
    good = bool(term) and key_bytes(key) is not None
    found = Term(term, key) if good else Term(0)
    if directory:
        found.file = str(Path(directory) / FILE)
        from_before_keys = record is not None and bool(term) and "key" not in record
        found.unread = "" if good or from_before_keys or record is None and not why else why or DAMAGED
        from ..routes import holds_a_pin
        found.pinned = holds_a_pin(directory)
    return found


def _whole(directory: Path | str) -> dict[str, Any]:
    try:
        with (Path(directory) / FILE).open("rb") as fh:
            found = json.loads(fh.read(4096))
    except (OSError, ValueError, RecursionError):
        return {}
    return found if isinstance(found, dict) else {}


def entrance(directory: Path | str | None) -> dict[str, Any]:
    """What is kept of the host's protected entrance on the network; {} for none."""
    found = _whole(directory).get(ENTRANCE) if directory else None
    if not entrance_named(found):
        return {}
    return {"port": found["port"], "pin": found["pin"], **{name: found[name] if isinstance(found.get(name), str) else "" for name in ("at", "joined_by")}}


def keep_entrance(directory: Path | str | None, port: int, pin: str, *, at: str = "", joined_by: str = "") -> None:
    """Keep it, beside the term where there is one. `at`: where it was reached; `joined_by`: the address our person joined with. Never raises."""
    wanted = {"port": port, "pin": pin, "at": str(at or "")[:500], "joined_by": str(joined_by or "")[:500]}
    was = entrance(directory)
    wanted = {name: value or (was.get(name, "") if was.get("pin") == pin else "") for name, value in wanted.items()}
    if not directory or not entrance_named(wanted) or was == wanted or not Path(directory).is_dir():
        return

    def add() -> dict[str, Any] | None:
        _, why = _looked(directory)
        return None if why else {**_whole(directory), ENTRANCE: wanted}         # one that cannot be used is a person's to put right
    _written(Path(directory) / FILE, add)


def _written(path: Path, made: Any) -> None:
    """`made()` at `path`, under the lock that every writer of it takes; None writes nothing."""
    tmp = path.with_name(f"{FILE}.{os.getpid()}.{os.urandom(4).hex()}.tmp")
    with contextlib.suppress(OSError), private_open(path.with_name(FILE + ".lock"), "a") as lock:
        with contextlib.suppress(ImportError, OSError):   # a share that cannot lock still remembers
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX)
        if (doc := made()) is None:
            return
        try:
            private_text(tmp, json.dumps(doc))
            os.replace(tmp, path)
        finally:
            with contextlib.suppress(OSError):
                tmp.unlink()


def proved_at(directory: Path | str | None) -> str:
    """The address at which it was proved, or ""."""
    url = _read(directory).get("url")
    return url if isinstance(url, str) else ""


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
    return (f"{STALE_HOST}. This machine heard term {term}{when} from {host}, which proved it, "
            f"and keeps it in {Path(directory) / FILE}. If this session never changed hosts, somebody with a copy "
            "of it did that: delete that file, then join again with a fresh link for a new token")


def said_of(kept: Any) -> str:
    """`said`, by whoever has what `known` gave and not the folder."""
    return said(Path(kept.file).parent if getattr(kept, "file", "") else None)


def remember(directory: Path | str | None, term: int | None, url: str = "") -> None:
    """Keep `term` – a proved one, with its key – if it is higher than the one on
    file, with the address that named it. Never raises. A bare number is
    nobody's proof and is not kept.

    Under a lock, because a command and the daemon may both have just seen a
    new host: read and replace apart, the slower one could put back a lower
    term over a higher. A directory that does not exist is not made here – the
    profile's own save makes it."""
    if not directory or not term or not getattr(term, "key", "") or term <= known(directory):
        return

    def raised() -> dict[str, Any] | None:
        if term <= (now := known(directory)) or now.unread and now.unread != DAMAGED:
            return None                                 # one that cannot be read NOW may hold a higher term: it is not written over
        kept = _whole(directory).get(ENTRANCE)
        return {"term": int(term), "key": term.key, "at": int(time.time()), "url": str(url or "")[:500],
                **({ENTRANCE: kept} if entrance_named(kept) else {})}
    _written(Path(directory) / FILE, raised)
