"""Who reviews whom and which issues are open, as THIS machine has heard it (D4.8).

The hub keeps both (`server/review.py`) and serves neither as a list: what it
publishes is one event per change – an assignment confirmed, a finding
recorded, a question asked, an issue resolved, a goal cancelled or verified –
to everybody who reads operations. Those events are in this participant's
inbox, so the present is worked out from them, by the hub's own rules:

* an assignment holds until the next one for the same subject;
* an issue is (family, subject, condition): new evidence replaces it,
  `review.resolve` ends it, and so does its goal being cancelled or verified;
* `coalesced`, `already_assigned` and refusals write no event and change
  nothing.

WHAT IT CANNOT KNOW, and a reader must not be told otherwise: anything from
before this participant's record begins, an issue the hub forgot or ended
without an event, and whom an assignment naming a goal or a task came down to
(the hub maps it to the holder and the event does not say which). So the
absence of a reviewer here is «none heard of», never «nobody reviews».

Incremental: `read` takes the operation events after the last one it saw.
"""
from __future__ import annotations

from typing import Any

#: Operation events read per page, and assignments and issues kept: the hub's
#: own caps (`review.MAX_ASSIGNMENTS`, `MAX_OPEN_ISSUES`) are 10,000 of each,
#: the oldest forgotten first here as there.
PAGE = 500
MAX_KEPT = 10_000

#: The coverage of an assignment that is not of a participant but of a dispute.
TIE_BREAKER = "tie-breaker"


#: What a review loop sends.
REVIEW_KINDS = frozenset({"review.assign", "review.finding", "review.resolve", "followup.sent", "recovery.attempt"})


class ReviewState:
    def __init__(self) -> None:
        self.seq = 0
        #: Whether any review operation was ever heard here, ended ones included:
        #: «none yet» and «none open» are different answers.
        self.heard = False
        #: participant id -> {"reviewer": id, "coverage": str}
        self.assigned: dict[str, dict[str, str]] = {}
        #: (family, subject, condition) -> {"handler": id, "asked": bool, "seq": int}
        self.issues: dict[tuple[str, str, str], dict[str, Any]] = {}

    def read(self, inbox: Any) -> None:
        from ..protocol import KIND_OP
        while True:
            page = inbox.after(self.seq, PAGE, only=KIND_OP)
            for env in page:
                self.feed(env)
                self.seq = max(self.seq, int(env.seq))
            if len(page) < PAGE:
                return

    def feed(self, env: Any) -> None:
        body = env.body if isinstance(env.body, dict) else {}
        op, outcome = body.get("op"), body.get("outcome")
        if not isinstance(op, dict) or not isinstance(outcome, dict):
            return
        said, result = op.get("body") if isinstance(op.get("body"), dict) else {}, outcome.get("result")
        kind, subject = op.get("kind"), said.get("subject")
        if kind in ("goal.cancel", "goal.verify") and result in ("cancelled", "verified"):
            self._end(said.get("goal_id"))
        elif not isinstance(subject, str) or not subject:
            return
        self.heard = self.heard or kind in REVIEW_KINDS
        if kind in ("goal.cancel", "goal.verify"):
            return
        if kind == "review.assign" and result == "assigned":
            coverage = str(outcome.get("coverage") or "")
            if coverage != TIE_BREAKER and isinstance(outcome.get("handler"), str):
                self._keep(self.assigned, subject, {"reviewer": outcome["handler"], "coverage": coverage})
        elif kind in ("review.finding", "followup.sent", "recovery.attempt") and result in ("recorded", "asked"):
            key = ("recovery" if kind == "recovery.attempt" else "finding", subject, str(said.get("condition") or ""))
            self._keep(self.issues, key, {"handler": str(outcome.get("handler") or ""),
                                          "asked": result == "asked", "seq": int(env.seq)})
        elif kind == "review.resolve" and result == "resolved":
            self.issues.pop((str(said.get("issue") or "finding"), subject, str(said.get("condition") or "")), None)

    @staticmethod
    def _keep(held: dict, key: Any, value: dict) -> None:
        held.pop(key, None)                 # newest last, so the oldest is first to go
        held[key] = value
        if len(held) > MAX_KEPT:
            del held[next(iter(held))]

    def _end(self, goal: Any) -> None:
        for key in [key for key in self.issues if key[1] == goal]:
            del self.issues[key]

    def view(self, keep: int = 4) -> dict[str, Any]:
        """What the panels draw: every assignment, the newest issues, and how many are open."""
        newest = sorted(self.issues.items(), key=lambda item: -item[1]["seq"])[:keep]
        return {"assigned": {subject: dict(row) for subject, row in self.assigned.items()},
                "issues": [{"family": family, "subject": subject, "condition": condition, "asked": row["asked"],
                            "handler": row["handler"]} for (family, subject, condition), row in newest],
                "open": len(self.issues)}
