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
import time
from typing import Any, Callable

from ..orchestration_schema import encode
from . import goal_parts
from .operations import Refused
from .review import end_subject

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
    seq        INTEGER NOT NULL DEFAULT 0,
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
-- WHO HOLDS A GOAL, by generation (S2.11). A goal with a target is that
-- participant's assignment; handing it to somebody else ends one generation
-- and opens the next, and only after the holder released it or was removed
-- (4.3: no transfer on silence). `state`: active, released, ended,
-- unresolved (cancelled while work was under way, until its holder says how
-- it ended), reconciled.
CREATE TABLE IF NOT EXISTS goal_assignments (
    goal_id       TEXT NOT NULL,
    generation    INTEGER NOT NULL,
    assignee_id   TEXT NOT NULL,
    state         TEXT NOT NULL,
    from_revision INTEGER NOT NULL,
    updated_at    REAL NOT NULL,
    PRIMARY KEY (goal_id, generation)
);
CREATE INDEX IF NOT EXISTS goal_assignments_assignee ON goal_assignments(assignee_id, state);
-- A result from a FORMER holder: kept as evidence for review, never applied
-- to the current assignment (4.5 «Late result from a previous owner»).
CREATE TABLE IF NOT EXISTS goal_late_results (
    goal_id     TEXT NOT NULL,
    generation  INTEGER NOT NULL,
    reporter_id TEXT NOT NULL,
    kind        TEXT NOT NULL,
    body        TEXT NOT NULL,
    at          REAL NOT NULL
);
-- Each completion report a holder made on a revision, the latest first read:
-- a verifier judges the evidence as last reported (review r3 F6).
CREATE TABLE IF NOT EXISTS goal_reports (
    goal_id     TEXT NOT NULL,
    revision    INTEGER NOT NULL,
    reporter_id TEXT NOT NULL,
    evidence    TEXT NOT NULL,
    at          REAL NOT NULL,
    -- How long it waited on its holder's machine before (`held.py`), and whether that is a minimum.
    held_s      INTEGER NOT NULL DEFAULT 0,
    held_least  INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS goal_reports_goal ON goal_reports(goal_id, revision, at);
-- A HOLDER'S PROMISES (R3.3): what evidence will exist, and by when, per goal
-- revision. A reviewer reads «overdue» from these, never from silence.
CREATE TABLE IF NOT EXISTS goal_renewals (
    goal_id       TEXT NOT NULL,
    revision      INTEGER NOT NULL,
    evidence_kind TEXT NOT NULL,
    at            REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS goal_promises (
    goal_id       TEXT NOT NULL,
    revision      INTEGER NOT NULL,
    evidence_kind TEXT NOT NULL,
    promiser_id   TEXT NOT NULL,
    due_at        REAL NOT NULL,
    note          TEXT NOT NULL DEFAULT '',
    at            REAL NOT NULL,
    PRIMARY KEY (goal_id, revision, evidence_kind)
);
-- WHEN EVIDENCE OF EACH KIND LAST ARRIVED on a revision (R3.3): one row per
-- kind, so at most five a revision, however often its holder reports.
CREATE TABLE IF NOT EXISTS goal_evidence_arrivals (
    goal_id       TEXT NOT NULL,
    revision      INTEGER NOT NULL,
    evidence_kind TEXT NOT NULL,
    at            REAL NOT NULL,
    seq           INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (goal_id, revision, evidence_kind)
) WITHOUT ROWID;
-- HOW OFTEN reports on a revision were REJECTED, and when last (R3.12): what a
-- retry is counted by, and from when its holder has time again. Kept per
-- generation of the holder: whoever is given the goal starts with none, but for
-- the one who had it before and the agents launched by or for that one (`carry`).
CREATE TABLE IF NOT EXISTS goal_sent_back (
    goal_id    TEXT NOT NULL,
    revision   INTEGER NOT NULL,
    generation INTEGER NOT NULL,
    times      INTEGER NOT NULL,
    at         REAL NOT NULL,
    PRIMARY KEY (goal_id, revision, generation)
) WITHOUT ROWID;
-- WHO WAS CHOSEN BY A DAEMON and not by a person (R3.12 E), by the generation it made: what
-- the choice was made on, for whoever wants to know why this agent has this goal.
CREATE TABLE IF NOT EXISTS goal_chosen (
    goal_id    TEXT NOT NULL,
    generation INTEGER NOT NULL,
    by_id      TEXT NOT NULL,
    said       TEXT NOT NULL,
    at         REAL NOT NULL,
    PRIMARY KEY (goal_id, generation)
) WITHOUT ROWID;
-- LET GO FOR A PERSON TO GIVE ON (`goal.release` with `leave`): no daemon chooses who has it next.
CREATE TABLE IF NOT EXISTS goal_left (
    goal_id    TEXT NOT NULL,
    generation INTEGER NOT NULL,
    PRIMARY KEY (goal_id, generation)
) WITHOUT ROWID;
-- WHEN a revision was first put before its holder's agent. A goal that was held
-- begins then, and not when it was set (`waits_for`).
CREATE TABLE IF NOT EXISTS goal_begun (
    goal_id    TEXT NOT NULL,
    revision   INTEGER NOT NULL,
    generation INTEGER NOT NULL,
    at         REAL NOT NULL,
    PRIMARY KEY (goal_id, revision, generation)
) WITHOUT ROWID;
-- WHICH items the current revision has been shown, so that none arrives
-- twice: a digest of each one's kind and id. A new revision starts afresh and
-- an ended goal needs none, so the older ones go (`_forget_items`).
CREATE TABLE IF NOT EXISTS goal_items_shown (
    goal_id       TEXT NOT NULL,
    revision      INTEGER NOT NULL,
    item          BLOB NOT NULL,
    PRIMARY KEY (goal_id, revision, item)
) WITHOUT ROWID;
-- A REPORT THAT A CHANGE TOOK BACK: of which revision, whose change, and to which revision. The report itself stays in
-- `goal_reports`. Not worked out from there: one that was REJECTED before the change was not taken back by it.
CREATE TABLE IF NOT EXISTS goal_superseded (
    goal_id     TEXT NOT NULL,
    revision    INTEGER NOT NULL,
    reporter_id TEXT NOT NULL,
    by_id       TEXT NOT NULL,
    now_at      INTEGER NOT NULL,
    at          REAL NOT NULL,
    PRIMARY KEY (goal_id, revision)
) WITHOUT ROWID;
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
                   "goal.progress", "goal.complete", "goal.verify", "goal.release", "goal.split"})

#: The fields of a goal that are its CONTENT — what a revision changes and what
#: a reversal is judged by. Not the bookkeeping (revision, issuer, state).
CONTENT = ("objective", "scope", "depends_on", "acceptance", "budget", "batch",
           "ownership", "target", "intake", "subagents")

#: Proposals kept PER ISSUER. Each is an edit somebody will want to read, and
#: «kept, not applied, not lost» means nobody else's can be pushed out: a
#: global cap that evicted the oldest let one participant's stale-revision
#: loop delete everybody's kept edits (review G2: the 1,000 filled in about
#: 42 minutes at the 24-a-minute request budget). So the cap is per issuer,
#: and at it THAT issuer's new proposal is refused, nobody's old one deleted.
#: A hundred: a hundred unresolved conflicts from one participant is a loop,
#: not a disagreement.
MAX_PROPOSALS_PER_ISSUER = 100

#: Before a TASK's id in `proposals.subject` (`task_proposals`). A client could
#: name a task like a goal until the hub refused it, and a session from before
#: may hold one: its edits would be shown with that goal, and ended by it.
TASK = "task:"

#: The states a task does not come back from; nothing is kept for its words then.
TASK_OVER = ("TASK_STATE_COMPLETED", "TASK_STATE_CANCELED")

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
    """The goal's own content, kept with each revision. Not the request it came
    from (review H11): putting back an earlier objective through a new request
    is still putting it back."""
    return {k: record[k] for k in CONTENT if k in record and k != "intake"}


def _words(record: dict[str, Any]) -> dict[str, Any]:
    """What a REVERSAL compares: what is to be done, and not who does it. With the holder in it, an earlier
    objective put back after one change of hands was no reversal, so two agents could flip it for ever;
    and a goal given back to a former holder, its words untouched, was one."""
    return {k: v for k, v in _content(record).items() if k != "target"}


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
    _forget_items(db, goal_id, revision)
    sets = ", ".join(f"{k}=?" for k in extra)
    db.execute(f"UPDATE goals SET revision=?, state=?, record=?, author_id=?, updated_at=?"
               f"{', ' + sets if sets else ''} WHERE goal_id=?",
               (revision, state, json.dumps(record), author_id, now, *extra.values(), goal_id))
    db.execute("INSERT INTO goal_revisions (goal_id, revision, content, digest, op_id,"
               " author_id, created_at, seq) VALUES (?,?,?,?,?,?,?,?)",
               (goal_id, revision, json.dumps(_content(record)), _digest(_words(record)),
                op_id, author_id, now, last_seq(db)))


def _check_target(db: sqlite3.Connection, op: dict[str, Any]) -> None:
    """A goal aimed at somebody who cannot receive it is refused, not stored:
    nobody would ever report on it, and it would sit «active» for ever."""
    if "target" in op and not (op.get("target") or {}).get("participant"):
        # A GOAL IS HELD BY A PARTICIPANT (review H13). A machine-only target
        # used to replace the record's target, skip the release rule, and
        # leave `owner` to fall back to the ISSUER — who could then report the
        # goal done while its real holder was refused as «not the target».
        raise Refused(400, "target_needs_participant",
                      "a goal's target names a participant; a machine alone holds nothing")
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


def _assignment(db, goal_id: str):
    """The goal's current generation, or None for a goal with no holder."""
    return db.execute("SELECT * FROM goal_assignments WHERE goal_id=? ORDER BY generation DESC"
                      " LIMIT 1", (goal_id,)).fetchone()


def owner(db, goal_id: str, record: dict[str, Any]) -> str:
    """WHO REPORTS ON A GOAL, decided in this one place (review H13): its
    current assignment's holder — released or not, so a releaser's later
    report is known as a former holder's — and for a goal never assigned (the
    session's) whoever set it. Every reader asks this: the report rule, the
    independence of a verification, `GET /goals/{id}`'s `holder`."""
    held = _assignment(db, goal_id)
    if held is not None:
        return held["assignee_id"]
    return (record.get("target") or {}).get("participant") or record.get("issuer", "")


def words_by(db: sqlite3.Connection, goal_id: str) -> dict[str, Any] | None:
    """Who wrote the words this goal has, and at which revision: `{by, revision}`.

    NOT `goals.author_id`, which is whoever made the LAST revision. Giving the goal on with its words as they are is one,
    and whoever did that was then told «your words were changed», was a party to a dispute over words they had never
    written, and stood before the next holder as their author. So: the first of the present unbroken run of the same words."""
    row = db.execute(
        "SELECT author_id, revision FROM goal_revisions WHERE goal_id=? AND revision > COALESCE((SELECT MAX(o.revision) FROM"
        " goal_revisions o, goals g WHERE g.goal_id=? AND o.goal_id=g.goal_id AND o.digest != (SELECT digest FROM goal_revisions"
        " WHERE goal_id=g.goal_id AND revision=g.revision)), 0) ORDER BY revision LIMIT 1", (goal_id, goal_id)).fetchone()
    return {"by": row["author_id"], "revision": int(row["revision"])} if row is not None else None


def checks_by(db: sqlite3.Connection, goal_id: str) -> dict[str, Any] | None:
    """`words_by`, of the CHECKS alone: what the holder is held to, and the verifier goes by."""
    row = db.execute(
        "SELECT author_id, revision FROM goal_revisions WHERE goal_id=? AND revision > COALESCE((SELECT MAX(o.revision) FROM"
        " goal_revisions o WHERE o.goal_id=? AND json_extract(o.content, '$.acceptance') IS NOT (SELECT json_extract(n.content,"
        " '$.acceptance') FROM goal_revisions n JOIN goals g ON g.goal_id=n.goal_id AND g.revision=n.revision WHERE n.goal_id=?)), 0)"
        " ORDER BY revision LIMIT 1", (goal_id, goal_id, goal_id)).fetchone()
    return {"by": row["author_id"], "revision": int(row["revision"])} if row is not None else None


def of_the_side(db: sqlite3.Connection, one: str, of: str) -> bool:
    """Is `one` that member, or an agent launched by it or for it? NOT whoever launched it, nor another agent of the same
    machine: with one person and a team on one machine everybody would be everybody's side, and a fresh agent began
    with the rejections of the one before it."""
    from ..parties import beneath
    from .launch_invites import host_marks, marks
    return beneath({**host_marks(db), **marks(db)}, one, of)


def checks_said(db: sqlite3.Connection, goal_id: str, **roles: str) -> dict[str, Any]:
    """`{"checks_by": {by, revision, side}}` where somebody changed the checks since the goal was set, else {}. `side`: which
    of `roles` (holder, reporter, verifier) that one is, or is of the side of.

    SAID AND NOT REFUSED (decided 2026-12-24): any member may change them, its holder too, and with two members a
    refusal would leave nobody to verify. So it is said where somebody verifies."""
    found = checks_by(db, goal_id)
    # A PART IS BORN WITH THE CHECKS OF WHOEVER CUT IT, its own holder as a rule: said from its first revision.
    if found is None or found["revision"] <= 1 and goal_parts.of(db, goal_id) is None:
        return {}
    return {"checks_by": {**found, "side": [role for role, who in roles.items() if of_the_side(db, found["by"], who)]}}


def superseded(db: sqlite3.Connection, goal_id: str) -> dict[str, Any] | None:
    """The report that a change of the goal took back, with its evidence, while nobody has reported since; else None."""
    row = db.execute("SELECT s.* FROM goal_superseded s WHERE s.goal_id=? AND NOT EXISTS (SELECT 1 FROM goal_reports r WHERE"
                     " r.goal_id=s.goal_id AND r.revision>=s.now_at) ORDER BY s.revision DESC LIMIT 1", (goal_id,)).fetchone()
    if row is None:
        return None
    last = db.execute("SELECT evidence, at FROM goal_reports WHERE goal_id=? AND revision=? ORDER BY at DESC, rowid DESC LIMIT 1",
                      (goal_id, row["revision"])).fetchone()
    return {"by": row["reporter_id"], "revision": int(row["revision"]), "changed_by": row["by_id"], "changed_to": int(row["now_at"]),
            "evidence": json.loads(last["evidence"]) if last is not None else [], "at": last["at"] if last is not None else row["at"]}


def take_back(db: sqlite3.Connection, row: sqlite3.Row, by: str, now_at: int, now: float) -> bool:
    """Note that the change `by` somebody, to revision `now_at`, takes back the report this goal had. Had it one?"""
    if row["state"] != "reported":
        return False
    db.execute("INSERT OR REPLACE INTO goal_superseded (goal_id, revision, reporter_id, by_id, now_at, at) VALUES (?,?,?,?,?,?)",
               (row["goal_id"], int(row["revision"]), row["reported_by"], by, now_at, now))
    return True


def carry(db: sqlite3.Connection, goal_id: str, was: int, now_at: int, now: float, generation: int, since: int | None = None) -> None:
    """What stands against its holder goes along with a change from the holder's OWN SIDE: how often its work was sent back,
    and what it promised and has not shown. All of it is counted by revision, and a holder cleared it by changing a word;
    or by letting the goal go and taking it again, which is a new generation (`since`, where it is not the same one)."""
    db.execute("INSERT OR REPLACE INTO goal_sent_back (goal_id, revision, generation, times, at) SELECT goal_id, ?, ?, times, at"
               " FROM goal_sent_back WHERE goal_id=? AND revision=? AND generation=?",
               (now_at, generation if since is None else since, goal_id, was, generation))
    for kind in [p["evidence_kind"] for p in promises_of(db, goal_id, was, now) if not p["kept"]]:
        db.execute("INSERT OR REPLACE INTO goal_promises (goal_id, revision, evidence_kind, promiser_id, due_at, note, at) SELECT goal_id, ?,"
                   " evidence_kind, promiser_id, due_at, note, at FROM goal_promises WHERE goal_id=? AND revision=? AND evidence_kind=?",
                   (now_at, goal_id, was, kind))
        db.execute("INSERT INTO goal_renewals (goal_id, revision, evidence_kind, at) SELECT goal_id, ?, evidence_kind, at FROM goal_renewals"
                   " WHERE goal_id=? AND revision=? AND evidence_kind=?", (now_at, goal_id, was, kind))


#: What a request settles beside the words and checks, which a new one that is silent about it takes away.
SETTLED = ("scope", "depends_on", "budget", "ownership", "subagents")


def last_seq(db: sqlite3.Connection) -> int:
    """The highest seq the event log has given out – inside an operation's
    commit, that operation's own event, which is written before it is applied.

    From SQLite's own counter, not MAX(seq): a report past its budget has its
    event removed again (`report_budget`), and the seq it had is still the one
    its evidence is known by."""
    row = db.execute("SELECT seq FROM sqlite_sequence WHERE name='events'").fetchone()
    return int(row[0]) if row is not None else 0


def evidence_seq(db: sqlite3.Connection, goal_id: str) -> int | None:
    """The event that last brought a goal evidence or a revision: what a
    finding about it is keyed by. 0 when its revision is from before the seq
    was kept; None when there is no such goal."""
    row = db.execute(
        "SELECT MAX(r.seq, COALESCE((SELECT MAX(a.seq) FROM goal_evidence_arrivals a WHERE"
        " a.goal_id=g.goal_id AND a.revision=g.revision), 0)) FROM goals g JOIN goal_revisions r"
        " ON r.goal_id=g.goal_id AND r.revision=g.revision WHERE g.goal_id=?", (goal_id,)).fetchone()
    return int(row[0]) if row is not None else None


def _forget_items(db: sqlite3.Connection, goal_id: str, before: int | None = None) -> None:
    """Drop what revisions before `before` were shown; all of it without one."""
    db.execute("DELETE FROM goal_items_shown WHERE goal_id=? AND revision < ?",
               (goal_id, 2**62 if before is None else before))


def _arrived(db, goal_id: str, revision: int, evidence: list[dict[str, Any]], now: float) -> None:
    """Note that a holder's report carried evidence, by kind.

    AN ITEM ARRIVES ONCE A REVISION. A holder that attaches one old test run to
    every «working» would otherwise look as though it moved, which is the
    fresh heartbeat in another field; and remembering only the last ones sent
    let two old runs, sent in turn, do the same (review R7H-10)."""
    shown = db.execute("SELECT COUNT(*) FROM goal_items_shown WHERE goal_id=? AND revision=?",
                       (goal_id, revision)).fetchone()[0]
    fresh = set()
    for kind, item in dict.fromkeys((item["kind"], item["id"]) for item in evidence):
        if shown >= MAX_ITEMS_SHOWN:
            break
        digest = hashlib.sha256(f"{kind}\0{item}".encode()).digest()[:16]
        if db.execute("INSERT OR IGNORE INTO goal_items_shown (goal_id, revision, item) VALUES (?,?,?)",
                      (goal_id, revision, digest)).rowcount:
            shown += 1
            fresh.add(kind)
    for kind in fresh:
        db.execute("INSERT INTO goal_evidence_arrivals (goal_id, revision, evidence_kind, at, seq)"
                   " VALUES (?,?,?,?,?) ON CONFLICT(goal_id, revision, evidence_kind) DO UPDATE SET"
                   " at=excluded.at, seq=excluded.seq", (goal_id, revision, kind, now, last_seq(db)))


def said_of_subagents(db: sqlite3.Connection, goal_id: str) -> dict[str, Any]:
    """`{"subagents": "unsupported"}` for a goal that asks for some, held by a participant whose CLI is not known to have any
    (R3.10): said to whoever gives it, by what that participant published. Its holder does the work itself, as ever."""
    row, held = _row(db, goal_id), _assignment(db, goal_id)
    if held is None or held["state"] != "active" or json.loads(row["record"]).get("subagents") is not True:
        return {}
    found = db.execute("SELECT doc FROM capabilities WHERE participant_id=?", (held["assignee_id"],)).fetchone()
    doc = json.loads(found["doc"] or "{}") if found is not None else {}
    native = (doc.get("delegation") or {}).get("native") if isinstance(doc, dict) else None
    return {"subagents": "unsupported"} if native is False else {}


def _assign(db, goal_id: str, assignee: str, revision: int, now: float) -> int:
    current = _assignment(db, goal_id)
    generation = (int(current["generation"]) + 1) if current else 1
    db.execute("INSERT INTO goal_assignments (goal_id, generation, assignee_id, state,"
               " from_revision, updated_at) VALUES (?,?,?,?,?,?)",
               (goal_id, generation, assignee, "active", revision, now))
    # NOTHING IS BEGUN BY A NEW HOLDER. The stage is the word of whoever held it before: left standing, a
    # goal released while «working» counted as begun by somebody who had not seen it, so it was typed past
    # the policy's number, and one released while «blocked» was theirs to unblock.
    db.execute("UPDATE goals SET stage='' WHERE goal_id=?", (goal_id,))
    return generation


#: Late results kept per goal from former holders. Each is evidence for a
#: reviewer, and a reviewer reads a handful; the status budget (96 a minute)
#: would otherwise let one former holder add about 138,000 rows a day at the
#: ~250 bytes measured for a two-item evidence body. Past this the result is
#: refused rather than an older one dropped: the first reports are the ones
#: that say what was done before the hand-over.
MAX_LATE_RESULTS_PER_GOAL = 64

#: Evidence items one revision is remembered to have been shown: the ordinary
#: reports it may write events for (256, `report_budget`) times the items one
#: may carry (16). At 256 items sixteen full reports filled it, and a promised
#: commit delivered after them was never an arrival (review R8H-3). Past it
#: more items are a loop, and such a goal is seen to stall instead of seeming to
#: move for ever. Full, it takes 262 KB, whatever the ids' length
#: (test_a_revision_remembers_every_item_its_reports_can_carry).
MAX_ITEMS_SHOWN = 256 * 16

#: Stages a holder reports to say how work in flight ended after a cancel.
RECONCILING = ("stopped", "finished_anyway", "uncertain")
#: Stages that mean work was under way when a goal was cancelled.
IN_FLIGHT = ("started", "working", "blocked")


#: Stages that say a goal was put before its agent, whatever became of it then.
STARTED = ("submitted", "started", "working", "blocked", "stopped", "finished_anyway", "uncertain")
#: Those of them in which its holder says that nobody works on it, so that it takes nobody's place. A goal
#: refused at delivery is reported `stopped`: with an agent replaced while three goals waited for it, those
#: three kept every further goal from whoever came after it. Not `blocked`, which goes on when it is
#: answered, and not `uncertain`, which may be under way.
LET_LIE = ("stopped", "finished_anyway")


def _policy(db: sqlite3.Connection) -> dict[str, Any]:
    """The session's policy as it stands inside this commit; {} for one that says nothing."""
    row = db.execute("SELECT body FROM session_policy ORDER BY revision DESC LIMIT 1").fetchone()
    body = json.loads(row["body"] or "{}") if row is not None else {}
    doc = body.get("policy") if isinstance(body, dict) else None
    return doc if isinstance(doc, dict) else {}


def _limit(db: sqlite3.Connection, name: str) -> int:
    """A limit of the session's policy as it stands inside this commit."""
    from .policy import DEFAULT_SESSION_POLICY
    limits = _policy(db).get("limits")
    found = limits.get(name) if isinstance(limits, dict) else None
    return found if type(found) is int else DEFAULT_SESSION_POLICY["limits"][name]


#: How long a released goal is left to a person before a daemon may choose who has it next. Whoever
#: released it to give it to somebody by hand types a second command, and reads a name first.
CHOICE_WAIT = 120.0


#: What a holder's agent says of its work, which no machine's receipt takes back.
AT_WORK = ("started", "working", "blocked")


def _overtaken(db: sqlite3.Connection, goal_id: str, revision: int, generation: int, said: str, receipt: str) -> bool:
    """Is this receipt (`goal.ack`) older than what is known of the goal by now?

    THE TWO COME BY DIFFERENT WAYS. The listener's receipts wait in the outbox when the hub does not answer, and the
    agent's own report is sent by its command at once: so «stored» arrived after «blocked», and the goal was one that
    nobody had begun, blocked for nobody, and free for a daemon's choice to be overruled. Of THIS revision and THIS holder:
    a goal changed or given on is stored and submitted anew. And «submitted» does count after «stopped» or «uncertain»,
    which is what a goal typed a second time says."""
    if db.execute("SELECT 1 FROM goal_begun WHERE goal_id=? AND revision=? AND generation=?", (goal_id, revision, generation)).fetchone() is None:
        return False
    return receipt == "stored" or said in AT_WORK


def unheld(db: sqlite3.Connection, goal_id: str) -> dict[str, Any] | None:
    """Why nobody holds a goal that somebody held, and since when; None while it is held, or never was.

    TWO WAYS AND NO THIRD: its holder released it, or was removed from the session. An agent that is
    silent, stalled or away still holds it, and may still be writing."""
    held = _assignment(db, goal_id)
    if held is None:
        return None
    if held["state"] == "released":
        left = db.execute("SELECT 1 FROM goal_left WHERE goal_id=? AND generation=?", (goal_id, held["generation"])).fetchone()
        return {"why": "released", "since": held["updated_at"], "generation": int(held["generation"]),
                **({"left": True} if left is not None else {})}
    gone = db.execute("SELECT revoked FROM participants WHERE id=?", (held["assignee_id"],)).fetchone()
    if held["state"] == "active" and (gone is None or gone["revoked"]):
        return {"why": "holder_removed", "since": None, "generation": int(held["generation"])}
    return None


def held_before(db: sqlite3.Connection, goal_id: str) -> list[str]:
    """Everybody who held it and does not now, the last first: each let it go, was removed, or was chosen by a
    daemon and overruled. No daemon chooses any of them for this goal again; a person may."""
    return list(dict.fromkeys(row["assignee_id"] for row in db.execute(
        "SELECT a.assignee_id FROM goal_assignments a WHERE a.goal_id=? AND NOT (a.state='active' AND a.generation="
        "(SELECT MAX(generation) FROM goal_assignments WHERE goal_id=a.goal_id)) ORDER BY a.generation DESC", (goal_id,))))


def _overruled(db: sqlite3.Connection, row: sqlite3.Row, held: sqlite3.Row) -> dict[str, Any] | None:
    """The choice that giving the goal to somebody else overrules, or None where it must be released first.

    MEANT FOR A PERSON, and ANY MEMBER'S PROGRAM CAN DO IT, whoever let the goal go included: the hub cannot tell. It
    gives nobody more than they had (review R23-7): in the moment before the choice each could give it to anybody.

    THE ONE EXCEPTION to «released first» (the lead's decision, 2026-12-22), and it ends when the goal is begun:
    nobody asked for that holder, so nobody need wait for its word. BEGUN BY WHAT THE HUB WAS TOLD: a goal typed a
    moment ago, whose report is still on its way, goes through here, and then two agents have read it. The first
    is told that it moved (`followup_notices.MOVED`).

    NOR ONE THAT ITS HOLDER HAS CUT INTO PARTS, which is something done about it, whatever its stage: the parts went
    on, and somebody else had a whole that they did not cut (review R25-7).

    NOR ONE THAT IS REPORTED: a report with no word before it leaves the stage empty, and the finished work went
    unverified while somebody began it again. `blocked` and `uncertain` are begun (`STARTED`): a blocked one goes on
    when it is answered, and nobody can say that an uncertain one is not being worked on."""
    if row["state"] != "active" or row["stage"] in STARTED or goal_parts.cut_by(db, row["goal_id"], held["assignee_id"]) or db.execute(
            "SELECT 1 FROM goal_chosen WHERE goal_id=? AND generation=?", (row["goal_id"], held["generation"])).fetchone() is None:
        return None
    return {"holder": held["assignee_id"], "generation": int(held["generation"])}


def _name(db: sqlite3.Connection, participant: str) -> str:
    row = db.execute("SELECT name FROM participants WHERE id=?", (participant,)).fetchone()
    return row["name"] if row is not None else ""


def _own_word(db: sqlite3.Connection, participant: str) -> str:
    """What this participant's own machine says of goals nobody holds; "" where its owner said nothing."""
    row = db.execute("SELECT doc FROM capabilities WHERE participant_id=?", (participant,)).fetchone()
    doc = json.loads(row["doc"] or "{}") if row is not None else {}
    said = doc.get("assign") if isinstance(doc, dict) else None
    return said if isinstance(said, str) else ""


def _may_be_chosen(db: sqlite3.Connection, op: dict[str, Any], row: sqlite3.Row, issuer_id: str, now: float) -> None:
    """A DAEMON'S CHOICE of who has a goal next, or a refusal (R3.12 E).

    DECIDED HERE, INSIDE THE COMMIT, AND ONCE. Two daemons can each believe they are the one to choose:
    after the first of them the goal is held at another generation, and the second is refused
    `already_chosen`. Not `conflict`, which would keep its edit aside for a person to read. And what
    limits the automation is asked here again, whatever the daemon that sent this had read.

    OFF UNTIL SOMEBODY SWITCHES IT ON, by the rule of the daemon that chooses (`review_followup.assigning`): the
    session's policy for everybody, or the CHOOSER's machine for what its own daemon does; an `off` that was said is
    stronger. With only an `off` refused, any member could send one where nobody had switched it on, and the record
    said «given by a daemon» with figures that member made up (review R23-6)."""
    goal_id, body, chosen = row["goal_id"], op["body"], op["body"]["chosen"]
    wanted = (op.get("target") or {}).get("participant")
    if not wanted or "intake" in op or set(body) - {"goal_id", "chosen"} or set(op["target"]) != {"participant"}:
        raise Refused(400, "bad_choice", "a choice names who has the goal next, and changes nothing else of it")
    words = (_policy(db).get("assign"), _own_word(db, issuer_id))
    if "off" in words or not {"running", "start"} & set(words):
        raise Refused(403, "assigning_off", "a goal nobody holds is left to a person here: neither this session's policy nor "
                                            "the machine that chose has switched that on, or one of them has it off")
    free = unheld(db, goal_id)
    if row["state"] != "active":
        raise Refused(409, "not_open", f"{goal_id} is {row['state']}: there is nothing to give anybody")
    if free is None or free["generation"] != chosen["generation"] or op["expected_revision"] != int(row["revision"]):
        raise Refused(409, "already_chosen", f"{goal_id} is not the goal nobody held that this choice was made for")
    if free.get("left"):
        raise Refused(409, "left_for_a_person", f"whoever let {goal_id} go left it for a person to give on")
    if free["why"] == "released" and now - free["since"] < CHOICE_WAIT:
        raise Refused(409, "left_to_a_person", f"{goal_id} was released a moment ago, and a person may be giving it on",
                      retry_after=int(CHOICE_WAIT - (now - free["since"])) + 1)
    if wanted in held_before(db, goal_id):
        raise Refused(409, "held_before", f"{wanted} held {goal_id} before, and a person decides whether they have it again")
    if _own_word(db, wanted) == "off":
        # ITS OWNER'S WORD, and not left to the daemon that chooses: an older one does not read it.
        raise Refused(403, "assigning_off", f"{wanted}'s own machine takes no goal by a daemon's choice")
    escalate = _policy(db).get("escalate")
    most = escalate.get("after_failed_reassignments") if isinstance(escalate, dict) else None
    if free["generation"] > (most if type(most) is int else 2):
        raise Refused(409, "reassigned_enough", f"{goal_id} changed hands as often as the policy lets it by itself")


def exist(db: sqlite3.Connection, wanted: Any) -> None:
    """Refuse to wait for a goal that is not there, or that was cancelled: neither will ever be verified."""
    for one in dict.fromkeys(wanted or []):
        row = db.execute("SELECT state FROM goals WHERE goal_id=?", (one,)).fetchone()
        if row is None:
            raise Refused(409, "dependency_missing", f"no goal {one} to wait for")
        if row["state"] == "cancelled":
            raise Refused(409, "dependency_cancelled", f"{one} was cancelled: what waits for it would wait for good")


def check_dependencies(db: sqlite3.Connection, goal_id: str, wanted: Any) -> None:
    """Refuse a dependency that NOTHING COULD EVER MEET (R3.12): a goal that does not exist, one
    that was cancelled, the goal itself, or a circle. Held for any of them it would wait for good,
    and nobody would be told what for. Whatever can still be met is not refused: it is waited for."""
    for one in wanted or []:
        if one == goal_id:
            raise Refused(409, "dependency_circle", f"{one} cannot wait for itself")
        part = goal_parts.of(db, one)
        if part is not None and part["parent"] == goal_id and one in goal_parts.still_open(db, goal_id):
            raise Refused(409, "dependency_circle", f"{one} is a part of {goal_id}, and a part waits for whatever its whole waits for")
    exist(db, wanted)
    no_circle(db, goal_id, wanted)


def no_circle(db: sqlite3.Connection, goal_id: str, wanted: Any = None) -> None:
    """Refuse if a goal that this one waits for, however far away, waits for itself. `wanted`: what `goal_id` is to
    depend on, where its record does not say it yet.

    THREE WAYS IN WHICH ONE WAITS FOR ANOTHER, and only the first was followed (review R25-1): its dependencies; a
    whole for its open parts, since it is reported after them; a part for whatever its whole depends on. A revision
    made a whole and its part wait for each other, and both were held for good.

    EACH GOAL IS READ ONCE, when its turn comes, and its record is not kept. Read once for every goal that waits for
    it, and all of them held together, 1,000 goals of 32 dependencies cost one commit 0.27 s and 248 MiB."""
    def depends(one: str) -> list[str] | None:
        """None: it is over, and waits for nothing any more."""
        if one == goal_id and wanted is not None:
            return list(wanted)
        row = db.execute("SELECT state, record FROM goals WHERE goal_id=?", (one,)).fetchone()
        return None if row is None or row["state"] in ("verified", "cancelled") else json.loads(row["record"]).get("depends_on") or []

    def after(one: str):
        own = depends(one)
        if own is None:
            return iter(())
        part = goal_parts.of(db, one)
        return iter(dict.fromkeys([*own, *goal_parts.still_open(db, one), *((depends(part["parent"]) or []) if part is not None else [])]))
    path, open_, seen = [goal_id], [after(goal_id)], {goal_id}
    while path:
        one = next(open_[-1], None)
        if one is None:
            path.pop()
            open_.pop()
        elif one in path:
            circle = [*path[path.index(one):], one]
            raise Refused(409, "dependency_circle", f"{circle[1]} already waits for {goal_id}" if one == goal_id else
                          f"{goal_id} would wait for goals that wait for each other: {' → '.join(circle[:8])}{' …' if len(circle) > 8 else ''}")
        elif one not in seen:
            seen.add(one)
            path.append(one)
            open_.append(after(one))


def _unmet(db: sqlite3.Connection, record: dict[str, Any]) -> list[dict[str, str]]:
    found = []
    for one in dict.fromkeys(record.get("depends_on") or []):
        row = db.execute("SELECT state FROM goals WHERE goal_id=?", (one,)).fetchone()
        state = row["state"] if row is not None else "missing"
        if state != "verified":
            found.append({"goal": one, "why": "dependency", "state": state})
    return found


def _of_its_parent(db: sqlite3.Connection, goal_id: str) -> list[dict[str, str]]:
    """What the goal it is a part of waits for: a part of that is no sooner to be begun than the whole."""
    part = goal_parts.of(db, goal_id)
    return _unmet(db, json.loads(_row(db, part["parent"])["record"])) if part is not None else []


def _kept_back(db: sqlite3.Connection, row: sqlite3.Row) -> bool:
    """Does this goal, not begun, wait for something other than its holder's hands?"""
    return bool(_unmet(db, json.loads(row["record"])) or goal_parts.moved(db, row["goal_id"]) or _of_its_parent(db, row["goal_id"]))


def waits_for(db: sqlite3.Connection, goal_id: str, kept: dict[str, Any] | None = None) -> list[dict[str, str]]:
    """What this goal waits for before it is put before its agent; [] when nothing keeps it.

    SAID, NOT DONE, HERE: the holder's daemon reads it and types nothing meanwhile. One of an older
    release does not ask, and types the goal at once, as it always did.

    * `parent_moved`: it is a part of a goal that has other words now than it was cut from (`goal_parts`).
    * `dependency`: a goal it depends on, or that the goal it is a part of depends on, is not VERIFIED yet. Cancelled later, it is still waited
      for: what this goal needed was not done, and whoever set it is told.
    * `holder_busy`: its holder has as many open goals as the policy allows one agent. A goal
      stops counting when it is REPORTED, released or cancelled, or its holder says it is stopped (`LET_LIE`) – not when it is verified, or an
      agent would stand idle while somebody checks. SO A HOLDER CAN HAVE ONE MORE FOR A WHILE: the
      next one began on its report, and the report was rejected.

    A goal that was begun is never held again. Of those not begun, the one given first comes
    first, and one that waits for a dependency takes nobody's place. `_turns` has the count, and whose goals
    are held behind whose. `kept`: a list's, as in `place`."""
    row = db.execute("SELECT state, stage, record FROM goals WHERE goal_id=?", (goal_id,)).fetchone()
    if row is None or row["state"] != "active" or row["stage"] in STARTED:
        return []
    if moved := goal_parts.moved(db, goal_id):
        return moved
    if unmet := [*_unmet(db, json.loads(row["record"])), *_of_its_parent(db, goal_id)]:
        return unmet
    held = _assignment(db, goal_id)
    if held is None or held["state"] != "active":
        return []
    return _turns(db, held["assignee_id"], kept)[1].get(goal_id, [])


#: Stages in which a holder does not work on a goal it was given: another of its goals is the active one.
PUT_DOWN = ("blocked", "stopped", "finished_anyway", "uncertain")


def _own_party(db: sqlite3.Connection, who: str) -> Callable[[str], bool]:
    """Do a member and `who` work for one and the same: whoever ASKED for them, or themselves where nobody did? NOT
    WHOSE MACHINE they run on: an agent that a stranger had put on cal's machine set goals that went ahead of
    everybody's there, as cal's own (review R25-8); its askings are counted to the stranger too. BY WHAT THE HUB
    RECORDED of launches, the host's own among them, and never by what anybody says of itself. An agent its person
    joined by hand stands for itself, though it sit beside another of the same person's."""
    from ..parties import behind
    from .launch_invites import host_marks, marks
    launched = {**host_marks(db), **marks(db)}
    mine = behind(launched, who)
    return lambda other: behind(launched, other) == mine


#: How many of the holder's own party's goals may be begun before one that a stranger gave earlier has its turn. As many
#: as an agent has places by default: one round of them.
PASSED = 3


#: Who GAVE the goal of an assignment `a` to its holder: giving is a revision, and the assignment names it. NEVER WHO CHANGED
#: ITS WORDS SINCE: any member may, and a stranger's one word sent an agent's own user behind strangers, while the holder
#: put a stranger's goal ahead by a change of its own. Only a release and a give move a goal in anybody's order.
#: A PART IS WHOSE THE WHOLE IS: whoever cut it wrote the parts, and that is as a rule the holder itself. A whole that
#: nobody was given is its first setter's.
SET_BY = ("COALESCE((SELECT (SELECT r.author_id FROM goal_revisions r WHERE r.goal_id=p.parent AND r.revision=COALESCE((SELECT n.from_revision"
          " FROM goal_assignments n WHERE n.goal_id=p.parent ORDER BY n.generation DESC LIMIT 1), 1)) FROM goal_parts p WHERE"
          " p.goal_id=a.goal_id), (SELECT r.author_id FROM goal_revisions r WHERE r.goal_id=a.goal_id AND r.revision=a.from_revision))")


def _given_by(db: sqlite3.Connection, goal_id: str) -> str:
    """Whoever gave it to the holder it has or had last; its first setter where it was given to nobody."""
    row = db.execute("SELECT author_id FROM goal_revisions WHERE goal_id=? AND revision=COALESCE((SELECT from_revision FROM goal_assignments"
                     " WHERE goal_id=? ORDER BY generation DESC LIMIT 1), 1)", (goal_id, goal_id)).fetchone()
    return row["author_id"] if row is not None else ""


def _begun_by(db: sqlite3.Connection, who: str, own: Callable[[str], bool]) -> list[float]:
    """When each goal of its own party that `who` ever began was begun."""
    return [row["at"] for row in db.execute(
        f"SELECT {SET_BY} AS author_id, MIN(b.at) AS at FROM goal_assignments a JOIN goal_begun b ON b.goal_id=a.goal_id AND b.generation=a.generation"
        " JOIN goals g ON g.goal_id=a.goal_id WHERE a.assignee_id=? GROUP BY a.goal_id", (who,)) if own(row["author_id"])]


def _turns(db: sqlite3.Connection, who: str, kept: dict[str, Any] | None = None
           ) -> tuple[list[tuple[str, str]], dict[str, list[dict[str, str]]]]:
    """(the holder's open goals in order, each with its standing; what each that waits for a place waits for).

    ONE COUNT, for `waits_for` and `place` alike: two would one day hold a goal that the other calls ready.

    THE POLICY'S NUMBER is for everybody together, first come first served. BUT A GOAL SET BY THE HOLDER'S OWN PARTY
    WAITS ONLY BEHIND OTHERS OF ITS OWN PARTY (review R23-3): three requests that a stranger made, settled and gave to
    an agent kept that agent's own user waiting until the agent did or dropped them. So such a goal may have ONE place
    past the number, and one at a time: a second waits behind it. Keeping a place free instead would have made two of
    the owner's three wherever agents were joined by hand, which to the hub are all strangers.

    AND A STRANGER'S GOAL WAITS FOR A BOUNDED NUMBER OF THE PARTY'S (review R25-9): with one stranger's goal in progress
    for long the party's took every place that came free, and an older one of another stranger still waited after 25 of
    them. Once `PASSED` of the party's were begun since it was given, it has the next turn at the ONE place past the
    number, unless strangers have as many goals open as the number itself. The party then waits behind its own alone, as ever.

    A GOAL IN PARTS TAKES NO PLACE IF ITS HOLDER CUT IT, who says by that that others do it. Cut by whoever handled its
    request it goes on taking its place, as if it were whole: twelve goals were put before one agent that way, none
    finished and none held (review R25-3). Whether it was begun when it was cut is not asked, since it is typed
    afterwards all the same. BUT WHAT SUCH A GOAL NEEDS TO BE DONE does not wait behind it, or with one place each would
    wait for the other for good. That has an end of its own, twice the number."""
    if kept is not None and who in kept:
        return kept[who]
    limit, in_parts, own = max(_limit(db, "concurrent_goals_per_agent"), 1), goal_parts.split(db), None
    begun, given, held_back, setter, cut = [], [], [], {}, []
    for row in db.execute(
        f"SELECT g.goal_id, g.stage, g.record, {SET_BY} AS author_id, a.updated_at, (SELECT MIN(b.at) FROM goal_begun b"
        " WHERE b.goal_id=g.goal_id AND b.generation=a.generation) AS begun_at"
        " FROM goal_assignments a JOIN goals g ON g.goal_id=a.goal_id"
            " WHERE a.assignee_id=? AND a.state='active' AND g.state='active' ORDER BY a.updated_at, g.goal_id", (who,)):
        setter[row["goal_id"]] = row["author_id"]
        if row["goal_id"] in in_parts and (row["stage"] in STARTED or goal_parts.cut_by(db, row["goal_id"], who)):
            # NOTHING OF IT IS ITS HOLDER'S TO DO while a part is open, as with one put down.
            theirs = row["stage"] not in LET_LIE and not goal_parts.cut_by(db, row["goal_id"], who)
            begun.append((row["begun_at"] or row["updated_at"], row["goal_id"], "blocked" if theirs else "stopped"))
            cut += [row["goal_id"]] if theirs else []
        elif row["stage"] in STARTED:
            begun.append((row["begun_at"] or row["updated_at"], row["goal_id"], row["stage"]))
        else:
            (held_back if _kept_back(db, row) else given).append(row)
    begun.sort()
    everything, placed, waits = [g for _, g, stage in begun if stage not in LET_LIE], [], {}
    cut += [row["goal_id"] for row in given if row["goal_id"] in in_parts]
    needed, since = goal_parts.needed(db, cut) if cut else set(), None
    for row in given:
        goal_id = row["goal_id"]
        taken, beside = everything, [g for g in everything if g not in cut]
        if goal_id in needed and (len(everything) < 2 * limit or len(beside) >= limit):
            taken = beside
        if len(taken) >= limit:
            own = own or _own_party(db, who)
            ours = [g for g in taken if own(setter[g])]
            # PAST THE NUMBER BY ONE OF THESE already, or as many of them as the number allows: behind those. What
            # strangers have past it, begun before the number went down, is not held against the party.
            mine = own(setter[goal_id])
            if not mine and len(taken) == limit and len(ours) > 0:
                since = _begun_by(db, who, own) if since is None else since
                if sum(at > row["updated_at"] for at in since) >= PASSED:
                    everything.append(goal_id)
                    placed.append(goal_id)
                    continue
            if not mine or len(ours) >= limit or min(len(taken) - limit, len(ours)) >= 1:
                behind = (ours if mine else taken)[:limit]
                waits[goal_id] = [{"goal": one, "why": "holder_busy", "holder": who} for one in behind]
                held_back.append(row)
                continue
        everything.append(goal_id)
        placed.append(goal_id)
    held_back.sort(key=lambda r: (r["updated_at"], r["goal_id"]))
    found = [*((g, "put down" if stage in PUT_DOWN else "ready") for _, g, stage in begun),
             *((g, "put down" if g in cut else "ready") for g in placed), *((r["goal_id"], "held") for r in held_back)], waits
    if kept is not None:
        kept[who] = found
    return found


def place(db: sqlite3.Connection, goal_id: str, kept: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """Where a goal stands among its holder's open ones: which is THE ACTIVE ONE, and in what order the
    others come. None for a goal nobody holds, or one reported, verified or cancelled.

    `{"standing": "active" | "ready" | "held", "n": 1.., "of": how many, "active": its id or None}`.
    A holder may have several (the policy says how many), and its agent has one `/goal`: somebody has
    to say which. HERE, and not in each daemon, or two readers would name two.

    * First those that were begun, the one begun first coming first; then those that may be, as they were
      given; then the HELD ones (`waits_for` says for what), as they were given.
    * The active one is the first that is neither held nor put down (`PUT_DOWN`). So a goal given later
      never takes the place of the one its agent is at, and a blocked one lets the next by.

    THE HOLDER'S OWN WORDS DO NOT CHOOSE: with two begun it may be at the second, and this says the first.

    One of constant size on each record, and not the whole order: 200 goals of one holder, listed,
    would have carried it 200 times. `kept` is that list's: the order is read once for each holder."""
    held = _assignment(db, goal_id)
    if held is None or held["state"] != "active":
        return None
    order = _turns(db, held["assignee_id"], kept)[0]
    active = next((g for g, standing in order if standing == "ready"), None)
    for n, (one, standing) in enumerate(order, 1):
        if one == goal_id:
            return {"standing": "active" if one == active else "held" if standing == "held" else "ready",
                    "n": n, "of": len(order), "active": active}
    return None


def left_waiting(db: sqlite3.Connection, *cancelled: str) -> list[dict[str, str]]:
    """The goals not begun that wait for one just cancelled (`for`), each with who is to be told: whoever made its last
    revision, and whoever SET it, who heard nothing once somebody else had changed a word."""
    return [{"goal": row["goal_id"], "setter": who, "for": goal_id} for goal_id in cancelled for row in db.execute(
        "SELECT g.goal_id, g.author_id, g.record, g.stage, (SELECT r.author_id FROM goal_revisions r WHERE r.goal_id=g.goal_id AND"
        " r.revision=1) AS first FROM goals g WHERE g.state='active' AND instr(g.record, ?) > 0",
        (json.dumps(goal_id),)).fetchall() for who in dict.fromkeys((row["author_id"], row["first"])) if who
        if row["stage"] not in STARTED and goal_id in (json.loads(row["record"]).get("depends_on") or [])][:64]     # 32 goals, two to be told of each


def _said_of_waiting(db: sqlite3.Connection, goal_id: str) -> dict[str, Any]:
    waits = waits_for(db, goal_id)
    return {"waits_for": waits} if waits else {}


def create(db: sqlite3.Connection, goal_id: str, record: dict[str, Any], issuer_id: str, op_id: str, now: float) -> None:
    """The rows of a goal at its first revision."""
    db.execute("INSERT INTO goals (goal_id, revision, state, record, author_id, updated_at)"
               " VALUES (?,?,?,?,?,?)", (goal_id, 1, "active", json.dumps(record), issuer_id, now))
    db.execute("INSERT INTO goal_revisions (goal_id, revision, content, digest, op_id,"
               " author_id, created_at, seq) VALUES (?,?,?,?,?,?,?,?)",
               (goal_id, 1, json.dumps(_content(record)), _digest(_words(record)), op_id, issuer_id, now, last_seq(db)))


def cancel(db: sqlite3.Connection, row: sqlite3.Row, issuer_id: str, op_id: str, now: float) -> None:
    """A goal's end by a cancel: its next revision, and what becomes of whoever held it."""
    goal_id, revision = row["goal_id"], int(row["revision"]) + 1
    _commit(db, goal_id, revision, "cancelled", {**json.loads(row["record"]), "revision": revision}, author_id=issuer_id,
            op_id=op_id, now=now, closed_by=issuer_id)
    end_subject(db, "goal", goal_id, now)
    held = _assignment(db, goal_id)
    if held is not None and held["state"] == "active":
        # WORK IN FLIGHT IS NOT UNDONE BY A RECORD (4.5): if the holder
        # had started, the assignment stays UNRESOLVED until it says
        # how it ended — stopped, finished anyway, or uncertain.
        in_flight = row["stage"] in IN_FLIGHT
        db.execute("UPDATE goal_assignments SET state=?, updated_at=? WHERE goal_id=?"
                   " AND generation=?", ("unresolved" if in_flight else "ended", now, goal_id, held["generation"]))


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
        if not goal_id.startswith("g_"):
            # A GOAL ID LOOKS LIKE ONE (review L7): «session», an op id or a
            # task id as a goal id mixed other subjects' rows into its record.
            raise Refused(400, "bad_goal_id", "a goal id begins g_")
        if db.execute("SELECT 1 FROM goals WHERE goal_id=?", (goal_id,)).fetchone():
            raise Refused(409, "goal_exists",
                          f"{goal_id} exists; revise it against its current revision")
        may_change(None)
        _check_target(db, op)
        if "intake" in op:
            # FROM A READY INTAKE (S2.12): that revision, its brief unchanged,
            # once. Checked here, in the goal's own commit.
            from .intake import committed_goal
            committed_goal(db, op["intake"], body, goal_id, issuer_id, revising=False)
        check_dependencies(db, goal_id, body.get("depends_on"))
        assignee = (op.get("target") or {}).get("participant")
        if not assignee:
            # THE SESSION GOAL is one shared record (S2.11): a second while one
            # is open would split the team's objective in two.
            for open_row in db.execute("SELECT goal_id, record FROM goals WHERE state IN ('active','reported')"):
                if not (json.loads(open_row["record"]).get("target") or {}).get("participant") \
                        and goal_parts.of(db, open_row["goal_id"]) is None:
                    raise Refused(409, "session_goal_exists",
                                  "the session already has its goal; revise it instead")
        record = {**{k: v for k, v in body.items() if k != "goal_id"},
                  "goal_id": goal_id, "revision": 1, "issuer": issuer_id,
                  **({"target": op["target"]} if "target" in op else {}),
                  **({"intake": op["intake"]} if "intake" in op else {})}
        create(db, goal_id, record, issuer_id, op["op_id"], now)
        if assignee:
            _assign(db, goal_id, assignee, 1, now)
        return {"goal_id": goal_id, "revision": 1, "result": "committed", **_said_of_waiting(db, goal_id), **said_of_subagents(db, goal_id)}

    row = _row(db, body["goal_id"])
    goal_id, current = row["goal_id"], int(row["revision"])
    record = json.loads(row["record"])

    if kind == "goal.split":
        return goal_parts.apply(db, op, row, issuer_id, now, may_change=may_change)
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
        if "chosen" in body:
            _may_be_chosen(db, op, row, issuer_id, now)
        if op["expected_revision"] != current:
            # THE SECOND OF TWO EDITS: kept, not applied, not lost.
            proposal = _propose(db, subject=goal_id, based_on=op["expected_revision"],
                                current=current, kind="conflict", issuer_id=issuer_id,
                                against_id=row["author_id"], op=op, now=now)
            return {"goal_id": goal_id, "revision": current, "result": "conflict",
                    "proposal_id": proposal}
        if kind == "goal.cancel":
            parts = goal_parts.cancel_all(db, goal_id, issuer_id, op["op_id"], now)     # cut from it, and for nothing now
            cancel(db, row, issuer_id, op["op_id"], now)
            left = left_waiting(db, goal_id, *(p["goal_id"] for p in parts))
            # AND THE PARTS BY NAME: their holders know them by their own ids, and were told nothing.
            return {"goal_id": goal_id, "revision": current + 1, "result": "cancelled", **({"parts": parts} if parts else {}),
                    **({"left_waiting": left} if left else {})}
        _check_target(db, op)
        wanted = (op.get("target") or {}).get("participant")
        held = _assignment(db, goal_id)
        overruled, ends = None, False
        if wanted and (held is None or held["assignee_id"] != wanted
                       or held["state"] != "active"):
            # TRANSFER ONLY AFTER RELEASE (4.3, 4.4: silence never authorises
            # a second writer). The holder released it, or was removed — in M2
            # the one confirmed end of write authority.
            if held is not None and held["state"] == "active":
                holder = db.execute("SELECT revoked FROM participants WHERE id=?",
                                    (held["assignee_id"],)).fetchone()
                if holder is not None and not holder["revoked"] \
                        and (overruled := _overruled(db, row, held)) is None:
                    raise Refused(409, "not_released",
                                  f"{goal_id} is still held by its assignee; it changes hands "
                                  "after they release it or are removed from the session")
                ends = True
        changed = {k: v for k, v in body.items()
                   if k in CONTENT and k not in ("goal_id",)}
        if "target" in op:
            changed["target"] = op["target"]
        if "intake" in op:
            # EACH REVISION NAMES THE REQUEST IT CAME FROM (review H11).
            changed["intake"] = op["intake"]
        if current >= MAX_REVISIONS:
            raise Refused(409, "revision_cap",
                          f"{goal_id} has {MAX_REVISIONS} revisions; set a new goal")
        new = {**record, **changed, "revision": current + 1}
        if "intake" in op:
            # A REVISION FROM A REQUEST IS THAT REQUEST'S BRIEF: every field it
            # settled, and none it left out — a field an earlier revision had
            # and this brief dropped is dropped, not carried over (review H3).
            from .intake import BRIEF_FIELDS
            for field in (*BRIEF_FIELDS, "batch"):
                if field not in body:
                    new.pop(field, None)
        stays = not wanted or (held is not None and held["state"] == "active"
                               and held["assignee_id"] == wanted)
        past: dict[str, Any] = {}
        if stays and "intake" not in op:
            # A REVISION CHANGES SOMETHING: what the goal says, who holds it,
            # where it goes, the evidence on its record, or the request it
            # comes from. One that changed nothing was committed all the same.
            # Naming the present holder, it could have the goal typed into the
            # same thread a second time (review R7C-5); naming nobody, it still
            # took back a report and began every count again (R8H-7). Another
            # thread, or another generation of it, IS a change; one left out is
            # not another. Evidence is a change to the record, whoever the goal
            # stays with, and was once thrown away with this refusal (R8H-7).
            was, target = record.get("target") or {}, op.get("target") or {}
            elsewhere = any(k in target and target[k] != was.get(k)
                            for k in ("thread", "generation", "machine"))
            if not elsewhere and _words(new) == _words(record) and not (body.get("evidence") or []):
                if wanted:
                    raise Refused(409, "already_holder",
                                  f"{goal_id} is already held by {wanted}, and this changes nothing else")
                raise Refused(409, "nothing_changed", f"this would leave {goal_id} as it is")
        if row["state"] == "reported" and body.get("over_report") is not True:
            # REPORTED DONE WHILE THE CHANGE WAS BEING SETTLED. A report makes no revision, so the number its author read is
            # still the goal's, and the change took back a report that its author had never seen. Kept aside, as any
            # edit against what has moved; whoever means it says so. WHATEVER THE CHANGE CARRIES: a goal given on, and one put to
            # another thread of its holder's, are begun anew as well, and neither names a request.
            # AFTER THE REFUSALS ABOVE: a change that alters nothing, or takes the goal from its holder, is kept for nobody to read.
            return {"goal_id": goal_id, "revision": current, "result": "conflict", "was": "reported",
                    "proposal_id": _propose(db, subject=goal_id, based_on=current, current=current, kind="conflict", issuer_id=issuer_id,
                                            against_id=row["reported_by"], op=op, now=now)}
        # A REVISION THAT LEAVES THE WORDS ALONE puts nothing back: the goal is given on, to whoever it is.
        # ONE INDEXED LOOKUP, not every earlier revision re-read and re-hashed
        # (review G4: 8.9 ms a revise at 1,000 revisions). The digest is
        # stored with each revision when it is written.
        # Under both digests: a revision written by an earlier build has the one with its holder in it. FOUND ONLY
        # WHERE THAT HOLDER IS THE PRESENT ONE, or there was none: words put back that an earlier build recorded
        # under somebody else are taken for new ones, once, and recorded without a holder from then on.
        restores = _words(new) != _words(record) and db.execute(
            "SELECT 1 FROM goal_revisions WHERE goal_id=? AND revision<? AND digest IN (?,?) LIMIT 1",
            (goal_id, current, _digest(_words(new)), _digest(_content(new)))).fetchone() is not None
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
                                # AGAINST WHOEVER WROTE the words it would replace, and not whoever gave the goal on
                                # since: the one left out was then outside the dispute, and could be the one to decide it.
                                against_id=(words_by(db, goal_id) or {"by": row["author_id"]})["by"], op=op, now=now)
            return {"goal_id": goal_id, "revision": current, "result": "dispute",
                    "proposal_id": proposal}
        if "intake" in op:
            # ONLY NOW, when this revision WILL be committed (review H10): a
            # revise answered «conflict» or «dispute» commits nothing, so it
            # must not use up its request — or the evidence a dispute asks
            # for could never be sent with it.
            from .intake import committed_goal
            committed_goal(db, op["intake"], new, goal_id, issuer_id, revising=True)
        if (new.get("depends_on") or []) != (record.get("depends_on") or []):
            check_dependencies(db, goal_id, new.get("depends_on"))
        if ends:
            # ONLY NOW, as with the request: an edit that is kept aside ended the hold of whoever has the goal, and gave it to nobody.
            db.execute("UPDATE goal_assignments SET state='ended', updated_at=? WHERE"
                       " goal_id=? AND generation=?", (now, goal_id, held["generation"]))
        wrote = (words_by(db, goal_id) or {"by": row["author_id"]})["by"]       # before this revision is one of them
        # WHOEVER GAVE THE GOAL REMAINS ITS AUTHOR where a daemon only chose who has it next: what
        # its author is told, they are told, and not the daemon's owner. Nor whoever changed a word since.
        own = of_the_side(db, issuer_id, owner(db, goal_id, record))
        _commit(db, goal_id, current + 1, "active", new, author_id=_given_by(db, goal_id) if "chosen" in body else issuer_id,
                op_id=op["op_id"], now=now, reported_by="")
        take_back(db, row, issuer_id, current + 1, now)
        if stays and own:
            carry(db, goal_id, current, current + 1, now, int(held["generation"]) if held is not None else 0)
        if _words(new) == _words(record):
            goal_parts.follow(db, goal_id, current, current + 1)
        if wanted and (held is None or held["assignee_id"] != wanted
                       or held["state"] != "active"):
            again, allowed = _assign(db, goal_id, wanted, current + 1, now) - 1, _limit(db, "reassignments_per_task")
            if again > allowed:
                # IT GOES THROUGH, and a person is told: refusing would leave the goal with nobody.
                past = {"reassigned": {"times": again, "allowed": allowed}}
            if overruled is not None:
                past["overruled"] = overruled
            if held is not None and of_the_side(db, wanted, held["assignee_id"]):
                carry(db, goal_id, current, current + 1, now, int(held["generation"]), again + 1)      # to the same side again
            if "chosen" in body:
                # BY NAME, for whoever reads the event: whom the daemon chose, and who had it.
                past["chosen"] = {"to": _name(db, wanted), "from": _name(db, held["assignee_id"])}
                db.execute("INSERT INTO goal_chosen (goal_id, generation, by_id, said, at) VALUES (?,?,?,?,?)",
                           (goal_id, again + 1, issuer_id, json.dumps({k: v for k, v in body["chosen"].items() if k != "generation"}), now))
        if "intake" in op and _words(new) != _words(record):
            # WHOSE WORDS IT CHANGED, by id, for their daemons to say so (`followup_notices.CHANGED`): whoever handled the
            # request that set the goal, and whoever wrote the words it had until now. Its holder is handed the goal anew,
            # which says it. NOT whoever ASKED for it: who that is, only the request's two parties know, and this event
            # goes to everybody.
            from .intake import set_by
            has = _assignment(db, goal_id)
            told = [who for who in dict.fromkeys((set_by(db, goal_id), wrote, row["reported_by"])) if who and who != issuer_id
                    and not (has is not None and has["state"] == "active" and has["assignee_id"] == who)]
            if told:
                past["changed_for"] = told
            if new.get("acceptance") != record.get("acceptance"):
                past["checks_changed"] = True
                if own:
                    past["by_holder"] = True    # what it is held to, by the one who is held to it
        if "intake" in op and (altered := [k for k in ("scope", "budget", "ownership") if record.get(k) and new.get(k) and record[k] != new[k]]):
            past["altered"] = altered
        # OF WHAT IT WAITED FOR, one that is missing is enough: with two, the other alone kept it from being seen.
        if "intake" in op and (dropped := [k for k in SETTLED if record.get(k) and not new.get(k) or k == "depends_on" and
                                           set(record.get(k) or []) - set(new.get(k) or [])]):
            # SAID, for whoever reads the answer or the event: a request that is silent about what the goal waited for
            # took that away, and the goal was begun at once (review of the goal change, 1).
            past["dropped"] = dropped
        if row["state"] == "reported":
            past["was"] = "reported"
            from .intake import set_by
            has = _assignment(db, goal_id)
            # GIVEN ON, its words as they were: nobody's words changed, and whoever had reported it, and whoever set it, were
            # told nothing.
            if back := [who for who in dict.fromkeys((row["reported_by"], set_by(db, goal_id))) if who and who != issuer_id
                        and who not in past.get("changed_for", ()) and not (
                            has is not None and has["state"] == "active" and has["assignee_id"] == who)]:
                past["taken_from"] = back
        for eid in dict.fromkeys(cited):
            db.execute("INSERT OR IGNORE INTO goal_evidence (goal_id, evidence_id, revision)"
                       " VALUES (?,?,?)", (goal_id, eid, current + 1))
        return {"goal_id": goal_id, "revision": current + 1, "result": "committed", **past, **_said_of_waiting(db, goal_id), **said_of_subagents(db, goal_id)}

    holder = owner(db, goal_id, record)
    held = _assignment(db, goal_id)

    if kind in ("goal.ack", "goal.progress", "goal.complete", "goal.release"):
        # A HOLDER WHO RELEASED THE GOAL HAS LET GO of it, even before anyone
        # else takes it: its later report is a former holder's, kept as
        # evidence, not applied as though it still held the work.
        let_go = (held is not None and held["state"] == "released"
                  and held["assignee_id"] == issuer_id)
        if issuer_id != holder or (let_go and kind != "goal.release"):
            former = db.execute("SELECT generation FROM goal_assignments WHERE goal_id=? AND"
                                " assignee_id=? ORDER BY generation DESC LIMIT 1",
                                (goal_id, issuer_id)).fetchone()
            if former is not None and kind != "goal.release":
                # A LATE RESULT FROM A PREVIOUS HOLDER (4.5): kept as evidence
                # for review; it does not close, move or touch the current
                # assignment.
                kept = db.execute("SELECT COUNT(*) FROM goal_late_results WHERE goal_id=?",
                                  (goal_id,)).fetchone()[0]
                if kept >= MAX_LATE_RESULTS_PER_GOAL:
                    raise Refused(409, "late_evidence_full",
                                  f"{goal_id} already keeps {MAX_LATE_RESULTS_PER_GOAL} late "
                                  "results from former holders")
                db.execute("INSERT INTO goal_late_results (goal_id, generation, reporter_id,"
                           " kind, body, at) VALUES (?,?,?,?,?,?)",
                           (goal_id, former["generation"], issuer_id, kind, json.dumps(body), now))
                return {"goal_id": goal_id, "revision": current, "result": "late_evidence"}
            raise Refused(403, "not_target", f"only {goal_id}'s target reports on it")
        if (row["state"] == "cancelled" and kind == "goal.progress"
                and body.get("stage") in RECONCILING and held is not None
                and held["state"] == "unresolved"):
            # HOW WORK IN FLIGHT ENDED, after a cancel: accepted whatever
            # revision the holder was on, since the cancel itself moved it.
            db.execute("UPDATE goal_assignments SET state='reconciled', updated_at=? WHERE"
                       " goal_id=? AND generation=?", (now, goal_id, held["generation"]))
            db.execute("UPDATE goals SET stage=?, updated_at=? WHERE goal_id=?",
                       (body["stage"], now, goal_id))
            return {"goal_id": goal_id, "revision": current, "result": "reconciled",
                    "stage": body["stage"]}

    # From here on: reports about the work, checked against the revision they
    # name. A report about an older revision is not about this goal any more.
    if body["revision"] != current:
        raise Refused(409, "stale_revision",
                      f"{goal_id} is at revision {current}, not {body['revision']}")

    if kind == "goal.release":
        if held is None or held["state"] != "active" or held["assignee_id"] != issuer_id:
            raise Refused(409, "nothing_held", f"{goal_id} is not yours to release")
        db.execute("UPDATE goal_assignments SET state='released', updated_at=? WHERE goal_id=?"
                   " AND generation=?", (now, goal_id, held["generation"]))
        if body.get("leave") is True:
            db.execute("INSERT OR IGNORE INTO goal_left (goal_id, generation) VALUES (?,?)", (goal_id, held["generation"]))
        return {"goal_id": goal_id, "revision": current, "result": "released",
                "generation": held["generation"]}

    if kind in ("goal.ack", "goal.progress", "goal.complete"):
        if row["state"] in ("cancelled", "verified"):
            raise Refused(409, f"goal_{row['state']}", f"{goal_id} is {row['state']}")
        if "known_rejections" in body:
            # A REPORT THAT WAITED OUT A CUT (`client/kept_reports.py`). Its machine looked before it sent it, and a rejection can come between
            # the two; it does not change the revision, so nothing else here would tell. In the commit there is no between.
            times = db.execute("SELECT times FROM goal_sent_back WHERE goal_id=? AND revision=? AND generation=?",
                               (goal_id, current, int(held["generation"]) if held is not None else 0)).fetchone()
            if times is not None and times["times"] > body["known_rejections"]:
                raise Refused(409, "sent_back", f"a report on {goal_id} was sent back since this one was typed")
        _arrived(db, goal_id, current, body.get("evidence") or [], now)
        if kind == "goal.complete" and (parts := goal_parts.still_open(db, goal_id)):
            raise Refused(409, "parts_open", f"{goal_id} is in parts, and {', '.join(parts[:4])}"
                          + (f" and {len(parts) - 4} more are" if len(parts) > 4 else " are" if len(parts) > 1 else " is")
                          + " not verified or cancelled yet: report the whole when they are")
        if kind == "goal.complete":
            evidence = encode(body.get("evidence") or []).decode()
            held_for = int(body.get("held_s") or 0), int(body.get("held_least") is True)
            last = db.execute("SELECT evidence FROM goal_reports WHERE goal_id=? AND revision=?"
                              " ORDER BY at DESC, rowid DESC LIMIT 1",
                              (goal_id, current)).fetchone()
            if row["state"] == "reported" and row["reported_by"] == issuer_id:
                if last is not None and last["evidence"] == evidence:
                    # THE SAME REPORT AGAIN (review H5): answered, no event.
                    return {"goal_id": goal_id, "revision": current,
                            "result": "already_reported"}
                # A CORRECTION (review r3 F6): other evidence while still
                # reported is recorded — on the revision's report budget — and
                # the verifier reads the LATEST report.
                from .report_budget import spend
                quiet = spend(db, "goal.complete", f"goal:{goal_id}:{current}", "reported")
                db.execute("INSERT INTO goal_reports (goal_id, revision, reporter_id, evidence, at, held_s, held_least)"
                           " VALUES (?,?,?,?,?,?,?)", (goal_id, current, issuer_id, evidence, now, *held_for))
                return {"goal_id": goal_id, "revision": current, "result": "report_corrected",
                        **quiet}
            db.execute("UPDATE goals SET state='reported', reported_by=?, updated_at=?"
                       " WHERE goal_id=?", (issuer_id, now, goal_id))
            db.execute("INSERT INTO goal_reports (goal_id, revision, reporter_id, evidence, at, held_s, held_least)"
                       " VALUES (?,?,?,?,?,?,?)", (goal_id, current, issuer_id, evidence, now, *held_for))
            said = {"goal_id": goal_id, "revision": current, "result": "reported"}
            if (words := words_by(db, goal_id)) is not None and words["revision"] > 1:
                # OF WHICH WORDS: its agent may have worked on the ones before, the new line still waiting to be read.
                said["words_by"] = {**words, "at": db.execute("SELECT created_at FROM goal_revisions WHERE goal_id=? AND revision=?",
                                                              (goal_id, words["revision"])).fetchone()[0]}
            return said
        generation = int(held["generation"]) if held is not None else 0
        if kind == "goal.progress" or not _overtaken(db, goal_id, current, generation, row["stage"], body["stage"]):
            db.execute("UPDATE goals SET stage=?, updated_at=? WHERE goal_id=?",
                       (body["stage"], now, goal_id))
        if body["stage"] in STARTED:
            db.execute("INSERT OR IGNORE INTO goal_begun (goal_id, revision, generation, at) VALUES (?,?,?,?)",
                       (goal_id, current, generation, now))
        from .report_budget import spend
        subject = f"goal:{goal_id}:{current}"
        if kind == "goal.ack":
            # Per holder GENERATION: a goal given to somebody new is delivered
            # again, and its delivery evidence is new evidence.
            held_now = _assignment(db, goal_id)
            subject += f":ack:g{held_now['generation'] if held_now is not None else 0}"
        return {"goal_id": goal_id, "revision": current, "result": "noted",
                "stage": body["stage"], **spend(db, kind, subject, body["stage"])}

    if kind == "goal.verify":
        if row["state"] != "reported":
            if row["state"] == "active" and (gone := superseded(db, goal_id)) is not None:
                from ..names import quoted
                raise Refused(409, "report_taken_back", f"the report on revision {gone['revision']} of {goal_id} no longer counts: "
                              f"{quoted(_name(db, gone['changed_by']))} changed the goal since (revision {gone['changed_to']})")
            raise Refused(409, "nothing_reported", f"{goal_id} has no report to verify")
        may_verify(row, holder)
        checks = checks_said(db, goal_id, holder=holder, reporter=row["reported_by"], verifier=issuer_id)
        verified = body["result"] == "verified"
        db.execute("UPDATE goals SET state=?, closed_by=?, reported_by=?, updated_at=?"
                   " WHERE goal_id=?",
                   ("verified" if verified else "active", issuer_id if verified else "",
                    row["reported_by"] if verified else "", now, goal_id))
        if verified:
            end_subject(db, "goal", goal_id, now)
            _forget_items(db, goal_id)
        else:
            db.execute("INSERT INTO goal_sent_back (goal_id, revision, generation, times, at) VALUES (?,?,?,1,?)"
                       " ON CONFLICT(goal_id, revision, generation) DO UPDATE SET times=times+1, at=excluded.at",
                       (goal_id, current, int(held["generation"]) if held is not None else 0, now))
        if verified:
            return {"goal_id": goal_id, "revision": current, "result": "verified", **checks}
        # COUNTED AND SAID, never refused: the work may be good all the same.
        times = db.execute("SELECT times FROM goal_sent_back WHERE goal_id=? AND revision=? AND generation=?", (
            goal_id, current, int(held["generation"]) if held is not None else 0)).fetchone()[0]
        return {"goal_id": goal_id, "revision": current, "result": "rejected", **checks,
                "sent_back": {"times": int(times), "allowed": _limit(db, "retries_per_task")}}

    raise Refused(400, "kind_not_enabled", kind)


def current_goal(store) -> dict[str, Any] | None:
    """The goal the dashboard shows: the most recently changed one that is not
    cancelled, in the shape its panel draws — id, revision, objective, checks."""
    with store._lock:
        # NOT A PART OF ONE THAT WAS CANCELLED: a verified part stays, and through it the panel showed the cancelled whole.
        row = store._db.execute("SELECT g.* FROM goals g LEFT JOIN goal_parts p ON p.goal_id=g.goal_id LEFT JOIN goals w ON"
                                " w.goal_id=p.parent WHERE g.state != 'cancelled' AND COALESCE(w.state, '') != 'cancelled'"
                                " ORDER BY g.updated_at DESC LIMIT 1").fetchone()
        if row is not None and (part := goal_parts.of(store._db, row["goal_id"])) is not None:
            # THE WHOLE, not whichever of its parts moved last: the panel would show another goal at every step.
            row = store._db.execute("SELECT * FROM goals WHERE goal_id=?", (part["parent"],)).fetchone() or row
        parts = goal_parts.shown(store._db, row["goal_id"])[1] if row is not None else None
    if row is None:
        return None
    record = json.loads(row["record"])
    verified = row["state"] == "verified"
    return {**({"parts": {"verified": sum(p["state"] == "verified" for p in parts), "of": len(parts)}} if parts else {}),
            "id": row["goal_id"], "revision": int(row["revision"]),
            "objective": record.get("objective", ""), "state": row["state"],
            "stage": row["stage"],
            "checks": [{"text": text, "passed": verified}
                       for text in record.get("acceptance") or []]}


#: Goals one list answers with, and the bytes they may take: the newest first,
#: and `more` says it was cut. A session works on a handful at once; two hundred
#: open ones is a runaway, and a goal's text may be 16 KB.
MAX_LISTED = 200
MAX_LIST_BYTES = 1024 * 1024


def listed(store, viewer_id: str, after: tuple[float, str] | None = None) -> dict[str, Any]:
    """The goals this viewer may read that have not ended, the newest set first, each
    as `read` serves it – and by `read`, so there is one rule for who may.

    A reviewer has to be able to ask what there is to review: a goal that has
    produced no event on its own feed was one it could not learn of.

    CUT, IT SAYS WHERE TO GO ON (`next`, given back as `after`): what a cut
    leaves out may be the stalled ones, which are what a reviewer is looking for
    (review R10C-3).

    BY WHEN IT WAS SET, WHICH NEVER MOVES. By `updated_at` a goal reported on
    between two pages was on neither, and that was thought to be news on the
    reader's feed; past its budget a report makes no event (`report_budget`), so
    a goal somebody had worked on for long was taken for ended. Now one is on
    neither page only if it was set meanwhile, and that is always an event."""

    from .memory import catch_up
    catch_up(store)
    with store._lock:
        ids = [(r[0], r[1]) for r in store._db.execute(
            "SELECT g.goal_id, r.created_at FROM goals g JOIN goal_revisions r ON r.goal_id=g.goal_id"
            " AND r.revision=1 WHERE g.state IN ('active','reported')"
            + (" AND (r.created_at<? OR (r.created_at=? AND g.goal_id>?))" if after else "")
            + " ORDER BY r.created_at DESC, g.goal_id LIMIT ?",
            (*((after[0], after[0], after[1]) if after else ()), MAX_LISTED + 1))]
    more, found, size, seen = len(ids) > MAX_LISTED, [], 0, None
    kept_aside = proposals_for(store, viewer_id)
    orders: dict[str, Any] = {}
    for goal_id, set_at in ids[:MAX_LISTED]:
        # The lock is taken per goal: a long list must not hold up live
        # delivery. So one may have ended since the ids were read.
        goal = read(store, goal_id, viewer_id, caught_up=True, kept_aside=kept_aside, orders=orders)
        if goal is None or goal["state"] not in ("active", "reported"):
            seen = {"at": set_at, "id": goal_id}
            continue
        size += len(encode(goal))
        if found and size > MAX_LIST_BYTES:
            more = True
            break
        found.append(goal)
        seen = {"at": set_at, "id": goal_id}
    return {"goals": found, "more": more, "next": seen if more else None, "served_at": time.time()}


def read(store, goal_id: str, viewer_id: str, *, caught_up: bool = False,
         kept_aside: list[dict[str, Any]] | None = None, orders: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """One goal, whole, for `collab goal show` — or None, the same answer for
    a goal that does not exist and one this viewer may not read.

    WHO MAY READ IT is not decided here: it is whoever may read the event
    that set it, asked of `Store._reader`, the one predicate every other
    reader uses. A second rule here («participants who read operations»)
    would be right today and drift the first time goal events gained an
    audience — and an older client that negotiated no operations would read
    through this route what the feed withholds from it.

    `caught_up` and `kept_aside` are for `listed`, which has done both once."""
    from ..protocol import KIND_OP
    from .memory import catch_up
    if not caught_up:
        catch_up(store)
    with store._lock:
        row = store._db.execute("SELECT * FROM goals WHERE goal_id=?", (goal_id,)).fetchone()
        first = store._db.execute("SELECT op_id FROM goal_revisions WHERE goal_id=? AND"
                                  " revision=1", (goal_id,)).fetchone()
        if row is None or first is None:
            return None
        # THE SETTING EVENT, by its timeline row (M5.1): one indexed lookup.
        # Scanning the log for the op id held the store lock 32 ms on a
        # 100,000-event log — on an unthrottled GET, stalling live delivery.
        # The scan stays only for a goal the timeline could not hold (it
        # stopped at its cap); the operations row that maps an op id to a seq
        # is pruned after two hours, the event never is.
        located = store._db.execute("SELECT seq FROM timeline WHERE subject=? AND"
                                    " kind='goal.set' LIMIT 1", (goal_id,)).fetchone()
        if located is None and goal_parts.of(store._db, goal_id) is not None:
            # A PART WAS SET BY THE EVENT THAT SPLIT ITS PARENT, whose number is with its first revision.
            located = store._db.execute("SELECT seq FROM goal_revisions WHERE goal_id=? AND revision=1", (goal_id,)).fetchone()
        if located is not None:
            candidates = store._db.execute(
                "SELECT seq, kind, room, recipient_id, sender_id, payload FROM events"
                " WHERE seq=?", (located[0],)).fetchall()
        else:
            candidates = store._db.execute(
                "SELECT seq, kind, room, recipient_id, sender_id, payload FROM events"
                " WHERE kind=? AND instr(payload, ?) > 0", (KIND_OP, first["op_id"])).fetchall()
        held = _assignment(store._db, goal_id)
        holder = owner(store._db, goal_id, json.loads(row["record"]))
        late = store._db.execute("SELECT COUNT(*) FROM goal_late_results WHERE goal_id=?",
                                 (goal_id,)).fetchone()[0]
        from .report_budget import quiet_now, spent
        budget = spent(store._db, f"goal:{goal_id}:{int(row['revision'])}")
        latest = store._db.execute(
            "SELECT reporter_id, evidence, at, held_s, held_least FROM goal_reports WHERE goal_id=? AND revision=?"
            " ORDER BY at DESC, rowid DESC LIMIT 1", (goal_id, int(row["revision"]))).fetchone()
        report = ({"by": latest["reporter_id"], "evidence": json.loads(latest["evidence"]),
                   "at": latest["at"], **({"held_s": latest["held_s"], "held_least": bool(latest["held_least"])} if latest["held_s"] else {})} if latest is not None else None)
        promises = promises_of(store._db, goal_id, int(row["revision"]), time.time())
        evidence_at = store._db.execute(
            "SELECT MAX(at) FROM goal_evidence_arrivals WHERE goal_id=? AND revision=?",
            (goal_id, int(row["revision"]))).fetchone()[0]
        revision_at = store._db.execute(
            "SELECT created_at FROM goal_revisions WHERE goal_id=? AND revision=?",
            (goal_id, int(row["revision"]))).fetchone()[0]
        sent_back = store._db.execute(
            "SELECT times, at FROM goal_sent_back WHERE goal_id=? AND revision=? AND generation=?",
            (goal_id, int(row["revision"]), int(held["generation"]) if held is not None else 0)).fetchone()
        waits, stands = waits_for(store._db, goal_id, orders), place(store._db, goal_id, orders)
        part_of, parts = goal_parts.shown(store._db, goal_id)
        free, earlier = unheld(store._db, goal_id), held_before(store._db, goal_id)
        chosen = store._db.execute("SELECT by_id, said, at FROM goal_chosen WHERE goal_id=? AND generation=?",
                                   (goal_id, int(held["generation"]) if held is not None else 0)).fetchone()
        begun = store._db.execute(
            "SELECT at FROM goal_begun WHERE goal_id=? AND revision=? AND generation=?",
            (goal_id, int(row["revision"]), int(held["generation"]) if held is not None else 0)).fetchone()
        keyed_by, words = evidence_seq(store._db, goal_id), words_by(store._db, goal_id)
        checks, taken_back = checks_said(store._db, goal_id, holder=holder, reporter=row["reported_by"], verifier=viewer_id), \
            superseded(store._db, goal_id) if row["state"] == "active" else None
        from .launch_invites import within_the_host
        same_machine = bool(row["closed_by"]) and row["state"] == "verified" and within_the_host(
            store._db, row["closed_by"], {row["reported_by"] or ""})
        mine = [int(r[0]) for r in store._db.execute(
            "SELECT generation FROM goal_assignments WHERE goal_id=? AND assignee_id=?"
            " ORDER BY generation", (goal_id, viewer_id))]
    event = next((c for c in candidates
                  if ((json.loads(c["payload"]).get("body") or {}).get("op") or {})
                  .get("op_id") == first["op_id"]), None)
    if event is None or not store._reader(viewer_id)(event):
        return None
    record = json.loads(row["record"])
    return {"id": goal_id, "revision": int(row["revision"]), "state": row["state"],
            "stage": row["stage"], "objective": record.get("objective", ""),
            "acceptance": record.get("acceptance") or [],
            # MAY ITS HOLDER USE SUB-AGENTS OF ITS OWN: asked for with the brief. Null where nobody said.
            "subagents": True if record.get("subagents") is True else None,
            # WHAT ELSE ITS REQUEST SETTLED: whoever changes the goal has to settle it again, and must see it first.
            **{k: record.get(k) or None for k in SETTLED if k != "subagents"},
            # WHOSE THE WORDS ARE, and since which revision. `author` is whoever made the last one.
            "words_by": words,
            # AND WHOSE THE CHECKS, where they changed: `{by, revision, side}`, for whoever is about to verify.
            **checks,
            # A REPORT that a change took back: kept, with its evidence, and counting for nothing.
            "superseded": taken_back,
            "target": record.get("target") or None, "intake": record.get("intake") or None,
            "author": row["author_id"], "reported_by": row["reported_by"],
            "closed_by": row["closed_by"], "updated_at": row["updated_at"],
            # Verified by the host's own party of its own work (`launch_invites.note_own`).
            **({"same_machine": True} if same_machine else {}),
            # WHAT A STALL IS COUNTED FROM (R3.3), never `updated_at`, which a
            # bare «working» moves: when evidence last arrived on this
            # revision (null: none yet), and when the revision was committed.
            "evidence_at": evidence_at, "revision_at": revision_at,
            # AND WHEN ITS WORK WAS LAST SENT BACK to this holder: the time the
            # report waited for its verifier was not the holder's.
            "sent_back": {"times": int(sent_back["times"]), "at": sent_back["at"]} if sent_back is not None else None,
            # WHAT A FINDING ABOUT THIS GOAL IS KEYED BY (`evidence_revision`):
            # the event that last brought it evidence or a revision. A
            # reviewer's own feed position moves with every event, and each
            # pass would ask the same question again as though on new evidence.
            # Null for a revision from before the seq was kept.
            "evidence_seq": keyed_by or None,
            "assignment": ({"generation": int(held["generation"]), "assignee": held["assignee_id"],
                            "state": held["state"]} if held is not None else None),
            # WHAT KEEPS IT from being put before its agent (`waits_for`): empty, or why.
            "waits_for": waits, "begun_at": begun["at"] if begun is not None else None,
            # AND WHERE IT STANDS among its holder's open goals (`place`): the active one, or which comes when.
            "place": stands,
            # WHAT IT IS A PART OF, at which revision of that; and its own parts, with who has each and how it stands.
            "part_of": part_of, "parts": parts,
            # WHY NOBODY HOLDS IT, who did before, and whether a daemon chose the holder it has (R3.12 E).
            "unheld": free, "held_before": earlier,
            "chosen": {**json.loads(chosen["said"]), "by": chosen["by_id"], "at": chosen["at"]} if chosen is not None else None,
            "late_results": int(late),
            # WHO REPORTS ON IT, as `apply` decides: the target, or for a goal
            # with none (the session's) whoever set it. And the generations
            # THIS reader held, so `collab goal progress` can tell a former
            # holder (whose report the hub keeps as late evidence) from a
            # stranger (refused) before it sends anything.
            "holder": holder,
            "your_generations": mine,
            # A SPENT REPORT BUDGET IS VISIBLE: reports on this revision still
            # move the stage, but the log no longer records them.
            "report_budget": budget, "quiet": quiet_now(budget),
            # THE LATEST REPORT on this revision, as the verifier judges it.
            "report": report,
            # THE HOLDER'S PROMISES on this revision (R3.3), each with
            # `overdue` read off the record.
            "promises": promises,
            "proposals": [p for p in (proposals_for(store, viewer_id) if kept_aside is None
                                      else kept_aside) if p["subject"] == goal_id]}


#: Promises one holder may renew on one (goal revision, evidence kind) — one
#: row each, so the table is bounded by revisions × four evidence kinds; a
#: renewal moves the due time, and this many renewals is a loop putting off a
#: deadline, not progress.
MAX_PROMISE_RENEWALS = 16


def promise(db: sqlite3.Connection, op: dict[str, Any], issuer_id: str,
            now: float) -> dict[str, Any]:
    """`checkpoint.promise`: the HOLDER of the goal's current revision says
    which evidence will exist and by when. Inside the op's commit.

    Only the holder (`owner`, and not after it released the goal), only on an
    open goal, only on its current revision. The same promise again is
    `already_promised` and writes no event; a new due time is a renewal,
    counted, and refused past `MAX_PROMISE_RENEWALS`. Whether it is KEPT is
    read off the record — `promises_of` — never inferred from activity: a
    fresh heartbeat is not progress (the plan's R3.3; the classifier that
    uses this is the daemon's)."""
    body = op["body"]
    row = _row(db, body["goal_id"])
    record = json.loads(row["record"])
    if row["state"] in ("cancelled", "verified"):
        raise Refused(409, f"goal_{row['state']}", f"{row['goal_id']} is {row['state']}")
    if body["revision"] != int(row["revision"]):
        raise Refused(409, "stale_revision",
                      f"{row['goal_id']} is at revision {row['revision']}, not {body['revision']}")
    holder = owner(db, row["goal_id"], record)
    held = _assignment(db, row["goal_id"])
    if issuer_id != holder or (held is not None and held["state"] != "active"):
        raise Refused(403, "not_target", f"only {row['goal_id']}'s holder promises on it")
    due = now + int(body["due_in_seconds"])
    kept = db.execute("SELECT due_at, note, at FROM goal_promises WHERE goal_id=? AND revision=?"
                      " AND evidence_kind=?", (row["goal_id"], body["revision"],
                                               body["evidence_kind"])).fetchone()
    note = body.get("note") or ""
    if kept is not None and abs(kept["due_at"] - due) < 1 and kept["note"] == note:
        return {"goal_id": row["goal_id"], "revision": body["revision"],
                "result": "already_promised"}
    renewals = db.execute("SELECT COUNT(*) FROM goal_renewals WHERE goal_id=? AND revision=?"
                          " AND evidence_kind=?", (row["goal_id"], body["revision"],
                                                   body["evidence_kind"])).fetchone()[0] \
        if kept is not None else 0
    if renewals >= MAX_PROMISE_RENEWALS:
        raise Refused(409, "promise_renewals",
                      f"this promise was moved {renewals} times; say what is blocking it "
                      f"(`goal.progress` blocked) instead of moving it again")
    if kept is not None:
        db.execute("INSERT INTO goal_renewals (goal_id, revision, evidence_kind, at)"
                   " VALUES (?,?,?,?)", (row["goal_id"], body["revision"], body["evidence_kind"], now))
    db.execute("INSERT INTO goal_promises (goal_id, revision, evidence_kind, promiser_id, due_at,"
               " note, at) VALUES (?,?,?,?,?,?,?) ON CONFLICT(goal_id, revision, evidence_kind)"
               " DO UPDATE SET due_at=excluded.due_at, note=excluded.note, at=excluded.at",
               (row["goal_id"], body["revision"], body["evidence_kind"], issuer_id, due, note, now))
    return {"goal_id": row["goal_id"], "revision": body["revision"],
            "result": "renewed" if kept is not None else "promised"}


def promises_of(db: sqlite3.Connection, goal_id: str, revision: int,
                now: float) -> list[dict[str, Any]]:
    """The promises on one goal revision. KEPT: evidence OF ITS KIND arrived
    after it was made, on a progress report or the completion. A checkpoint
    comes before the end of the work, so it must not take a completion to keep
    one, and evidence of another kind says nothing about it. What the evidence
    shows is not judged here: a failed test run is the test evidence promised.
    `overdue`: past its time and not kept. At most four rows (one per kind)."""
    arrived = dict(db.execute("SELECT evidence_kind, at FROM goal_evidence_arrivals WHERE"
                              " goal_id=? AND revision=?", (goal_id, revision)).fetchall())
    out = []
    for p in db.execute("SELECT evidence_kind, promiser_id, due_at, note, at FROM goal_promises"
                        " WHERE goal_id=? AND revision=? ORDER BY due_at LIMIT 8",
                        (goal_id, revision)):
        kept = arrived.get(p["evidence_kind"], -1.0) >= p["at"]
        out.append({"evidence_kind": p["evidence_kind"], "by": p["promiser_id"],
                    "due_at": p["due_at"], "note": p["note"], "kept": kept,
                    "overdue": not kept and now > p["due_at"]})
    return out


def proposals_for(store, viewer_id: str | None) -> list[dict[str, Any]]:
    """Open conflicts and disputes, for their audience only: the participant
    whose edit was kept aside and the author of the revision it collided with.
    No viewer is NOBODY (review G6): a caller that forgot to say who is asking
    gets none, never everybody's."""
    if not viewer_id:
        return []
    # Filtered IN the query: the newest fifty of everybody's, filtered after,
    # would show a viewer none of theirs once others had made fifty. SO TOO FOR
    # THE ROOM, and FIFTY OF EACH KIND: fifty late edits of a task put a goal's
    # conflict out of its author's sight, and then, that author being taken out
    # of the task's room, left the list empty.
    columns = "p.id, p.subject, p.based_on, p.current, p.kind, p.issuer_id, p.against_id, p.created_at"
    mine = "(p.issuer_id=? OR p.against_id=?)"
    with store._lock:
        found = store._db.execute(
            f"SELECT {columns}, 1 AS seen FROM proposals p WHERE {mine} AND substr(p.subject, 1, ?) != ?"
            " ORDER BY p.created_at DESC LIMIT 50", (viewer_id, viewer_id, len(TASK), TASK)).fetchall()
        found += store._db.execute(
            f"SELECT {columns}, {IN_REACH} AS seen FROM proposals p JOIN tasks t ON t.id = substr(p.subject, ?)"
            f" WHERE {mine} AND substr(p.subject, 1, ?) = ? AND (seen OR p.issuer_id=?)"
            " ORDER BY p.created_at DESC LIMIT 50",
            (viewer_id, len(TASK) + 1, viewer_id, viewer_id, len(TASK), TASK, viewer_id)).fetchall()
    out = []
    for row in sorted(found, key=lambda r: -r["created_at"]):
        one = dict(row)
        if not one.pop("seen"):
            # THE SENDER'S OWN, of a task in a room they were taken out of: the
            # id alone, which they were given when it was kept. It counts against
            # their bound, and what they cannot name they cannot end.
            one.update(subject="", based_on=0, current=0, against_id="")
        out.append(one)
    return out


#: Whether the reader (one parameter) may read the room of task `t`: anybody
#: may, but a private room's members only. Somebody taken out of it is a party
#: to an edit still and a member no longer, so this is asked at every read.
IN_REACH = ("NOT EXISTS (SELECT 1 FROM rooms r WHERE r.name=t.room AND r.private=1 AND NOT EXISTS"
            " (SELECT 1 FROM room_members m WHERE m.room=r.name AND m.participant_id=?))")


def withdraw(store, proposal_id: str, by_id: str) -> bool:
    """End a kept-aside edit: by the participant who sent it, or by the author
    of the revision it collided with — its two parties, and nobody else.
    False when there is no such proposal for this participant (the same answer
    whether it never existed or is somebody else's).

    ITS SENDER ALWAYS MAY, also from outside the private room its task is in:
    it counts against that sender's bound, for goals and open tasks alike. The
    other party only while they can read the task."""
    with store._lock:
        cur = store._db.execute(
            "DELETE FROM proposals WHERE id=? AND (issuer_id=? OR (against_id=? AND (substr(subject, 1, ?) != ?"
            f" OR EXISTS (SELECT 1 FROM tasks t WHERE t.id = substr(proposals.subject, ?) AND {IN_REACH}))))",
            (proposal_id, by_id, by_id, len(TASK), TASK, len(TASK) + 1, by_id))
        store._db.commit()
    return cur.rowcount == 1
