"""The issue key: one shared finding, one question per condition (R3.4 and 4.2, the hub half).

Several reviewers watch the same session. When two of them see the same
stall, the hub must record ONE finding, not two; when one asks the agent about
it, nobody asks the same question again until the evidence changes («One
question per condition digest»). Plan 4.2, «Separate issue identity»:

    a unique hub key over the session, authorized audience, subject, condition
    and evidence revision. Grant one current handler a versioned claim and
    reject stale claims. A resolved condition that recurs gets a fresh
    generation. A matching text hash alone cannot suppress an intentional
    second request.

THE KEY is (audience, subject and its kind, condition, evidence_revision) — the
text of a note or a question is never part of it. The audience of these kinds is the
session today (their contract `Spec`), so the audience part is «session».

* `review.finding` — the first for a key opens the issue (generation 1, the
  finder its handler) and is `recorded`; another for the same key is
  `coalesced`: answered, kept in the ledger, NO event (`UNCHANGED`). A finding
  on the same subject and condition at a HIGHER evidence revision replaces
  the issue and opens the next generation. That is how a condition RECURS:
  with new evidence, a fresh generation. An older revision is `stale_evidence`.
* `followup.sent` — the question about an issue, asked once per key: the
  second is refused `already_asked` until the evidence revision moves. Only
  the issue's current HANDLER asks; a handler removed from the session, or
  known not to be here, holds nothing, and the asker takes the claim at the next generation (recorded).
  A question with no finding before it opens the issue itself.
* `recovery.attempt` — one per key, like a finding, so a machine that vanished
  raises ONE recovery, however many reviewers noticed.
* `review.resolve` — THE END of an issue, and it is its REVIEWER'S to say. The
  confirmed reviewer's word is final until the evidence moves (`resolved`).
  Recording a finding makes nobody its judge: while its finder could end it,
  any member recorded one at the true evidence, ended it, and the reviewer's
  own finding and question were refused for as long as the stall lasted
  (review R7H-3). Where no reviewer is confirmed, anybody but the one it is
  about may set it aside (`set_aside`), which does not bind a reviewer that is
  confirmed later; so may a participant that is its own confirmed reviewer,
  which binds nobody else. A goal that is cancelled or verified ends its own
  (`end_subject`). Until 2026-12-21 nothing ended an issue, so ten thousand
  distinct conditions closed the table for the life of the session (R6-11).

AN EVIDENCE REVISION IS THE SEQ OF THE NEWEST EVENT IT RESTS ON — the one
number about evidence that every reader of the log agrees on. Who may choose
it is what kept going wrong. Any number at all let one finding at 2**31-1 make
every real one after it stale for good (R6-12). Any seq up to the log's end let
the stalled holder itself record one there, ahead of the reviewer, whose own
key does not move while the goal is stalled (R7H-4). So:

* A GOAL'S IS THE HUB'S TO SAY: exactly its `evidence_seq` (`goals.evidence_seq`,
  served on `GET /goals/{id}`). Lower is `stale_evidence`, higher is
  `unknown_evidence`, whoever sends it.
* FOR A PARTICIPANT OR A TASK the hub knows no such number, and takes any seq
  up to the last it gave out. There the confirmed reviewer cannot be got ahead
  of: what somebody else recorded, at whatever seq, does not make its own
  finding stale, and while it holds the issue a finding by anybody else is the
  same observation (`coalesced`), at whatever seq.
* FOR A THREAD, A MACHINE, or anything else with no reviewer the hub can name,
  the same without that protection: a member can record a finding at the log's
  end, and others are `stale_evidence` until they name a later event. Anybody
  can then do so, so it silences nobody for good.

WHO REVIEWS WHOM is `collab.review_rule`, the one rule the hub and every
daemon compute. `review.assign` is confirmed only for the reviewer that rule
selects from the roster as it is inside the commit; it used to be whatever was
sent, so a member could appoint itself reviewer of anybody, or of itself (6h,
R6-13). A reviewer in that roster publishes `review: periodic` AND is present.

WHAT KIND A SUBJECT IS, ITS SENDER SAYS (`subject_kind`), and only that kind's
table is asked. Guessed from the id, a task proposed under a participant's id,
under a machine's, or under a thread's label took that one's issues over
(reviews R7H-2, R8H-1); no list of forbidden ids closes the last, since a label
looks like nothing in particular. A participant, goal, task or dispute that
does not exist is `unknown_subject` – and so is a task in a private room to
somebody outside it. An operation about one is told to the room alone, and its
reviewer is a member of it (`private_subjects`, `_reviewer`). A thread and a
machine are taken as named, and told to everybody.

WHOEVER HOLDS THE WORK is whom a goal or a task comes down to (`about`): its
reviewer is its holder's, one assignment under the holder's id, so it changes
with the holder and there is no second one to keep in step. A dispute's
reviewer is its tie-breaker, by `decisions`' own rule. Anything else – a
machine, a chat thread, a goal nobody holds – has no reviewer the hub can
name, and anybody may follow up on it.

ANY MEMBER MAY SEND A CORRECT ASSIGNMENT: the rule decides, not the sender.

PRESENCE IS NOT IN THE ROSTER GENERATION, so a daemon that computed from the
current one can still name a reviewer that has just left, or miss one that has
just come back. That refusal is `presence_changed` and says who is selected
now, so the daemon need not guess; `not_selected` is for one no presence would
select.

A CONFIRMED REVIEWER IS ONE WHILE IT REVIEWS: a member, present, its loop on
(`_confirmed`). One that turned its loop off, with nobody to replace it, left
everybody else's follow-ups `not_reviewer` and every new assignment
`uncovered`, with no way out but removing it (review R7H-5). Until it is back or
another is confirmed, its subject stands as one with no reviewer.

A SELF-REVIEW HOLDS NOBODY BACK. A machine's one reviewer watches itself, and
that must never be what keeps others from asking about it (R6-13): its subject
stays open to anyone's follow-up, an issue it found or asked itself about can
be taken over and asked again, and one it ended itself anybody else can open
again on the same evidence.

WHAT THE HUB TAKES ON TRUST: the machine a participant says it is on, and
that a daemon that says it reviews does.

WHAT IS NOT HERE: the ladder's other steps, and the wording of a question (an
owner decision: a template or a model).

BOUNDED: ONE ROW per (subject, condition) — new evidence replaces it, so the
rows do not grow with revisions. `MAX_OPEN_ISSUES` caps the open ones and
`MAX_RESOLVED_ISSUES` the ended ones, oldest forgotten first: all a forgotten
one costs is that its generation begins at 1 again.
"""

from __future__ import annotations

import json
import sqlite3
import time
from typing import Any, Callable, NamedTuple

from .. import review_rule
from . import private_subjects

SCHEMA = """
-- (`issues`, without the kind, is a development build's; nothing reads it.)
CREATE TABLE IF NOT EXISTS review_issues (
    audience          TEXT NOT NULL,
    family            TEXT NOT NULL,
    subject_kind      TEXT NOT NULL,
    subject           TEXT NOT NULL,
    condition         TEXT NOT NULL,
    evidence_revision INTEGER NOT NULL,
    generation        INTEGER NOT NULL,
    state             TEXT NOT NULL,
    handler_id        TEXT NOT NULL,
    asked             INTEGER NOT NULL DEFAULT 0,
    at                REAL NOT NULL,
    asked_at          REAL,
    PRIMARY KEY (audience, family, subject_kind, subject, condition)
);
CREATE INDEX IF NOT EXISTS review_issues_state ON review_issues(audience, state, at);
-- WHO REVIEWS WHOM (R3.2, the hub half): one current reviewer per subject, by
-- generation, confirmed against the roster generation it was computed from.
CREATE TABLE IF NOT EXISTS review_assignments (
    subject           TEXT PRIMARY KEY,
    reviewer_id       TEXT NOT NULL,
    generation        INTEGER NOT NULL,
    roster_generation INTEGER NOT NULL,
    at                REAL NOT NULL,
    coverage          TEXT NOT NULL DEFAULT ''
);
"""

#: Open issues per session. A review pass emits findings for real conditions
#: — a few per participant per hour; ten thousand open at once is a reviewer
#: in a loop, refused rather than stored.
MAX_OPEN_ISSUES = 10_000

#: Ended issues kept, so the same evidence does not open one again. As many as
#: may be open: a session that has settled ten thousand conditions loses only
#: the memory of the oldest. MEASURED full, both caps reached: 20,000 rows of
#: ordinary ids take 3.5 MB with their indexes
#: (test_the_issue_table_costs_what_its_caps_were_set_against).
MAX_RESOLVED_ISSUES = 10_000

#: Assignments kept: one per participant, and one per dispute somebody confirmed
#: a tie-breaker for. As many as issues may be open; past it the oldest is
#: forgotten, and its subject is merely unassigned until it is confirmed again.
MAX_ASSIGNMENTS = 10_000

KINDS = frozenset({"review.finding", "followup.sent", "recovery.attempt", "review.assign",
                   "review.resolve"})


def roster_generation(db: sqlite3.Connection) -> int:
    """The roster's generation: the capabilities revision, which moves on a
    join, a removal and a capability change — what a reviewer's rendezvous
    hashing is computed over."""
    return int(db.execute("SELECT COALESCE(MAX(rev), 0) FROM capabilities").fetchone()[0])


def about(db: sqlite3.Connection, kind: str, subject: str) -> str | None:
    """The participant a subject comes down to: itself if it is one, a goal's
    holder, a task's owner; None for anything else, or for work nobody holds."""
    if kind == "participant":
        return subject
    if kind == "goal":
        goal = db.execute("SELECT record FROM goals WHERE goal_id=?", (subject,)).fetchone()
        if goal is None:
            return None
        from .goals import owner
        return owner(db, subject, json.loads(goal["record"])) or None
    if kind == "task":
        task = db.execute("SELECT owner_id FROM tasks WHERE id=?", (subject,)).fetchone()
        return (task["owner_id"] or None) if task is not None else None
    return None


def _must_exist(db: sqlite3.Connection, kind: str, subject: str, reader: str) -> None:
    from . import decisions
    from .operations import Refused
    if kind == "participant":
        there = db.execute("SELECT 1 FROM participants WHERE id=?", (subject,)).fetchone()
    elif kind == "goal":
        there = db.execute("SELECT 1 FROM goals WHERE goal_id=?", (subject,)).fetchone()
    elif kind == "task":
        there = db.execute("SELECT 1 FROM tasks WHERE id=?", (subject,)).fetchone()
    elif kind == "dispute":
        there = decisions.find(db, subject)
    else:
        return
    # SAID THE SAME of one in a private room to somebody outside it.
    if not there or private_subjects.hidden(db, kind, subject, reader):
        raise Refused(404, "unknown_subject", f"no {kind} {subject} in this session")


#: A task in a private room its reader (the parameter) is not in, by `{0}`, the
#: SQL expression for its id.
_HIDDEN = ("SELECT 1 FROM tasks t JOIN rooms r ON r.name=t.room AND r.private=1 WHERE t.id={0}"
           " AND NOT EXISTS (SELECT 1 FROM room_members m WHERE m.room=t.room AND m.participant_id=?)")


def _reviewer(db: sqlite3.Connection, kind: str, subject: str, who: str | None, now: float, policy: Any,
              presence: Callable[[str], bool | None] | None = None) -> str | None:
    """Whose a follow-up about `subject` is: the reviewer confirmed for `who`, whom
    it comes down to. IN A PRIVATE ROOM ONLY SOMEBODY IN IT: where the confirmed one
    is outside, whom the rule selects among the members, and None where it selects
    nobody. Held to one who may not even know of the task, nobody could ask."""
    found = _confirmed(db, who, now, presence)
    room = private_subjects.of(db, kind, subject)
    if not room or who is None:
        return found
    inside = private_subjects.members(db, room)
    if found in inside:
        return found
    return rule_for({pid: seat for pid, seat in seats(db, now, presence).items() if pid in inside},
                    who, policy).reviewer or None


def _confirmed(db: sqlite3.Connection, who: str | None, now: float,
               presence: Callable[[str], bool | None] | None = None) -> str | None:
    """The reviewer confirmed for a participant, itself included, while it
    still reviews (see the module)."""
    row = db.execute("SELECT reviewer_id FROM review_assignments WHERE subject=?", (who,)).fetchone()
    seat = seats(db, now, presence).get(row["reviewer_id"]) if row is not None else None
    return row["reviewer_id"] if seat is not None and seat.reviews else None


class Seat(NamedTuple):
    """One current member, as the rules that choose among members see it."""

    present: bool       # see `is_present`
    machine: str
    reads: bool         # reads operations at all
    periodic: bool      # its daemon says it runs the review loop
    party: str = ""     # see `parties.standing`; "" and () for one nobody brought in
    asked: tuple[str, ...] = ()
    counted: str = ""   # see `review_rule.Member.counted`

    @property
    def reviews(self) -> bool:
        return self.reads and self.periodic and self.present


def is_present(feed: bool | None, updated_at: float | None, now: float) -> bool:
    """THE PRESENCE RULE, for the rules that choose among members and for the
    pages that say who is here: what a participant's feed says
    (`Hub.presence`), and only where that says nothing – a hub just restarted,
    a client that opens no feed – capabilities re-sent within `FRESH_SECONDS`.
    `last_seen` would not do: only a join writes it."""
    from .capabilities import FRESH_SECONDS
    return feed if feed is not None else now - float(updated_at or 0) <= FRESH_SECONDS


def seats(db: sqlite3.Connection, now: float,
          presence: Callable[[str], bool | None] | None = None) -> dict[str, Seat]:
    """Every current member, as the rules see it."""
    from ..protocol import supports_orchestration

    def parsed(text: str | None) -> dict[str, Any]:
        try:
            value = json.loads(text or "{}")
        except ValueError:
            return {}
        return value if isinstance(value, dict) else {}
    from .launch_invites import host_marks, marks
    out, launched, own = {}, marks(db), host_marks(db)
    for row in db.execute("SELECT p.id, p.meta, c.doc, c.updated_at FROM participants p LEFT JOIN"
                          " capabilities c ON c.participant_id = p.id WHERE p.revoked = 0"):
        meta = parsed(row["meta"])
        feed = presence(row["id"]) if presence is not None else None
        out[row["id"]] = Seat(is_present(feed, row["updated_at"], now), str(meta.get("machine_id") or ""),
                              supports_orchestration(meta),
                              parsed(row["doc"]).get("review") == "periodic",
                              *((mark["party"], tuple(mark["asked"])) if (mark := launched.get(row["id"])) else ("", ())),
                              own.get(row["id"], {}).get("counted_with") or "")
    return out


def rule_for(roster: dict[str, Seat], subject: str, policy: Any,
             only: str | None = None) -> review_rule.Assignment:
    """What the shared rule says of `subject` on this roster (`seats`); with
    `only`, what it would say if that one alone were present."""
    members = [review_rule.Member(pid, seat.machine, seat.reads and seat.periodic and
                                  (seat.present if only is None else pid == only), seat.party, seat.asked, seat.counted)
               for pid, seat in roster.items()]
    return review_rule.reviewer_of(subject, members, mode=policy.mode,
                                   orchestrator=policy.orchestrator_id)


def assign(db: sqlite3.Connection, op: dict[str, Any], issuer_id: str, now: float, *,
           policy: Any, presence: Callable[[str], bool | None] | None = None) -> dict[str, Any]:
    """`review.assign`: the HUB CONFIRMS a reviewer assignment computed by a
    client from the roster at `roster_generation` (4.4 «The hub confirms each
    assignment generation before action»). An assignment computed from an
    older roster is refused `stale_roster` — recompute and send again — so two
    clients that hashed different rosters cannot both win. The same assignment
    again is `already_assigned` (no event); a different reviewer opens the
    next generation, and from then on the earlier one's follow-ups are
    refused: a partitioned client may keep checking locally, but cannot claim
    new shared follow-ups.

    ONLY WHOM THE RULE SELECTS (`rule_for`), whoever sends it; on a dispute, only
    the tie-breaker (R3.5). The answer carries `coverage` — how the rule came to
    it: local, self-review or cross-machine — so a reader can show that a
    participant watches itself, which is never an independent review."""
    from . import decisions
    from .operations import Refused
    body = op["body"]
    current = roster_generation(db)
    if int(body["roster_generation"]) != current:
        raise Refused(409, "stale_roster",
                      f"computed from roster generation {body['roster_generation']}; it is "
                      f"{current} now — recompute and send again")
    kind, subject, reviewer = body["subject_kind"], body["subject"], body["reviewer"]
    _must_exist(db, kind, subject, issuer_id)
    if kind == "task" and private_subjects.of_task(db, subject):
        # IT STANDS FOR THE WHOLE SESSION, and would be told only to the room.
        raise Refused(409, "room_private", "an assignment is about a participant and the whole session's to "
                                           "know: name who holds the task, not the task")
    person = db.execute("SELECT revoked FROM participants WHERE id=?", (reviewer,)).fetchone()
    if person is None or person["revoked"]:
        raise Refused(404, "unknown_reviewer", f"no participant {reviewer} in this session")
    if kind == "dispute":
        choice = decisions.tie_breaker(db, subject, decisions.find(db, subject), policy, now, presence)
        coverage = "tie-breaker"
    else:
        subject = about(db, kind, subject)
        if subject is None:
            raise Refused(409, "uncovered", f"nobody reviews {body['subject']}: a {kind} has a reviewer "
                                            "through whoever holds it, and nobody does")
        roster = seats(db, now, presence)
        found = rule_for(roster, subject, policy)
        choice, coverage = found.reviewer, found.kind
        if coverage == review_rule.UNCOVERED:
            raise Refused(409, "uncovered",
                          f"nobody reviews {subject}: it has left, or no daemon that could review it is "
                          "running its review loop")
        if reviewer not in (choice, subject) and \
                rule_for(roster, subject, policy, only=reviewer).reviewer == reviewer:
            refusal = Refused(409, "presence_changed",
                              f"{choice} is selected for {subject} now: who is present has changed, "
                              "which does not move the roster generation; read it again and resend")
            refusal.detail["selected"] = choice
            raise refusal
    if reviewer != choice:
        raise Refused(403, "not_selected", f"{reviewer} is not the one selected for {subject}")
    held = db.execute("SELECT reviewer_id, generation, coverage FROM review_assignments"
                      " WHERE subject=?", (subject,)).fetchone()
    same = held is not None and held["reviewer_id"] == reviewer
    generation = (int(held["generation"]) if held is not None else 0) + (0 if same else 1)
    said = {"generation": generation, "handler": reviewer, "coverage": coverage}
    if same and held["coverage"] == coverage:
        return {"result": "already_assigned", **said}
    db.execute("INSERT INTO review_assignments (subject, reviewer_id, generation, roster_generation,"
               " at, coverage) VALUES (?,?,?,?,?,?) ON CONFLICT(subject) DO UPDATE SET"
               " reviewer_id=excluded.reviewer_id, generation=excluded.generation,"
               " roster_generation=excluded.roster_generation, at=excluded.at,"
               " coverage=excluded.coverage", (subject, reviewer, generation, current, now, coverage))
    extra = db.execute("SELECT COUNT(*) FROM review_assignments").fetchone()[0] - MAX_ASSIGNMENTS
    if extra > 0:
        db.execute("DELETE FROM review_assignments WHERE subject IN (SELECT subject FROM"
                   " review_assignments ORDER BY at LIMIT ?)", (extra,))
    return {"result": "assigned", **said}


def _known_evidence(db: sqlite3.Connection, kind: str, subject: str, evidence: int) -> bool:
    """Refuse evidence the hub knows to be wrong; True when the subject is a
    goal, whose number it knows exactly. See the module."""
    from .operations import Refused
    from .goals import evidence_seq, last_seq
    if kind == "goal":
        own = evidence_seq(db, subject) or 0
        if evidence != own:
            raise Refused(409, "stale_evidence" if evidence < own else "unknown_evidence",
                          f"{subject}'s evidence is at {own or 'no event the hub kept'} "
                          f"(`evidence_seq`), not {evidence}")
        return True
    newest = last_seq(db)
    if evidence > newest:
        raise Refused(409, "unknown_evidence",
                      f"evidence_revision is the seq of an event; the newest is {newest}, "
                      f"not {evidence}")
    return False


_KEY = "audience=? AND family=? AND subject_kind=? AND subject=? AND condition=?"


def _trim_resolved(db: sqlite3.Connection, audience: str) -> None:
    extra = db.execute("SELECT COUNT(*) FROM review_issues WHERE audience=? AND"
                       " state IN ('resolved','set_aside')",
                       (audience,)).fetchone()[0] - MAX_RESOLVED_ISSUES
    if extra > 0:
        db.execute("DELETE FROM review_issues WHERE rowid IN (SELECT rowid FROM review_issues WHERE audience=?"
                   " AND state IN ('resolved','set_aside') ORDER BY at LIMIT ?)", (audience, extra))


def end_subject(db: sqlite3.Connection, kind: str, subject: str, now: float) -> None:
    """End every open issue about a subject that is itself over: a cancelled or
    verified goal has nothing left to follow up, and nobody would come back to
    resolve it."""
    if db.execute("UPDATE review_issues SET state='resolved', at=? WHERE audience='session' AND"
                  " family IN ('finding','recovery') AND subject_kind=? AND subject=? AND state='open'",
                  (now, kind, subject)).rowcount:
        _trim_resolved(db, "session")


def resolve(db: sqlite3.Connection, op: dict[str, Any], issuer_id: str, now: float,
            presence: Callable[[str], bool | None] | None = None, policy: Any = None) -> dict[str, Any]:
    """`review.resolve`: the condition is over. See the module for who may."""
    from .operations import Refused
    body = op["body"]
    kind, subject, condition = body["subject_kind"], body["subject"], body["condition"]
    evidence = int(body["evidence_revision"])
    _must_exist(db, kind, subject, issuer_id)
    key = ("session", body.get("issue", "finding"), kind, subject, condition)
    row = db.execute("SELECT * FROM review_issues WHERE " + _KEY, key).fetchone()
    if row is None:
        raise Refused(404, "unknown_issue", f"no issue {subject}/{condition}")
    if evidence != int(row["evidence_revision"]):
        raise Refused(409, "stale_evidence",
                      f"{subject}/{condition} is at evidence revision {row['evidence_revision']}, "
                      f"not {evidence}")
    said = {"generation": int(row["generation"]), "handler": row["handler_id"]}
    if row["state"] != "open":
        return {"result": "already_resolved", **said}
    who = about(db, kind, subject)
    reviewer = _reviewer(db, kind, subject, who, now, policy, presence)
    if issuer_id != reviewer and (issuer_id == who or reviewer not in (None, who)):
        raise Refused(403, "not_reviewer",
                      f"{subject}/{condition} is for its confirmed reviewer to resolve; with none, "
                      "for anybody but the one it is about")
    # Its handler from here on is WHO ENDED IT.
    db.execute("UPDATE review_issues SET state=?, at=?, handler_id=? WHERE " + _KEY,
               ("resolved" if issuer_id == reviewer != who else "set_aside", now, issuer_id, *key))
    _trim_resolved(db, "session")
    return {"result": "resolved", "generation": said["generation"], "handler": issuer_id}


#: Rows of each kind one read answers with, the newest first. A dashboard shows
#: a dozen; the tables may hold ten thousand of each.
MAX_LISTED = 200


def listed(store, viewer_id: str,
           presence: Callable[[str], bool | None] | None = None) -> dict[str, Any]:
    """Who reviews whom, and what is open, as far as this participant may see.

    WHAT THE EVENTS SHOWED, NOW: every one of these rows was announced to
    whoever reads operations, and a reader that joined later has no event for
    it. The one thing left out is what a private room's task would tell an
    outsider. Disputes are not here: who decides one is for its parties
    (`decisions.readable`).

    An issue names the participant its subject comes down to (`about`) and that
    one's reviewer, which the events cannot say: a goal changes hands and an
    assignment is kept under its holder's id, not the goal's."""
    now, policy = time.time(), store.policy()
    with store._lock:
        db = store._db
        roster = seats(db, now, presence)
        if viewer_id not in roster or not roster[viewer_id].reads:
            return {"assignments": [], "issues": [], "more": {"assignments": False, "issues": False},
                    "served_at": now}
        rows = db.execute(
            "SELECT a.* FROM review_assignments a JOIN participants p ON p.id=a.subject AND p.revoked=0"
            " ORDER BY a.at DESC, a.subject LIMIT ?", (MAX_LISTED + 1,)).fetchall()
        reviewers = {r["subject"]: r["reviewer_id"] for r in db.execute(
            "SELECT subject, reviewer_id FROM review_assignments WHERE subject IN"
            " (SELECT id FROM participants WHERE revoked=0)")}
        found = db.execute(
            "SELECT i.* FROM review_issues i WHERE i.audience='session' AND i.state='open' AND NOT"
            " (i.subject_kind='task' AND EXISTS (" + _HIDDEN.format("i.subject") + ")) ORDER BY i.at DESC, i.subject LIMIT ?",
            (viewer_id, MAX_LISTED + 1)).fetchall()

        def counts(reviewer: str | None) -> bool:
            seat = roster.get(reviewer or "")
            return seat is not None and seat.reviews
        issues = []
        for i in found[:MAX_LISTED]:
            who = about(db, i["subject_kind"], i["subject"])
            reviewer = reviewers.get(who)
            if private_subjects.of(db, i["subject_kind"], i["subject"]):
                reviewer = _reviewer(db, i["subject_kind"], i["subject"], who, now, policy, presence)
            issues.append({
                "issue": i["family"], "subject_kind": i["subject_kind"], "subject": i["subject"],
                "about": who if who in roster else None,
                "reviewer": reviewer if counts(reviewer) else None, "condition": i["condition"],
                "evidence_revision": i["evidence_revision"], "generation": i["generation"],
                "state": "asked" if i["asked"] else "found", "handler": i["handler_id"], "at": i["at"],
                "asked_at": _asked_at(i)})
    return {"assignments": [{"subject": r["subject"], "reviewer": r["reviewer_id"],
                             "coverage": r["coverage"], "generation": r["generation"], "at": r["at"],
                             "counts": counts(r["reviewer_id"])} for r in rows[:MAX_LISTED]],
            "issues": issues,
            "more": {"assignments": len(rows) > MAX_LISTED, "issues": len(found) > MAX_LISTED},
            "served_at": now}


def _family(kind: str) -> str:
    # A question is about a finding: they share an issue.
    return "recovery" if kind == "recovery.attempt" else "finding"


def _asked_at(row: sqlite3.Row) -> float | None:
    """When the question now standing was asked; None while it is only found, and
    for one asked before this was kept – in a file that may not be written the
    column itself can be missing (`authority.py`)."""
    return row["asked_at"] if row["asked"] and "asked_at" in row.keys() else None


def _asked_already(subject: str, condition: str, evidence: int) -> Exception:
    from .operations import Refused
    return Refused(409, "already_asked",
                   f"{subject} was already asked about {condition} at evidence revision {evidence}; "
                   "ask again when the evidence changes")


def _here(db: sqlite3.Connection, who: str, now: float, presence: Callable[[str], bool | None] | None) -> bool:
    """Does this handler still hold its issue? BY THE RULE THAT JUDGES A REVIEWER AND A TIE-BREAKER, `is_present`: its feed is open, or was a moment ago.
    AND BY NOTHING WEAKER. That a member has not been heard from for a while takes away nothing that it holds, and a question is something held:
    only a feed that was seen to close says that it has gone. With no way to ask, it is here."""
    if presence is None:
        return True
    seat = seats(db, now, presence).get(who)
    return seat is None or seat.present


def _whose_checks(db: sqlite3.Connection, kind: str, subject: str, op: dict[str, Any]) -> dict[str, Any]:
    """Of a question about a goal: who changed its checks, for the line that is typed to whoever is asked to verify."""
    row = db.execute("SELECT record, reported_by FROM goals WHERE goal_id=?", (subject,)).fetchone() if kind == "goal" else None
    if row is None:
        return {}
    from . import goals
    return goals.checks_said(db, subject, holder=goals.owner(db, subject, json.loads(row["record"])), reporter=row["reported_by"],
                             verifier=str((op.get("target") or {}).get("participant") or ""))


def apply(db: sqlite3.Connection, op: dict[str, Any], issuer_id: str, now: float, *,
          policy: Any, presence: Callable[[str], bool | None] | None = None) -> dict[str, Any]:
    from .operations import Refused
    if op["kind"] == "review.assign":
        return assign(db, op, issuer_id, now, policy=policy, presence=presence)
    if op["kind"] == "review.resolve":
        return resolve(db, op, issuer_id, now, presence, policy)
    body = op["body"]
    kind, subject, condition = body["subject_kind"], body["subject"], body["condition"]
    evidence = int(body["evidence_revision"])
    _must_exist(db, kind, subject, issuer_id)
    if op["kind"] == "followup.sent" and private_subjects.hidden(db, kind, subject, op["target"]["participant"]):
        raise Refused(409, "room_private", "whoever is asked has to be in the task's room, where it is told")
    who = about(db, kind, subject)
    reviewer = _reviewer(db, kind, subject, who, now, policy, presence)
    if reviewer == who:
        reviewer = None                 # a self-review: see the module
    assigned = reviewer if op["kind"] == "followup.sent" else None
    if assigned is not None and assigned != issuer_id:
        # THE SUBJECT HAS A CONFIRMED REVIEWER, and it is somebody else: a
        # follow-up is that reviewer's to send (HR2).
        raise Refused(409, "not_reviewer",
                      f"{body['subject']} is reviewed by another participant now; a follow-up "
                      "is theirs to send")
    audience = "session"
    key = (audience, _family(op["kind"]), kind, subject, condition)
    exact = _known_evidence(db, kind, subject, evidence)
    row = db.execute("SELECT * FROM review_issues WHERE " + _KEY, key).fetchone()
    # GOT AHEAD OF BY SOMEBODY ELSE'S NUMBER, the reviewer takes its place.
    ahead = (row is not None and issuer_id == reviewer != row["handler_id"]
             and evidence < int(row["evidence_revision"]))
    if row is not None and not ahead and evidence < int(row["evidence_revision"]):
        raise Refused(409, "stale_evidence",
                      f"{subject}/{condition} is at evidence revision {row['evidence_revision']}, "
                      f"not {evidence}")
    if (not exact and row is not None and row["state"] == "open" and op["kind"] != "followup.sent"
            and issuer_id != reviewer == row["handler_id"]):
        return {"result": "coalesced", "generation": int(row["generation"]), "handler": reviewer}
    # What the one it is about did with it holds nobody else back: see the module.
    own = row is not None and row["handler_id"] == who and issuer_id != who
    # …and what was only set aside does not bind its confirmed reviewer.
    again = row is not None and row["state"] == "set_aside" and (
        own or issuer_id == reviewer)
    # A QUESTION ASKED IS ASKED, whoever set the issue aside since and why it is
    # open again: on the same evidence it is not asked twice. Its loop off for a
    # moment, a reviewer found its issue set aside and could ask once more
    # (review R8H-6). What the one it is about asked itself never counted.
    was_asked = again and not own and bool(row["asked"]) and evidence == int(row["evidence_revision"])
    if was_asked and op["kind"] == "followup.sent":
        raise _asked_already(subject, condition, evidence)
    if row is None or evidence > int(row["evidence_revision"]) or again or ahead:
        # A NEW KEY. It takes the place of the condition's older one, BEFORE
        # the cap is asked: replacing an open issue adds none, and asked first
        # the cap refused new evidence on an issue already open (R6-11).
        db.execute("DELETE FROM review_issues WHERE " + _KEY, key)
        if db.execute("SELECT COUNT(*) FROM review_issues WHERE audience=? AND state='open'",
                      (audience,)).fetchone()[0] >= MAX_OPEN_ISSUES:
            raise Refused(429, "issues_full", "the session holds as many open issues as it keeps; "
                                              "resolve some", retry_after=60)
        generation = (int(row["generation"]) if row is not None else 0) + 1
        asked = 1 if op["kind"] == "followup.sent" or was_asked else 0
        # WHEN IT WAS ASKED, apart from `at`, which is when the issue was opened:
        # whoever takes it over must know how long the question has waited. One
        # that still stands from before keeps its own time.
        asked_at = now if op["kind"] == "followup.sent" else _asked_at(row) if was_asked else None
        db.execute("INSERT INTO review_issues (audience, family, subject_kind, subject, condition,"
                   " evidence_revision, generation, state, handler_id, asked, at, asked_at)"
                   " VALUES (?,?,?,?,?,?,?,'open',?,?,?,?)",
                   (*key, evidence, generation, issuer_id, asked, now, asked_at))
        return {"result": "asked" if op["kind"] == "followup.sent" else "recorded", "generation": generation,
                "handler": issuer_id, **(_whose_checks(db, kind, subject, op) if op["kind"] == "followup.sent" else {})}
    if row["state"] != "open":
        raise Refused(409, "issue_resolved",
                      f"{subject}/{condition} was resolved at evidence revision {evidence}; "
                      "it opens again on newer evidence")
    if op["kind"] != "followup.sent":
        # THE SAME OBSERVATION from another reviewer, or again: one finding.
        return {"result": "coalesced", "generation": int(row["generation"]),
                "handler": row["handler_id"]}
    if row["asked"] and not own:
        raise _asked_already(subject, condition, evidence)
    generation, handler = int(row["generation"]), row["handler_id"]
    if issuer_id != handler and assigned == issuer_id:
        # The confirmed reviewer takes the claim from whoever found it first.
        generation += 1
        handler = issuer_id
    elif issuer_id != handler:
        holder = db.execute("SELECT revoked FROM participants WHERE id=?", (handler,)).fetchone()
        if (holder is not None and not holder["revoked"] and not own and _here(db, handler, now, presence)
                and not private_subjects.hidden(db, kind, subject, handler)):
            raise Refused(409, "issue_held",
                          f"{subject}/{condition} is in another reviewer's hands")
        # THE HANDLER IS NOT HERE (`_here`), and would hold the question back for as long as it is away. OR IT WAS REMOVED, from the session or from the private room, where
        # it cannot even see what it held (review R13b-6), or is whom it is about:
        # the claim passes to the asker, versioned.
        generation += 1
        handler = issuer_id
    db.execute("UPDATE review_issues SET asked=1, asked_at=?, handler_id=?, generation=? WHERE " + _KEY,
               (now, handler, generation, *key))
    return {"result": "asked", "generation": generation, "handler": handler, **_whose_checks(db, kind, subject, op)}


__all__ = ["KINDS", "MAX_ASSIGNMENTS", "MAX_OPEN_ISSUES", "MAX_RESOLVED_ISSUES", "SCHEMA", "Seat",
           "about", "apply", "assign", "end_subject", "is_present", "listed", "resolve",
           "roster_generation", "rule_for", "seats"]
