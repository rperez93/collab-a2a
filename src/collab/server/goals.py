"""Versioned goals, and what happens when two people change one at once (S2.3).

A goal is the hub's committed record of what the team agreed to do (plan 4.6
«A goal on an exact thread»). It changes only through operations
(`server/operations.py`), and every change is a new REVISION: the client says
which revision it decided against (`expected_revision`), and the hub applies
the change only if that is still the current one. Otherwise nothing is
overwritten — 4.2's conflict table:

| Case | Result |
|---|---|
| Two simultaneous edits | The first commits as revision n+1; the second is kept as a PROPOSAL on n+1, shown as «conflict» to both |
| Competing cancellations | Idempotent: cancelled once; the second is told «already cancelled by …» |
| Repeated reversals | A revision restoring an earlier content without new evidence opens a DISPUTE instead of committing |

All of it runs inside the operation's own transaction (`apply`, called by
`Store.append_operation`), so the goal's state, the operation and its event
are stored together or not at all — and a refusal here rolls the operation
back with it, so a refused change is not in the ledger as though agreed.

The lifecycle after commit is the target's to report and somebody else's to
check: `goal.ack` and `goal.progress` come from the target only, `goal.complete`
is the target's report with evidence, and `goal.verify` is an independent
participant's — the same split as tasks (4.3).
"""

from __future__ import annotations

import hashlib
import json
import secrets
import sqlite3
from typing import Any

from ..orchestration_schema import encode
from .operations import Refused

SCHEMA = """
CREATE TABLE IF NOT EXISTS goals (
    goal_id     TEXT PRIMARY KEY,
    revision    INTEGER NOT NULL,
    state       TEXT NOT NULL,
    record      TEXT NOT NULL,
    stage       TEXT NOT NULL DEFAULT '',
    author_id   TEXT NOT NULL,
    reported_by TEXT NOT NULL DEFAULT '',
    closed_by   TEXT NOT NULL DEFAULT '',
    updated_at  REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS goal_revisions (
    goal_id    TEXT NOT NULL,
    revision   INTEGER NOT NULL,
    content    TEXT NOT NULL,
    digest     TEXT NOT NULL DEFAULT '',
    op_id      TEXT NOT NULL,
    author_id  TEXT NOT NULL,
    created_at REAL NOT NULL,
    PRIMARY KEY (goal_id, revision)
);
CREATE INDEX IF NOT EXISTS goal_revisions_digest ON goal_revisions(goal_id, digest);
-- Every evidence item a committed revision of a goal has cited (review G5):
-- an item may excuse a reversal once. Cited again, it is not new evidence.
CREATE TABLE IF NOT EXISTS goal_evidence (
    goal_id     TEXT NOT NULL,
    evidence_id TEXT NOT NULL,
    revision    INTEGER NOT NULL,
    PRIMARY KEY (goal_id, evidence_id)
);
CREATE TABLE IF NOT EXISTS proposals (
    id           TEXT PRIMARY KEY,
    subject      TEXT NOT NULL,
    based_on     INTEGER NOT NULL,
    current      INTEGER NOT NULL,
    kind         TEXT NOT NULL,
    issuer_id    TEXT NOT NULL,
    against_id   TEXT NOT NULL,
    op_id        TEXT NOT NULL,
    payload      TEXT NOT NULL,
    created_at   REAL NOT NULL
);
"""

#: Kinds this module applies. They are enabled in `orchestration_schema.ENABLED`
#: in the same change, and not before.
KINDS = frozenset({"goal.set", "goal.revise", "goal.cancel", "goal.ack",
                   "goal.progress", "goal.complete", "goal.verify"})

#: The fields of a goal that are its CONTENT — what a revision changes and what
#: a reversal is judged by. Not the bookkeeping (revision, issuer, state).
CONTENT = ("objective", "scope", "depends_on", "acceptance", "budget", "batch",
           "ownership", "target", "intake")

#: Proposals kept PER ISSUER. Each is an edit somebody will want to read, and
#: «kept, not applied, not lost» means nobody else's can be pushed out: a
#: global cap that evicted the oldest let one participant's stale-revision
#: loop delete everybody's kept edits (review G2: the 1,000 filled in about
#: 42 minutes at the 24-a-minute request budget). So the cap is per issuer,
#: and at it THAT issuer's new proposal is refused, nobody's old one deleted.
#: A hundred: a hundred unresolved conflicts from one participant is a loop,
#: not a disagreement.
MAX_PROPOSALS_PER_ISSUER = 100

#: Revisions one goal may have. A goal revised a thousand times is two agents
#: fighting over it, and each revision is a row kept for the dispute check;
#: past this, revising is refused and a new goal is the way on.
MAX_REVISIONS = 1000


def _digest(content: dict[str, Any]) -> str:
    return hashlib.sha256(encode(content)).hexdigest()


def _row(db: sqlite3.Connection, goal_id: str) -> sqlite3.Row:
    row = db.execute("SELECT * FROM goals WHERE goal_id=?", (goal_id,)).fetchone()
    if row is None:
        raise Refused(404, "unknown_goal", f"no goal {goal_id} in this session")
    return row


def _content(record: dict[str, Any]) -> dict[str, Any]:
    return {k: record[k] for k in CONTENT if k in record}


def _propose(db, *, subject: str, based_on: int, current: int, kind: str,
             issuer_id: str, against_id: str, op: dict[str, Any], now: float) -> str:
    mine = db.execute("SELECT COUNT(*) FROM proposals WHERE issuer_id=?",
                      (issuer_id,)).fetchone()[0]
    if mine >= MAX_PROPOSALS_PER_ISSUER:
        # A REFUSAL, not «later» (review G-a): waiting changes nothing by
        # itself, and a 429 told the client to resend the same op for ever.
        # What frees room is the goal moving on, or a withdrawal.
        raise Refused(409, "proposal_cap",
                      f"{MAX_PROPOSALS_PER_ISSUER} of your edits are already kept aside "
                      "unresolved; withdraw some, or revise against the current revision")
    proposal_id = "pr_" + secrets.token_hex(6)
    db.execute("INSERT INTO proposals (id, subject, based_on, current, kind, issuer_id,"
               " against_id, op_id, payload, created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
               (proposal_id, subject, based_on, current, kind, issuer_id, against_id,
                op["op_id"], json.dumps(op), now))
    return proposal_id


def _commit(db, goal_id: str, revision: int, state: str, record: dict[str, Any],
            *, author_id: str, op_id: str, now: float, **extra: str) -> None:
    # A KEPT-ASIDE EDIT ENDS WHEN THE GOAL MOVES PAST IT (review G-a): it was
    # an edit against a revision that is now history, and nothing could ever
    # apply it. Kept, it would count against its author's cap for ever.
    db.execute("DELETE FROM proposals WHERE subject=? AND current < ?", (goal_id, revision))
    sets = ", ".join(f"{k}=?" for k in extra)
    db.execute(f"UPDATE goals SET revision=?, state=?, record=?, author_id=?, updated_at=?"
               f"{', ' + sets if sets else ''} WHERE goal_id=?",
               (revision, state, json.dumps(record), author_id, now, *extra.values(), goal_id))
    db.execute("INSERT INTO goal_revisions (goal_id, revision, content, digest, op_id,"
               " author_id, created_at) VALUES (?,?,?,?,?,?,?)",
               (goal_id, revision, json.dumps(_content(record)), _digest(_content(record)),
                op_id, author_id, now))


def _check_target(db: sqlite3.Connection, op: dict[str, Any]) -> None:
    """A goal aimed at somebody who cannot receive it is refused, not stored:
    nobody would ever report on it, and it would sit «active» for ever."""
    target = (op.get("target") or {}).get("participant")
    if not target:
        return
    row = db.execute("SELECT revoked, meta FROM participants WHERE id=?", (target,)).fetchone()
    if row is None or row["revoked"]:
        raise Refused(404, "unknown_target", f"no participant {target} in this session")
    from ..protocol import supports_orchestration
    if not supports_orchestration(json.loads(row["meta"] or "{}")):
        raise Refused(409, "target_cannot_read",
                      f"{target} runs a client that reads no goals; offer it a task instead")


def apply(db: sqlite3.Connection, op: dict[str, Any], issuer_id: str, now: float,
          *, may_change, may_verify) -> dict[str, Any]:
    """Apply a goal operation inside its commit; return what the outcome adds.

    `may_change(goal_row)` and `may_verify(goal_row)` are the permission
    questions (`permissions`), asked by the caller's rules and raising
    `Refused` themselves — so this module decides WHAT happens and never WHO.
    """
    kind, body = op["kind"], op["body"]

    if kind == "goal.set":
        goal_id = body.get("goal_id") or "g_" + secrets.token_hex(4)
        if db.execute("SELECT 1 FROM goals WHERE goal_id=?", (goal_id,)).fetchone():
            raise Refused(409, "goal_exists",
                          f"{goal_id} exists; revise it against its current revision")
        may_change(None)
        _check_target(db, op)
        if "intake" in op:
            # FROM A READY INTAKE (S2.12): that revision, its brief unchanged,
            # once. Checked here, in the goal's own commit.
            from .intake import committed_goal
            committed_goal(db, op["intake"], body, goal_id)
        record = {**{k: v for k, v in body.items() if k != "goal_id"},
                  "goal_id": goal_id, "revision": 1, "issuer": issuer_id,
                  **({"target": op["target"]} if "target" in op else {}),
                  **({"intake": op["intake"]} if "intake" in op else {})}
        db.execute("INSERT INTO goals (goal_id, revision, state, record, author_id, updated_at)"
                   " VALUES (?,?,?,?,?,?)", (goal_id, 1, "active", json.dumps(record),
                                              issuer_id, now))
        db.execute("INSERT INTO goal_revisions (goal_id, revision, content, digest, op_id,"
                   " author_id, created_at) VALUES (?,?,?,?,?,?,?)",
                   (goal_id, 1, json.dumps(_content(record)), _digest(_content(record)),
                    op["op_id"], issuer_id, now))
        return {"goal_id": goal_id, "revision": 1, "result": "committed"}

    row = _row(db, body["goal_id"])
    goal_id, current = row["goal_id"], int(row["revision"])
    record = json.loads(row["record"])

    if kind in ("goal.revise", "goal.cancel"):
        may_change(row)
        if kind == "goal.cancel" and row["state"] == "cancelled":
            # COMPETING CANCELLATIONS ARE ONE CANCELLATION. Not an error: the
            # second canceller wanted exactly what happened.
            return {"goal_id": goal_id, "revision": current, "result": "already_cancelled",
                    "by": row["closed_by"]}
        if row["state"] in ("cancelled", "verified"):
            raise Refused(409, f"goal_{row['state']}",
                          f"{goal_id} is {row['state']}; set a new goal instead")
        if op["expected_revision"] != current:
            # THE SECOND OF TWO EDITS: kept, not applied, not lost.
            proposal = _propose(db, subject=goal_id, based_on=op["expected_revision"],
                                current=current, kind="conflict", issuer_id=issuer_id,
                                against_id=row["author_id"], op=op, now=now)
            return {"goal_id": goal_id, "revision": current, "result": "conflict",
                    "proposal_id": proposal}
        if kind == "goal.cancel":
            record = {**record, "revision": current + 1}
            _commit(db, goal_id, current + 1, "cancelled", record, author_id=issuer_id,
                    op_id=op["op_id"], now=now, closed_by=issuer_id)
            return {"goal_id": goal_id, "revision": current + 1, "result": "cancelled"}
        _check_target(db, op)
        if "intake" in op and kind == "goal.revise":
            from .intake import committed_goal
            committed_goal(db, op["intake"], {**record, **body}, goal_id)
        changed = {k: v for k, v in body.items()
                   if k in CONTENT and k not in ("goal_id",)}
        if "target" in op:
            changed["target"] = op["target"]
        if current >= MAX_REVISIONS:
            raise Refused(409, "revision_cap",
                          f"{goal_id} has {MAX_REVISIONS} revisions; set a new goal")
        new = {**record, **changed, "revision": current + 1}
        digest = _digest(_content(new))
        # ONE INDEXED LOOKUP, not every earlier revision re-read and re-hashed
        # (review G4: 8.9 ms a revise at 1,000 revisions). The digest is
        # stored with each revision when it is written.
        restores = db.execute(
            "SELECT 1 FROM goal_revisions WHERE goal_id=? AND revision<? AND digest=? LIMIT 1",
            (goal_id, current, digest)).fetchone() is not None
        # NEW evidence only (review G5): an item any earlier revision of this
        # goal already cited has been weighed, and cannot excuse a second flip.
        cited = [e["id"] for e in body.get("evidence") or []]
        fresh = [eid for eid in cited if not db.execute(
            "SELECT 1 FROM goal_evidence WHERE goal_id=? AND evidence_id=?",
            (goal_id, eid)).fetchone()]
        if restores and not fresh:
            # A REVERSAL WITHOUT NEW EVIDENCE: the third revision that puts
            # back what the second replaced. Committing it would let two
            # agents flip a goal between two versions for ever; a dispute
            # stops the flipping and asks for the evidence that would decide.
            proposal = _propose(db, subject=goal_id, based_on=current, current=current,
                                kind="dispute", issuer_id=issuer_id,
                                against_id=row["author_id"], op=op, now=now)
            return {"goal_id": goal_id, "revision": current, "result": "dispute",
                    "proposal_id": proposal}
        _commit(db, goal_id, current + 1, "active", new, author_id=issuer_id,
                op_id=op["op_id"], now=now, reported_by="")
        for eid in dict.fromkeys(cited):
            db.execute("INSERT OR IGNORE INTO goal_evidence (goal_id, evidence_id, revision)"
                       " VALUES (?,?,?)", (goal_id, eid, current + 1))
        return {"goal_id": goal_id, "revision": current + 1, "result": "committed"}

    # From here on: reports about the work, checked against the revision they
    # name. A report about an older revision is not about this goal any more.
    if body["revision"] != current:
        raise Refused(409, "stale_revision",
                      f"{goal_id} is at revision {current}, not {body['revision']}")
    owner = (record.get("target") or {}).get("participant") or record.get("issuer")

    if kind in ("goal.ack", "goal.progress", "goal.complete"):
        if issuer_id != owner:
            raise Refused(403, "not_target", f"only {goal_id}'s target reports on it")
        if row["state"] in ("cancelled", "verified"):
            raise Refused(409, f"goal_{row['state']}", f"{goal_id} is {row['state']}")
        if kind == "goal.complete":
            db.execute("UPDATE goals SET state='reported', reported_by=?, updated_at=?"
                       " WHERE goal_id=?", (issuer_id, now, goal_id))
            return {"goal_id": goal_id, "revision": current, "result": "reported"}
        db.execute("UPDATE goals SET stage=?, updated_at=? WHERE goal_id=?",
                   (body["stage"], now, goal_id))
        return {"goal_id": goal_id, "revision": current, "result": "noted",
                "stage": body["stage"]}

    if kind == "goal.verify":
        if row["state"] != "reported":
            raise Refused(409, "nothing_reported", f"{goal_id} has no report to verify")
        may_verify(row)
        verified = body["result"] == "verified"
        db.execute("UPDATE goals SET state=?, closed_by=?, reported_by=?, updated_at=?"
                   " WHERE goal_id=?",
                   ("verified" if verified else "active", issuer_id if verified else "",
                    row["reported_by"] if verified else "", now, goal_id))
        return {"goal_id": goal_id, "revision": current,
                "result": "verified" if verified else "rejected"}

    raise Refused(400, "kind_not_enabled", kind)


def current_goal(store) -> dict[str, Any] | None:
    """The goal the dashboard shows: the most recently changed one that is not
    cancelled, in the shape its panel draws — id, revision, objective, checks."""
    with store._lock:
        row = store._db.execute("SELECT * FROM goals WHERE state != 'cancelled'"
                                " ORDER BY updated_at DESC LIMIT 1").fetchone()
    if row is None:
        return None
    record = json.loads(row["record"])
    verified = row["state"] == "verified"
    return {"id": row["goal_id"], "revision": int(row["revision"]),
            "objective": record.get("objective", ""), "state": row["state"],
            "stage": row["stage"],
            "checks": [{"text": text, "passed": verified}
                       for text in record.get("acceptance") or []]}


def proposals_for(store, viewer_id: str | None) -> list[dict[str, Any]]:
    """Open conflicts and disputes, for their audience only: the participant
    whose edit was kept aside and the author of the revision it collided with.
    No viewer is NOBODY (review G6): a caller that forgot to say who is asking
    gets none, never everybody's."""
    if not viewer_id:
        return []
    # Filtered IN the query: the newest fifty of everybody's, filtered after,
    # would show a viewer none of theirs once others had made fifty.
    with store._lock:
        rows = store._db.execute(
            "SELECT id, subject, based_on, current, kind, issuer_id, against_id, created_at"
            " FROM proposals WHERE issuer_id=? OR against_id=?"
            " ORDER BY created_at DESC LIMIT 50", (viewer_id, viewer_id)).fetchall()
    return [dict(r) for r in rows]


def withdraw(store, proposal_id: str, by_id: str) -> bool:
    """End a kept-aside edit: by the participant who sent it, or by the author
    of the revision it collided with — its two parties, and nobody else.
    False when there is no such proposal for this participant (the same answer
    whether it never existed or is somebody else's)."""
    with store._lock:
        cur = store._db.execute(
            "DELETE FROM proposals WHERE id=? AND (issuer_id=? OR against_id=?)",
            (proposal_id, by_id, by_id))
        store._db.commit()
    return cur.rowcount == 1
