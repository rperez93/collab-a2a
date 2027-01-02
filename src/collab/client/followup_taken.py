"""Which follow-up steps this reviewer has taken, and when (R3.4).

The hub remembers that a question was asked, and nothing of the steps after it.
Without this file a teammate would be offered the same work at every pass.

WRITTEN BEFORE THE STEP IS SENT. A crash between the two loses one step; written
after, it would repeat one at every restart. `take` answers False when it could
not be written, and then the step must NOT be sent: what is not remembered is
not done, or a full disk becomes a reminder every minute.

A REVIEWER THAT TAKES OVER HAS NONE OF THIS, and may repeat at most one step for
each finding: the question is refused by the hub, and the next step restarts the
wait. That is accepted; the alternative is a record on the hub.

ONE ROW A CONDITION, as the hub keeps one issue: newer evidence replaces the row.
At most `MAX_ROWS`; past that no step is taken until `prune` frees a row, rather
than one forgotten and repeated.

One writer: the daemon of the profile. Not locked.
"""
from __future__ import annotations

import contextlib
import json
import os
from pathlib import Path
from typing import Any, Iterable, Mapping

from .followup import HANDOFF, NOT_TAKEN, PUT, REFUSED, REFUSED_FOR, SEEN, STEPS, WAIT
from .review_loop import MAX_FINDINGS, Finding
from ..private_dirs import private_text

FILE = "followups.json"

#: Four passes that each raise all they may (`MAX_FINDINGS`), and more than the
#: 200 issues one read of the hub lists. A row is some 150 bytes, so the file
#: rewritten at each step stays under 100 KiB (the test has the figure).
MAX_ROWS = 4 * MAX_FINDINGS
MAX_BYTES = 1024 * 1024

#: What a row may hold a time for.
MARKS = (*STEPS, SEEN, REFUSED, NOT_TAKEN, PUT)


def _key(kind: str, subject_kind: str, subject: str, condition: str) -> str:
    # The hub's families, so that its rows find ours (`prune`).
    return json.dumps(["recovery" if kind in ("recovery", "recovery.attempt") else "finding",
                       subject_kind, subject, condition])


class Taken:
    def __init__(self, directory: Path | str) -> None:
        self.path = Path(directory) / FILE
        self._rows: dict[str, dict[str, Any]] = {}
        # A file that cannot be read is an empty one: each step may then be
        # repeated once, and the hub still refuses a second question.
        with contextlib.suppress(OSError, ValueError, RecursionError):
            with self.path.open("rb") as fh:
                raw = fh.read(MAX_BYTES + 1)
            found = json.loads(raw) if len(raw) <= MAX_BYTES else {}
            for key, row in (found.items() if isinstance(found, dict) else ()):
                if (len(self._rows) < MAX_ROWS and isinstance(row, dict) and type(row.get("evidence")) is int
                        and isinstance(row.get("steps"), dict)):
                    steps = {s: float(at) for s, at in row["steps"].items()
                             if s in MARKS and type(at) in (int, float) and abs(at) < 1e12}
                    self._rows[key] = {"evidence": row["evidence"], "steps": steps}

    def of(self, finding: Finding) -> Mapping[str, float]:
        """The steps taken on this finding's evidence: `next_step`'s `taken`."""
        row = self._rows.get(_key(finding.kind, finding.subject_kind, finding.subject, finding.condition))
        return dict(row["steps"]) if row and row["evidence"] == finding.evidence_revision else {}

    def take(self, finding: Finding, step: str, now: float) -> bool:
        """Remember a step, BEFORE it is sent. False: do not send it."""
        if step not in MARKS:
            raise ValueError(f"not a step: {step!r}")
        return self._keep(finding, {**self.of(finding), step: now})

    def back(self, finding: Finding, step: str) -> None:
        """Forget a step that PROVABLY did nothing: the next pass takes it."""
        self._keep(finding, {s: at for s, at in self.of(finding).items() if s != step})

    def refused(self, finding: Finding) -> bool:
        """The hub took no choice from this machine. True: the choice is taken back, and the next pass makes it again.

        FROM THE FIRST REFUSAL, which is kept with the steps: a daemon started again does not begin the time again.
        Once that has passed the choice stays, marked as not taken, and a person is due at once. A first refusal later
        than this choice is from a hub whose clock went back, and counts as long ago: it would hold the goal until then."""
        steps = dict(self.of(finding))
        now = steps.get(HANDOFF)
        if now is None:
            return False                    # no choice is remembered: there is none to take back
        first = steps.setdefault(REFUSED, now)
        again = 0 <= now - first < REFUSED_FOR
        if again:
            steps.pop(HANDOFF, None)
        else:
            steps[NOT_TAKEN] = now
        return self._keep(finding, steps) and again

    def _keep(self, finding: Finding, steps: dict[str, float]) -> bool:
        key = _key(finding.kind, finding.subject_kind, finding.subject, finding.condition)
        if key not in self._rows and len(self._rows) >= MAX_ROWS:
            return False
        rows = {**self._rows, key: {"evidence": finding.evidence_revision, "steps": steps}}
        if not self._write(rows):
            return False
        self._rows = rows
        return True

    def prune(self, issues: Iterable[Mapping[str, Any]], *, more: bool, served_at: float) -> int:
        """Forget what the hub no longer lists as open. `more`: its list was cut
        short, and what is not on it may still be open, so nothing is forgotten.
        Nor is a row whose last step is newer than a wait before the list: the
        operation that opens its issue may still be on its way."""
        if more:
            return 0
        listed = {_key(*(str(i.get(k)) for k in ("issue", "subject_kind", "subject", "condition"))) for i in issues}
        rows = {key: row for key, row in self._rows.items()
                if key in listed or max(row["steps"].values(), default=0.0) > served_at - WAIT}
        gone = len(self._rows) - len(rows)
        if gone and self._write(rows):
            self._rows = rows
            return gone
        return 0

    def _write(self, rows: dict[str, dict[str, Any]]) -> bool:
        tmp = self.path.with_name(f"{FILE}.{os.getpid()}.{os.urandom(4).hex()}.tmp")
        try:
            private_text(tmp, json.dumps(rows))
            os.replace(tmp, self.path)
            return True
        except OSError:
            return False
        finally:
            with contextlib.suppress(OSError):
                tmp.unlink()


__all__ = ["FILE", "MAX_ROWS", "Taken"]
