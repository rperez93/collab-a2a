"""Decisions: one per dispute revision, by the one tie-breaker the rule selects (R3.5, the hub half).

A goal revision that puts back an earlier version without new evidence opens
a DISPUTE (a kept-aside proposal of kind `dispute`, `goals.apply`). Plan 4.4,
«Tie-breaker selection», decides who settles it, and this module holds the
hub's part of that rule.

WHO DECIDES, computed inside the commit (`tie_breaker`):

* single-orchestrator mode: the orchestrator, party or not;
* shared mode: among members that read operations, are OUTSIDE the dispute and
  are PRESENT, the lowest hash of (dispute, participant). Local and remote are
  equal;
* OUTSIDE is outside both parties' own machines too (S2.6): an agent that one
  of them brought in, or asked for, is no somebody else (`collab.parties`).
  With only such ones there, NOBODY decides and the dispute stays open: a
  party would otherwise win by the agents it brings in, and the election below
  would be won by bringing in one;
* ONE TICKET A PARTY in that draw (`rendezvous.lowest_by_party`), and not one a
  member: whoever brings in sixteen agents does not decide everybody's ties;
* no member outside the dispute at all: one of the two parties, by the lowest
  hash of (dispute, revision, participant) — «the eligible peer elected for
  this revision». Presence does not count here: if it did, a party could win
  by waiting for the other to disconnect;
* members outside it exist but none is present: NOBODY. The dispute stays
  open (`no_tie_breaker`), as the plan says of a dispute with no available
  decision maker. Falling back to a party would hand it the decision for
  waiting until the neutral ones went home.

A TIE-BREAKER THAT DISCONNECTS stops being selected, and the next lowest hash
is. To keep the former one from being selected again the moment it returns,
the replacement is confirmed with `review.assign` on the dispute — the
«new reviewer generation» of the plan. A confirmed tie-breaker stays the one
while it is present, and a late decision from the former is `not_selected`.
`review.assign` on a dispute therefore accepts only the participant this rule
selects, as it does by its own rule for every other subject.

PRESENT is `review.is_present`: an open feed, or fresh capabilities.

WHO SEES A DISPUTE (`readable`): its two parties, and whoever the rule selects
at the moment of asking — a replacement as soon as it is one, the former
tie-breaker no longer. The change kept aside is shown to nobody else; before,
the one who had to decide was told neither that there was a dispute nor what
it was about.

ONE DECISION PER (dispute, revision). A second is refused `decided`.
`decision.reopen` opens the next revision, and only on evidence this dispute
has not weighed yet: an item cited once, by a decision or a reopen, cannot
reopen it again. Without that, one failed check would reopen it for ever.

A DECISION CHANGES NO GOAL. It says which way the tie went; whoever acts on it
revises the goal, citing the dispute as the new evidence that lets an earlier
version back in.

A DEBATE IN A CHAT THREAD is the other kind of dispute. The hub cannot see one,
so somebody opens it (`thread_disputes`); from then on it is decided, reopened
and listed here like a goal's. Detecting the stall is the daemon's half.

BOUNDS. A decision points at its EVENT instead of copying it: the event log is
never pruned and already holds the words. Not at its operation, whose ledger
row is gone after two hours. The dispute does keep the change that was
proposed: a reopened one is decided after its kept-aside edit has ended. `MAX_DECISIONS` caps a session and
`MAX_REVISIONS` one dispute; figures beside each.
"""

from __future__ import annotations

import functools
import json
import sqlite3
from typing import Any, Callable

from ..rendezvous import lowest_by_party

SCHEMA = """
CREATE TABLE IF NOT EXISTS disputes (
    dispute    TEXT PRIMARY KEY,
    subject    TEXT NOT NULL,
    parties    TEXT NOT NULL,
    revision   INTEGER NOT NULL,
    state      TEXT NOT NULL,
    proposed   TEXT NOT NULL DEFAULT '{}',
    -- A thread's dispute (`thread_disputes`): its room and thread, who opened
    -- it, and since when it has been open. Empty for a goal's.
    thread     TEXT NOT NULL DEFAULT '',
    opened_by  TEXT NOT NULL DEFAULT '',
    opened_at  REAL NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS decisions (
    dispute    TEXT NOT NULL,
    revision   INTEGER NOT NULL,
    by_id      TEXT NOT NULL,
    seq        INTEGER NOT NULL,
    at         REAL NOT NULL,
    PRIMARY KEY (dispute, revision)
);
-- What a dispute has already weighed: an item reopens it once.
CREATE TABLE IF NOT EXISTS dispute_evidence (
    dispute     TEXT NOT NULL,
    evidence_id TEXT NOT NULL,
    revision    INTEGER NOT NULL,
    PRIMARY KEY (dispute, evidence_id)
) WITHOUT ROWID;
"""

#: Revisions one dispute may have. Each needs evidence nobody had cited, so
#: sixteen is a question that evidence is not settling; a person should.
MAX_REVISIONS = 16

#: Decisions kept per session. Set against the worst one can store: its own
#: rows, 32 evidence ids of 64 characters (16 on the record, 16 on the reopen)
#: and a proposed change as large as an operation may be, 16 KB. MEASURED on
#: the file: 20 KB, so 20 MB here if every one were that; an ordinary decision,
#: a sentence of change and two ids, takes 246 bytes
#: (test_what_a_decision_costs_on_disk_is_what_its_cap_was_set_against).
MAX_DECISIONS = 1000

#: Disputes one read answers with. A participant with more open than this has
#: a session to talk to, not a list to page.
MAX_LISTED = 50

KINDS = frozenset({"dispute.open", "decision.record", "decision.reopen"})


def find(db: sqlite3.Connection, dispute: str) -> dict[str, Any] | None:
    """The dispute, from its own row once decided, else from the kept-aside
    edit that opened it. None when there is neither: never opened, withdrawn,
    or ended undecided because its goal moved on."""
    row = db.execute("SELECT * FROM disputes WHERE dispute=?", (dispute,)).fetchone()
    if row is not None:
        return {"subject": row["subject"], "parties": json.loads(row["parties"]),
                "revision": int(row["revision"]), "state": row["state"],
                "proposed": json.loads(row["proposed"]), "opened_by": row["opened_by"],
                "thread": bool(row["thread"])}
    proposal = db.execute("SELECT subject, issuer_id, against_id, payload FROM proposals WHERE id=? AND"
                          " kind='dispute'", (dispute,)).fetchone()
    if proposal is None:
        return None
    return {"subject": proposal["subject"],
            "parties": sorted({proposal["issuer_id"], proposal["against_id"]} - {""}),
            "revision": 1, "state": "open", "proposed": _proposed(proposal["payload"]),
            "opened_by": proposal["issuer_id"], "thread": False}


def _proposed(payload: str) -> dict[str, Any]:
    """What the kept-aside edit would change, and why its author said to: the
    body of the operation, and the target it named."""
    op = json.loads(payload)
    return {**{k: v for k, v in op["body"].items() if k != "goal_id"},
            **({"target": op["target"]} if "target" in op else {})}


def readable(store, viewer_id: str,
             presence: Callable[[str], bool | None] | None = None) -> list[dict[str, Any]]:
    """The OPEN disputes this participant may read, at most `MAX_LISTED`:
    those it is the one to decide, then those it is a party to or opened."""
    import time

    from . import private_subjects
    from .review import seats
    policy, now, out = store.policy(), time.time(), []
    if policy.mode == "legacy":
        return []
    with store._lock:
        db = store._db
        # ONE roster for the whole list: read per dispute, it cost as much
        # again for each (the test has the figure).
        # And one reading of who brought in whom, which nobody changes while the lock
        # is held: read again for each, it was a third of what the list cost.
        roster, brought = seats(db, now, presence), Brought(db)
        if viewer_id not in roster or not roster[viewer_id].reads:
            return []
        ids = [r[0] for r in db.execute(
            "SELECT dispute FROM disputes WHERE state='open' UNION SELECT id FROM proposals WHERE"
            " kind='dispute' AND id NOT IN (SELECT dispute FROM disputes)")]
        found = {pid: find(db, pid) for pid in ids}
        for dispute, one in found.items():
            choice = tie_breaker(db, dispute, one, policy, now, roster=roster, brought=brought)
            if viewer_id not in (*one["parties"], one["opened_by"], choice) \
                    or private_subjects.hidden(db, "dispute", dispute, viewer_id):
                continue
            goal = db.execute("SELECT revision, state, record, updated_at FROM goals WHERE goal_id=?",
                              (one["subject"],)).fetchone()
            record = json.loads(goal["record"]) if goal is not None else {}
            out.append({"id": dispute, "revision": one["revision"], "parties": one["parties"],
                        "tie_breaker": choice, "yours": choice == viewer_id,
                        "opened_by": one["opened_by"],
                        "about": "thread" if one["thread"] else "goal", "proposed": one["proposed"],
                        "goal": {"id": one["subject"], "revision": goal["revision"],
                                 "state": goal["state"], "objective": record.get("objective", ""),
                                 "acceptance": record.get("acceptance") or []}
                        if goal is not None else None})
    # Yours to decide first: that is what somebody is waiting for.
    out.sort(key=lambda d: (not d["yours"], d["id"]))
    return out[:MAX_LISTED]


def voices(db: sqlite3.Connection, dispute: str, found: dict[str, Any]) -> set[str] | None:
    """Who can read a private room's debate from its first message; None for one
    that everybody can."""
    from . import private_subjects
    room = private_subjects.of_dispute(db, dispute)
    if not room:
        return None
    return {pid for pid, since in private_subjects.members(db, room).items() if since < found["proposed"]["first"]}


class Brought:
    """Who brought in whom, read once, and what follows from it for each member."""

    def __init__(self, db: sqlite3.Connection) -> None:
        from .. import parties
        from .launch_invites import host_marks, marks
        # From the record and not the roster: a party that has left has no seat.
        self.launched = marks(db)
        # THE HOST'S OWN AGENTS ARE ITS PARTY HERE. Nothing is refused them: they may be
        # chosen as anybody, only not sixteen times as often.
        self.everybody = {**host_marks(db), **self.launched}
        # Each member's once, however many disputes ask.
        self.standing = functools.cache(functools.partial(parties.standing, self.launched))
        self.party = functools.cache(functools.partial(parties.party, self.everybody))


def tie_breaker(db: sqlite3.Connection, dispute: str, found: dict[str, Any], policy: Any,
                now: float, presence: Callable[[str], bool | None] | None = None,
                roster: dict | None = None, brought: Brought | None = None) -> str | None:
    """Who decides this dispute's current revision, or None: see the module's
    rule. `roster` is `review.seats`, and `brought` the record of who brought in
    whom, for a caller that already read them."""
    from .review import seats
    able = voices(db, dispute, found)
    if policy.mode == "single":
        return (policy.orchestrator_id or None) if able is None or policy.orchestrator_id in able else None
    members = {pid: seat for pid, seat in
               (seats(db, now, presence) if roster is None else roster).items()
               if seat.reads and (able is None or pid in able)}
    others = [pid for pid in members if pid not in found["parties"]]
    from ..parties import apart
    brought = brought or Brought(db)
    standing, whose = brought.standing, brought.party
    if others:
        sides = [(pid, standing(pid)) for pid in found["parties"]]
        neutral = [pid for pid in others
                   if all(apart(pid, standing(pid), side, its) for side, its in sides)]
    else:
        return lowest_by_party((pid for pid in members if pid in found["parties"]), whose,
                               dispute, found["revision"])
    present = [pid for pid in neutral if members[pid].present]
    confirmed = db.execute("SELECT reviewer_id FROM review_assignments WHERE subject=?",
                           (dispute,)).fetchone()
    if confirmed is not None and confirmed["reviewer_id"] in present:
        return confirmed["reviewer_id"]
    return lowest_by_party(present, whose, dispute)


def weigh(db: sqlite3.Connection, dispute: str, revision: int, evidence: list[dict]) -> int:
    """Note the evidence against the dispute; how many items were NEW to it."""
    return sum(db.execute("INSERT OR IGNORE INTO dispute_evidence (dispute, evidence_id, revision)"
                          " VALUES (?,?,?)", (dispute, item["id"], revision)).rowcount
               for item in evidence)


def apply(db: sqlite3.Connection, op: dict[str, Any], issuer_id: str, now: float,
          policy: Any, presence: Callable[[str], bool | None] | None = None) -> dict[str, Any]:
    from .operations import Refused
    from .permissions import OPERATION_ACTIONS, Actor, allowed
    if op["kind"] == "dispute.open":
        from .thread_disputes import open_dispute
        return open_dispute(db, op, issuer_id, now, policy)
    body = op["body"]
    dispute, evidence = body["dispute"], body.get("evidence") or []
    from . import private_subjects
    found = find(db, dispute) if not private_subjects.hidden(db, "dispute", dispute, issuer_id) else None
    if found is None:
        raise Refused(404, "unknown_dispute", f"no open dispute {dispute}")
    revision = found["revision"]
    about = {"dispute": dispute, **({"goal_id": found["subject"]} if found["subject"] else {})}
    if int(body["revision"]) != revision:
        raise Refused(409, "stale_revision",
                      f"{dispute} is at revision {revision}, not {body['revision']}")
    if op["kind"] == "decision.reopen":
        if found["state"] != "decided":
            raise Refused(409, "not_decided", f"{dispute} revision {revision} is still open")
        if revision >= MAX_REVISIONS:
            raise Refused(409, "dispute_revisions",
                          f"{dispute} was reopened up to revision {revision}; a person should "
                          "settle it")
        # A refusal below rolls this back with the rest of the transaction.
        if not weigh(db, dispute, revision + 1, evidence):
            raise Refused(409, "no_new_evidence",
                          "a decision is reopened on evidence this dispute has not weighed yet")
        db.execute("UPDATE disputes SET revision=?, state='open', opened_at=? WHERE dispute=?",
                   (revision + 1, now, dispute))
        return {"result": "reopened", "revision": revision + 1, **about}
    if found["state"] == "decided":
        raise Refused(409, "decided", f"{dispute} revision {revision} is decided; reopen it "
                                      "with new evidence to decide again")
    choice = tie_breaker(db, dispute, found, policy, now, presence)
    if choice is None:
        raise Refused(409, "no_tie_breaker",
                      f"nobody independent of both sides is here to decide {dispute}; it stays open"
                      if policy.mode != "single" else
                      f"the orchestrator, who decides {dispute}, cannot read it; it stays open")
    verdict = allowed(OPERATION_ACTIONS[op["kind"]], Actor(issuer_id), policy,
                      {"selected_id": choice})
    if not verdict:
        raise Refused(403, verdict.code, verdict.reason)
    if db.execute("SELECT COUNT(*) FROM decisions").fetchone()[0] >= MAX_DECISIONS:
        # Not a 429: waiting frees nothing, and a client would resend for ever.
        raise Refused(409, "decisions_full", f"the session keeps {MAX_DECISIONS} decisions")
    # The parties are copied: the edit they come from ends when its goal moves on.
    db.execute("INSERT INTO disputes (dispute, subject, parties, revision, state, proposed, opened_by)"
               " VALUES (?,?,?,?,'decided',?,?) ON CONFLICT(dispute) DO UPDATE SET state='decided'",
               (dispute, found["subject"], json.dumps(found["parties"]), revision,
                json.dumps(found["proposed"], ensure_ascii=False), found["opened_by"]))
    # The newest event IS this operation's: `append_operation` wrote it before
    # calling this, in the same write transaction.
    seq = db.execute("SELECT COALESCE(MAX(seq), 0) FROM events").fetchone()[0]
    db.execute("INSERT INTO decisions (dispute, revision, by_id, seq, at) VALUES (?,?,?,?,?)",
               (dispute, revision, issuer_id, seq, now))
    weigh(db, dispute, revision, evidence)
    return {"result": "decided", "revision": revision, "by": issuer_id, **about}


__all__ = ["KINDS", "MAX_DECISIONS", "MAX_REVISIONS", "SCHEMA", "apply", "find",
           "readable", "tie_breaker", "weigh"]
