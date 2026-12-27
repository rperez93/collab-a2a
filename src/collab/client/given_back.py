"""A participant's own words, given back by a host that alone may have them (H6.6). They are SHOWN, and nothing sends them again.

A host started from a backup made before a handoff answers «stored» until it hears of its successor. As it lets go it sends each
connected author the messages and comments that they had written to it since, whole, over their own feed and to them alone
(`server/tell_authors.py`). Here they are kept for 30 days, and `collab again` shows them.

WHY NOTHING IS SENT AGAIN. A message has no identity that two hosts share: each numbers by itself after the cut, and the copy that the
session may have was stored without any mark that could be looked for. «Is this the same one» is a guess by its words and its place, and a
room has no more than its name across the cut either. Built on that guess, sending again said things twice, and private words in an
open room. It takes a key that a message has from its FIRST sending on. Until there is one, whoever still wants something said says it with
`collab send`, and chooses place and people as for any message.

NOBODY IS TOLD LESS than by the versions that said only a number. Whatever a former host had taken is announced once, whether it was found in
the session, was not, or nobody could be asked (`PATIENCE`); and all of it is listed. THE GUESS DECIDES ONLY THE WORDS of that line. The
session's host is asked, from the number up to which the former one knew that both have the same record, and only if it is a later host.

WHO IS BELIEVED: the host whose key was proved on the very feed that it came by, for this session and this participant. And only so
far: that these are this participant's words is that host's word, and it is shown as that.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import re
import sqlite3
import time
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable

from ..held import SAID_FROM, length, refusal
from ..protocol import DEFAULT_ROOM, MAX_MESSAGE, scrub, scrub_block

#: What the telling is signed as (`succession.sign`), and the name of its event.
EVENT = "former-host-words"
#: Words kept of all such hosts together, and how long. The host holds itself to the same (`server/tell_authors.py`).
MOST, MOST_CHARACTERS, KEEP = 1_000, 2_000_000, 30 * 86_400.0
#: One telling, in characters as it comes. One message is 96 KiB at the most, each of its characters written as two escapes.
MOST_DATA = 256 * 1024
#: Pages of 200 events that the session's host is asked for, and seconds. What was not come to by then counts as not found.
#: Measured: a record of 420,000 events was looked through to its 100,000th in 2.2 s, once.
PAGES, LOOKING = 500, 20.0
#: The words come right behind the count (`tell_authors.WITHIN`), which waits so long for them: told at once it counted them all.
WORDS_WITHIN = 6.0
#: For so long the session's host may be waited for, before the line goes out and says no more than that they may not be there. Collab 2.5 said it
#: at once. TEN SECONDS: the words take two and the count waits six for them, and a listener that finds the new host at its first tries has asked
#: it by then (every three seconds). Whoever never meets a later host, or was removed at it, was told nothing, for as long as it lasted.
PATIENCE = 10.0
#: Tellings of which a row remembers that it came with them, the first ones. A host tells once as it ends; without a bound each repeat made
#: the row longer. PAST THEM AN EVENT WRITES NOTHING: with a commit for each, a write to the outbox beside them waited up to 6.6 s of its 10.
TELLINGS = 4
#: What `collab again` shows at once: an agent's tool cuts a longer answer, and what was cut had been marked as looked at.
AT_ONCE, AT_ONCE_CHARACTERS = 50, 20_000

_ID = re.compile(r"[0-9A-Za-z_.:-]{1,128}")
_TELLING = re.compile(r"[0-9a-f]{16}")
_TABLE = ("CREATE TABLE IF NOT EXISTS former_host_words (id TEXT PRIMARY KEY, telling TEXT NOT NULL, term INTEGER NOT NULL,"
          " since INTEGER NOT NULL, kind TEXT NOT NULL, subject TEXT NOT NULL, about TEXT NOT NULL, room TEXT NOT NULL, private INTEGER NOT NULL,"
          " to_id TEXT NOT NULL, to_name TEXT NOT NULL, thread TEXT NOT NULL, said_at TEXT NOT NULL, held_s INTEGER NOT NULL, seq INTEGER NOT NULL,"
          " text TEXT NOT NULL, state TEXT NOT NULL, at REAL NOT NULL, told INTEGER NOT NULL DEFAULT 0, shown INTEGER NOT NULL DEFAULT 0)")
_COLUMNS = ("id", "telling", "term", "since", "kind", "subject", "about", "room", "private", "to_id", "to_name", "thread", "said_at", "held_s",
            "seq", "text", "state", "at", "told", "shown")

# state. heard: the session's host has not been asked. missing: they were not found there. partly: nor in as much of it as was looked through.
# there: the same words are.
#: What is to be told by now. `?`: rows that came before this and nobody could be asked about.
_DUE = "told=0 AND (state<>'heard' OR at<=?)"


# --- as they come ----------------------------------------------------------------------------------

def _time(at: Any) -> bool:
    if not isinstance(at, str) or len(at) > 40:
        return False
    with contextlib.suppress(ValueError, OverflowError):
        when = datetime.fromisoformat(at)
        return when.tzinfo is not None and abs(time.time() - when.timestamp()) < 366 * 86_400
    return False


def _whole(value: Any) -> bool:
    return type(value) is int and 0 <= value < 2 ** 63


def _row(one: Any, me: str) -> dict[str, Any] | None:
    """One of them, if it is in the form that the host sends and names this participant as its author; else None."""
    if not isinstance(one, dict) or one.get("from") != me or one.get("kind") not in ("message", "comment") or not _time(one.get("at")):
        return None
    text, seq, held = one.get("text"), one.get("seq"), one.get("held_s") or 0
    if not isinstance(text, str) or not text.strip() or len(text) > MAX_MESSAGE or not _whole(seq) or not seq or refusal(held):
        return None
    room, to_id, to, about, subject, thread = (one.get(k) or "" for k in ("room", "to_id", "to", "about", "subject", "thread"))
    if not all(isinstance(v, str) and len(v) <= 128 for v in (room, to_id, to, about, subject, thread)):
        return None
    if one["kind"] == "comment" and (subject not in ("task", "project") or not _ID.fullmatch(about)):
        return None
    return {"kind": one["kind"], "subject": subject, "about": about, "room": room, "private": int(one.get("private") is True), "to_id": to_id,
            "to_name": to, "thread": thread, "said_at": one["at"], "held_s": int(held), "seq": seq, "text": text,
            "id": "w_" + hashlib.sha256(json.dumps([one["kind"], seq, one["at"], about, room, to_id, text]).encode()).hexdigest()[:12]}


def heard(profile: Any, data: str, host: Any = None) -> int:
    """Take in one telling; how many of its rows are kept now that were not. `host`: the term, with its key, proved on this feed."""
    from .. import succession
    from .operations import Outbox
    try:
        said = json.loads(data)
    except (ValueError, RecursionError):
        return 0
    key, me = getattr(host, "key", ""), profile.participant_id
    if not isinstance(said, dict) or not {"session", "term", "to", "words", "telling", "since", "signature"} <= set(said) or not key or not me:
        return 0
    signature = said.pop("signature")
    if (said["session"] != profile.session_id or said["to"] != me or type(said["term"]) is not int or said["term"] != int(host)
            or not isinstance(said["words"], list) or not isinstance(said["telling"], str) or not _TELLING.fullmatch(said["telling"])
            or not _whole(said["since"]) or not succession.signed_by(key, EVENT, said, signature)):
        return 0
    # EACH ONCE: the same one a thousand times fits into one event.
    rows = list({row["id"]: row for one in said["words"][:MOST] if (row := _row(one, me)) is not None}.values())
    known = _tellings(profile)
    rows = [row for row in rows if row["id"] not in known or _is_news(known[row["id"]], said["telling"])]
    if not rows:
        return 0
    kept, now = 0, time.time()
    with Outbox(profile.dir)._db() as db:
        db.execute(_TABLE)
        _forget(db, now)
        count, size = db.execute("SELECT COUNT(*), COALESCE(SUM(LENGTH(text)), 0) FROM former_host_words").fetchone()
        for row in rows:
            # KNOWN FROM BEFORE: a host that was restored twice tells them twice. They came with both tellings, and neither's count has them.
            if (before := db.execute("SELECT telling FROM former_host_words WHERE id=?", (row["id"],)).fetchone()) is not None:
                if _is_news(before[0], said["telling"]):
                    db.execute("UPDATE former_host_words SET telling=telling||' '||? WHERE id=?", (said["telling"], row["id"]))
                continue
            if count >= MOST or size + len(row["text"]) > MOST_CHARACTERS:
                continue
            row.update(telling=said["telling"], term=said["term"], since=said["since"], state="heard", at=now, told=0, shown=0)
            db.execute(f"INSERT INTO former_host_words ({', '.join(_COLUMNS)}) VALUES ({', '.join('?' * len(_COLUMNS))})",
                       [row[c] for c in _COLUMNS])
            kept, count, size = kept + 1, count + 1, size + len(row["text"])
    return kept


def _is_news(tellings: str, telling: str) -> bool:
    return telling not in (of := tellings.split()) and len(of) < TELLINGS


def _tellings(profile: Any) -> dict[str, str]:
    """By row, with which tellings it came. Read without the outbox's lock."""
    path = Path(profile.dir) / "operations.db"
    if not path.exists():
        return {}
    with contextlib.closing(sqlite3.connect(f"{path.absolute().as_uri()}?mode=ro", uri=True, timeout=5)) as db:
        return dict(db.execute("SELECT id, telling FROM former_host_words")) if _there(db) else {}


# --- what is kept ----------------------------------------------------------------------------------

def _there(db: sqlite3.Connection) -> bool:
    return db.execute("SELECT 1 FROM sqlite_master WHERE name='former_host_words'").fetchone() is not None


def _forget(db: sqlite3.Connection, now: float) -> None:
    """After 30 days THEY ARE GONE, from the file too and not only from the list: private words lay there until another such host spoke."""
    db.execute("PRAGMA secure_delete=ON")
    db.execute("DELETE FROM former_host_words WHERE at<?", (now - KEEP,))


def rows(directory: Path | str) -> list[dict[str, Any]]:
    """All of them of the last 30 days, as they were said. Read-only, and makes no file."""
    path = Path(directory) / "operations.db"
    if not path.exists():
        return []
    with contextlib.closing(sqlite3.connect(f"{path.absolute().as_uri()}?mode=ro", uri=True, timeout=5)) as db:
        return [dict(zip(_COLUMNS, found)) for found in db.execute(
            f"SELECT {', '.join(_COLUMNS)} FROM former_host_words WHERE at>=? ORDER BY said_at, seq", (time.time() - KEEP,))] if _there(db) else []


def left(db: sqlite3.Connection, others: dict[str, Any], at: float, now: float) -> dict[str, Any] | None:
    """What a host's count (`former_host`) has over the words that came with it. None where that is nothing, or while they may be on their way.

    BY THE TELLING, and not by the host: one that is put back twice from one backup has the same term and key, and the words of the first time
    hid as many of the second, of which nobody was told."""
    telling = others.get("telling")
    if not telling:
        return others                                         # of a host that gives none back
    if now - at < WORDS_WITHIN:
        return None
    whole = {f"{kind}s": n for kind, n in db.execute("SELECT kind, COUNT(*) FROM former_host_words WHERE instr(telling, ?) GROUP BY kind",
                                                     (telling,))} if _there(db) else {}
    kinds = {kind: over for kind, n in others["kinds"].items() if (over := n - whole.get(kind, 0)) > 0}
    return {**others, "kinds": kinds} if kinds else None


def untold(db: sqlite3.Connection) -> dict[str, Any] | None:
    """What its author has not been told of, for one line: numbers and two times. `there`: how many of them are in the session by their words."""
    cut = time.time() - PATIENCE
    found = db.execute("SELECT MAX(rowid), SUM(kind='message'), SUM(kind='comment'), SUM(state='there'), MIN(said_at), MAX(said_at)"
                       f" FROM former_host_words WHERE {_DUE}", (cut,)).fetchone() if _there(db) else (None,)
    return None if found[0] is None else {"upto": f"{found[0]}_{cut!r}", "messages": found[1], "comments": found[2], "there": found[3],
                                          "first": found[4], "last": found[5]}


def told(db: sqlite3.Connection, upto: str) -> None:
    """What `untold` named, and nothing that has become due since: the line may take a minute to arrive."""
    row, _, cut = upto.partition("_")
    db.execute(f"UPDATE former_host_words SET told=1 WHERE rowid<=? AND {_DUE}", (int(row), float(cut)))


def waiting(db: sqlite3.Connection) -> int:
    """For `collab status`: how many nobody has looked at yet."""
    return db.execute("SELECT COUNT(*) FROM former_host_words WHERE shown=0 AND at>=?",
                      (time.time() - KEEP,)).fetchone()[0] if _there(db) else 0


def looked_at(profile: Any, found: Iterable[dict[str, Any]]) -> None:
    from .operations import Outbox
    with Outbox(profile.dir)._db() as db:
        _forget(db, time.time())
        db.executemany("UPDATE former_host_words SET shown=1 WHERE id=?", [(row["id"],) for row in found])


def clock(at: str) -> str:
    return datetime.fromisoformat(at).astimezone().strftime("%Y-%m-%d %H:%M")


#: 2.5.0'S OWN SENTENCE, in the line and at the head of the list. An agent that has the line alone had been asked to say again what was there.
LOOK_FIRST = "Look at the conversation and the board first: what did arrive would be there twice"
ASK_FIRST = "An agent shows its person that list, and says again only what they tell it to"


def describe(found: dict[str, Any]) -> str:
    """The one line about them. Every word is ours, with numbers and two times put in."""
    what = " and ".join(f"{n} {kind if n > 1 else kind[:-1]}" for kind in ("messages", "comments") if (n := found[kind]))
    many, there = found["messages"] + found["comments"], found["there"]
    where = (f" The same words by you are in the session{'' if there == many == 1 else f' for all {many}' if there == many else f' for {there} of them'}, "
             "which may be these or others." if there else "")
    return (f"Collab request: {what} that a former host of this session names as yours, taken between {clock(found['first'])} and "
            f"{clock(found['last'])}, may not be in the session: it had lost the session to another host by then. That they are yours is its word.{where} "
            f"Nothing was sent again, and collab sends none of them. {LOOK_FIRST}. `collab again` shows them whole. {ASK_FIRST}")


# --- what the session has --------------------------------------------------------------------------

def _found(ours: list[dict[str, Any]], hub: Any, me: str) -> tuple[set[str], bool]:
    """The ids of those whose words this participant has in the session too, in the same place AND THREAD, ONE FOR ONE: who wrote «yes» twice,
    where the session has one of them, has one found. It serves only what this participant may read there now. And whether all of it was
    looked through."""
    there: Counter[tuple[str, ...]] = Counter()
    after, through, until, whole = min(row["since"] for row in ours), None, time.monotonic() + LOOKING, False
    from .hub_client import HubError
    for _ in range(PAGES):
        page = hub.replay_page(after, through=through)
        events, cursor, top = (page.get(k) for k in ("events", "cursor", "through")) if isinstance(page, dict) else (None,) * 3
        if not isinstance(events, list) or type(cursor) is not int or type(top) is not int:
            raise HubError("the session's host did not say what it has")
        through = top if through is None else through
        for event in events:
            if not isinstance(event, dict) or event.get("fromId") != me:
                continue
            body, text = event.get("body") if isinstance(event.get("body"), dict) else {}, str(event.get("text") or "")
            if event.get("kind") == "chat":
                there["message", str(event.get("room") or ""), str(event.get("toId") or ""), str(event.get("thread") or ""), text] += 1
            elif body.get("action") == "comment":
                there["comment", str(event.get("kind")), str(body.get("id") or ""), text] += 1
        if whole := cursor <= after or cursor >= through:
            break
        if time.monotonic() > until:
            break
        after = cursor
    found = set()
    for row in ours:
        same = (("comment", row["subject"], row["about"], row["text"]) if row["kind"] == "comment"
                else ("message", row["room"], row["to_id"], row["thread"], row["text"]))
        if there[same] > 0:
            there[same] -= 1
            found.add(row["id"])
    return found, whole


def ask(profile: Any, hub: Any) -> int:
    """Ask the session's host about those of which it has not been asked, and note it. How many it was asked about.

    ONLY A LATER HOST THAN THE ONE THAT GAVE THEM, by the term that whoever answers here has PROVED: started once more, the former host serves
    until it hears of its successor. It has them all, they counted as being in the session, and nobody was told. Looked at before and after:
    the host may change in the middle."""
    from .operations import Outbox
    hub.check_host(force=True)
    term = hub.served_by
    ours = [row for row in rows(profile.dir) if row["state"] == "heard" and row["term"] < int(term or 0)]
    if not ours:
        return 0
    found, whole = _found(ours, hub, profile.participant_id)
    hub.check_host(force=True)
    if hub.served_by != term:
        return 0                                              # as if it had not been asked; it is at the next look
    with Outbox(profile.dir)._db() as db:
        db.executemany("UPDATE former_host_words SET state=? WHERE id=? AND state='heard'",
                       [("there" if row["id"] in found else "missing" if whole else "partly", row["id"]) for row in ours])
    return len(ours)


def due(profile: Any) -> bool:
    """Is there anything to ask the session's host about, and is a later one known than the host that gave it?"""
    from . import host_term
    path = Path(profile.dir) / "operations.db"
    if not path.exists():
        return False
    # THE TERM ALONE: the listener asks this at every look at its outbox, and the words are up to 2,000,000 characters.
    with contextlib.closing(sqlite3.connect(f"{path.absolute().as_uri()}?mode=ro", uri=True, timeout=5)) as db:
        of, first = db.execute("SELECT MIN(CASE WHEN state='heard' THEN term END), MIN(at) FROM former_host_words").fetchone() if _there(db) else (
            None, None)
    if first is not None and first < time.time() - KEEP:
        looked_at(profile, ())                                # the listener's look at its outbox is where their 30 days end
    return of is not None and int(host_term.known(profile.dir)) > of


# --- what a person or an agent reads ---------------------------------------------------------------

STATES = {"heard": "the session has not been asked", "missing": "not found in the session",
          "partly": "not found in the part of the session that was looked through", "there": "the same words are in the session"}

HEAD = ("Given back by a former host of this session, which took them after it may have lost the session. That they are yours is that host's "
        f"word. Collab sends none of them again. {LOOK_FIRST}. What is missing and still wanted, say again with `collab send`, to whom and where "
        f"you choose. {ASK_FIRST}.")


def some_of(kept: list[dict[str, Any]], every: bool = False) -> list[dict[str, Any]]:
    """What is shown at once: those that nobody has looked at first, the oldest first; and where all were looked at, the last ones."""
    if every:
        return kept
    unseen, out, size = [row for row in kept if not row["shown"]], [], 0
    for row in unseen or reversed(kept):
        size += len(row["text"])
        if out and (len(out) == AT_ONCE or size > AT_ONCE_CHARACTERS):
            break
        out.append(row)
    return out if unseen else out[::-1]


def shown(found: Iterable[dict[str, Any]]) -> list[str]:
    """Each whole, cleaned for a terminal."""
    out = []
    for row in found:
        room = f"#{row['room'] or DEFAULT_ROOM}"
        where = (f"on {row['subject']} {row['about']}" if row["kind"] == "comment"
                 else f"to {row['to_name'] or 'somebody'} alone ({row['to_id'] or 'no id: whoever had that name'})" if row["to_id"] or row["to_name"]
                 else f"in the private room {room}" if row["private"] else f"in {room}")
        said = [f"{row['id']}  {row['kind']} {where}", *([f"in thread {row['thread']}"] if row["thread"] else []), f"taken {clock(row['said_at'])}"
                + (f" after it had waited {length(row['held_s'])} on your machine" if row["held_s"] >= SAID_FROM else ""), STATES.get(row["state"], "")]
        out += [scrub("  ".join(said)), scrub_block(row["text"]), ""]
    return out


__all__ = ["EVENT", "HEAD", "MOST_DATA", "ask", "due", "heard", "left", "looked_at", "rows", "shown", "some_of"]
