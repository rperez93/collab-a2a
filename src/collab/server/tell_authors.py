"""Tell the machines of those whose requests a restored host had recorded, as it lets go (H6.6, `server/held_here.py`).

OVER THE FEEDS THAT ARE OPEN, as an event of a name of its own with no number, in no history: a listener that does not know it
passes over it, as those of the released versions do. Each member hears only of its OWN requests, by their ids and nothing
else: no words, no kind, no name of anybody. And how many messages, tasks, comments, files and projects of its own there are besides,
which are in no member's outbox, with the times of the first and the last (`others`, in the first event alone). No new route, and nothing goes to the host that has the session now.

THEN WHAT IT HAD SAID ITSELF, whole, messages and comments, in events of another name (`pieces`, `client/given_back.py`): its own, and to
nobody else. ONLY WHEN EVERYBODY HAS HEARD THE FIRST, and in turns, an event for each. Member by member in the same two seconds, 24 of a
hundred were told and 76 heard nothing at all, where 2.5.0 had told all hundred. Both events of one end name the same `telling`, by which
the member's machine does not count twice what came with its words.

SIGNED with this host's signing key, over the session, the term it served under, whom it is for and the ids. A member believes
it for requests that it had recorded with this host in this term, and for no others (`client/former_host.py`).

NEVER IN THE WAY OF THE END. It runs behind the list, on the same thread, in what is left of the same five seconds
(`held_here.WITHIN`), and has a limit of its own besides (`WITHIN`). Whoever is not connected then is not told, nor is anybody
by a host that hears of its successor at its start and serves nobody.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
import secrets
import sqlite3
import time
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator
from urllib.parse import quote

logger = logging.getLogger("collab.hub")

#: The event with somebody's own words, and what it is signed as (`client/given_back.EVENT`).
EVENT = "former-host-words"

#: Ids in one telling (`client/former_host.MOST`): the 201st is in a second one. And tellings to one member, of whose feed the
#: queue holds 256: past 2,000 requests, 83 minutes of the 24 that the hub takes from one member in a minute, the rest are in the
#: list alone, and the log says so.
AT_A_TIME, PIECES = 200, 10
#: The whole of it: putting it into the feeds, and waiting for the feeds to have taken it.
WITHIN = 2.0
#: The last of it, in which no more words are put and the feeds take what they have.
TAKEN_IN = 0.4

#: What is counted, by the kind of its event. MESSAGES AND COMMENTS ONE BY ONE; of the rest how many different ones, since one claim
#: of a task is up to three events. EACH KIND BY WHAT WAS DONE, for the name on an event is not always its author's:
#: - a FILE only as it is shared. The hub writes «received» under the name of whoever FETCHED it, and they were told of a file
#:   that they had written.
#: - a COMMENT is an event of the task or the project it is on, and is none of those.
#: - a TASK and a PROJECT by every other act: proposing, claiming, reporting, checking one, a pull request on it. Each is what this member
#:   did, on a task of anybody's, and a claim that did not come over is worth a look at the board. So these are said as «changed», and
#:   not as «wrote» (`operations.describe_untold`).
#: - a MESSAGE always. One is not typed by whoever it names: the session's standing goal, that goes to each who joins, in the host's name.
#:   It has no mark of its own, and only the host's own person can read one too many for it.
COUNTED = {"chat": "messages", "task": "tasks", "file": "files", "project": "projects"}


def counted_as(kind: str, verb: str) -> str:
    """The kind it is counted under, or ""."""
    if kind in ("task", "project") and verb == "comment":
        return "comments"
    return "" if kind == "file" and verb != "shared" else COUNTED.get(kind, "")


#: The highest count that is said (`client/former_host.COUNT`), which nobody comes near: a host takes a few hundred a minute.
COUNT = 100_000

_ID = re.compile(r"op_[0-9a-f]{32}")


def others(rows: Iterable[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """By member: how many of each kind it wrote that no outbox knows of, and between which times. Numbers alone."""
    from ..protocol import local_datetime
    found: dict[str, dict[str, Any]] = {}
    for row in rows:
        kind, at = counted_as(row.get("kind") or "", getattr(row, "verb", "")), row.get("at")
        when = local_datetime(at) if isinstance(at, str) else None      # an event keeps its time as text
        at = when.timestamp() if when is not None else at
        if not kind or not row.get("author_id") or not isinstance(at, (int, float)):
            continue
        said = found.setdefault(row["author_id"], {"kinds": {}, "first": at, "last": at})
        said["kinds"].setdefault(kind, set()).add(row.get("seq") if kind in ("messages", "comments") else row.get("id"))
        said["first"], said["last"] = min(said["first"], at), max(said["last"], at)
    return {who: {"kinds": {kind: min(len(which), COUNT) for kind, which in said["kinds"].items()},
                  "first": int(said["first"]), "last": int(said["last"])} for who, said in found.items()}


#: Words given back to one member: their number, their characters, and how much goes into one event. PAST THEM they are in the count
#: and in the list (`collab held`): the feeds have two seconds.
WORDS, CHARACTERS, IN_ONE = 1_000, 2_000_000, 128 * 1024
#: One record of the file, in characters: the hub takes 96 KiB of a message at the most.
RECORD = 262_144


def reading(database: Path | str) -> sqlite3.Connection:
    """Read-only. One connection for all of it, by whichever thread has the turn; never two at once."""
    return sqlite3.connect(f"file:{quote(str(database))}?mode=ro", uri=True, timeout=1, check_same_thread=False)


def by_author(rows: Iterable[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """The messages and comments of each, in ONE pass: for each member all of them were gone through again."""
    found: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        if row.get("author_id") and counted_as(row.get("kind") or "", getattr(row, "verb", "")) in ("messages", "comments"):
            found.setdefault(row["author_id"], []).append(row)
    return found


def pieces(db: sqlite3.Connection, rows: Iterable[dict[str, Any]], member: str, rooms: Iterable[str] = ()) -> Iterator[list[dict[str, Any]]]:
    """What `member` had said in these rows of theirs, whole, a list for each event, each read as it is asked for. THE FILE IS ASKED and not
    the row: whoever wrote an event is in it twice, beside its text and in it, and where the two do not agree it is given to nobody. Its own
    machine looks again. `rooms`: the private ones."""
    out: list[dict[str, Any]] = []
    room, left, size = 0, CHARACTERS, 0
    for row in rows:
        found = db.execute("SELECT kind, sender_id, ts, payload FROM events WHERE seq=? AND length(payload)<=?", (row["seq"], RECORD)).fetchone()
        try:
            event = json.loads(found[3])
            body = event.get("body") or {}
            if row.get("author_id") != member or found[1] != member or event.get("fromId") != member or not event.get("text"):
                continue
            one = {"kind": "message" if found[0] == "chat" else "comment", "from": member, "seq": row["seq"], "at": found[2],
                   "text": event["text"], "room": event.get("room") or "", "to_id": event.get("toId") or "", "to": event.get("to") or "",
                   "thread": event.get("thread") or "", "held_s": event.get("held_s") or 0, "private": event.get("room") in rooms}
            if one["kind"] == "comment":
                one.update(subject=found[0], about=body.get("id") or "")
            long = len(json.dumps(one))
        except (TypeError, ValueError, AttributeError, RecursionError):
            continue
        left -= len(one["text"])
        if size == WORDS or left < 0:
            break
        if out and room + long > IN_ONE:
            yield out
            out, room = [], 0
        out.append(one)
        room, size = room + long + 2, size + 1
    if out:
        yield out


def install(app: Any, hub: Any, store: Any, session_id: str) -> Callable[..., None]:
    """`tell(rows, since)`, for the thread that has written the list. It never raises. `since`: the number of the last event of which this
    host knew that the session has it. Both hosts number by themselves from there on, so whoever looks for these words at the session has
    to begin there, and not at the number that they had here."""
    of: dict[str, Any] = {}

    @app.on_event("startup")
    async def _loop() -> None:
        of["loop"] = asyncio.get_running_loop()

    def tell(rows: Iterable[dict[str, Any]], since: int = 0) -> None:
        try:
            _tell(rows, since)
        except Exception as exc:                              # noqa: BLE001 – the host ends all the same
            logger.warning("those whose requests this host had recorded could not be told: %s", type(exc).__name__)

    def _tell(rows: Iterable[dict[str, Any]], since: int) -> None:
        from .. import succession
        until, loop, rows = time.monotonic() + WITHIN, of.get("loop"), list(rows)
        besides = others(rows)
        theirs: dict[str, dict[str, None]] = {who: {} for who in besides}
        for row in rows:
            if isinstance(row.get("id"), str) and _ID.fullmatch(row["id"]) and row.get("author_id"):
                theirs.setdefault(row["author_id"], {})[row["id"]] = None
        directory = Path(store.path).parent
        if not theirs or loop is None or not (directory / succession.FILE).exists():
            return                                      # a key made now would be nobody's
        private, _ = succession.host_key(directory)

        if over := sum(max(0, len(ids) - AT_A_TIME * PIECES) for ids in theirs.values()):
            logger.warning("%d request(s) are in the list and are told to nobody: more than %d by one member", over, AT_A_TIME * PIECES)

        telling = secrets.token_hex(8)

        async def put() -> int:
            told = 0
            for member, ids in theirs.items():
                ids, heard = list(ids), False
                for at in range(0, max(1, min(len(ids), AT_A_TIME * PIECES)), AT_A_TIME):
                    said = {"session": session_id, "term": int(store.term), "to": member, "ids": ids[at:at + AT_A_TIME]}
                    if at == 0 and member in besides:
                        said.update(others=besides[member], telling=telling)
                    heard |= await hub.ask(member, {**said, "signature": succession.sign(private, "former-host", said)}, event="former-host")
                told += heard
            # ONLY NOW THE WORDS, and never at the price of the above.
            try:
                await give_back()
            except Exception as exc:                          # noqa: BLE001 – how many there were has been told
                logger.warning("the words of those who wrote could not be given back: %s", type(exc).__name__)
            # TAKEN BY THE FEEDS before the server is told to stop, which ends them.
            while hub.waiting(theirs) and time.monotonic() < until:
                await asyncio.sleep(0.02)
            await asyncio.sleep(0.05)
            return told

        async def give_back() -> None:
            wrote = {member: of_theirs for member, of_theirs in by_author(rows).items() if hub.hears(member)} if any(
                "seq" in row for row in rows) else {}
            if not wrote:
                return
            with contextlib.closing(reading(store.path)) as db:
                rooms = {row[0] for row in db.execute("SELECT name FROM rooms WHERE private = 1")}
                turns = {member: pieces(db, of_theirs, member, rooms) for member, of_theirs in wrote.items()}
                while turns:
                    for member in list(turns):
                        if time.monotonic() > until - TAKEN_IN:
                            logger.warning("%d of %d member(s) were not given back all their words in time; `collab held` has them",
                                           len(turns), len(wrote))
                            return
                        if (some := await asyncio.to_thread(next, turns[member], None)) is None:
                            del turns[member]
                            continue
                        said = {"session": session_id, "term": int(store.term), "to": member, "words": some, "telling": telling, "since": since}
                        await hub.ask(member, {**said, "signature": await asyncio.to_thread(succession.sign, private, EVENT, said)}, event=EVENT)
        going = asyncio.run_coroutine_threadsafe(put(), loop)
        try:
            told = going.result(max(0.0, until - time.monotonic()) + 0.2)
        except BaseException:
            going.cancel()
            raise
        logger.warning("this host had taken what %d member(s) wrote after it may have lost the session; %d of them heard so on "
                       "their feed", len(theirs), told)
    return tell


__all__ = ["AT_A_TIME", "COUNT", "COUNTED", "PIECES", "WITHIN", "by_author", "install", "others", "pieces", "reading"]
