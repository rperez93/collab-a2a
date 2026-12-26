"""Who reviews whom: the one rule the hub and every daemon compute alike (R3.2).

Plan 4.4, «Who reviews whom». Each daemon works out which participants its
agent keeps an eye on, the hub confirms each assignment before anybody acts on
it, and a subject's follow-ups are then taken only from its reviewer
(`server/review.py`). That is only a rule if both sides run THE SAME
arithmetic on the same roster. Until this module the hub confirmed whatever it
was sent – so any member could appoint itself reviewer of anybody and take
over its follow-ups (review round 3, 6h), a participant could be confirmed as
its own reviewer where another was available (round 6, R6-13), and a second
copy of the rule in a daemon would have disagreed with the first in silence.
So it lives here, outside `server/` and `client/`, pure: no clock, no
database, no network. Who is IN the roster, and who counts as reviewing, is
the caller's to establish; this decides among them.

THE RULE, for one roster:

* SINGLE mode. The session's one orchestrator reviews everybody, itself
  included (`self-review`: it watches its own progress; that is never an
  independent acceptance of its own work). If it does not review – it is
  gone, or its timer is off – nobody does: a single-orchestrator session does
  not quietly grow a second one.

* SHARED mode, machine by machine. The participants on a machine are divided
  among that machine's reviewers by rendezvous hashing on the subject's id:
  a subject is reviewed by the reviewer with the lowest hash of
  (subject, reviewer), ITSELF EXCLUDED where another local reviewer exists.
  - A machine's ONLY reviewer reviews itself, flagged `self-review`.
  - A machine with NO reviewer is adopted by the next machine, in the fixed
    order of machine ids, that has one; the assignment is flagged
    `cross-machine`. («A disabled timer never counts as active coverage»: a
    participant whose loop is off is not a reviewer, whatever else it is.)
  - No machine with a reviewer anywhere: the subject is UNCOVERED, and that is
    an answer (`reviewer` is ""), never an error. It is shown, not hidden.
  - NOBODY REVIEWS ITS OWN PARTY, nor whoever it was brought in for
    (`collab.parties`, S2.6). An agent that a member's machine carried in is no
    somebody else to that member, so for that subject it is no reviewer at all:
    a subject left with none here but itself reviews itself, and one that does
    not review is adopted, by the next machine with somebody who may. In SINGLE
    mode this does not hold: the orchestrator reviews everybody, the agents it
    brought in and whoever brought it in included, marked `local` like the rest.
    That is what the mode says, and who may VERIFY is asked elsewhere and still
    leaves its own party out.

WHAT MOVES WHEN THE ROSTER MOVES. The hash takes the subject and the
candidate and nothing else – not the roster's generation – so a reviewer that
joins takes only the subjects it now wins, and one that leaves gives up only
its own (`tests/test_who_reviews_whom_is_one_rule.py` counts them). The
generation is what the hub CONFIRMS an assignment against; it versions the
roster, it does not shuffle it.

A reviewer has no authority over whom it reviews (plan 4.4). This module
names who asks the question; nothing here lets anybody answer it for another.
"""

from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass
from typing import Iterable

from .parties import apart
from .rendezvous import lowest_by_party

LOCAL, SELF_REVIEW, CROSS_MACHINE, UNCOVERED = "local", "self-review", "cross-machine", "uncovered"

#: The values `kind` takes, for a caller that draws or validates them.
KINDS = (LOCAL, SELF_REVIEW, CROSS_MACHINE, UNCOVERED)


@dataclass(frozen=True)
class Member:
    """One participant as the rule sees it.

    `machine` is the pseudonymous machine id the participant reported; an
    empty one is a machine of its own (a participant that reports none cannot
    be shown to share a machine with anybody). `reviews` is «runs a periodic
    review and can be reached»: the caller decides it, from the capability a
    daemon publishes and from presence."""

    id: str
    machine: str = ""
    reviews: bool = False
    #: Its `parties.standing`, from the hub's mark on its roster row; "" and ()
    #: for a member that nobody brought in, which is a party of its own.
    party: str = ""
    asked: tuple[str, ...] = ()
    #: Whom it is DRAWN with, where the hub names that apart from `party` (`counted_with`): the host's own agents, whom
    #: no rule refuses anything. Drawn one by one they reviewed nearly everybody.
    counted: str = ""

    @property
    def ticket(self) -> str:
        return self.party or self.counted


def _apart(reviewer: Member, subject: Member) -> bool:
    return apart(reviewer.id, (reviewer.party or reviewer.id, reviewer.asked),
                 subject.id, (subject.party or subject.id, subject.asked))


@dataclass(frozen=True)
class Assignment:
    subject: str
    reviewer: str      # "" when uncovered
    kind: str          # one of KINDS


def _machine(member: Member) -> str:
    # NUL cannot occur in an id (`orchestration_schema._ID`), so a machine made
    # up for a participant that named none can never collide with a real one.
    return member.machine or f"\0{member.id}"


def assignments(members: Iterable[Member], *, mode: str = "shared",
                orchestrator: str = "") -> dict[str, Assignment]:
    """Every member's reviewer, by subject id. Deterministic in the SET of
    members: their order does not matter, and a member given twice counts once
    (the later record wins, as a re-read roster row would)."""
    roster = {member.id: member for member in members if member.id}
    if mode == "single":
        chosen = roster.get(orchestrator)
        if chosen is None or not chosen.reviews:
            return {sid: Assignment(sid, "", UNCOVERED) for sid in roster}
        return {sid: Assignment(sid, chosen.id, SELF_REVIEW if sid == chosen.id else LOCAL)
                for sid in roster}

    by_machine: dict[str, list[Member]] = {}
    for member in roster.values():
        by_machine.setdefault(_machine(member), []).append(member)
    reviewers = {machine: sorted(m.id for m in people if m.reviews)
                 for machine, people in by_machine.items()}
    order = sorted(by_machine)
    out: dict[str, Assignment] = {}
    # THE MACHINES THAT HAVE A REVIEWER, in the fixed order, so that two daemons
    # never both conclude «it is mine» – and so that a roster of many machines
    # with none costs no more than those that have one.
    staffed = [machine for machine in order if reviewers[machine]]

    def may(candidates: list[str], member: Member) -> list[str]:
        return [rid for rid in candidates if _apart(roster[rid], member)]

    def drawn(candidates: list[str], member: Member) -> str | None:
        return lowest_by_party(candidates, lambda rid: roster[rid].ticket, member.id)
    for machine, people in by_machine.items():
        after = bisect_right(staffed, machine)
        for member in people:
            if others := may(reviewers[machine], member):
                out[member.id] = Assignment(member.id, drawn(others, member) or "", LOCAL)
            elif member.reviews:
                out[member.id] = Assignment(member.id, member.id, SELF_REVIEW)
            else:
                # The next machine, going round, with somebody who may.
                adopter = next((found for there in staffed[after:] + staffed[:after]
                                if there != machine and (found := may(reviewers[there], member))), [])
                out[member.id] = (Assignment(member.id, drawn(adopter, member) or "", CROSS_MACHINE) if adopter
                                  else Assignment(member.id, "", UNCOVERED))
    return out


def reviewer_of(subject: str, members: Iterable[Member], *, mode: str = "shared",
                orchestrator: str = "") -> Assignment:
    """One subject's assignment; a subject that is not in the roster is
    uncovered – nobody reviews somebody the roster does not hold."""
    return assignments(members, mode=mode, orchestrator=orchestrator).get(
        subject, Assignment(subject, "", UNCOVERED))


def reviewed_by(reviewer: str, members: Iterable[Member], *, mode: str = "shared",
                orchestrator: str = "") -> list[Assignment]:
    """What one reviewer is to keep an eye on, in subject order – what a
    daemon's review pass iterates over."""
    return sorted((a for a in assignments(members, mode=mode, orchestrator=orchestrator).values()
                   if a.reviewer == reviewer), key=lambda a: a.subject)


__all__ = ["Assignment", "CROSS_MACHINE", "KINDS", "LOCAL", "Member", "SELF_REVIEW", "UNCOVERED",
           "assignments", "reviewed_by", "reviewer_of"]
