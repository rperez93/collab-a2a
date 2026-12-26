"""An edit of a task's words that lost the race: kept, not applied, not lost (S2.3).

A goal's edit made against an older revision has been kept for its two parties
since S2.3 (`goals._propose`). A task's was refused, and only its sender heard
of it: somebody who had written a better description while another claimed the
task was told to look at the board, and whoever now did the work never learned
that there was one. The plan says «same for tasks», so it is the same table,
the same bound and the same two ways to an end. What differs, differs because a
task is not a goal:

* THE WORDS ONLY (`words`): the verb `update` with a title, a detail or both,
  and nothing else. A claim or a completion that comes late is refused as it
  always was: taken up later it would be a second owner, or a report on work
  that nobody did.
* WHO IT IS KEPT AGAINST. For a goal, the author of the revision it collided
  with. For a task, its OWNER where that is somebody else: the usual collision
  is with a claim, whose author is the owner, and only the owner may change a
  claimed task's words. Kept against whoever had filed the task under a project
  meanwhile, it would have been shown to nobody who could take it. Where the
  sender owns the task or nobody does, whoever changed it last.
* WHOSE EDIT IS KEPT. A goal asks `may_change` first. Here: the owner, and
  whoever proposed the task, who could change its words until somebody claimed
  it – that claim is what the edit lost to, so the rule of now would refuse the
  very edit this is for. Anybody else's was never going to be applied.
* THE WORDS ARE IN NO EVENT. A task may be in a private room, and an event
  addressed to one participant is theirs in history for good, also after they
  were taken out of the room. So the notice says ids, and the words are read
  from the board, where the room is asked at every read.
* WHEN IT ENDS (`Store._end_task_proposals`): when the words change, the task
  changes hands, or it is finished. The first two are what makes a goal's next
  revision, and ends an edit of it. A task's revision moves at every report and
  filing too, and an edit would have ended before it was read. Its sender is
  told that it ended, once and by ids.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import time
from typing import Any

from ..orchestration_schema import encode
from ..protocol import MAX_DETAIL
from . import goals

#: What an `update` may carry and still be about the words alone. `room` is
#: sent by every client and never moves a task that exists.
_ABOUT_WORDS = frozenset({"action", "id", "title", "detail", "revision", "room"})


def words(body: dict[str, Any]) -> dict[str, str]:
    """The words this request would change, or {} where it is not only that.

    A `project` beside them makes it a filing too: half of a request kept and
    half refused would be neither what was asked nor a refusal."""
    if body.get("action") != "update" or set(body) - _ABOUT_WORDS:
        return {}
    said = {"title": str(body["title"])} if body.get("title") else {}
    if "detail" in body:
        said["detail"] = str(body["detail"])
    return said


def _notes(detail: str) -> set[str]:
    """What verifiers wrote into a task's detail when they rejected a report (`Store.verify_task`)."""
    return {part for part in detail.split("\n\n") if part.startswith("verification rejected: ")}


def keep(store, task_id: str, *, based_on: Any, said: dict[str, str],
         issuer_id: str) -> dict[str, Any] | None:
    """Keep a stale edit; `{"id", "against", "taker", "new"}`, or None where the
    answer stays the plain refusal it was. `taker` may change the words now. Raises `goals.Refused` at the bound."""
    # WHAT CANNOT BE KEPT IS REFUSED AS IT ALWAYS WAS, and is no fault of the
    # hub's: a revision that no clock ever gave (SQLite takes no integer past 64
    # bits, `isfinite` none past a double), words longer than a task's may be,
    # or half a character. Each was a 500 or a 413 that any member could cause.
    try:
        based_on = float(based_on) if type(based_on) in (int, float) else math.nan
        "".join(said.values()).encode()
    except (OverflowError, UnicodeEncodeError):
        return None
    if not said or not math.isfinite(based_on) or len(said.get("detail", "")) > MAX_DETAIL:
        return None
    if not store._sees_operations(issuer_id):
        # AN OLDER CLIENT is answered as it always was: it cannot read what
        # was kept, nor end it, and it would count against its bound for good.
        return None
    proposer, last = store.task_proposer(task_id), store.task_last_changed_by(task_id)
    subject = goals.TASK + task_id
    # ONE EDIT, ONE PROPOSAL, however often it is sent. A goal's operation has
    # an id for that; a request about a task has none, so it is known by what
    # it says: who, of which revision, which words.
    key = "t_" + hashlib.sha256(encode([issuer_id, subject, based_on, said])).hexdigest()[:32]
    with store._lock:
        db = store._db
        task = db.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        if task is None or task["state"] in goals.TASK_OVER:
            return None
        owner = task["owner_id"] or ""
        if issuer_id not in (owner, proposer):
            return None
        if all(task[field] == value for field, value in said.items()):
            return None                     # it says so already: a repeat of an edit that was taken, say
        if "detail" in said and _notes(task["detail"] or "") - _notes(said["detail"]):
            # A REJECTION'S NOTE it does not have: taken, it would wipe what its
            # sender never saw. One kept before the note ends with it; this one
            # was written before it and came after.
            return None
        against = owner if owner and owner != issuer_id else last or issuer_id
        had = db.execute("SELECT id, against_id FROM proposals WHERE subject=? AND op_id=?",
                         (subject, key)).fetchone()
        if had is not None:
            return {"id": had["id"], "against": had["against_id"], "taker": owner or proposer, "new": False}
        made = goals._propose(db, subject=subject, based_on=based_on, current=task["updated_at"],
                              kind="conflict", issuer_id=issuer_id, against_id=against,
                              op={"op_id": key, "kind": "task.update", "body": said}, now=time.time())
        db.commit()
    return {"id": made, "against": against, "taker": owner or proposer, "new": True}


def find(store, task_id: str, proposal_id: str, viewer_id: str) -> dict[str, str] | None:
    """The words of an edit kept aside on this task, for one of its two parties."""
    if not re.fullmatch(r"pr_[0-9a-f]{12}", proposal_id):
        return None                         # no id of ours, and not always something SQLite can be asked
    with store._lock:
        row = store._db.execute(
            "SELECT payload FROM proposals WHERE id=? AND subject=? AND (issuer_id=? OR against_id=?)",
            (proposal_id, goals.TASK + task_id, viewer_id, viewer_id)).fetchone()
    return json.loads(row["payload"])["body"] if row is not None else None


def on_the_board(store, viewer_id: str) -> dict[str, list[dict[str, Any]]]:
    """Task id → the edits kept aside on it that this reader is a party to,
    with their words, where they may read the task's room. Nothing for a client that reads no operations, as with a
    goal's (`Hub.snapshot`)."""
    if not store._sees_operations(viewer_id):
        return {}
    with store._lock:
        rows = store._db.execute(
            "SELECT p.*, t.id AS task_id, t.owner_id, pa.name FROM proposals p"
            # The task by its own key: put together the other way round, every
            # edit kept would have read the whole board.
            " JOIN tasks t ON t.id = substr(p.subject, ?) LEFT JOIN participants pa ON pa.id = p.issuer_id"
            # The room before the limit, or fifty edits that this reader may not
            # see would hide the one that they may.
            f" WHERE substr(p.subject, 1, ?) = ? AND (p.issuer_id=? OR p.against_id=?) AND {goals.IN_REACH}"
            " ORDER BY p.created_at DESC LIMIT 50",
            (len(goals.TASK) + 1, len(goals.TASK), goals.TASK, viewer_id, viewer_id, viewer_id)).fetchall()
    out: dict[str, list[dict[str, Any]]] = {}
    for row in rows:
        out.setdefault(row["task_id"], []).append({
            "id": row["id"], "kind": row["kind"], "based_on": row["based_on"],
            "issuer_id": row["issuer_id"], "by": row["name"] or row["issuer_id"],
            "against_id": row["against_id"], "created_at": row["created_at"],
            "words": json.loads(row["payload"])["body"],
            # WHO MAY TAKE IT is not both of them, so each is told which it is:
            # the rule of `update` (4.3), its owner's, and its proposer's while
            # nobody has it.
            "yours_to_take": viewer_id == (row["owner_id"] or store.task_proposer(row["task_id"]))})
    return out


__all__ = ["find", "keep", "on_the_board", "words"]
