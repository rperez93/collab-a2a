"""How many report EVENTS one subject may write before the rest go quietly.

M5.1 measured an operation's event at about 770 bytes plus 100 of index, kept
for the life of the session, and the status budget lets one participant send
96 reports a minute: a daemon looping on «working» writes about 150 MB a day
into a log nobody prunes. A SUBJECT is one goal REVISION for `goal.progress`,
one request for `launch.status` and `wake.status`. Past its budget a report is
still APPLIED (the goal's stage moves) and answered `noted_quietly`, with no
event — and the answer SAYS so: «applied, not written to the log: …».

THREE BUDGETS, so a flood of one kind of report can never spend another's:

* ORDINARY reports («started», «working», …): the first `EVENTS_PER_SUBJECT`
  (256). The 256th carries `NOTICE`, so the log says why it went quiet.
* TRUE ENDINGS (stopped, finished anyway, uncertain; failed, joined, …): the
  FIRST of each ending per subject is always written, however many reports
  came before. A repeat of the SAME ending is quiet but applied; a DIFFERENT
  ending after one (stopped, then finished anyway) is written. At most three
  per goal revision, five per request.
* `blocked`, the stage that waits on a person (decided 2026-12-19; delete it
  from `NEEDS_A_HUMAN` to revert): the first `BLOCKED_PER_SUBJECT` (64),
  whatever «working» spent. The 64th carries `BLOCKED_NOTICE`.

So one goal revision writes at most 256 + 64 + 3 progress events, however a
holder alternates. Before these budgets an always-written state had no bound
at all: «working», «blocked», «working»… wrote a blocked event every second
report, about 60 MB a day from one participant.

WHAT STOPS A HOLDER BUYING BUDGET BY FORCING REVISIONS: less than one would
like. In a SHARED session `goal.change` is anybody's, the holder included, so
a holder may revise its own goal and start a fresh budget
(test_a_holder_can_revise_its_own_goal_in_a_shared_session). What bounds that
is the request budget (24 revisions a minute per participant), the goal's
`MAX_REVISIONS` (1,000), and — with committed goals required to come from a
ready request — a new READY intake revision for every revision, which needs
the requester's own answers. In a SINGLE-orchestrator session only the
orchestrator revises.
"""

from __future__ import annotations

import sqlite3
from typing import Any

#: Ordinary report events written per subject. 256 «working» reports on one
#: goal revision is a loop, not progress; at ~870 bytes each that is about
#: 220 KB per revision at most.
EVENTS_PER_SUBJECT = 256

#: `blocked` events written per subject. A person reads each one; 64 is more
#: blocks than any revision has a reason for, and with the ordinary 256 and the
#: three endings keeps one revision's progress events near 280 KB.
BLOCKED_PER_SUBJECT = 64

NOTICE = "further reports on this subject are recorded without events"
BLOCKED_NOTICE = "further blocked reports on this subject are recorded without events"

#: States that END what they report on, per kind: the first of each is always
#: written.
TRUE_ENDINGS = {
    "goal.progress": frozenset({"stopped", "finished_anyway", "uncertain"}),
    # DELIVERY EVIDENCE (review r3 F7): an ack of each stage, the first of
    # each always written — `stored`, then `submitted` — so the evidence that
    # a goal reached its thread is never swallowed by a long «working» loop.
    # Their subject carries the holder generation (see goals.apply).
    "goal.ack": frozenset({"stored", "submitted"}),
    "launch.status": frozenset({"joined", "failed", "uncertain", "unavailable",
                                "needs_local_action"}),
    "wake.status": frozenset({"joined", "failed", "uncertain", "unavailable",
                              "needs_local_action"}),
}

#: States that wait on a person, per kind: their own budget, which no flood of
#: ordinary reports can spend.
NEEDS_A_HUMAN = {
    "goal.progress": frozenset({"blocked"}),
}

#: Every state that is never swallowed by an ordinary flood: for the readers
#: (the timeline) that only ask «is this one of those».
ENDINGS = {kind: TRUE_ENDINGS.get(kind, frozenset()) | NEEDS_A_HUMAN.get(kind, frozenset())
           for kind in set(TRUE_ENDINGS) | set(NEEDS_A_HUMAN)}

SCHEMA = """
CREATE TABLE IF NOT EXISTS report_budget (
    subject TEXT PRIMARY KEY,
    written INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS report_budget_states (
    subject TEXT NOT NULL,
    state   TEXT NOT NULL,
    written INTEGER NOT NULL,
    PRIMARY KEY (subject, state)
);
"""


def _quiet(why: str, written: int) -> dict[str, Any]:
    return {"result": "noted_quietly", "written": written,
            "quiet": f"applied, not written to the log: {why}"}


def spend(db: sqlite3.Connection, kind: str, subject: str, state: str) -> dict[str, Any]:
    """Inside the report's own transaction: what to add to its outcome.

    {} — write the event as usual; {"notice": …} — write it, and it is the last
    of its budget; {"result": "noted_quietly", "quiet": …} — write no event,
    and say why."""
    if state in TRUE_ENDINGS.get(kind, ()) or state in NEEDS_A_HUMAN.get(kind, ()):
        row = db.execute("SELECT written FROM report_budget_states WHERE subject=? AND state=?",
                         (subject, state)).fetchone()
        written = int(row[0]) if row else 0
        ending = state in TRUE_ENDINGS.get(kind, ())
        limit = 1 if ending else BLOCKED_PER_SUBJECT
        if written >= limit:
            return _quiet(f"«{state}» was already recorded for this revision" if ending
                          else f"{written} {state} reports already recorded for this revision",
                          written)
        db.execute("INSERT INTO report_budget_states (subject, state, written) VALUES (?,?,1)"
                   " ON CONFLICT(subject, state) DO UPDATE SET written = written + 1",
                   (subject, state))
        if not ending and written + 1 == limit:
            return {"notice": BLOCKED_NOTICE}
        return {}
    row = db.execute("SELECT written FROM report_budget WHERE subject=?", (subject,)).fetchone()
    written = int(row[0]) if row else 0
    if written >= EVENTS_PER_SUBJECT:
        return _quiet(f"{written} reports already recorded for this revision", written)
    db.execute("INSERT INTO report_budget (subject, written) VALUES (?, 1) ON CONFLICT(subject)"
               " DO UPDATE SET written = written + 1", (subject,))
    if written + 1 == EVENTS_PER_SUBJECT:
        return {"notice": NOTICE}
    return {}


def spent(db: sqlite3.Connection, subject: str) -> dict[str, int]:
    """What this subject has written, by budget: {"reports": n, <state>: n, …}."""
    out = {}
    row = db.execute("SELECT written FROM report_budget WHERE subject=?", (subject,)).fetchone()
    if row:
        out["reports"] = int(row[0])
    for state, written in db.execute(
            "SELECT state, written FROM report_budget_states WHERE subject=?", (subject,)):
        out[state] = int(written)
    return out


def quiet_now(counts: dict[str, int]) -> list[str]:
    """For `collab goal show`: each budget this revision has spent, as a sentence."""
    said = []
    if counts.get("reports", 0) >= EVENTS_PER_SUBJECT:
        said.append(f"applied, not written to the log: {counts['reports']} reports already "
                    "recorded for this revision")
    for state in sorted(NEEDS_A_HUMAN.get("goal.progress", ())):
        if counts.get(state, 0) >= BLOCKED_PER_SUBJECT:
            said.append(f"applied, not written to the log: {counts[state]} {state} reports "
                        "already recorded for this revision")
    return said
