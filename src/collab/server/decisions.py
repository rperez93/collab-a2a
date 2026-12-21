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
selects; otherwise it would be a way to appoint oneself.

PRESENT is `remote_launch.executor`'s rule: an open feed, or capabilities
re-sent within `FRESH_SECONDS`. `last_seen` would not do: only a join writes it.

ONE DECISION PER (dispute, revision). A second is refused `decided`.
`decision.reopen` opens the next revision, and only on evidence this dispute
has not weighed yet: an item cited once, by a decision or a reopen, cannot
reopen it again. Without that, one failed check would reopen it for ever.

A DECISION CHANGES NO GOAL. It says which way the tie went; whoever acts on it
revises the goal, citing the dispute as the new evidence that lets an earlier
version back in.

ONLY DISPUTES THE HUB OPENED can be decided. A debate stalled in a chat thread
has no record here, and no operation kind opens one; that and detecting the
stall belong to the daemon's half.

BOUNDS. A row points at its EVENT instead of copying it: the event log is
never pruned and already holds the words. Not at its operation, whose ledger
row is gone after two hours. `MAX_DECISIONS` caps a session and
`MAX_REVISIONS` one dispute; figures beside each.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any, Callable

from ..rendezvous import lowest

SCHEMA = """
CREATE TABLE IF NOT EXISTS disputes (
    dispute    TEXT PRIMARY KEY,
    subject    TEXT NOT NULL,
    parties    TEXT NOT NULL,
    revision   INTEGER NOT NULL,
    state      TEXT NOT NULL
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

#: Decisions kept per session. Set against the worst a decision can store: its
#: own rows plus 32 evidence ids of 64 characters (16 on the record, 16 on the
#: reopen). MEASURED on the file, with every id at its longest: 5.7 KB a
#: decision, so under 6 MB here
#: (test_what_a_decision_costs_on_disk_is_what_its_cap_was_set_against).
MAX_DECISIONS = 1000

KINDS = frozenset({"decision.record", "decision.reopen"})


def find(db: sqlite3.Connection, dispute: str) -> dict[str, Any] | None:
    """The dispute, from its own row once decided, else from the kept-aside
    edit that opened it. None when there is neither: never opened, withdrawn,
    or ended undecided because its goal moved on."""
    row = db.execute("SELECT * FROM disputes WHERE dispute=?", (dispute,)).fetchone()
    if row is not None:
        return {"subject": row["subject"], "parties": json.loads(row["parties"]),
                "revision": int(row["revision"]), "state": row["state"]}
    proposal = db.execute("SELECT subject, issuer_id, against_id FROM proposals WHERE id=? AND"
                          " kind='dispute'", (dispute,)).fetchone()
    if proposal is None:
        return None
    return {"subject": proposal["subject"],
            "parties": sorted({proposal["issuer_id"], proposal["against_id"]} - {""}),
            "revision": 1, "state": "open"}


def tie_breaker(db: sqlite3.Connection, dispute: str, found: dict[str, Any], policy: Any,
                now: float, connected: Callable[[str], bool] | None = None) -> str | None:
    """Who decides this dispute's current revision, or None: see the module's rule."""
    from ..protocol import supports_orchestration
    from .capabilities import FRESH_SECONDS
    if policy.mode == "single":
        return policy.orchestrator_id or None
    members: dict[str, bool] = {}
    for row in db.execute("SELECT p.id, p.meta, c.updated_at FROM participants p LEFT JOIN"
                          " capabilities c ON c.participant_id = p.id WHERE p.revoked = 0"):
        try:
            meta = json.loads(row["meta"] or "{}")
        except ValueError:
            continue
        if supports_orchestration(meta):
            members[row["id"]] = (connected is not None and connected(row["id"])) or \
                now - float(row["updated_at"] or 0) <= FRESH_SECONDS
    neutral = [pid for pid in members if pid not in found["parties"]]
    if not neutral:
        return lowest((pid for pid in members if pid in found["parties"]),
                      dispute, found["revision"])
    present = [pid for pid in neutral if members[pid]]
    confirmed = db.execute("SELECT reviewer_id FROM review_assignments WHERE subject=?",
                           (dispute,)).fetchone()
    if confirmed is not None and confirmed["reviewer_id"] in present:
        return confirmed["reviewer_id"]
    return lowest(present, dispute)


def _weigh(db: sqlite3.Connection, dispute: str, revision: int, evidence: list[dict]) -> int:
    """Note the evidence against the dispute; how many items were NEW to it."""
    return sum(db.execute("INSERT OR IGNORE INTO dispute_evidence (dispute, evidence_id, revision)"
                          " VALUES (?,?,?)", (dispute, item["id"], revision)).rowcount
               for item in evidence)


def apply(db: sqlite3.Connection, op: dict[str, Any], issuer_id: str, now: float,
          policy: Any, connected: Callable[[str], bool] | None = None) -> dict[str, Any]:
    from .operations import Refused
    from .permissions import OPERATION_ACTIONS, Actor, allowed
    body = op["body"]
    dispute, evidence = body["dispute"], body.get("evidence") or []
    found = find(db, dispute)
    if found is None:
        raise Refused(404, "unknown_dispute", f"no open dispute {dispute}")
    revision = found["revision"]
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
        if not _weigh(db, dispute, revision + 1, evidence):
            raise Refused(409, "no_new_evidence",
                          "a decision is reopened on evidence this dispute has not weighed yet")
        db.execute("UPDATE disputes SET revision=?, state='open' WHERE dispute=?",
                   (revision + 1, dispute))
        return {"result": "reopened", "revision": revision + 1}
    if found["state"] == "decided":
        raise Refused(409, "decided", f"{dispute} revision {revision} is decided; reopen it "
                                      "with new evidence to decide again")
    choice = tie_breaker(db, dispute, found, policy, now, connected)
    if choice is None:
        raise Refused(409, "no_tie_breaker",
                      f"nobody who may decide {dispute} is here; it stays open")
    verdict = allowed(OPERATION_ACTIONS[op["kind"]], Actor(issuer_id), policy,
                      {"selected_id": choice})
    if not verdict:
        raise Refused(403, verdict.code, verdict.reason)
    if db.execute("SELECT COUNT(*) FROM decisions").fetchone()[0] >= MAX_DECISIONS:
        # Not a 429: waiting frees nothing, and a client would resend for ever.
        raise Refused(409, "decisions_full", f"the session keeps {MAX_DECISIONS} decisions")
    # The parties are copied: the edit they come from ends when its goal moves on.
    db.execute("INSERT INTO disputes (dispute, subject, parties, revision, state)"
               " VALUES (?,?,?,?,'decided') ON CONFLICT(dispute) DO UPDATE SET state='decided'",
               (dispute, found["subject"], json.dumps(found["parties"]), revision))
    # The newest event IS this operation's: `append_operation` wrote it before
    # calling this, in the same write transaction.
    seq = db.execute("SELECT COALESCE(MAX(seq), 0) FROM events").fetchone()[0]
    db.execute("INSERT INTO decisions (dispute, revision, by_id, seq, at) VALUES (?,?,?,?,?)",
               (dispute, revision, issuer_id, seq, now))
    _weigh(db, dispute, revision, evidence)
    return {"result": "decided", "revision": revision, "by": issuer_id}


__all__ = ["KINDS", "MAX_DECISIONS", "MAX_REVISIONS", "SCHEMA", "apply", "find", "tie_breaker"]
