"""A debate in a chat thread becomes a dispute the tie-breaker can decide (R3.5, the hub half).

`goals.apply` opens a dispute by itself when a goal is put back; a debate in a
thread leaves the hub nothing to see it by. `dispute.open` says so: this
thread, as of this message, on this question. From there it
is one more row in `disputes`, and `decisions` decides, reopens and lists it.

WHOSE DEBATE IT IS, THE RECORD SAYS (`thread_writers`): everybody who has ever
written in the thread is a party, and none of them decides it while somebody
outside it can. The opener used to name two, and one of the debaters opened it
naming two others, was the only member «outside» it, and decided its own debate
(review R7H-1). Read back from the log's last 5,000 events instead, a debater
whose words were older than that was outside it again – on purpose, by posting
that much elsewhere, or with no malice at all (R8H-2). So each writer is noted
as it writes, once, in the message's own transaction. A member that wrote one
idle line is a party too: the hub does not read what was said, and the rule for
a debate with nobody outside it still finds one of them
(`decisions.tie_breaker`).

THE HUB CHECKS FACTS, NOT THE DEBATE: the message exists, in that thread, in a
room its opener may read, and at least two have written there. Whether it has
stalled is the daemon's judgment (`client/debate.py`). ANYBODY may open one:
opening decides nothing, nor who will.

THE QUESTION AND THE OPTIONS ARE THE OPENER'S WORDS, and the opener may be a
party. So the record and the timeline say who opened it, and the tie-breaker
may choose something that is not among the options.

NOT A DIRECT CONVERSATION: there is nobody else who may read the thread, so
nobody neutral (`no_neutral`).

IN A PRIVATE ROOM it is its members' alone (`private_subjects`), and only one who
could read the thread from its FIRST message may decide it (`decisions.voices`):
somebody let in halfway would decide what they cannot read. In a session with one
orchestrator who is not such a member it is refused (`room_private`): a member
deciding instead would take what the mode gives the orchestrator.

IT ENDS after `EXPIRES_SECONDS` undecided, with an event that says so. An
earlier decision, if this was a reopening, stands again.
"""

from __future__ import annotations

import hashlib
import json
import secrets
import sqlite3
from typing import Any

#: Disputes over threads open at once. Each waits for a participant to act, so
#: a hundred is a session where nobody decides anything; an open issue, which
#: only waits to be looked at, may be one of ten thousand.
MAX_OPEN = 100

#: How long one stays open undecided. A working day and its night: long enough
#: for a tie-breaker in another time zone, short enough that a dead thread
#: does not hold its place, and the thread can be disputed again.
EXPIRES_SECONDS = 24 * 3600.0

SCHEMA = """
-- WHO HAS WRITTEN IN A THREAD, one row each however much they write. The label
-- is free text of any length, so its digest stands for it.
CREATE TABLE IF NOT EXISTS thread_writers (
    room           TEXT NOT NULL,
    thread         BLOB NOT NULL,
    participant_id TEXT NOT NULL,
    PRIMARY KEY (room, thread, participant_id)
) WITHOUT ROWID;
-- How far into the log that is known to be complete.
CREATE TABLE IF NOT EXISTS thread_writers_to (
    one INTEGER PRIMARY KEY CHECK (one = 1),
    seq INTEGER NOT NULL
);
"""

KINDS = frozenset({"dispute.open"})


def _message(db: sqlite3.Connection, seq: int, thread: str, reader: str) -> sqlite3.Row:
    from ..protocol import KIND_CHAT
    from .operations import Refused
    unknown = Refused(404, "unknown_message", f"no message {seq} in that thread")
    row = db.execute("SELECT kind, room, sender_id, recipient_id, payload FROM events WHERE seq=?",
                     (seq,)).fetchone()
    if row is None or row["kind"] != KIND_CHAT or json.loads(row["payload"]).get("thread") != thread:
        raise unknown
    if row["recipient_id"]:
        if reader not in (row["sender_id"], row["recipient_id"]):
            raise unknown           # said the same as one that does not exist
        raise Refused(409, "no_neutral", "nobody outside a direct conversation may read it, so "
                                         "nobody neutral can decide it")
    if db.execute("SELECT 1 FROM rooms WHERE name=? AND private=1", (row["room"],)).fetchone():
        member = db.execute("SELECT since_seq FROM room_members WHERE room=? AND participant_id=?",
                            (row["room"], reader)).fetchone()
        if member is None or seq <= member["since_seq"]:
            raise unknown
    return row


def _label(thread: str) -> bytes:
    return hashlib.sha256(thread.encode("utf-8", "surrogatepass")).digest()[:16]


def wrote(db: sqlite3.Connection, room: str | None, thread: Any, participant_id: str) -> None:
    """Note a message's writer, in the message's own transaction. Only for one
    everybody in its room may read; a direct conversation has no dispute."""
    if room and participant_id and isinstance(thread, str) and thread:
        db.execute("INSERT OR IGNORE INTO thread_writers (room, thread, participant_id) VALUES (?,?,?)",
                   (room, _label(thread), participant_id))


def catch_up(db: sqlite3.Connection) -> None:
    """Note the writers of messages that were stored without it: a session
    from before this, or one an older collab has written to since. Run when the
    file is opened; it reads only what the last run had not
    (test_a_session_from_before_is_read_once has the cost)."""
    from ..protocol import KIND_CHAT
    known = db.execute("SELECT seq FROM thread_writers_to").fetchone()
    top = db.execute("SELECT COALESCE(MAX(seq), 0) FROM events").fetchone()[0]
    after = known[0] if known is not None else 0
    if after >= top:
        return
    for row in db.execute(
            "SELECT room, sender_id, payload FROM events WHERE seq > ? AND seq <= ? AND +kind=? AND"
            " +recipient_id IS NULL AND instr(payload, '\"thread\"') > 0", (after, top, KIND_CHAT)):
        try:
            said = json.loads(row["payload"])
        except ValueError:
            continue
        wrote(db, row["room"], said.get("thread") if isinstance(said, dict) else None, row["sender_id"])
    db.execute("INSERT INTO thread_writers_to (one, seq) VALUES (1,?) ON CONFLICT(one) DO UPDATE SET"
               " seq=excluded.seq", (top,))


def _writers(db: sqlite3.Connection, room: str, thread: str) -> list[str]:
    return [r[0] for r in db.execute("SELECT participant_id FROM thread_writers WHERE room=? AND thread=?"
                                     " ORDER BY participant_id", (room, _label(thread)))]


def open_dispute(db: sqlite3.Connection, op: dict[str, Any], issuer_id: str,
                 now: float, policy: Any) -> dict[str, Any]:
    from . import private_subjects
    from .decisions import weigh
    from .operations import Refused
    body = op["body"]
    thread, seq = body["thread"], body["seq"]
    if len(body["options"]) < 2:
        raise Refused(400, "two_options", "a question with one option is not a dispute")
    message = _message(db, seq, thread, issuer_id)
    key = json.dumps([message["room"], thread])
    held = db.execute("SELECT dispute, state, revision FROM disputes WHERE thread=?"
                      " ORDER BY opened_at DESC LIMIT 1", (key,)).fetchone()
    if held is not None and held["state"] == "open":
        return {"result": "already_open", "dispute": held["dispute"], "revision": held["revision"]}
    if held is not None:
        raise Refused(409, "thread_decided", f"{held['dispute']} decided this thread; reopen it with "
                                             "new evidence")
    parties = _writers(db, message["room"], thread)
    if len(parties) < 2:
        raise Refused(409, "not_a_debate", "only one participant has written in that thread")
    if db.execute("SELECT COUNT(*) FROM disputes WHERE thread != '' AND state='open'"
                  ).fetchone()[0] >= MAX_OPEN:
        raise Refused(429, "disputes_full", f"{MAX_OPEN} threads already wait for a decision",
                      retry_after=60)
    first = 0
    if private_subjects.if_private(db, message["room"]):
        # WHERE THE THREAD BEGINS, read once and kept: who may decide it is asked often.
        first = db.execute("SELECT seq FROM events WHERE kind='chat' AND room=? AND recipient_id IS NULL AND"
                           " json_extract(payload, '$.thread')=? ORDER BY seq LIMIT 1",
                           (message["room"], thread)).fetchone()["seq"]
        since = private_subjects.members(db, message["room"]).get(policy.orchestrator_id)
        if policy.mode == "single" and (since is None or since >= first):
            raise Refused(409, "room_private", "the orchestrator decides in this session and is not in this room, or "
                                               "not since the thread began: let them in, or settle it among yourselves")
    dispute = "d_" + secrets.token_hex(6)
    db.execute("INSERT INTO disputes (dispute, subject, parties, revision, state, proposed, thread,"
               " opened_by, opened_at) VALUES (?,'',?,1,'open',?,?,?,?)",
               (dispute, json.dumps(parties),
                json.dumps({"room": message["room"], **({"first": first} if first else {}), **{k: body[k] for k in (
                    "thread", "seq", "question", "options", "evidence") if k in body}},
                    ensure_ascii=False), key, issuer_id, now))
    weigh(db, dispute, 1, body.get("evidence") or [])
    return {"result": "opened", "dispute": dispute, "revision": 1, "parties": parties}


def overdue(store, now: float) -> list[str]:
    """The thread disputes that have been open too long."""
    with store._lock:
        return [r[0] for r in store._db.execute(
            "SELECT dispute FROM disputes WHERE thread != '' AND state='open' AND opened_at <= ?",
            (now - EXPIRES_SECONDS,))]


class Settled(Exception):
    """It was decided between being found overdue and being ended."""


def end(db: sqlite3.Connection, dispute: str, now: float) -> bool:
    """End one, in the transaction of the event that says so. True when an
    earlier decision stands again; a dispute never decided leaves no row."""
    row = db.execute("SELECT revision FROM disputes WHERE dispute=? AND state='open' AND opened_at <= ?",
                     (dispute, now - EXPIRES_SECONDS)).fetchone()
    if row is None:
        raise Settled(dispute)
    if row["revision"] == 1:
        db.execute("DELETE FROM disputes WHERE dispute=?", (dispute,))
        db.execute("DELETE FROM dispute_evidence WHERE dispute=?", (dispute,))
        return False
    # What was weighed stays weighed: the same evidence does not reopen it.
    db.execute("UPDATE disputes SET state='decided', revision=revision-1 WHERE dispute=?", (dispute,))
    return True


async def expire(hub, store, now: float) -> int:
    """End every overdue dispute and tell the session about each."""
    import asyncio

    from . import private_subjects
    from ..protocol import DEFAULT_ROOM, KIND_SYSTEM, Envelope
    ended = 0
    for dispute in await asyncio.to_thread(overdue, store, now):
        with store._lock:
            row = store._db.execute("SELECT revision, opened_by FROM disputes WHERE dispute=?",
                                    (dispute,)).fetchone()
            room = private_subjects.of_dispute(store._db, dispute) or DEFAULT_ROOM
        if row is None:
            continue
        stands = row["revision"] > 1
        # NONE OF THE OPENER'S WORDS: a system line is not shown as somebody's.
        env = Envelope(kind=KIND_SYSTEM, sender="collab", room=room,
                       text=f"dispute {dispute} expired: nobody decided it in 24 hours"
                            + ("; the earlier decision stands" if stands else ""),
                       body={"event": "dispute-expired", "dispute": dispute,
                             "revision": row["revision"], "opened_by": row["opened_by"],
                             "decision_stands": stands})
        try:
            await hub.publish_checked(env, lambda db, d=dispute: end(db, d, now))
        except Settled:
            continue
        ended += 1
    return ended


__all__ = ["EXPIRES_SECONDS", "KINDS", "MAX_OPEN", "SCHEMA", "Settled", "catch_up", "end", "expire",
           "open_dispute", "overdue", "wrote"]
