"""Excerpts that members gave each other: the one table that holds their words, and who may read it (S2.8).

THE WORDS ARE HERE AND NOWHERE ELSE. The event that tells a reader of one says its id, its size and who gave it. An event is
in the log for good, in each reader's inbox, in what a summary reads and in what is exported; words in it could not be
taken back. So they leave by one route, asked each time, and «taken back» is one row emptied.

NOT AN OPERATION, for the same reason: an operation's body lies in its sender's outbox and in the log.

WHO READS: its author, and the members it was given to by id, or those of one PRIVATE room as they read that room's messages
– whoever came later reads what came after. Asked at each reading, so that one who is removed has lost it at once. An open
room is everybody and is refused.

A STANDBY'S COPY AND A HANDOFF take the database whole, so both hold this table and the same rules answer from it.
"""
from __future__ import annotations

import contextlib
import json
import re
import sqlite3
import time
from typing import Any

from fastapi import HTTPException, Request, Response

from ..excerpt import ID, MAX_READERS, refused, sha256
from ..protocol import KIND_EXCERPT, Envelope

SCHEMA = """
CREATE TABLE IF NOT EXISTS excerpts (
    id TEXT PRIMARY KEY, author_id TEXT NOT NULL, room TEXT NOT NULL DEFAULT '', readers TEXT NOT NULL DEFAULT '[]',
    about TEXT NOT NULL DEFAULT '', words TEXT NOT NULL, sha256 TEXT NOT NULL, characters INTEGER NOT NULL,
    given_at REAL NOT NULL, seq INTEGER NOT NULL DEFAULT 0, taken_back_at REAL);
CREATE INDEX IF NOT EXISTS excerpts_by_author ON excerpts (author_id, given_at);
"""

#: Excerpts one member may have standing, and a session may hold in all: 1.6 MB of one member's words, 16 MB of everybody's.
MAX_EACH = 200
MAX_ALL = 2_000

#: How many one list names, and how many that one member took back are remembered: the newest.
LISTED, REMEMBERED = 500, 200

#: What one member may give and take back in a minute, together. A person gives a few an hour.
A_MINUTE = 30

_ABOUT = re.compile(r"[A-Za-z]{1,3}_[0-9A-Za-z_-]{1,64}")


class Refused(HTTPException):
    """A sentence for a person, and a `code`. NEVER A WORD OF THE EXCERPT: this is sent back, and may be logged."""

    def __init__(self, status: int, code: str, detail: str) -> None:
        super().__init__(status_code=status, detail=detail)
        self.code = code


def _active(db: sqlite3.Connection, participant: str) -> bool:
    return db.execute("SELECT 1 FROM participants WHERE id=? AND revoked=0", (participant,)).fetchone() is not None


def _since(db: sqlite3.Connection, room: str, participant: str) -> int | None:
    row = db.execute("SELECT since_seq FROM room_members m JOIN rooms r ON r.name=m.room WHERE m.room=? AND r.private=1"
                     " AND m.participant_id=?", (room, participant)).fetchone()
    return int(row[0]) if row is not None else None


def asked(body: Any) -> dict[str, Any]:
    """The request held to its shape and its words to the checks. Raises `Refused`."""
    if not isinstance(body, dict) or set(body) - {"id", "words", "to", "room", "members", "about"}:
        raise Refused(400, "invalid", "an excerpt has an id, its words, and members or one private room")
    words, to, room, about = body.get("words"), body.get("to") or [], body.get("room") or "", body.get("about") or ""
    if not isinstance(words, str) or not isinstance(body.get("id"), str) or not ID.fullmatch(body["id"]):
        raise Refused(400, "invalid", "an excerpt needs its id and its words")
    if not isinstance(room, str) or not isinstance(about, str) or not isinstance(to, list) or not all(isinstance(one, str) for one in to):
        raise Refused(400, "invalid", "say whom by participant id, or one private room by its name")
    if bool(to) == bool(room):
        raise Refused(400, "audience", "name the members who may read it, or one private room: one of the two")
    members = body.get("members")
    if room and not (isinstance(members, list) and members and all(isinstance(one, str) for one in members)):
        raise Refused(400, "audience", "with a room, say who is in it, by id, as its author was shown")
    if len(to) > MAX_READERS:
        raise Refused(400, "audience", f"an excerpt names at most {MAX_READERS} members: make a private room for more")
    if about and not _ABOUT.fullmatch(about):
        raise Refused(400, "invalid", "--about takes the id of a task or a goal")
    if found := refused(words):
        raise Refused(422, "refused_words", "nothing was stored. " + "; ".join(one.said() for one in found))
    return {"id": body["id"], "words": words, "to": sorted(set(to)), "room": room, "members": set(members) if room else set(), "about": about}


def _check(db: sqlite3.Connection, author: str, ask: dict[str, Any]) -> None:
    if not _active(db, author):
        raise Refused(403, "removed", "only a member of the session gives an excerpt")
    if ask["room"]:
        if _since(db, ask["room"], author) is None:
            # THE SAME ANSWER for an open room, for one that is not there and for a private one this member is not in.
            raise Refused(404, "no_private_room", "you are in no private room of that name. An open room is everybody, and an excerpt is never for everybody")
        # AS IT WAS SHOWN. Anybody in the room may let somebody in, also between the look and this.
        inside = {r[0] for r in db.execute("SELECT m.participant_id FROM room_members m JOIN participants p ON p.id=m.participant_id"
                                           " WHERE m.room=? AND p.revoked=0", (ask["room"],))} - {author}
        if inside != ask["members"] - {author}:
            raise Refused(409, "room_changed", "somebody came into that room or left it since you were shown who is in it: look again")
    for one in ask["to"]:
        if one == author or not _active(db, one):
            raise Refused(404, "no_member", "each reader is another member who is in the session now")
    if about := ask["about"]:
        task = db.execute("SELECT t.room, r.private FROM tasks t LEFT JOIN rooms r ON r.name=t.room WHERE t.id=?", (about,)).fetchone()
        private = task["room"] if task is not None and task["private"] else ""
        if private and _since(db, private, author) is None or task is None and db.execute(
                "SELECT 1 FROM goals WHERE goal_id=?", (about,)).fetchone() is None:
            raise Refused(404, "no_subject", "there is no task or goal of that id that you may read")
        # NEVER WIDER THAN WHERE THE SUBJECT LIVES. A goal is in no room, and narrows nothing.
        if private and ask["room"] != private and (ask["room"] or any(_since(db, private, one) is None for one in ask["to"])):
            raise Refused(403, "too_wide", "that task is in a private room, and not everybody you name is in it")
    own = db.execute("SELECT COUNT(*) FROM excerpts WHERE author_id=? AND taken_back_at IS NULL", (author,)).fetchone()[0]
    every = db.execute("SELECT COUNT(*) FROM excerpts WHERE taken_back_at IS NULL").fetchone()[0]
    if own >= MAX_EACH or every >= MAX_ALL:
        raise Refused(409, "full", f"no more excerpts are kept ({MAX_EACH} of one member, {MAX_ALL} in a session): take one back first")


def _event(row: Any, author: str, action: str, to: tuple[str, str] | None) -> Envelope:
    body = {"action": action, "id": row["id"], "characters": row["characters"], **({"about": row["about"]} if row["about"] else {})}
    return Envelope(kind=KIND_EXCERPT, sender=author, sender_id=row["author_id"], body=body, text="",
                    room=None if to else row["room"], to=to[1] if to else None, to_id=to[0] if to else "")


def _tell(store: Any, row: Any, author: str, action: str) -> list[Envelope]:
    """The events that are still owed about this row, written. ASKED OF THE LOG and not remembered: a hub that ended between two
    readers tells the others as the same request comes again."""
    with store._lock:
        named = [(one, p["name"]) for one in json.loads(row["readers"])
                 if (p := store._db.execute("SELECT name FROM participants WHERE id=? AND revoked=0", (one,)).fetchone()) is not None]
        done = {(r["recipient_id"] or "") for r in store._db.execute(
            "SELECT recipient_id, payload FROM events WHERE seq>=? AND kind=? AND sender_id=?", (row["seq"], KIND_EXCERPT, row["author_id"]))
            if (b := json.loads(r["payload"]).get("body") or {}).get("id") == row["id"] and b.get("action") == action}
    owed = [None] if row["room"] and "" not in done else [one for one in named if one[0] not in done]
    return [store._append_keyed(_event(row, author, action, one))[0] for one in owed]


def give(store: Any, author: Any, body: Any) -> tuple[dict[str, Any], list[Envelope]]:
    """Store it and write its events. The same id with the same words and readers is the same excerpt; with others it is refused."""
    ask = asked(body)
    with store._lock:
        db = store._db
        db.execute("BEGIN IMMEDIATE")
        try:
            row = db.execute("SELECT * FROM excerpts WHERE id=?", (ask["id"],)).fetchone()
            if row is not None and (row["author_id"], row["sha256"], row["room"], json.loads(row["readers"]), row["about"], row["taken_back_at"]) != (
                    author.id, sha256(ask["words"]), ask["room"], ask["to"], ask["about"], None):
                raise Refused(409, "taken_id", "that id is another excerpt's, or was taken back: share it anew")
            if row is None:
                _check(db, author.id, ask)
                top = db.execute("SELECT COALESCE(MAX(seq), 0) FROM events").fetchone()[0]
                db.execute("INSERT INTO excerpts (id, author_id, room, readers, about, words, sha256, characters, given_at, seq)"
                           " VALUES (?,?,?,?,?,?,?,?,?,?)", (ask["id"], author.id, ask["room"], json.dumps(ask["to"]), ask["about"], ask["words"],
                                                             sha256(ask["words"]), len(ask["words"]), time.time(), top + 1))
                row = db.execute("SELECT * FROM excerpts WHERE id=?", (ask["id"],)).fetchone()
            db.commit()
        except BaseException:
            db.rollback()
            raise
    return _said(row), _tell(store, row, author.name, "given")


def _said(row: Any) -> dict[str, Any]:
    return {k: row[k] for k in ("id", "author_id", "room", "about", "sha256", "characters", "given_at", "taken_back_at")} | {"readers": json.loads(row["readers"])}


def _may_read(db: sqlite3.Connection, row: Any, viewer: str) -> bool:
    if viewer == row["author_id"]:
        return True
    if row["room"]:
        since = _since(db, row["room"], viewer)
        return since is not None and since < row["seq"]
    return viewer in json.loads(row["readers"])


def read(store: Any, viewer: str, excerpt: str) -> dict[str, Any]:
    """The words, for whoever may read them now. ONE ANSWER for one that is not there and one that is not theirs."""
    with store._lock:
        row = store._db.execute("SELECT * FROM excerpts WHERE id=?", (excerpt,)).fetchone() if ID.fullmatch(excerpt) else None
        if row is None or not _active(store._db, viewer) or not _may_read(store._db, row, viewer):
            raise Refused(404, "no_excerpt", "there is no excerpt of that id for you")
        if row["taken_back_at"] is not None:
            raise Refused(410, "taken_back", "its author took it back")
        return {**_said(row), "words": row["words"]}


def listed(store: Any, viewer: str) -> list[dict[str, Any]]:
    """Those this member gave or may read, those that stand first and then the newest, without their words.

    ASKED FOR THIS VIEWER. The newest of everybody's were read and then looked through: a member who gave and took back a
    few thousand pushed another's own out of that one's list."""
    with store._lock:
        rows = store._db.execute(
            "SELECT * FROM excerpts x WHERE author_id=? OR EXISTS (SELECT 1 FROM json_each(x.readers) WHERE value=?)"
            " OR EXISTS (SELECT 1 FROM room_members m WHERE m.room=x.room AND m.participant_id=? AND m.since_seq<x.seq)"
            " ORDER BY taken_back_at IS NOT NULL, given_at DESC, id LIMIT ?", (viewer, viewer, viewer, LISTED)).fetchall()
        return [_said(r) for r in rows if _may_read(store._db, r, viewer)]


def _empty(db: sqlite3.Connection, which: str, value: str) -> None:
    """The words and their digest, by which a short text could be guessed. OVERWRITTEN AS THEY GO: the store runs with
    `secure_delete=FAST`, which leaves the pages that a long text had beside its row, and its tail stood in the file."""
    db.execute("PRAGMA secure_delete=ON")
    try:
        db.execute(f"UPDATE excerpts SET words='', sha256='', taken_back_at=COALESCE(taken_back_at, ?) WHERE {which}", (time.time(), value))
    finally:
        db.execute("PRAGMA secure_delete=FAST")


def _off_the_disk(db: sqlite3.Connection) -> None:
    """And out of the write-ahead log, which keeps them until it is begun anew. BEST EFFORT, in milliseconds: somebody who is
    reading the file at that moment holds it up, and then it goes with the next checkpoint."""
    with contextlib.suppress(sqlite3.Error):
        db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()


def left(store: Any, participant: str) -> list[Envelope]:
    """A member was removed: what they gave is taken back, and their readers are told.

    THEY CANNOT DO IT THEMSELVES ANY MORE, and as somebody else nobody could: joined again they have another id, and whoever
    hosts is not its author. Left standing, it was served for good and counted towards the session's number for good. As a
    member's shared skills go, for the same reason. Whoever wants it to stay asks them before."""
    with store._lock:
        db = store._db
        author = db.execute("SELECT name FROM participants WHERE id=?", (participant,)).fetchone()
        rows = db.execute("SELECT id FROM excerpts WHERE author_id=? AND taken_back_at IS NULL", (participant,)).fetchall()
        if author is None or not rows:
            return []
        db.execute("BEGIN IMMEDIATE")
        try:
            _empty(db, "author_id=?", participant)
            db.commit()
        except BaseException:
            db.rollback()
            raise
        _off_the_disk(db)
        rows = [db.execute("SELECT * FROM excerpts WHERE id=?", (r["id"],)).fetchone() for r in rows]
    return [event for row in rows for event in _tell(store, row, author["name"], "taken back")]


def take_back(store: Any, author: Any, excerpt: str) -> tuple[dict[str, Any], list[Envelope]]:
    """The words go; who gave what to whom, and when, stays, as the event that told of it does. Again is the same answer.

    TOLD to those who may read it at this moment: whoever was removed since is told nothing."""
    with store._lock:
        db = store._db
        db.execute("BEGIN IMMEDIATE")
        try:
            row = db.execute("SELECT * FROM excerpts WHERE id=? AND author_id=?", (excerpt, author.id)).fetchone()
            if row is None:
                raise Refused(404, "no_excerpt", "there is no excerpt of that id that you gave")
            _empty(db, "id=?", excerpt)
            row = db.execute("SELECT * FROM excerpts WHERE id=?", (excerpt,)).fetchone()
            db.execute("DELETE FROM excerpts WHERE author_id=? AND id!=? AND taken_back_at IS NOT NULL AND id NOT IN (SELECT id FROM excerpts"
                       " WHERE author_id=? AND taken_back_at IS NOT NULL ORDER BY taken_back_at DESC LIMIT ?)", (author.id, excerpt, author.id, REMEMBERED))
            db.commit()
        except BaseException:
            db.rollback()
            raise
        _off_the_disk(db)
        if row["room"] and _since(db, row["room"], author.id) is None:
            return _said(row), []               # its author has left that room, and speaks in it no more
    return _said(row), _tell(store, row, author.name, "taken back")


def install(app: Any, hub: Any, store: Any, require: Any) -> None:
    """The four routes. The events are written and delivered under the hub's own lock for them, as every other is: a later one
    must reach nobody first."""
    import asyncio

    from ..excerpt import MAX_BYTES
    from ..protocol import EXT_PREFIX
    from .operations import read_body

    async def told(change: Any, *args: Any) -> dict[str, Any]:
        async with hub._publish_lock:
            said, events = await asyncio.to_thread(change, store, *args)
            for event in events:
                await hub._deliver(event)
        return {"excerpt": said}

    from .auth import RateLimiter
    acts = RateLimiter(limit=A_MINUTE, window=60)

    def in_time(user: Any) -> None:
        if not acts.allow(user.id):
            raise HTTPException(status_code=429, detail=f"at most {A_MINUTE} excerpts are given and taken back in a minute",
                                headers={"Retry-After": str(acts.retry_after(user.id) or 60)})

    @app.post(f"{EXT_PREFIX}/excerpts", tags=["collab"])
    async def give_excerpt(request: Request) -> dict[str, Any]:
        user = require(request)
        in_time(user)
        # SIX BYTES OF JSON for a character at most, and the readers' ids beside them.
        return await told(give, user, await read_body(request, limit=6 * MAX_BYTES + 8 * 1024))

    @app.get(f"{EXT_PREFIX}/excerpts", tags=["collab"])
    async def list_excerpts(request: Request) -> dict[str, Any]:
        user = require(request)
        return {"excerpts": await asyncio.to_thread(listed, store, user.id)}

    @app.get(f"{EXT_PREFIX}/excerpts/{{excerpt_id}}", tags=["collab"])
    async def read_excerpt(request: Request, response: Response, excerpt_id: str) -> dict[str, Any]:
        user = require(request)
        response.headers["Cache-Control"] = "no-store"
        return {"excerpt": await asyncio.to_thread(read, store, user.id, excerpt_id)}

    @app.delete(f"{EXT_PREFIX}/excerpts/{{excerpt_id}}", tags=["collab"])
    async def take_excerpt_back(request: Request, excerpt_id: str) -> dict[str, Any]:
        user = require(request)
        in_time(user)
        return await told(take_back, user, excerpt_id)


__all__ = ["MAX_ALL", "MAX_EACH", "Refused", "SCHEMA", "give", "install", "left", "listed", "read", "take_back"]
