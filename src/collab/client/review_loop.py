"""One review pass: what this participant's daemon notices, with no model (R3.1).

Plan 4.4, «One pass, no model». A daemon whose review loop is on looks, every
interval, at the participants the shared rule gives it (`collab.review_rule`),
at each goal they hold (`checkpoints.classify`) and at the threads it may read
(`debate.scan`), and emits a finding for whatever needs a look. Most passes
find nothing, and a pass that finds nothing must cost nothing: no model call,
no network, a few milliseconds of CPU.

THIS MODULE IS THE PASS AND THE CLOCK, AND NOTHING ELSE. It is handed a `View`
– what the daemon already holds on disk – and returns `Findings`. It reads no
file, opens no connection and imports no reasoner: there is no code path from
here to a model, which is a stronger promise than a counter that stays at
zero (`tests/test_ten_idle_reviews_call_no_model.py` holds both). Sending the
findings as `review.finding` operations, and what is done about them, are the
daemon's and the follow-up ladder's.

WHAT A FINDING IS KEYED BY. The hub keeps one issue per (subject, condition)
and lets a question be asked again only when its evidence revision moves
(`server/review.py`). So the revision named here is the SUBJECT'S OWN: a
goal's `evidence_seq` as the hub serves it, a thread's last message that
brought a new pointer. Never the reader's place in the feed – that grows with
every event in the session, and would turn «once per condition» into «once
per pass». A subject whose own revision cannot be read raises nothing and is
counted (`unkeyed`), so the gap is visible and no finding is sent that the hub
would misread.

AN INCOMPLETE VIEW RAISES NOTHING NEW. «Rebuild on cursor gaps before treating
a view as complete»: a daemon that knows it missed events does not report on
the half it has – a goal's report may be in the half it lacks – and says so.

THE CLOCK (`Schedule`) is monotonic, runs ONE catch-up pass however long the
machine slept («never one per missed interval»), reports how late a pass
began, and takes a new interval at once.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Mapping, Sequence

from .. import review_rule
from ..rendezvous import lowest_by_party
from . import checkpoints, debate

#: Plan 4.4: `orchestration_review_interval_seconds`, default 60, enabled
#: range 15–900; 0 turns periodic review off.
DEFAULT_INTERVAL = 60.0
MIN_INTERVAL, MAX_INTERVAL = 15.0, 900.0

#: The most findings one pass returns. A session where everything is on fire
#: is told so in sixty-four findings as well as in six thousand, and the hub's
#: own rate (24 a minute per participant) would refuse the rest anyway; the
#: remainder is counted in `dropped` and seen again at the next pass.
MAX_FINDINGS = 64

_IDENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}\Z")


def interval(value: Any) -> float:
    """A setting's value as an interval: 0 (off), or clamped into 15–900.
    Anything unreadable is the default – a review loop that a typo in a
    setting silently turned off is the failure this guards."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value != value:
        return DEFAULT_INTERVAL
    if value <= 0:
        return 0.0
    return float(min(MAX_INTERVAL, max(MIN_INTERVAL, value)))


def party_of(members: Iterable[review_rule.Member]) -> Callable[[str], str]:
    """Whose party each member is of; its own where nobody brought it in."""
    of = {m.id: m.ticket for m in members}
    return lambda pid: of.get(pid) or pid


def thread_subject(label: str) -> str:
    """A thread's label as a finding's subject. A label is free text and a
    subject is an id, so one that does not fit is named by its digest –
    stable, so two reviewers name the same thread the same way."""
    if isinstance(label, str) and _IDENT.match(label):
        return label
    return "t_" + hashlib.sha256(str(label).encode("utf-8", "replace")).hexdigest()[:24]


@dataclass(frozen=True)
class View:
    """What a pass reads. Built by the daemon from what it already holds."""

    me: str
    members: Sequence[review_rule.Member] = ()
    mode: str = "shared"
    orchestrator: str = ""
    #: Goals as `GET /goals` serves them (each with `holder`, `evidence_seq`).
    goals: Sequence[dict[str, Any]] = ()
    #: participant id → can its daemon be reached; missing means «cannot tell».
    reachable: Mapping[str, bool | None] = field(default_factory=dict)
    #: thread label → its authorised chat events (the caller bounds how many).
    threads: Mapping[str, Sequence[dict[str, Any]]] = field(default_factory=dict)
    #: thread label → the seq of its first message, where the caller holds only
    #: the tail: what a finding is keyed by must not move as the tail does.
    first_seqs: Mapping[str, int] = field(default_factory=dict)
    #: thread label → the pointers cited by messages the caller no longer holds,
    #: and the seq of the last of those that added one (`debate.scan`).
    cited: Mapping[str, Iterable[str]] = field(default_factory=dict)
    moved: Mapping[str, int] = field(default_factory=dict)
    #: thread label → who put its debate to somebody (`dispute.open`), and (subject, evidence revision) → who asked for the answer that a thread waits
    #: for (`followup.sent`): both as the feed told everybody.
    openers: Mapping[str, str] = field(default_factory=dict)
    askers: Mapping[tuple[str, int], str] = field(default_factory=dict)
    #: («goal» or «thread», its id, evidence revision) → who told the hub that nobody holds it, or that an answer is waited for: the last whom the hub
    #: recorded, whose issue it is (`finder`, `one_pass`).
    raisers: Mapping[tuple[str, str, int], str] = field(default_factory=dict)
    #: Those whose feed is open and from whom nothing came for longer than they let pass by their own word (`unheard.since`).
    quiet: frozenset[str] = frozenset()
    #: Participants KNOWN to have been removed: the hub said so (`withdrawn` in
    #: its capabilities). One that is merely not in `members` is not in here.
    removed: frozenset[str] = frozenset()
    #: False when the daemon knows its local view has a gap.
    complete: bool = True


#: `About.gone`. Two words, because only the first lets anybody else have the goal.
REMOVED, UNLISTED = "removed", "not on the roster"


@dataclass(frozen=True)
class About:
    """Who a finding is about, for whoever acts on it (`followup.next_step`).
    Ids and numbers: a thread's label and its messages are somebody's words."""

    #: Of a goal: who holds it now; "" when nobody does.
    holder: str = ""
    #: Whether that holder is gone: `REMOVED` when it is known, `UNLISTED` when
    #: it is only not on the roster this pass was given, "" when it is there.
    gone: str = ""
    #: Of a goal: its assignment's generation, 1 for the first holder.
    generation: int = 0
    #: Of a goal: its revision; whether the hub knows of a daemon's choice (its record says `unheld`, if only
    #: null); when it was released, by the hub's clock; and who held it and let it go.
    revision: int = 0
    choosable: bool = False
    released_at: float | None = None
    left: bool = False              # its holder let it go for a PERSON to give on
    former: tuple[str, ...] = ()
    #: Of a thread: who the stall is between, who is waited for, and the
    #: newest message it was read from.
    parties: tuple[str, ...] = ()
    waiting_for: str = ""
    seq: int = 0
    #: A thread outside the open room: its name here is a digest, and only
    #: that room's members may be asked about it.
    private: bool = False
    #: Of a thread: the evidence revision is only where this reader's record of
    #: the thread begins (`debate.Stall.floor_keyed`), so another reader, or
    #: this one after a restart, may name a different one for the same stall.
    floor_keyed: bool = False
    #: Of a thread: who took the step that everybody heard of, the dispute or the question; "" where nobody did.
    whose: str = ""


#: The name `review_wiring.thread_label` gives a thread outside the open room.
#: An open thread that was CALLED this is taken for one too: nobody is asked
#: about it, which is the safe way to be wrong.
_OUTSIDE = re.compile(r"t_[0-9a-f]{24}\Z")


@dataclass(frozen=True)
class Finding:
    #: `review.finding`, or `recovery.attempt` for a holder that cannot be
    #: reached – a different family on the hub, so «gone» is never coalesced
    #: with «there and not moving».
    kind: str
    subject: str
    #: What the subject IS – `goal` or `thread` here. The hub looks an id up
    #: as the kind it is told and nothing else: guessed from which table
    #: happened to hold the id, a task proposed under a machine's id or a
    #: thread's label took over that subject's follow-ups (review R8H-1).
    subject_kind: str
    condition: str
    evidence_revision: int
    #: How the reviewer comes to be looking: local, self-review, cross-machine,
    #: «thread», or «unheld» for a goal nobody holds or whose holder is gone. A self-review finding is progress monitoring of oneself
    #: and is marked so all the way to whoever reads it.
    coverage: str
    #: NOT PART OF WHAT MAKES TWO FINDINGS THE SAME: a thread's newest message
    #: moves with each «as I said», and the finding is the one it was.
    about: About = field(default=About(), compare=False)


@dataclass(frozen=True)
class Findings:
    findings: tuple[Finding, ...] = ()
    #: How many participants this reviewer watches (itself included when the
    #: rule says self-review).
    watched: int = 0
    #: Participants nobody reviews – the coverage gap the dashboard shows.
    uncovered: tuple[str, ...] = ()
    #: Needed a look, but the subject's own evidence revision was unreadable.
    unkeyed: int = 0
    #: Beyond `MAX_FINDINGS` this pass.
    dropped: int = 0
    #: The view had a known gap: nothing was raised, and that is said.
    incomplete: bool = False
    #: The earliest time anything here deserves another look; a promised long
    #: test puts this at its due time and not at the next interval.
    next_look: float = 0.0


def _generation(goal: dict[str, Any]) -> int:
    assignment = goal.get("assignment")
    found = assignment.get("generation") if isinstance(assignment, dict) else None
    return found if type(found) is int and found > 0 else 0


def _let_go(goal: dict[str, Any]) -> dict[str, Any]:
    """Of a goal's record, what a choice of its next holder is made on (`About`)."""
    revision, free, former = goal.get("revision"), goal.get("unheld"), goal.get("held_before")
    at = free.get("since") if isinstance(free, dict) else None
    return {"revision": revision if type(revision) is int else 0, "choosable": "unheld" in goal,
            "left": isinstance(free, dict) and free.get("left") is True,
            "released_at": float(at) if type(at) in (int, float) else None,
            "former": tuple(p for p in former if isinstance(p, str)) if isinstance(former, list) else ()}


def one_pass(view: View, *, now: float, every: float = DEFAULT_INTERVAL,
             stall_after: float = checkpoints.STALL_AFTER) -> Findings:
    """What `view.me` notices at `now`. Pure: the same view and time give the
    same findings, in the same order."""
    assigned = review_rule.assignments(view.members, mode=view.mode,
                                       orchestrator=view.orchestrator)
    mine = {a.subject: a.kind for a in assigned.values() if a.reviewer == view.me}
    uncovered = tuple(sorted(s for s, a in assigned.items() if a.kind == review_rule.UNCOVERED))
    soonest = now + max(1.0, every)
    if not view.complete:
        return Findings(watched=len(mine), uncovered=uncovered, incomplete=True, next_look=soonest)

    found: list[Finding] = []
    unkeyed = 0
    reviewers = sorted(m.id for m in view.members if m.reviews)
    roster, whose = {m.id for m in view.members}, party_of(view.members)
    for goal in (view.goals if isinstance(view.goals, (list, tuple)) else ()):
        if not isinstance(goal, dict):
            continue
        holder, gone = goal.get("holder"), ""
        holding = isinstance(holder, str) and holder and checkpoints.held(goal)
        if holding:
            gone = REMOVED if holder in view.removed else UNLISTED if holder not in roster else ""
        if holding and not gone:
            if holder not in mine:
                continue
            coverage = mine[holder]
        else:
            # NOBODY'S GOAL has a reviewer too, or nobody would ever say it
            # has no owner: a goal its holder released, or one the record
            # names no holder for, falls to one reviewer by the same lowest
            # hash – not to the former holder's reviewer, who is watching a
            # participant and not this goal any more (review R7C-7).
            # SO DOES ONE WHOSE HOLDER IS GONE. Removing a participant leaves
            # its assignment active, and nobody reviews somebody who is not
            # there: each reviewer left the goal to another, for good.
            subject = goal.get("id")
            # An id that is not an id cannot be keyed or hashed (a lone
            # surrogate is valid JSON and raises when encoded): counted, not
            # raised, and never the end of the pass (review R8C-9).
            if not isinstance(subject, str) or not _IDENT.match(subject):
                unkeyed += 1
                continue
            if finder(view.raisers, reviewers, whose, goal) != view.me:
                continue
            coverage = "unheld"
            if not gone:
                holder = ""
            elif gone == REMOVED:
                # Released in all but the record: unheld at once, whatever it
                # promised. One that is only not listed is read as it stands –
                # a roster can be behind, and that is no reason for an alarm.
                goal = {**goal, "assignment": {"generation": _generation(goal), "state": "ended"}}
        progress = checkpoints.classify(goal, now=now, reachable=view.reachable.get(holder),
                                        stall_after=stall_after)
        soonest = min(soonest, checkpoints.next_look(progress, now=now, interval=every))
        if progress.kind not in checkpoints.NEEDS_A_LOOK:
            continue
        subject, revision = goal.get("id"), goal.get("evidence_seq")
        if (not isinstance(subject, str) or not _IDENT.match(subject)
                or isinstance(revision, bool) or not isinstance(revision, int) or revision <= 0):
            unkeyed += 1
            continue
        found.append(Finding(
            "recovery.attempt" if progress.kind == checkpoints.UNREACHABLE else "review.finding",
            subject, "goal", progress.condition, revision, coverage,
            About(holder=holder if isinstance(holder, str) else "", gone=gone, generation=_generation(goal), **_let_go(goal))))

    # A THREAD HAS ONE REVIEWER TOO, or every daemon that can read a room
    # would raise the same stall. Among the participants that review, one
    # outside the two parties where there is one (nobody judges its own
    # argument), by the same lowest hash. The hub coalesces duplicates anyway;
    # this is so they are not sent.
    threads = view.threads if isinstance(view.threads, dict) else {}
    firsts = view.first_seqs if isinstance(view.first_seqs, dict) else {}
    cited = view.cited if isinstance(view.cited, dict) else {}
    moved = view.moved if isinstance(view.moved, dict) else {}
    for label in sorted(key for key in threads if isinstance(key, str)):
        for stall in debate.scan(label, threads[label], now=now, first_seq=firsts.get(label),
                                 cited_before=cited.get(label) or (), moved_before=moved.get(label)):
            # WHOEVER TOOK THE STEP THAT ALL OF US HEARD OF GOES ON WITH IT, and nobody is drawn while that one is here: it opened the dispute, or
            # asked. Drawn anew at every reading, a debate of three was put to TWO PERSONS, since each finder had a ladder of its own; and a question
            # was left with nobody, when the one who had found it first came back and was drawn again. Gone, or off: drawn as ever.
            # NOR IS IT WHOEVER HAS NOT BEEN HEARD FROM: noticing begins now, and it was drawn every time, with its feed open, and told nobody for 40
            # minutes. It keeps what it holds: the hub lets nobody else ask in its place. One that never said how often it reads is not judged.
            took = _took(view, label, stall)
            # OR TOLD THE HUB that an answer is waited for: nobody else may ask. No step yet, so it is not `whose`: gone before it has asked, it has told no
            # person either, and holds nobody's line back.
            has = took or (view.raisers.get(("thread", thread_subject(label), stall.evidence_seq), "") if stall.condition == debate.UNANSWERED else "")
            heard = [r for r in reviewers if r not in view.quiet] or reviewers
            outside = [r for r in heard if r not in stall.parties]
            if (has if has in heard else lowest_by_party(outside or heard, whose, thread_subject(label))) != view.me:
                continue
            if stall.evidence_seq <= 0:
                unkeyed += 1
                continue
            found.append(Finding("review.finding", thread_subject(label), "thread",
                                 stall.condition, stall.evidence_seq, "thread",
                                 About(parties=stall.parties, waiting_for=stall.waiting_for, seq=stall.seq,
                                       private=bool(_OUTSIDE.match(label)), floor_keyed=stall.floor_keyed, whose=took)))

    found.sort(key=lambda f: (f.subject, f.condition))
    return Findings(tuple(found[:MAX_FINDINGS]), watched=len(mine), uncovered=uncovered,
                    unkeyed=unkeyed, dropped=max(0, len(found) - MAX_FINDINGS),
                    next_look=soonest)


def finder(raisers: Mapping[tuple[str, str, int], str], reviewers: Sequence[str], whose: Callable[[str], str], goal: Mapping[str, Any]) -> str | None:
    """Who looks after a goal that nobody holds: WHOEVER TOLD THE HUB OF IT, while that one reviews and is here; else the one that is drawn.

    The issue is that one's at the hub, and another that finds it reads «not ours». Drawn anew at each pass, a reviewer that came later was the one, and did
    nothing; and the first found the goal no more. No person was told of it any more, and a line that stood in NEEDS YOU was gone."""
    subject, revision = goal.get("id"), goal.get("evidence_seq")
    raised = raisers.get(("goal", str(subject), revision), "") if type(revision) is int else ""
    return raised if raised in reviewers else lowest_by_party(reviewers, whose, str(subject or ""))


def _took(view: View, label: str, stall: debate.Stall) -> str:
    """Who put this debate to somebody, or asked for this answer; "" for nobody. A question is of one evidence: the next one is asked by whoever is drawn."""
    if stall.condition in (debate.REPEATED, debate.EXCHANGES):
        return view.openers.get(label, "")
    return view.askers.get((thread_subject(label), stall.evidence_seq), "") if stall.condition == debate.UNANSWERED else ""


class Schedule:
    """When the next pass is due, on a clock that only goes forward.

    The daemon's heartbeat asks `due(now)` on every beat and calls `ran(now)`
    when a pass has begun. After a sleep of an hour the answer is ONE pass,
    and the next is a whole interval later: the pass reads accumulated change
    at once, so a pass per missed interval would only be the same reading
    sixty times.
    """

    def __init__(self, every: Any, now: float) -> None:
        self.every = interval(every)
        self._next = now + self.every if self.every else float("inf")

    def due(self, now: float) -> bool:
        return bool(self.every) and now >= self._next

    @property
    def next(self) -> float:
        """When the next pass is due, on the clock `now` is given in; infinite
        while the timer is off."""
        return self._next

    def ran(self, now: float) -> float:
        """A pass began at `now`: schedule the next and return how LATE this
        one was, in seconds (0.0 when on time) – a pass delayed by a slow
        heartbeat or by the pass before it says so instead of looking punctual."""
        late = max(0.0, now - self._next) if self.every else 0.0
        self._next = now + self.every if self.every else float("inf")
        return late

    def not_before(self, when: float) -> None:
        """Bring the next pass FORWARD to `when` (a promise falling due), never
        push it back past the interval."""
        if self.every and when < self._next:
            self._next = when

    def set_interval(self, every: Any, now: float) -> None:
        """A live change of the setting. A shorter interval takes effect now,
        counted from this moment; turning it off cancels the pending pass;
        turning it on starts a whole interval from now."""
        new = interval(every)
        if new == self.every:
            return
        self.every = new
        self._next = now + new if new else float("inf")

    @property
    def publishes(self) -> str:
        """The capability a daemon with this schedule publishes: a disabled
        timer «never counts as active coverage»."""
        return "periodic" if self.every else "off"


__all__ = ["About", "REMOVED", "UNLISTED", "DEFAULT_INTERVAL", "Finding", "Findings", "MAX_FINDINGS", "MAX_INTERVAL",
           "MIN_INTERVAL", "Schedule", "View", "interval", "one_pass", "thread_subject"]
