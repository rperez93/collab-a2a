"""Private intake: a request refined into a brief before it becomes a goal (S2.12, plan 4.1.1).

A request for new work — from a person, a peer, a plugin — gets a durable id at
its source and one handler. It is refined in private between the two: the
handler asks grouped questions, ONLY the requester answers, and when nothing
material is open the handler marks it READY with the brief it settled
(objective and acceptance checks, at least). Only a ready intake revision can
commit a goal, and at most one goal per revision, and only its HANDLER commits
it, carrying EVERY field of the brief unchanged.

WHAT THE GATE GUARANTEES, and what it does not (review H4): a goal's brief was
settled — the requester's own answers to the handler's questions, not a
peer's guess, a worker summary or a timeout — and cannot be changed on the way
to a goal. It does NOT guarantee a second party: a requester may claim its own
request (a session of one agent must still be able to make a goal), and then
one participant refines, readies and commits alone. The ready event says so
(`self_refined: true`), so a reader can tell.

States, 4.1.1's own::

    received ──claim──▶ refining ⇄ awaiting_clarification
                           │  (clarify / respond)
                           └──ready──▶ ready ──goal.set──▶ committed
    any non-final ──cancel──▶ cancelled        (final; never revived)
    committed ──supersedes──▶ refining ──…──▶ ready ──goal.revise──▶ committed
                           (of the SAME goal: never a second one)

A material change is a new REVISION of the same intake (`intake.create` with
`supersedes`), back to refining with the same handler; a goal names the
revision it was committed from, and a reply to an older revision is refused.
A COMMITTED intake superseded produced a goal already, so its next ready
revision can only revise THAT goal (review H2); a ready revision's brief is
settled, and a different brief is a new revision, not a second `ready`
(review H1).

PRIVATE TO ITS TWO PARTIES, on every route: each intake event is addressed to
the other party (as a direct event), so `Store._reader` — the one visibility
predicate — keeps it from everybody else. A request addressed to the team and
not yet claimed is addressed to its requester alone; that it exists, and who
asked, is listed to orchestration readers (`open_intakes`) so one can claim
it — never its words.

Every function here runs inside the operation's transaction (`apply=`), so the
intake's state, the ledger row and the event are stored together or not at all.
No text from an intake ever goes into a trace: the hub's `op.recorded` carries
only the op id, kind and outcome.
"""

from __future__ import annotations

import json
import secrets
import sqlite3
from typing import Any

from .operations import Refused

SCHEMA = """
CREATE TABLE IF NOT EXISTS intakes (
    id           TEXT PRIMARY KEY,
    revision     INTEGER NOT NULL,
    state        TEXT NOT NULL,
    requester_id TEXT NOT NULL,
    handler_id   TEXT NOT NULL DEFAULT '',
    target_id    TEXT NOT NULL DEFAULT '',
    text         TEXT NOT NULL,
    brief        TEXT NOT NULL DEFAULT '',
    reply_room   TEXT NOT NULL DEFAULT '',
    goal_id      TEXT NOT NULL DEFAULT '',
    created_at   REAL NOT NULL,
    updated_at   REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS intake_questions (
    intake_id   TEXT NOT NULL,
    revision    INTEGER NOT NULL,
    question_id TEXT NOT NULL,
    question    TEXT NOT NULL,
    known       TEXT NOT NULL DEFAULT '',
    recommendation TEXT NOT NULL DEFAULT '',
    answer      TEXT,
    asked_at    REAL NOT NULL,
    answered_at REAL,
    PRIMARY KEY (intake_id, revision, question_id)
);
CREATE TABLE IF NOT EXISTS intake_goals (
    intake_id TEXT NOT NULL,
    revision  INTEGER NOT NULL,
    goal_id   TEXT NOT NULL,
    PRIMARY KEY (intake_id, revision)
);
"""

KINDS = frozenset({"intake.create", "intake.claim", "intake.clarify", "intake.respond",
                   "intake.ready", "intake.cancel"})

#: Questions one intake revision may carry. 4.1.1 asks for «concise, grouped
#: questions»; thirty-two is several rounds of grouping, and a handler past it
#: is interrogating, not clarifying. With the schema's own bounds (question
#: 1,000, known 1,000, recommendation 500, answer 2,000 characters) a revision
#: holds at most about 145 KB of a person's words.
MAX_QUESTIONS = 32

#: Intakes one requester may have open (not committed, not cancelled). Each
#: holds a person's words; a loop creating them would fill the store.
MAX_OPEN_PER_REQUESTER = 64

FINAL = ("committed", "cancelled")

#: The fields a ready brief settles — every one of them carried unchanged by
#: the goal committed from it (review H3).
BRIEF_FIELDS = ("objective", "acceptance", "scope", "depends_on", "budget", "ownership", "subagents")


def _row(db: sqlite3.Connection, intake_id: str) -> sqlite3.Row:
    row = db.execute("SELECT * FROM intakes WHERE id=?", (intake_id,)).fetchone()
    if row is None:
        # The same answer for «no such intake» and «somebody else's»: an
        # outsider learns nothing by probing ids.
        raise Refused(404, "unknown_intake", f"no intake {intake_id} of yours")
    return row


def _party(row, issuer_id: str) -> None:
    if issuer_id not in (row["requester_id"], row["handler_id"]):
        raise Refused(404, "unknown_intake", f"no intake {row['id']} of yours")


def _revision(row, named: dict[str, Any]) -> None:
    if named["revision"] != row["revision"]:
        raise Refused(409, "stale_revision",
                      f"{row['id']} is at revision {row['revision']}, not {named['revision']}")


def _open_questions(db, row) -> int:
    return int(db.execute(
        "SELECT COUNT(*) FROM intake_questions WHERE intake_id=? AND revision=? AND answer IS NULL",
        (row["id"], row["revision"])).fetchone()[0])


def apply(db: sqlite3.Connection, op: dict[str, Any], issuer_id: str, now: float,
          may_handle: Any = None) -> dict[str, Any]:
    """Apply one intake operation inside its commit; return what the outcome adds."""
    kind, body = op["kind"], op["body"]

    if kind == "intake.create":
        if body.get("supersedes"):
            return _supersede(db, op, issuer_id, now)
        intake_id = body.get("id") or "in_" + secrets.token_hex(6)
        if not intake_id.startswith("in_"):
            # AN INTAKE ID LOOKS LIKE ONE (review r3 F14), as a goal id begins
            # g_: one beginning g_ joined a goal's summary scope.
            raise Refused(400, "bad_intake_id", "a request id begins in_")
        if db.execute("SELECT 1 FROM intakes WHERE id=?", (intake_id,)).fetchone():
            # ONE ANSWER, whoever's it is (review r3 F13): a taken id says only
            # that it is taken.
            raise Refused(409, "id_unavailable", "that id is not available; a new request needs a new id")
        open_now = db.execute(
            "SELECT COUNT(*) FROM intakes WHERE requester_id=? AND state NOT IN (?,?)",
            (issuer_id, *FINAL)).fetchone()[0]
        if open_now >= MAX_OPEN_PER_REQUESTER:
            raise Refused(409, "intake_cap",
                          f"{MAX_OPEN_PER_REQUESTER} of your requests are open; finish or cancel some")
        target = (op.get("target") or {}).get("participant") or ""
        db.execute("INSERT INTO intakes (id, revision, state, requester_id, target_id, text,"
                   " reply_room, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
                   (intake_id, 1, "received", issuer_id, target, body["text"],
                    body.get("reply_room") or "", now, now))
        return {"intake_id": intake_id, "revision": 1, "result": "received"}

    row = _row(db, body["intake"]["id"])
    # WHO MAY HEAR ANYTHING ABOUT IT, FIRST (review H15). Its state, revision
    # and whether somebody claimed it are the parties' to know: a refusal to
    # anybody else is the same 404 as an id that never existed. Who may still
    # CLAIM it is a party-to-be: the participant it was addressed to, or —
    # addressed to the team and not yet claimed — any participant.
    party = issuer_id in (row["requester_id"], row["handler_id"])
    # A HANDLER REMOVED FROM THE SESSION holds nothing (review L5): the
    # request is open to claim again by whoever could have claimed it first
    # — the participant it was addressed to, or anybody for a team request —
    # with its questions and answers kept (4.1.1: «a replacement handler must
    # be authorized for the same context»).
    handler = db.execute("SELECT revoked FROM participants WHERE id=?",
                         (row["handler_id"],)).fetchone() if row["handler_id"] else None
    gone = handler is not None and bool(handler["revoked"])
    # A HANDLER WHO MAY NOT COMMIT holds nothing either (review r3 F3): in
    # single mode a participant that claimed a request — before the mode
    # changed, say — can never commit its goal, so the orchestrator may take
    # it over, and the outcome records from whom.
    squatted = (kind == "intake.claim" and bool(row["handler_id"]) and not gone
                and row["handler_id"] != issuer_id and may_handle is not None
                and not may_handle(row["handler_id"]) and may_handle(issuer_id))
    if squatted:
        gone = True
    candidate = (kind == "intake.claim" and (not row["handler_id"] or gone)
                 and row["state"] not in FINAL
                 and (not row["target_id"] or row["target_id"] == issuer_id or squatted
                      or (gone and issuer_id == row["requester_id"])))
    if not party and not candidate:
        raise Refused(404, "unknown_intake", f"no intake {row['id']} of yours")
    if row["state"] in FINAL:
        raise Refused(409, f"intake_{row['state']}",
                      f"{row['id']} is {row['state']}; a {row['state']} request does not revive"
                      if row["state"] == "cancelled" else
                      f"{row['id']} produced its goal; a change is a new revision (supersedes)")

    if kind == "intake.claim":
        _revision(row, body["intake"])
        if may_handle is not None and not may_handle(issuer_id) and row["handler_id"] != issuer_id:
            raise Refused(403, "not_permitted",
                          "only a participant who may commit the goal it becomes handles a "
                          "request; in this session that is the orchestrator")
        if row["handler_id"] and not gone:
            if row["handler_id"] == issuer_id:
                return {"intake_id": row["id"], "revision": row["revision"],
                        "result": "already_claimed"}
            raise Refused(409, "intake_claimed", f"{row['id']} already has its handler")
        db.execute("UPDATE intakes SET handler_id=?, state=?, updated_at=? WHERE id=?",
                   (issuer_id, "refining" if row["state"] == "received" else row["state"],
                    now, row["id"]))
        return {"intake_id": row["id"], "revision": row["revision"], "result": "claimed",
                **({"taken_over_from": row["handler_id"]} if squatted else {})}

    _party(row, issuer_id)
    _revision(row, body["intake"])

    if kind == "intake.clarify":
        if issuer_id != row["handler_id"]:
            raise Refused(403, "not_handler", "only the request's handler asks")
        if row["state"] not in ("refining", "awaiting_clarification"):
            raise Refused(409, "intake_not_refining", f"{row['id']} is {row['state']}")
        asked = db.execute("SELECT COUNT(*) FROM intake_questions WHERE intake_id=? AND revision=?",
                           (row["id"], row["revision"])).fetchone()[0]
        if asked >= MAX_QUESTIONS:
            raise Refused(409, "question_cap", f"{MAX_QUESTIONS} questions on one revision")
        try:
            db.execute("INSERT INTO intake_questions (intake_id, revision, question_id, question,"
                       " known, recommendation, asked_at) VALUES (?,?,?,?,?,?,?)",
                       (row["id"], row["revision"], body["question_id"], body["question"],
                        body.get("known") or "", body.get("recommendation") or "", now))
        except sqlite3.IntegrityError:
            from .authority import refusal_passes
            refusal_passes()
            raise Refused(409, "question_exists", f"{body['question_id']} was already asked") from None
        db.execute("UPDATE intakes SET state='awaiting_clarification', updated_at=? WHERE id=?",
                   (now, row["id"]))
        return {"intake_id": row["id"], "revision": row["revision"], "result": "asked",
                "question_id": body["question_id"]}

    if kind == "intake.respond":
        # ONLY THE REQUESTER ANSWERS, by participant id: a peer's guess, a
        # worker's summary or somebody who took the requester's name cannot.
        if issuer_id != row["requester_id"]:
            raise Refused(403, "not_requester", "only the person who asked answers")
        question = db.execute(
            "SELECT answer FROM intake_questions WHERE intake_id=? AND revision=? AND question_id=?",
            (row["id"], row["revision"], body["question_id"])).fetchone()
        if question is None:
            raise Refused(404, "unknown_question", f"no question {body['question_id']} on this revision")
        if question["answer"] is not None:
            # The same question answered twice — a crossing reply, a second
            # orchestrator relaying it — is the FIRST answer, not a change.
            return {"intake_id": row["id"], "revision": row["revision"],
                    "result": "already_answered", "question_id": body["question_id"]}
        db.execute("UPDATE intake_questions SET answer=?, answered_at=? WHERE intake_id=?"
                   " AND revision=? AND question_id=?",
                   (body["answer"], now, row["id"], row["revision"], body["question_id"]))
        still_open = _open_questions(db, row)
        db.execute("UPDATE intakes SET state=?, updated_at=? WHERE id=?",
                   ("awaiting_clarification" if still_open else "refining", now, row["id"]))
        return {"intake_id": row["id"], "revision": row["revision"], "result": "answered",
                "question_id": body["question_id"], "open_questions": still_open}

    if kind == "intake.ready":
        if issuer_id != row["handler_id"]:
            raise Refused(403, "not_handler", "only the request's handler marks it ready")
        if _open_questions(db, row):
            raise Refused(409, "questions_open", "the requester has questions to answer first")
        if row["state"] not in ("refining", "ready"):
            raise Refused(409, "intake_not_refining", f"{row['id']} is {row['state']}")
        # BEFORE THE BRIEF IS SETTLED: refused only at the goal, a dependency nothing can meet
        # left a brief that no goal could come from, and that only its requester could change.
        from .goals import check_dependencies
        check_dependencies(db, row["goal_id"], body.get("depends_on"))
        brief = {k: body[k] for k in BRIEF_FIELDS if k in body}
        self_refined = row["handler_id"] == row["requester_id"]
        if row["state"] == "ready":
            # A READY BRIEF IS SETTLED (review H1): the same brief again is the
            # same ready; a different one silently replaced what the requester
            # had agreed to. A change is a new revision.
            if json.loads(row["brief"] or "{}") != brief:
                raise Refused(409, "brief_settled",
                              f"{row['id']} revision {row['revision']} is ready with its brief; "
                              "a change is a new revision (intake.create with supersedes)")
            return {"intake_id": row["id"], "revision": row["revision"], "result": "already_ready",
                    **({"self_refined": True} if self_refined else {})}
        db.execute("UPDATE intakes SET state='ready', brief=?, updated_at=? WHERE id=?",
                   (json.dumps(brief), now, row["id"]))
        return {"intake_id": row["id"], "revision": row["revision"], "result": "ready",
                **({"self_refined": True} if self_refined else {})}

    if kind == "intake.cancel":
        db.execute("UPDATE intakes SET state='cancelled', updated_at=? WHERE id=?", (now, row["id"]))
        return {"intake_id": row["id"], "revision": row["revision"], "result": "cancelled"}

    raise Refused(400, "kind_not_enabled", kind)


def _supersede(db, op: dict[str, Any], issuer_id: str, now: float) -> dict[str, Any]:
    """A material change: a new revision of the same intake, refined again."""
    named = op["body"]["supersedes"]
    row = _row(db, named["id"])
    if issuer_id != row["requester_id"]:
        raise Refused(404, "unknown_intake", f"no intake {row['id']} of yours")
    if row["state"] == "cancelled":
        raise Refused(409, "intake_cancelled", f"{row['id']} is cancelled; a cancelled request does not revive")
    _revision(row, named)
    if row["state"] in FINAL:
        # Back from committed to refining: open again, so counted again.
        open_now = db.execute(
            "SELECT COUNT(*) FROM intakes WHERE requester_id=? AND state NOT IN (?,?)",
            (issuer_id, *FINAL)).fetchone()[0]
        if open_now >= MAX_OPEN_PER_REQUESTER:
            raise Refused(409, "intake_cap",
                          f"{MAX_OPEN_PER_REQUESTER} of your requests are open; finish or cancel some")
    revision = int(row["revision"]) + 1
    db.execute("UPDATE intakes SET revision=?, state=?, text=?, brief='', updated_at=? WHERE id=?",
               (revision, "refining" if row["handler_id"] else "received", op["body"]["text"],
                now, row["id"]))
    return {"intake_id": row["id"], "revision": revision, "result": "revised"}


def audience_peer(db_or_store, op: dict[str, Any], issuer_id: str) -> str:
    """The other party an intake event is addressed to: requester ↔ handler.
    Before a handler exists, the named target; with neither, the issuer alone."""
    body = op["body"]
    intake_id = (body.get("intake") or {}).get("id") or (body.get("supersedes") or {}).get("id")
    if op["kind"] == "intake.create" and not intake_id:
        return (op.get("target") or {}).get("participant") or issuer_id
    store = db_or_store
    with store._lock:
        row = store._db.execute("SELECT requester_id, handler_id, target_id FROM intakes WHERE id=?",
                                (intake_id,)).fetchone()
    if row is None:
        return issuer_id
    other = row["handler_id"] if issuer_id == row["requester_id"] else row["requester_id"]
    return other or row["target_id"] or issuer_id


def committed_goal(db: sqlite3.Connection, intake: dict[str, Any], goal: dict[str, Any],
                   goal_id: str, issuer_id: str, *, revising: bool) -> None:
    """Inside a goal's commit — called only once the goal WILL be committed
    (review H10): the intake it names must be READY at that revision; only its
    HANDLER commits it (plan 4.1.1: the handler folds the replies into the
    draft and commits one goal revision); the goal must carry EVERY field the
    brief settled, unchanged, and nothing the brief did not (review H3); and a
    request produces one goal — a goal.set from an intake that already
    produced one is refused, and a revision from it may revise only that goal
    (review H2). At most one goal change per intake revision.

    WHOSE GOAL a revision may change: anybody's, in shared mode (the plan's 4.3,
    kept by the owner on 2026-12-24). Review round 3 (F16) had it held to the
    request that SET the goal, or any member could rewrite any goal by refining
    a request of their own and naming it. That is now meant. What bounds it: the
    words are settled first and are one revision with its author's name, whoever
    held or wrote the goal is told (`goals.apply`), nobody takes it from one who
    was given it, and words put back without new evidence are a dispute. The
    session's own goal was given to nobody, and may be given with the change.

    THE TARGET is not the brief's: `intake.ready` settles WHAT is to be done
    (3d37ef57), and who does it is named when the goal is committed — within
    the committer's own permissions, which `goal.change` and the release rule
    already check."""
    row = db.execute("SELECT * FROM intakes WHERE id=?", (intake["id"],)).fetchone()
    if row is None or issuer_id not in (row["requester_id"], row["handler_id"]):
        # ONE ANSWER for a request that is not there and for one that is somebody else's,
        # and what can be done, to a member who may read the goal and not its request.
        raise Refused(404, "unknown_intake", f"no intake {intake['id']} of yours"
                      + ("; whoever changes a goal settles a request of their own for it" if revising else ""))
    if row["revision"] != intake["revision"] or row["state"] != "ready":
        raise Refused(409, "intake_not_ready",
                      f"{intake['id']} revision {intake['revision']} is not ready")
    if issuer_id != row["handler_id"]:
        raise Refused(403, "not_handler", "the request's handler commits the goal it settled")
    asker = db.execute("SELECT revoked FROM participants WHERE id=?", (row["requester_id"],)).fetchone()
    if asker is None or asker["revoked"]:
        # A REMOVED PARTICIPANT ASKS FOR NOTHING MORE (review R13b-2): settled before
        # it was removed and committed after, its words still became work. In the
        # commit, because the removal can land while the handler is sending.
        raise Refused(409, "requester_gone",
                      f"whoever asked for {intake['id']} has been removed from the session; if the work is "
                      "still wanted, somebody here asks for it")
    brief = json.loads(row["brief"] or "{}")
    if goal.get("batch") is not None:
        # A BATCH IS NOT SETTLED BY A REQUEST (review r3 F4): the brief has no
        # such field, so a goal from a request carries none — not one the
        # committer added, not one a revision carried over.
        raise Refused(409, "intake_mismatch",
                      "a goal from a request carries only what the request settled (batch)")
    for field in BRIEF_FIELDS:
        if goal.get(field) != brief.get(field):
            raise Refused(409, "intake_mismatch",
                          f"a goal carries every field its request settled, unchanged ({field})")
    # A REQUEST IS ABOUT ONE GOAL, the one it set or first changed: named for a
    # second, the words settled for one piece of work would stand for another.
    if revising:
        if row["goal_id"] and row["goal_id"] != goal_id:
            raise Refused(409, "intake_not_this_goals",
                          f"{row['id']} is about {row['goal_id']}; a change to {goal_id} is settled in a request of its own")
    elif row["goal_id"]:
        produced = db.execute("SELECT state FROM goals WHERE goal_id=?",
                              (row["goal_id"],)).fetchone()
        # The goal it produced was CANCELLED: the request may set a new one
        # from a new revision (F17) — otherwise a ready brief nothing can
        # commit is a dead end no party can leave.
        if produced is not None and produced["state"] != "cancelled":
            raise Refused(409, "intake_used",
                          f"{row['id']} already produced {row['goal_id']}; a change to it revises "
                          "that goal")
    try:
        db.execute("INSERT INTO intake_goals (intake_id, revision, goal_id) VALUES (?,?,?)",
                   (row["id"], row["revision"], goal_id))
    except sqlite3.IntegrityError:
        from .authority import refusal_passes
        refusal_passes()
        raise Refused(409, "intake_used", "a goal was already committed from that revision") from None
    db.execute("UPDATE intakes SET state='committed', goal_id=? WHERE id=?", (goal_id, row["id"]))


def set_by(db: sqlite3.Connection, goal_id: str) -> str:
    """Who handled the request that SET this goal; "" where none did, or none is known.

    NOT THE REQUEST ON ITS RECORD, which is the one its present words came from. Any member may
    change a goal's words, and by that alone would have become «whoever handled its request»."""
    # ONE THAT WROTE ITS FIRST REVISION: a part, and a goal from before requests, was set by none, and the first request
    # that touched it later was taken for the one it came from.
    row = db.execute("SELECT i.handler_id FROM intake_goals g JOIN intakes i ON i.id=g.intake_id JOIN goal_revisions r ON"
                     " r.goal_id=g.goal_id AND r.revision=1 AND r.author_id=i.handler_id WHERE g.goal_id=? AND g.rowid="
                     "(SELECT MIN(rowid) FROM intake_goals WHERE goal_id=g.goal_id)", (goal_id,)).fetchone()
    return str(row["handler_id"] or "") if row is not None else ""


def open_intakes(store, viewer_id: str) -> list[dict[str, Any]]:
    """Unclaimed requests addressed to the team, for a reader that could claim
    one: id, revision, requester and when — never the words."""
    with store._lock:
        rows = store._db.execute(
            "SELECT id, revision, requester_id, created_at FROM intakes WHERE state='received'"
            " AND handler_id='' AND (target_id='' OR target_id=?) ORDER BY created_at LIMIT 100",
            (viewer_id,)).fetchall()
    return [dict(r) for r in rows]


def read(store, intake_id: str, viewer_id: str) -> dict[str, Any] | None:
    """The whole intake — words, questions, answers, brief — to its two parties
    only; None to anybody else (the same as no such intake)."""
    with store._lock:
        row = store._db.execute("SELECT * FROM intakes WHERE id=?", (intake_id,)).fetchone()
        if row is None or viewer_id not in (row["requester_id"], row["handler_id"]):
            return None
        questions = store._db.execute(
            "SELECT question_id, question, known, recommendation, answer FROM intake_questions"
            " WHERE intake_id=? AND revision=? ORDER BY asked_at", (intake_id, row["revision"])).fetchall()
    found = dict(row)
    found["brief"] = json.loads(found["brief"]) if found["brief"] else None
    found["questions"] = [dict(q) for q in questions]
    return found
