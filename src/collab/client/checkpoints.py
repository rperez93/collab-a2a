"""Is this goal moving? Read off the record, with no model and no command run (R3.3).

Plan «checkpoint promises» and 4.4. A reviewer that watches ACTIVITY is fooled
both ways: an agent whose process is alive and whose heartbeat is fresh looks
busy for hours on a task that stopped moving, and an agent running a long
test looks dead. So activity is not read at all. Two things are:

* what the holder PROMISED – which evidence will exist, and by when
  (`checkpoint.promise`; the hub serves each promise with `kept` and
  `overdue`, read off its own record, `server/goals.promises_of`); and
* when EVIDENCE last arrived – the latest report on this revision.

and one fact about the holder that is not activity: whether it can be REACHED
at all. A holder that is gone is a different finding from one that is there
and not moving, and gets a different treatment (plan 4.4: «its work becomes
unknown, one recovery.attempt finding is raised, and nothing is reassigned on
silence alone»).

THE CLASSES, in the order they are decided:

    closed       the goal is cancelled or verified; nothing to watch
    reported     its holder has reported it complete and it waits for
                 somebody else to verify: the holder owes nothing more, so
                 this is not its stall – but a report nobody has looked at
                 for `stall_after` is a pending decision, and is raised
    unheld       the goal is live and NOBODY holds it: its holder released it
                 or the assignment ended. The hub goes on naming the last
                 holder in `holder` (it is who may still report late
                 evidence), so the assignment is what is read – or the one
                 who let it go would be chased for a stall, and that the goal
                 has no owner would never be said (review R7C-7)
    waiting      held by the hub's word: it depends on a goal that is not done, or
                 its holder has another open. Nobody was given it, so nobody is
                 asked about it (R3.12)
    blocked      the holder's own latest word on it is «blocked» or «stopped»
                 (`goal.progress`'s stage). It said so; no promise shields
                 that, and nobody has to infer it from silence
    overdue      a promise is past its time and nothing was reported since it
                 was made – the one thing that starts an investigation
    promised     a promise is pending and not yet due: LEFT ALONE, however
                 quiet the record is. This is the long test.
    unknown      the record cannot say (no holder, no time to count from):
                 never reported as fine
    progressing  evidence arrived within `stall_after`
    unreachable  no evidence for `stall_after` and the holder cannot be reached
    stalled      no evidence for `stall_after` and the holder IS there –
                 busy, or looking busy, and not progressing

This module decides the class. It sends nothing, asks nobody and runs
nothing: what is done about a class is the follow-up ladder's (R3.4), and the
daemon never runs a goal's test itself – evidence is what participants report.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

CLOSED, OVERDUE, PROMISED, UNKNOWN = "closed", "overdue", "promised", "unknown"
PROGRESSING, UNREACHABLE, STALLED = "progressing", "unreachable", "stalled"
REPORTED, UNVERIFIED, BLOCKED, UNHELD = "reported", "unverified", "blocked", "unheld"
WAITING = "waiting"
KINDS = (CLOSED, REPORTED, UNVERIFIED, UNHELD, WAITING, BLOCKED, OVERDUE, PROMISED, UNKNOWN, PROGRESSING,
         UNREACHABLE, STALLED)

#: The kinds a review pass raises a finding for. `unknown` is among them on
#: purpose: «mark anything missing or stale as unknown, never as fine».
NEEDS_A_LOOK = frozenset({OVERDUE, UNKNOWN, UNREACHABLE, STALLED, UNVERIFIED, BLOCKED, UNHELD})

#: The hub's own words for a goal's state (`server/goals.py`): `active` while
#: it is being worked, `reported` once its holder has called it complete,
#: then `verified` or `cancelled`. Read here as they are served – the goal
#: RECORD's schema calls the first «open», and a classifier written to that
#: word called every live goal unreadable (found by running it against the
#: hub's real answer, which is why the tests do).
_WORKED, _REPORTED, _ENDED = "active", "reported", ("cancelled", "verified")

#: How long an open goal may go without evidence, with no promise pending,
#: before it is called stalled. Fifteen passes of the default 60 s review, and
#: under the plan's own example of a checkpoint («within 25 minutes»): a
#: holder that expects a longer silence says so with a promise – one sentence
#: – and is then left alone until it is due. Not a setting: a number people
#: tune to quieten a reviewer is how a stall stops being seen.
STALL_AFTER = 15 * 60.0

#: What a finding is keyed by, with the subject (`review.finding`'s
#: `condition`). A closed set: the hub coalesces findings on it across
#: reviewers, so two spellings of one condition would be two issues.
CONDITIONS = {OVERDUE: "promise_overdue", UNKNOWN: "record_incomplete",
              UNREACHABLE: "holder_unreachable", STALLED: "no_evidence",
              UNVERIFIED: "report_unverified", BLOCKED: "holder_blocked",
              UNHELD: "goal_unheld"}


@dataclass(frozen=True)
class Progress:
    kind: str
    #: `CONDITIONS[kind]` for a kind that needs a look, with the promised
    #: evidence kind appended for an overdue promise; "" otherwise.
    condition: str = ""
    #: The time the class counts from: the promise's due time, or the last
    #: evidence. 0.0 when there is none.
    since: float = 0.0
    #: For `promised`: when the earliest pending promise falls due.
    until: float = 0.0
    #: Why `unknown`, in a closed word; "" otherwise.
    missing: str = ""


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except OverflowError:
        # JSON has no ceiling on an integer: 10**400 parses, and `float()` of
        # it raises. One such `due_at` ended the pass for every goal after it
        # (review R7C-9).
        return None
    return number if number == number and abs(number) != float("inf") else None


def held(goal: Any) -> bool:
    """Whether somebody holds this goal NOW. `holder` alone does not say: the
    hub keeps naming the last holder after a release. An assignment that is
    not `active` – released, ended, unresolved – is nobody's; a record with no
    assignment at all (an older hub) is taken at its `holder`'s word."""
    if not isinstance(goal, dict):
        return False
    assignment = goal.get("assignment")
    if isinstance(assignment, dict) and assignment.get("state") not in (None, "active"):
        return False
    return True


def classify(goal: dict[str, Any], *, now: float, reachable: bool | None,
             stall_after: float = STALL_AFTER) -> Progress:
    """One goal, as `GET /goals` serves it, at the hub's time `now`.

    `reachable` is whether the holder's daemon can be reached – an open feed
    or capabilities fresh within the hub's bound – or None when the caller
    cannot tell. It is NOT «the agent looks busy»: nothing here reads a
    heartbeat, a process or a pane, which is the whole point.

    Every field is read defensively: the record came over a network from a
    hub that may be older, newer or wrong, and a review pass that raises is a
    review that silently stops (`Daemon`'s heartbeat swallows it).
    """
    state = goal.get("state") if isinstance(goal, dict) else None
    if state in _ENDED:
        return Progress(CLOSED)
    if state == _REPORTED:
        # The holder has done its part. How long the report has waited is
        # counted from the report itself; a report with no readable time is
        # not called fresh.
        report = goal.get("report") if isinstance(goal.get("report"), dict) else {}
        at = _number(report.get("at")) or _number(goal.get("updated_at"))
        if at is None or at <= 0:
            return Progress(UNKNOWN, CONDITIONS[UNKNOWN], missing="time")
        if now - at < stall_after:
            return Progress(REPORTED, since=at)
        return Progress(UNVERIFIED, CONDITIONS[UNVERIFIED], since=at)
    if state != _WORKED:
        # A record with no state, or one this build does not know, is not
        # «closed»: it is unreadable, and that is said.
        return Progress(UNKNOWN, CONDITIONS[UNKNOWN], missing="state")

    if not held(goal):
        return Progress(UNHELD, CONDITIONS[UNHELD], since=_number(goal.get("updated_at")) or 0.0)

    if isinstance(goal.get("waits_for"), list) and goal["waits_for"]:
        # HELD, by a dependency or by its holder's open goal: its agent has not been given it.
        return Progress(WAITING, since=_number(goal.get("revision_at")) or 0.0)

    if goal.get("stage") in ("blocked", "stopped"):
        # Keyed by which of the two it said, so «blocked» that becomes
        # «stopped» is a new condition and not a repeat of the old one.
        return Progress(BLOCKED, f"holder_{goal['stage']}",
                        since=_number(goal.get("updated_at")) or 0.0)

    listed = goal.get("promises")
    promises = [p for p in listed if isinstance(p, dict)] if isinstance(listed, list) else []
    overdue = sorted((_number(p.get("due_at")) or 0.0, str(p.get("evidence_kind") or ""))
                     for p in promises if p.get("overdue") is True)
    if overdue:
        due, evidence_kind = overdue[0]
        suffix = f".{evidence_kind}" if evidence_kind in ("commit", "test", "pr", "review") else ""
        return Progress(OVERDUE, CONDITIONS[OVERDUE] + suffix, since=due)
    # PENDING: not kept, not overdue, and due at a time that can be read and
    # has not passed. A promise the hub calls neither kept nor overdue but
    # whose due time HAS passed by our reading of `now` is not trusted to
    # shield anything: the hub's word decides `overdue`, ours only `pending`.
    pending = sorted(due for p in promises
                     if p.get("kept") is not True and p.get("overdue") is not True
                     and (due := _number(p.get("due_at"))) is not None and due > now)
    if pending:
        return Progress(PROMISED, until=pending[0])

    if not goal.get("holder"):
        return Progress(UNKNOWN, CONDITIONS[UNKNOWN], missing="holder")
    # WHEN EVIDENCE LAST ARRIVED. A hub that serves `evidence_at` (the latest
    # report on this revision that CARRIED evidence) is read by that and by
    # `revision_at`, when the revision was committed – so a holder posting
    # «working» every few minutes with nothing attached does not reset the
    # clock: that is the fresh heartbeat again, in another field. A hub that
    # does not serve them is read as before, by its latest report and
    # `updated_at`, which any stage change moves; less strict, and said.
    if "evidence_at" in goal:
        # AND FROM WHEN IT WAS SENT BACK. A report that waited two hours for its verifier and was
        # then rejected left its holder a stall two hours old: asked why nothing moved 272 s after
        # it heard of the rejection (measured, 2026-12-22).
        back = goal.get("sent_back") if isinstance(goal.get("sent_back"), dict) else {}
        # NOR WAS THE TIME IT WAS HELD (`waits_for`): its holder's begins when it was put before it.
        marks = [t for t in (_number(goal.get("evidence_at")), _number(goal.get("revision_at")), _number(back.get("at")),
                             _number(goal.get("begun_at")))
                 if t is not None and t > 0]
    else:
        report = goal.get("report") if isinstance(goal.get("report"), dict) else {}
        marks = [t for t in (_number(report.get("at")), _number(goal.get("updated_at")))
                 if t is not None and t > 0]
    if not marks:
        return Progress(UNKNOWN, CONDITIONS[UNKNOWN], missing="time")
    last = max(marks)
    if now - last < stall_after:
        return Progress(PROGRESSING, since=last)
    if reachable is False:
        return Progress(UNREACHABLE, CONDITIONS[UNREACHABLE], since=last)
    # `reachable` None lands here too: not knowing whether the holder is
    # there is no reason to call a silent goal fine, and «stalled» asks the
    # holder a question – which is also how one finds out.
    return Progress(STALLED, CONDITIONS[STALLED], since=last)


def next_look(progress: Progress, *, now: float, interval: float) -> float:
    """When this goal next deserves a pass: at the promise's due time for one
    that is promised (so a long test costs nothing until then), otherwise at
    the next interval. Never in the past, never further than the promise."""
    if progress.kind == PROMISED and progress.until > now:
        return progress.until
    return now + max(1.0, interval)


__all__ = ["CLOSED", "CONDITIONS", "KINDS", "NEEDS_A_LOOK", "OVERDUE", "PROGRESSING", "PROMISED",
           "BLOCKED", "Progress", "REPORTED", "STALLED", "STALL_AFTER", "UNHELD", "UNKNOWN", "UNREACHABLE", "UNVERIFIED", "WAITING",
           "classify", "held", "next_look"]
