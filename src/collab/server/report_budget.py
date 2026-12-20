"""How many report EVENTS one subject may write before the rest go quietly.

M5.1 measured an operation's event at about 770 bytes plus 100 of index, kept
for the life of the session, and the status budget lets one participant send
96 reports a minute: a daemon looping on «working» writes about 150 MB a day
into a log nobody prunes. So each subject — a goal REVISION for
`goal.progress`, a request for `launch.status` and `wake.status` — writes its
first `EVENTS_PER_SUBJECT` reports as events; after that the report is still
APPLIED (the goal's stage moves) and answered `noted_quietly`, with no event.

Two rules keep that from hiding anything:

* THE LAST EVENT SAYS SO. The 256th carries a notice that further reports on
  this subject are recorded without events, so a reader of the log sees why it
  went quiet instead of inferring that the work stopped.
* AN ENDING IS ALWAYS WRITTEN. A report that ends something — stopped,
  finished anyway, uncertain, failed, joined — is written however many came
  before: a flood of «working» must never swallow the one report that matters.
  So is `blocked` (decided 2026-12-19, revertible by deleting the one word):
  not an ending, but the stage that needs a human, and a holder that blocks
  after 256 «working» reports must not block in silence.
"""

from __future__ import annotations

import sqlite3
from typing import Any

#: Report events written per subject. 256 «working» reports on one goal
#: revision is a loop, not progress; at ~870 bytes each that is about 220 KB
#: per revision at most, instead of unbounded.
EVENTS_PER_SUBJECT = 256

NOTICE = "further reports on this subject are recorded without events"

#: States ALWAYS written, per kind: those that END what they report on, and
#: for a goal `blocked`, which waits on a human.
ENDINGS = {
    "goal.progress": frozenset({"stopped", "finished_anyway", "uncertain", "blocked"}),
    "launch.status": frozenset({"joined", "failed", "uncertain", "unavailable",
                                "needs_local_action"}),
    "wake.status": frozenset({"joined", "failed", "uncertain", "unavailable",
                              "needs_local_action"}),
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS report_budget (
    subject TEXT PRIMARY KEY,
    written INTEGER NOT NULL
);
"""


def spend(db: sqlite3.Connection, kind: str, subject: str, state: str) -> dict[str, Any]:
    """Inside the report's own transaction: what to add to its outcome.

    {} — write the event as usual; {"notice": NOTICE} — write it, and it is the
    last ordinary one; {"result": "noted_quietly"} — write no event."""
    row = db.execute("SELECT written FROM report_budget WHERE subject=?", (subject,)).fetchone()
    written = int(row[0]) if row else 0
    if state not in ENDINGS.get(kind, ()) and written >= EVENTS_PER_SUBJECT:
        return {"result": "noted_quietly"}
    db.execute("INSERT INTO report_budget (subject, written) VALUES (?, 1) ON CONFLICT(subject)"
               " DO UPDATE SET written = written + 1", (subject,))
    if state not in ENDINGS.get(kind, ()) and written + 1 == EVENTS_PER_SUBJECT:
        return {"notice": NOTICE}
    return {}
