"""`collab held`: what this machine took as a host that no longer was one, to be read (H6.6).

    collab held [--all] [--json]       what is held here, by whom, with the first words
    collab held show ID...             the whole of it

A host started from a backup made before a handoff answers «stored» until it hears of its successor (`server/held_here.py`). As it
lets go it gives each author who is connected their own words back (`server/tell_authors.py`). WHOEVER WAS NOT CONNECTED is told
nothing, and their words lay in a database that no command opened, beside a list of ids. This opens it, for the person of that
machine. NOTHING IS SENT AND NOTHING IS CHANGED: it reads, and asks the session's host who is still in the session.

WHOSE WORDS THEY ARE IS SAID BY THE DATABASE and never by the list, which only says which ones to look up: a row whose author,
time and place in the record do not agree with the event there is shown without words.
"""
from __future__ import annotations

import contextlib
import functools
import json
import os
import sqlite3
import stat
from pathlib import Path
from typing import Any, Iterator
from urllib.parse import quote

#: The most that is shown of one thing. The hub takes 8,000 characters of a message, a comment or a description; more than this was
#: written by no hub, and what is shown says where the rest lies.
WHOLE = 60_000
#: Rows shown without `--all`, and first words of one.
SHOWN, FIRST = 50, 80
#: Bytes read of the list, and of one event.
MOST_BYTES, EVENT_BYTES = 16 * 1024 * 1024, 1024 * 1024


class HeldRefused(Exception):
    """Why nothing is read, in words for a person."""


def add_parser(sub: Any, add_session_flag: Any, func: Any) -> None:
    p = sub.add_parser("held", help="what this machine took as a host after the session had moved, to be read; it sends nothing")
    p.add_argument("action", nargs="?", choices=("list", "show"), default="list",
                   help="list it (the default), or show the whole of some")
    p.add_argument("ids", nargs="*", metavar="ID", help="which ones, by the id in the list")
    p.add_argument("--all", action="store_true", help="every one of them")
    p.add_argument("--json", action="store_true", help="print it as JSON")
    add_session_flag(p)
    p.set_defaults(func=func)


def _line(value: Any, limit: int = 200) -> str:
    from .protocol import scrub
    return " ".join(scrub(" ".join(str(value).split())).split())[:limit]


# --- whose files these are ---------------------------------------------------------------------

def _closed(home: Path) -> bool:
    """Is this state directory open to its owner alone, as collab keeps it (`config.ensure_home`)? Then nobody else comes to anything in it,
    and what is written on the files inside does not matter: with an open umask collab's own folder can be written by everybody there, and was
    refused (four hosts, 2026-12-27)."""
    try:
        fd = os.open(home, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0))
    except OSError:
        return False
    try:
        info = os.fstat(fd)
        return stat.S_ISDIR(info.st_mode) and hasattr(os, "getuid") and info.st_uid == os.getuid() and not info.st_mode & 0o077
    finally:
        os.close(fd)


def _mine(fd: int, path: Path, closed: bool) -> None:
    info = os.fstat(fd)
    folder = stat.S_ISDIR(info.st_mode)
    if not folder and not stat.S_ISREG(info.st_mode):
        raise HeldRefused(f"{path} is no ordinary file, and is not read")
    if hasattr(os, "getuid") and info.st_uid != os.getuid():
        raise HeldRefused(f"{path} belongs to another user of this machine: what it says somebody wrote is not believed")
    if info.st_mode & 0o022 and not closed:
        raise HeldRefused(f"{path} can be written by other users of this machine: what it says somebody wrote is not believed. "
                          f"If it is as it should be, `chmod go-w {path}` and run this again")


def _opened(path: Path, closed: bool = False) -> int:
    """A descriptor of a file or folder that nobody else could have written, by `routes.private_records`' rule for a record it
    trusts. No link is followed: it would be another file that was looked at than the one that is read."""
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    except FileNotFoundError:
        raise
    except OSError as exc:
        raise HeldRefused(f"{path} cannot be opened as a file of your own ({exc.strerror})") from exc
    try:
        _mine(fd, path, closed)
    except BaseException:
        os.close(fd)
        raise
    return fd


def _bytes(path: Path, closed: bool) -> bytes:
    with os.fdopen(_opened(path, closed), "rb") as found:
        raw = found.read(MOST_BYTES + 1)
    if len(raw) > MOST_BYTES:
        raise HeldRefused(f"{path} is larger than this reads ({MOST_BYTES // (1024 * 1024)} MiB)")
    return raw


@contextlib.contextmanager
def _database(folder: Path, closed: bool) -> Iterator[sqlite3.Connection]:
    path = folder / "hub.db"
    for one in (path, *(folder / f"hub.db{end}" for end in ("-wal", "-shm", "-journal"))):
        # AND WHAT LIES BESIDE IT: SQLite reads a journal as part of the database.
        try:
            os.close(_opened(one, closed))
        except FileNotFoundError:
            if one == path:
                raise HeldRefused(f"the words are not here: there is no {path}") from None
    try:
        with contextlib.closing(sqlite3.connect(f"file:{quote(str(path))}?mode=ro", uri=True, timeout=5)) as db:
            yield db
    except sqlite3.Error as exc:
        raise HeldRefused(f"{path} could not be read ({_line(exc)})") from exc


# --- what is held ------------------------------------------------------------------------------

def _changed(db: sqlite3.Connection) -> dict[tuple[str, str], list[tuple[int, str]]]:
    """Of each task and project, who changed it last and who the last other one was: enough to say of ANY author whether somebody else
    did after them. ONE PASS OVER THE RECORD: for each proposal all later events were read again, 6.9 s of processor for 2,000."""
    last: dict[tuple[str, str], list[tuple[int, str]]] = {}
    for seq, kind, sender, payload in db.execute("SELECT seq, kind, sender_id, payload FROM events WHERE kind IN ('task', 'project') AND"
                                                 " length(payload) <= ? ORDER BY seq", (EVENT_BYTES,)):
        body = _loaded(payload).get("body")
        if isinstance(body, dict) and body.get("action") != "comment":
            one = last.setdefault((kind, str(body.get("id") or "")), [])
            one[:] = [(seq, sender), *[before for before in one if before[1] != sender][:1]]
    return last


def _words(db: sqlite3.Connection, seq: int, author: str, kind: str, body: dict[str, Any], text: str, changed: Any) -> str:
    """What the author typed, whole; "" where the event has no words of theirs. `changed()`: `_changed`, read when it is first needed."""
    verb = body.get("action")
    if kind == "chat" or kind in ("task", "project") and verb == "comment":
        return text
    if kind not in ("task", "project") or verb != "propose":
        return ""
    about, table = str(body.get("id") or ""), f"{kind}s"
    if any(other != author and at > seq for at, other in changed().get((kind, about), ())):
        # THE BOARD KEEPS ONE DESCRIPTION, whoever wrote it last: shown as it stands, it could be somebody else's words.
        return f"{text}\n(somebody else has changed it since, so its description is not shown as theirs)"
    row = db.execute(f"SELECT detail FROM {table} WHERE id = ? AND length(detail) <= ?", (about, EVENT_BYTES)).fetchone()
    return f"{text}\n\n{row[0]}" if row and row[0] else text


def _loaded(raw: Any) -> dict[str, Any]:
    try:
        doc = json.loads(raw)
    except (ValueError, TypeError, RecursionError):
        return {}
    return doc if isinstance(doc, dict) else {}


def gather(profile: Any) -> list[dict[str, Any]]:
    """What the list names, each with its words from the database, the oldest first; [] where there is no list."""
    from .protocol import scrub_block
    from .server import held_here
    folder = Path(profile.dir)
    try:
        # AND THE FOLDER IS BEHIND THAT DOOR: a link in it may lead to one that is open to everybody.
        closed = _closed(Path(profile.home)) and folder.resolve().is_relative_to(Path(profile.home).resolve())
        os.close(_opened(folder, closed))
        listed = _loaded(_bytes(folder / held_here.FILE, closed)).get("writes")
    except FileNotFoundError:
        return []
    if not isinstance(listed, list):
        raise HeldRefused(f"{folder / held_here.FILE} is not the list that this machine wrote")
    out = []
    with _database(folder, closed) as db:
        rooms = {row[0] for row in db.execute("SELECT name FROM rooms WHERE private = 1")}
        inside = {row[0]: row[1] for row in db.execute("SELECT room, since_seq FROM room_members WHERE participant_id = ?",
                                                       (profile.participant_id,))}
        changed = functools.cache(lambda: _changed(db))
        for row in listed[:held_here.MOST]:
            if not isinstance(row, dict):
                continue
            seq = row.get("seq") if type(row.get("seq")) is int and 0 < row["seq"] < 2 ** 63 else None
            one = {"id": str(seq) if seq else _line(row.get("id"), 80), "author": _line(row.get("author"), 40),
                   "author_id": _line(row.get("author_id"), 80), "kind": _line(row.get("kind"), 80), "at": _line(row.get("at"), 40), "seq": seq,
                   "about": _line(row.get("id"), 80), "where": "", "text": "", "private": False,
                   "why": "it has no words: look whether the session has it"}
            out.append(one)
            if one["about"].startswith("op_"):
                one["why"] = "a request: whoever made it can send it again with `collab again ID`"
                one["id"] = one["about"]
                continue
            if seq is None or row.get("kind") == "join":
                one["id"] = one["about"]
                continue
            found = db.execute("SELECT kind, room, sender, recipient, sender_id, recipient_id, ts, payload FROM events"
                               " WHERE seq = ? AND length(payload) <= ?", (seq, EVENT_BYTES)).fetchone()
            if found is None or (found[0], found[4], found[6]) != (row.get("kind"), row.get("author_id"), row.get("at")):
                one["why"] = "hub.db has something else in that place now, or nothing: it was put back since, and the words are not here"
                continue
            kind, room, _, to, author, to_id, at, payload = found
            event = _loaded(payload)
            body = event.get("body") if isinstance(event.get("body"), dict) else {}
            raw = _words(db, seq, author, kind, body, str(event.get("text") or ""), changed)
            text = scrub_block(raw)
            one.update(author_id=author, where=f"to {_line(to, 40)} alone" if to_id else f"in #{_line(room or 'general', 64)}",
                       # BETWEEN OTHERS: while the session was here it was served to nobody on this machine. Its person may open the
                       # database and read it; an agent that lists what is held is not to read a private room by it.
                       private=bool(to_id and profile.participant_id not in (author, to_id)
                                    or room in rooms and not (room in inside and seq > inside[room])))
            if text.strip():
                one.update(text=text[:WHOLE] + (f"\n(longer than this shows: the whole is event {seq} in {folder / 'hub.db'})" if len(text) > WHOLE else ""),
                           why="")
    return sorted(out, key=lambda one: one["seq"] or 2 ** 63)


# --- what a person reads -----------------------------------------------------------------------

def _when(at: str) -> str:
    from .protocol import local_datetime
    with contextlib.suppress(ValueError, OverflowError, OSError):
        import time
        return time.strftime("%Y-%m-%d %H:%M %z", time.localtime(float(at)))        # what is no event keeps its time as a number
    when = local_datetime(at)
    return when.strftime("%Y-%m-%d %H:%M %z") if when is not None else at


def _first(one: dict[str, Any]) -> str:
    if not one["text"]:
        return one["why"]
    return "(between others: `collab held show ID` shows it to a person at a terminal)" if one["private"] else _line(one["text"], FIRST)


def _left(profile: Any, rows: list[dict[str, Any]]) -> list[str] | None:
    """Those who wrote and are not in the session any more; None where its host did not say."""
    from .cli import _client
    from .client.hub_client import HubError
    try:
        with _client(profile) as hub:
            found = hub.participants()
    except HubError:
        return None
    people = found.get("participants") if isinstance(found, dict) else None
    if not isinstance(people, list):
        return None
    here = {p.get("id") for p in people if isinstance(p, dict)}
    return list(dict.fromkeys(one["author"] or one["author_id"] for one in rows if one["author_id"] and one["author_id"] not in here))


def _public(one: dict[str, Any], whole: bool) -> dict[str, Any]:
    out = {k: one[k] for k in ("id", "author", "author_id", "kind", "at", "about", "where", "private", "why")}
    if one["text"] and not one["private"]:
        out["text" if whole else "first_words"] = one["text"] if whole else _first(one)
    return out


def run(args: Any, profile: Any) -> int:
    from . import cli as c
    ids, whole = list(args.ids), args.action == "show"

    def refused(why: str, code: int = 1) -> int:
        if args.json:
            print(json.dumps({"state": "refused", "detail": why}))
        else:
            c.fail(why)
        return code
    if not whole and ids:
        return refused("`collab held` lists them all; `collab held show ID` shows one", 2)
    if whole and bool(ids) == bool(args.all):
        return refused("say which: `collab held show ID...`, or `--all`", 2)
    try:
        rows = gather(profile)
    except HeldRefused as exc:
        return refused(str(exc))
    except OSError as exc:
        return refused(f"what is held here could not be read ({_line(exc)})")
    if missing := [i for i in ids if i not in {one["id"] for one in rows}]:
        return refused(f"nothing by that id is held here: {', '.join(_line(i, 80) for i in missing[:10])}. `collab held` lists what is")
    chosen = [one for one in rows if one["id"] in ids] if ids else rows
    left = _left(profile, rows) if rows and not whole else None
    if args.json:
        print(json.dumps({"held": [_public(one, whole) for one in chosen], **({} if whole else {"not_in_the_session": left})}, ensure_ascii=False))
        return 0
    if not rows:
        print("nothing is held here: this machine has no list of writes that it took after the session had moved")
        return 0
    if whole:
        from .memory_cli import a_person
        person = a_person()                     # a convention against accidents and no proof, as it says there
        for one in chosen:
            print(f"{one['id']}  {one['author']}  {one['kind']}  {one['where']}  {_when(one['at'])}")
            print(one["text"] if one["text"] and (person or not one["private"]) else _first(one), end="\n\n")
        return 0
    for one in chosen if args.all else chosen[-SHOWN:]:
        print(f"{one['id']:>8}  {_when(one['at'])}  {one['author']}  {one['kind']}  {one['where']}  {_first(one)}")
    if len(chosen) > SHOWN and not args.all:
        print(c.dim(f"the last {SHOWN} of {len(chosen)}; `--all` lists every one"))
    if left:
        c.warn(f"not in the session any more: {', '.join(_line(name, 40) for name in left[:20])}" + (f" and {len(left) - 20} more" if len(left) > 20 else ""))
    print(c.dim("whether the session has them is not known here, and nothing is sent. `collab held show ID` shows the whole of one. An author who "
                "was connected as this host let go was told how much there is, and given as much of their own words as two seconds allowed: with many "
                "members that is little or nothing. Ask them all"))
    return 0


__all__ = ["add_parser", "gather", "run"]
