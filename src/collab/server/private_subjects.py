"""Which private room an operation belongs to, by WHAT IT IS ABOUT.

`Store._reader` has always hidden an operation's event from whoever is not in the
room it was placed in. Every operation was placed in the open one, so a review of
a private room's task told the whole session its id and the words of the note
(review R10H-7), and a private thread could not be disputed at all.

THE HUB PLACES IT, inside the commit, and never by a field the sender fills in: a
task's operation goes to the task's room, a thread's dispute to the room the
thread is in, and everything about that dispute after it. In an open room nothing
changes: those stay in the default room, where every reader looks for them.

AN ASSIGNMENT IS ABOUT A PARTICIPANT, not about the task it was thought of by: it
is refused on a private task, and sent naming who holds it.

WHAT SOMEBODY OUTSIDE STILL LEARNS: that the log grew, by the gaps in its numbers,
as with a direct message; that a hundred threads are disputed, or ten thousand
issues open, on meeting either limit (`thread_disputes.MAX_OPEN`,
`review.MAX_OPEN_ISSUES`).

EVERY KIND THE HUB ACCEPTS IS IN ONE OF THE TWO SETS BELOW, and a test holds it.
`task.*` is not accepted today. Enabled without a place, each would tell the
session the id and the words of a private room's task.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any


#: Told in the room of what they are about, by `of_operation`.
PLACED = frozenset({"review.finding", "review.resolve", "followup.sent", "recovery.attempt", "review.assign",
                    "dispute.open", "decision.record", "decision.reopen"})

#: About nothing that is in a room: a goal and a request are in none, and the rest
#: are about participants, machines, budgets or the session itself.
IN_NO_ROOM = frozenset({
    "launch.request", "launch.status", "wake.request", "wake.status",
    "goal.set", "goal.revise", "goal.cancel", "goal.split", "goal.ack", "goal.progress", "goal.complete", "goal.verify",
    "goal.release", "checkpoint.promise", "budget.reserve", "budget.settle", "budget.release",
    "assignments.pause", "assignments.resume",
    "intake.create", "intake.claim", "intake.clarify", "intake.respond", "intake.ready", "intake.cancel"})


def members(db: sqlite3.Connection, room: str) -> dict[str, int]:
    """Who is in a private room now, and after which event each came in."""
    return {r["participant_id"]: int(r["since_seq"]) for r in db.execute(
        "SELECT participant_id, since_seq FROM room_members WHERE room=?", (room,))}


def if_private(db: sqlite3.Connection, room: str | None) -> str:
    return room if room and db.execute("SELECT 1 FROM rooms WHERE name=? AND private=1", (room,)).fetchone() else ""


def of_task(db: sqlite3.Connection, task: str) -> str:
    row = db.execute("SELECT room FROM tasks WHERE id=?", (task,)).fetchone()
    return if_private(db, row["room"]) if row is not None else ""


def of_dispute(db: sqlite3.Connection, dispute: str) -> str:
    row = db.execute("SELECT thread FROM disputes WHERE dispute=?", (dispute,)).fetchone()
    if row is None or not row["thread"]:
        return ""                           # a goal's: a goal is in no room
    try:
        return if_private(db, json.loads(row["thread"])[0])
    except (ValueError, IndexError, TypeError):
        return ""                           # a key this build did not write


def of(db: sqlite3.Connection, kind: str, subject: str) -> str:
    """The private room `subject` belongs to; "" for one that everybody may read of."""
    return of_task(db, subject) if kind == "task" else of_dispute(db, subject) if kind == "dispute" else ""


def of_operation(db: sqlite3.Connection, op: dict[str, Any]) -> str:
    body = op["body"]
    if op["kind"] == "dispute.open":
        row = db.execute("SELECT room FROM events WHERE seq=?", (body["seq"],)).fetchone()
        return if_private(db, row["room"]) if row is not None else ""
    if op["kind"] in ("decision.record", "decision.reopen"):
        return of_dispute(db, body["dispute"])
    return of(db, body["subject_kind"], body["subject"]) if "subject_kind" in body else ""


def hidden(db: sqlite3.Connection, kind: str, subject: str, reader: str) -> bool:
    """Whether `reader` may not know that `subject` exists."""
    room = of(db, kind, subject)
    return bool(room) and reader not in members(db, room)


__all__ = ["IN_NO_ROOM", "PLACED", "hidden", "if_private", "members", "of", "of_dispute", "of_operation", "of_task"]
