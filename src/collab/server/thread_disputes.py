"""A debate in a chat thread becomes a dispute the tie-breaker can decide (R3.5, the hub half).

`goals.apply` opens a dispute by itself when a goal is put back; a debate in a
thread leaves the hub nothing to see it by. `dispute.open` says so: this
thread, as of this message, between these two, on this question. From there it
is one more row in `disputes`, and `decisions` decides, reopens and lists it.

THE HUB CHECKS FACTS, NOT THE DEBATE: the message exists, in that thread, in a
room everybody may read; both parties are members and have written in the
thread. Whether it has stalled is the daemon's judgment (`client/debate.py`).
ANYBODY may open one, a party included: opening decides nothing, and the
opener has no say in who does.

THE QUESTION AND THE OPTIONS ARE THE OPENER'S WORDS, and the opener may be a
party. So the record and the timeline say who opened it, and the tie-breaker
may choose something that is not among the options.

OPEN ROOMS ONLY. In a direct conversation there is nobody else who may read
the thread, so nobody neutral (`no_neutral`). A private room's dispute would
have to be addressed to its members, and operations are addressed to the
session: refused (`room_private`), until they can be.

IT ENDS after `EXPIRES_SECONDS` undecided, with an event that says so. An
earlier decision, if this was a reopening, stands again.
"""

from __future__ import annotations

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

#: Events searched back from the message named, for each party's words in the
#: thread. A thread that stalled did so just now; without an end, a party that
#: never wrote cost a read of the whole log inside the commit
#: (test_opening_costs_a_bounded_read_of_the_log has the figure).
LOOK_BACK = 5000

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
        raise Refused(409, "room_private", "a thread in a private room cannot be disputed yet")
    return row


def open_dispute(db: sqlite3.Connection, op: dict[str, Any], issuer_id: str,
                 now: float) -> dict[str, Any]:
    from ..protocol import KIND_CHAT
    from .decisions import weigh
    from .operations import Refused
    body = op["body"]
    thread, seq, parties = body["thread"], body["seq"], sorted(set(body["parties"]))
    if len(parties) != 2:
        raise Refused(400, "two_parties", "a dispute is between two different participants")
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
    for party in parties:
        person = db.execute("SELECT revoked FROM participants WHERE id=?", (party,)).fetchone()
        if person is None or person["revoked"]:
            raise Refused(404, "unknown_party", f"no participant {party} in this session")
        # The instr is a cheap sieve; the parse decides.
        said = db.execute("SELECT payload FROM events WHERE seq > ? AND seq <= ? AND +sender_id=? AND"
                          " +kind=? AND +room=? AND +recipient_id IS NULL AND instr(payload, ?) > 0"
                          " ORDER BY seq DESC",
                          (seq - LOOK_BACK, seq, party, KIND_CHAT, message["room"],
                           json.dumps(thread)))
        if not any(json.loads(row["payload"]).get("thread") == thread for row in said):
            raise Refused(409, "not_a_party", f"{party} has said nothing in that thread")
    if db.execute("SELECT COUNT(*) FROM disputes WHERE thread != '' AND state='open'"
                  ).fetchone()[0] >= MAX_OPEN:
        raise Refused(429, "disputes_full", f"{MAX_OPEN} threads already wait for a decision",
                      retry_after=60)
    dispute = "d_" + secrets.token_hex(6)
    db.execute("INSERT INTO disputes (dispute, subject, parties, revision, state, proposed, thread,"
               " opened_by, opened_at) VALUES (?,'',?,1,'open',?,?,?,?)",
               (dispute, json.dumps(parties),
                json.dumps({"room": message["room"], **{k: body[k] for k in (
                    "thread", "seq", "question", "options", "evidence") if k in body}},
                    ensure_ascii=False), key, issuer_id, now))
    weigh(db, dispute, 1, body.get("evidence") or [])
    return {"result": "opened", "dispute": dispute, "revision": 1}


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

    from ..protocol import DEFAULT_ROOM, KIND_SYSTEM, Envelope
    ended = 0
    for dispute in await asyncio.to_thread(overdue, store, now):
        with store._lock:
            row = store._db.execute("SELECT revision, opened_by FROM disputes WHERE dispute=?",
                                    (dispute,)).fetchone()
        if row is None:
            continue
        stands = row["revision"] > 1
        # NONE OF THE OPENER'S WORDS: a system line is not shown as somebody's.
        env = Envelope(kind=KIND_SYSTEM, sender="collab", room=DEFAULT_ROOM,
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


__all__ = ["EXPIRES_SECONDS", "KINDS", "LOOK_BACK", "MAX_OPEN", "Settled", "end", "expire",
           "open_dispute", "overdue"]
