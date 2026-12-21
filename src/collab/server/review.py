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

THE KEY is (audience, subject, condition, evidence_revision) — the text of a
note or a question is never part of it. The audience of these kinds is the
session today (their contract `Spec`), so the audience part is «session».

* `review.finding` — the first for a key opens the issue (generation 1, the
  finder its handler) and is `recorded`; another for the same key is
  `coalesced`: answered, kept in the ledger, NO event (`UNCHANGED`). A finding
  on the same subject and condition at a HIGHER evidence revision supersedes
  the open one: the old is `superseded`, the new opens at the next generation.
  That is how a condition RECURS: with new evidence, a fresh generation. The
  same key again after it was superseded is `stale_evidence`.
* `followup.sent` — the question about an issue, asked once per key: the
  second is refused `already_asked` until the evidence revision moves. Only
  the issue's current HANDLER asks; a handler removed from the session holds
  nothing, and the asker takes the claim at the next generation (recorded).
  A question with no finding before it opens the issue itself.
* `recovery.attempt` — one per key, like a finding, so a machine that vanished
  raises ONE recovery, however many reviewers noticed.

WHAT IS NOT HERE: who is a reviewer (HR2, reviewer assignment generations —
until then any participant allowed `plan.propose` may find and ask), the
ladder's other steps, and the wording of a question (an owner decision: a
template or a model). This module only keeps the key.

BOUNDED: every read is one indexed lookup on the key or on (subject,
condition); `MAX_OPEN_ISSUES` caps open issues per session, and the request
rate (24 a minute per participant) caps how fast they come.
"""

from __future__ import annotations

import sqlite3
from typing import Any, Callable

SCHEMA = """
CREATE TABLE IF NOT EXISTS issues (
    audience          TEXT NOT NULL,
    family            TEXT NOT NULL,
    subject           TEXT NOT NULL,
    condition         TEXT NOT NULL,
    evidence_revision INTEGER NOT NULL,
    generation        INTEGER NOT NULL,
    state             TEXT NOT NULL,
    handler_id        TEXT NOT NULL,
    asked             INTEGER NOT NULL DEFAULT 0,
    at                REAL NOT NULL,
    PRIMARY KEY (audience, family, subject, condition, evidence_revision)
);
CREATE INDEX IF NOT EXISTS issues_condition ON issues(audience, family, subject, condition, state);
CREATE INDEX IF NOT EXISTS issues_open ON issues(audience, state);
-- WHO REVIEWS WHOM (R3.2, the hub half): one current reviewer per subject, by
-- generation, confirmed against the roster generation it was computed from.
CREATE TABLE IF NOT EXISTS review_assignments (
    subject           TEXT PRIMARY KEY,
    reviewer_id       TEXT NOT NULL,
    generation        INTEGER NOT NULL,
    roster_generation INTEGER NOT NULL,
    at                REAL NOT NULL
);
"""

#: Open issues per session. A review pass emits findings for real conditions
#: — a few per participant per hour; ten thousand open at once is a reviewer
#: in a loop, refused rather than stored.
MAX_OPEN_ISSUES = 10_000

KINDS = frozenset({"review.finding", "followup.sent", "recovery.attempt", "review.assign"})


def roster_generation(db: sqlite3.Connection) -> int:
    """The roster's generation: the capabilities revision, which moves on a
    join, a removal and a capability change — what a reviewer's rendezvous
    hashing is computed over."""
    return int(db.execute("SELECT COALESCE(MAX(rev), 0) FROM capabilities").fetchone()[0])


def current_reviewer(db: sqlite3.Connection, subject: str) -> str | None:
    """The subject's assigned reviewer, if one is assigned and still a member."""
    row = db.execute("SELECT r.reviewer_id FROM review_assignments r JOIN participants p"
                     " ON p.id = r.reviewer_id WHERE r.subject=? AND p.revoked=0",
                     (subject,)).fetchone()
    return row["reviewer_id"] if row is not None else None


def assign(db: sqlite3.Connection, op: dict[str, Any], issuer_id: str, now: float, *,
           policy: Any, connected: Callable[[str], bool] | None = None) -> dict[str, Any]:
    """`review.assign`: the HUB CONFIRMS a reviewer assignment computed by a
    client from the roster at `roster_generation` (4.4 «The hub confirms each
    assignment generation before action»). An assignment computed from an
    older roster is refused `stale_roster` — recompute and send again — so two
    clients that hashed different rosters cannot both win. The same assignment
    again is `already_assigned` (no event); a different reviewer opens the
    next generation, and from then on the earlier one's follow-ups are
    refused: a partitioned client may keep checking locally, but cannot claim
    new shared follow-ups.

    ON A DISPUTE it confirms the TIE-BREAKER (R3.5), who then decides it. So
    there the hub accepts only the participant its own rule selects: taken
    from anybody, it would let a party appoint itself judge."""
    from . import decisions
    from .operations import Refused
    body = op["body"]
    current = roster_generation(db)
    if int(body["roster_generation"]) != current:
        raise Refused(409, "stale_roster",
                      f"computed from roster generation {body['roster_generation']}; it is "
                      f"{current} now — recompute and send again")
    reviewer = db.execute("SELECT revoked, meta FROM participants WHERE id=?",
                          (body["reviewer"],)).fetchone()
    if reviewer is None or reviewer["revoked"]:
        raise Refused(404, "unknown_reviewer", f"no participant {body['reviewer']} in this session")
    dispute = decisions.find(db, body["subject"])
    if dispute is not None and body["reviewer"] != decisions.tie_breaker(
            db, body["subject"], dispute, policy, now, connected):
        raise Refused(403, "not_selected",
                      f"{body['reviewer']} is not the one selected to decide {body['subject']}")
    held = db.execute("SELECT reviewer_id, generation, roster_generation FROM review_assignments"
                      " WHERE subject=?", (body["subject"],)).fetchone()
    if held is not None and held["reviewer_id"] == body["reviewer"]:
        return {"result": "already_assigned", "generation": int(held["generation"]),
                "handler": held["reviewer_id"]}
    generation = (int(held["generation"]) if held is not None else 0) + 1
    db.execute("INSERT INTO review_assignments (subject, reviewer_id, generation, roster_generation, at)"
               " VALUES (?,?,?,?,?) ON CONFLICT(subject) DO UPDATE SET"
               " reviewer_id=excluded.reviewer_id, generation=excluded.generation,"
               " roster_generation=excluded.roster_generation, at=excluded.at",
               (body["subject"], body["reviewer"], generation, current, now))
    return {"result": "assigned", "generation": generation, "handler": body["reviewer"]}


def _family(kind: str) -> str:
    # A question is about a finding: they share an issue.
    return "recovery" if kind == "recovery.attempt" else "finding"


def apply(db: sqlite3.Connection, op: dict[str, Any], issuer_id: str, now: float, *,
          policy: Any, connected: Callable[[str], bool] | None = None) -> dict[str, Any]:
    from .operations import Refused
    if op["kind"] == "review.assign":
        return assign(db, op, issuer_id, now, policy=policy, connected=connected)
    body = op["body"]
    assigned = current_reviewer(db, body["subject"]) if op["kind"] == "followup.sent" else None
    if assigned is not None and assigned != issuer_id:
        # THE SUBJECT HAS A CONFIRMED REVIEWER, and it is somebody else: a
        # follow-up is that reviewer's to send (HR2).
        raise Refused(409, "not_reviewer",
                      f"{body['subject']} is reviewed by another participant now; a follow-up "
                      "is theirs to send")
    audience, family = "session", _family(op["kind"])
    subject, condition, evidence = body["subject"], body["condition"], int(body["evidence_revision"])
    row = db.execute("SELECT * FROM issues WHERE audience=? AND family=? AND subject=? AND"
                     " condition=? AND evidence_revision=?",
                     (audience, family, subject, condition, evidence)).fetchone()
    if row is None:
        # A NEW KEY. Older evidence revisions of the same condition, still
        # open, are superseded by it; the generation follows the newest.
        latest = db.execute(
            "SELECT MAX(generation), MAX(evidence_revision) FROM issues WHERE audience=? AND"
            " family=? AND subject=? AND condition=?",
            (audience, family, subject, condition)).fetchone()
        if latest[1] is not None and evidence < int(latest[1]):
            raise Refused(409, "stale_evidence",
                          f"{subject}/{condition} is at evidence revision {latest[1]}, "
                          f"not {evidence}")
        if db.execute("SELECT COUNT(*) FROM issues WHERE audience=? AND state='open'",
                      (audience,)).fetchone()[0] >= MAX_OPEN_ISSUES:
            raise Refused(429, "issues_full", "the session holds as many open issues as it keeps; "
                                              "resolve some", retry_after=60)
        db.execute("UPDATE issues SET state='superseded' WHERE audience=? AND family=? AND"
                   " subject=? AND condition=? AND state='open'",
                   (audience, family, subject, condition))
        generation = int(latest[0] or 0) + 1
        asked = 1 if op["kind"] == "followup.sent" else 0
        db.execute("INSERT INTO issues (audience, family, subject, condition, evidence_revision,"
                   " generation, state, handler_id, asked, at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                   (audience, family, subject, condition, evidence, generation, "open",
                    issuer_id, asked, now))
        return {"result": "asked" if asked else "recorded", "generation": generation,
                "handler": issuer_id}
    if row["state"] != "open":
        raise Refused(409, "stale_evidence",
                      f"{subject}/{condition} has newer evidence than revision {evidence}")
    if op["kind"] != "followup.sent":
        # THE SAME OBSERVATION from another reviewer, or again: one finding.
        return {"result": "coalesced", "generation": int(row["generation"]),
                "handler": row["handler_id"]}
    if row["asked"]:
        raise Refused(409, "already_asked",
                      f"{subject} was already asked about {condition} at evidence revision "
                      f"{evidence}; ask again when the evidence changes")
    generation, handler = int(row["generation"]), row["handler_id"]
    if issuer_id != handler and assigned == issuer_id:
        # The confirmed reviewer takes the claim from whoever found it first.
        generation += 1
        handler = issuer_id
    elif issuer_id != handler:
        holder = db.execute("SELECT revoked FROM participants WHERE id=?", (handler,)).fetchone()
        if holder is not None and not holder["revoked"]:
            raise Refused(409, "issue_held",
                          f"{subject}/{condition} is in another reviewer's hands")
        # THE HANDLER WAS REMOVED: the claim passes to the asker, versioned.
        generation += 1
        handler = issuer_id
    db.execute("UPDATE issues SET asked=1, handler_id=?, generation=? WHERE audience=? AND"
               " family=? AND subject=? AND condition=? AND evidence_revision=?",
               (handler, generation, audience, family, subject, condition, evidence))
    return {"result": "asked", "generation": generation, "handler": handler}


__all__ = ["KINDS", "MAX_OPEN_ISSUES", "SCHEMA", "apply", "assign", "current_reviewer",
           "roster_generation"]
