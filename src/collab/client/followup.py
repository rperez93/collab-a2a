"""What to do about a finding: one step, and why (R3.4, plan 4.4).

«Follow-up, in order, stopping at the first that resolves it»: one targeted
question; help from a teammate; a handoff, only with the owner's release or its
removal; a human. `next_step` gives the ONE step that is due now, or `nothing`
with the reason. It is asked again at each review pass, and each step is taken
once for a finding's key: the subject, its condition and its evidence revision.
New evidence is a new key, and the ladder starts again.

SILENCE NEVER AUTHORISES A SECOND WRITER. A handoff comes out of one place, for
a goal nobody holds or whose holder was REMOVED from the session. However long
a holder says nothing, and whether or not it can be reached, its goal stays its
own: a person is told instead. Being absent from the roster is not being
removed: the caller says `removed`, or it is not so.

THE QUESTION IS A FIXED SENTENCE, one for each condition, all in `SENTENCES`.
A fixed sentence or a model's is the OWNER'S DECISION and is still open; it is a
table so that the answer changes a table. They carry ids and numbers and no
peer's words: what a thread or a goal says could otherwise speak to an agent in
the reviewer's name.

PURE. No clock, no disk, no network, no settings and no model. What was already
done is handed in (`taken`; `followup_taken.Taken` keeps it), because the hub
records only that a question was asked: without it an offer would be made again
at every pass.

A DEBATE THAT GOES ROUND is put to somebody to decide, once (`SETTLE`, R3.5): a dispute is opened, and who
debates and who decides are each told once by their own machine (`followup_notices`). Two agents that kept
answering each other were 102 turns in two hours, and nobody heard of it. The plan has one orchestrator post
a summary; that is a model's turn, and this asks none.

WHAT IT LEAVES TO OTHERS. A ready task is offered to an idle agent by its own
machine (`task_pickup`).
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Iterable, Mapping

from ..parties import apart
from ..rendezvous import lowest_by_party
from . import checkpoints, debate
from .review_loop import REMOVED, Finding
from .scheduler import UNSURE, Choice, Row

NOTHING, ASK, OFFER, HANDOFF, SETTLE, HUMAN = "nothing", "ask", "offer", "handoff", "settle", "human"
STEPS = (NOTHING, ASK, OFFER, HANDOFF, SETTLE, HUMAN)

#: What an offer's condition begins with, before the stall's own: `help.no_evidence`. A KEY OF ITS OWN at the hub, which
#: takes one question for each: under the stall's it was asked already, of the holder. No finding has this name, and it
#: has no ladder: nothing is followed up about an offer.
HELP = "help"

#: In `taken`: when somebody else's question was first SEEN on the hub's issue,
#: for a hub that does not say when it was asked.
SEEN = "seen"
#: Not a step either: the dispute that `SETTLE` asked for was seen open at the hub.
PUT = "put"

#: Of a choice that the hub refuses because nobody switched that on, AS THE HUB KNOWS IT (`assigning_off`): when it
#: was refused first, and when it was refused for the last time and is not made again. Neither is a step.
REFUSED, NOT_TAKEN = "refused", "not_taken"

#: How long such a choice is made again, counted by the hub's time from the first refusal. A machine's setting is
#: published up to 15 s after it is made; this is four times that. ASKED OF A REFUSAL, not of a pass: passes are 60 s
#: apart by default and up to 900, and a time that simply ran out would have run out before the second choice.
REFUSED_FOR = 60.0

#: How long a step is given before the next. The time a goal may be silent
#: before it is called stalled, for the same reason: an answer is work too.
WAIT = checkpoints.STALL_AFTER

#: How long after the last word of a member that is silent (`unheard`) a step still waits for it, where nobody else can take
#: it. THE NEXT STEP IS A PERSON, AND THE LAST: taken for a minute's silence, it was still the last when that member was back.
#: The time that every step is given, and long enough for what passes by itself: cut off for four minutes, a listener was heard
#: again nine seconds after its link was back (`server/last_heard.LEAST`). Longer, a goal that nobody holds would lie for as
#: long as a tunnel keeps the connection of a machine that is off. One that reads the roster so seldom that it is called
#: silent only after more than this is not waited for: it has had its time.
QUIET_FOR = WAIT

#: How long a goal that was let go is left to a person before anybody is chosen for it. The hub holds a
#: choice to the same time (`server/goals.CHOICE_WAIT`): asked sooner it would refuse, and the step be spent.
CHOICE_WAIT = 120.0

#: Every reason there is. CLOSED: a reader maps each to words of its own.
WHY = {
    # nothing
    "not_ours": "another participant is its reviewer, or handles it",
    "behind": "the issue rests on newer evidence than this finding",
    "waiting": "a step was taken and has not had its time",
    "done": "every step was taken on this evidence",
    "private_thread": "a thread outside the open room: its members are not asked from here",
    "debate": "nothing is to be decided; whom it is between is told by their own machines",
    "unknown_condition": "a condition this version has no step for",
    "choice_needed": "the scheduler has to be asked who could take it",
    "not_heard_from": "only somebody who has been silent for a short while could do it, and may be back",
    # a step
    "first_question": "nobody has asked about this evidence",
    "no_answer": "the last step changed nothing",
    "circular": "it goes back and forth with nothing new, and somebody has to decide",
    "undecided": "it was put to somebody to decide, and is not decided",
    "decided_before": "it was decided once and goes round again, and no daemon opens a decided one",
    "not_put": "it could not be put to anybody to decide",
    "nobody_neutral": "nobody outside the debate is here to decide it",
    "unheld": "nobody holds it",
    "holder_removed": "its holder was removed from the session",
    # a human, and no other step
    "unreachable": "whom it is about cannot be reached",
    "nobody_to_ask": "there is nobody to ask",
    "nobody_can": "nobody could take it",
    "left_for_a_person": "whoever let it go left it for a person to give on",
    "left_to_a_person": "it was let go a moment ago, and a person may be giving it on",
    "paused": "the session is paused, and a goal given on is new work",
    "assigning_off": "a goal nobody holds is left to a person here",
    "hub_cannot": "this hub takes no choice made by a daemon",
    "choice_refused": "the hub takes no choice from this machine, because neither the session's policy nor this machine's "
                      "published setting has that switched on, or one of them has it off",
    "capacity_unknown": "the first choice's account is not known, and the policy says to ask",
    "reassigned_enough": "it changed hands as often as the policy allows",
}

#: Said where the session's policy would start an agent, and this machine's owner has not said so.
START_WITHHELD = (". No agent was started for it: the session's policy says so, and this machine's own setting has to say it "
                  "too – `collab config orchestration_assign start`")

#: The steps for each condition, in order. A condition is a key here, or it is
#: one of `debate.CONDITIONS`.
_HELP, _TELL = (ASK, OFFER, HUMAN), (ASK, HUMAN)
LADDER: dict[str, tuple[str, ...]] = {
    "no_evidence": _HELP, "promise_overdue": _HELP, "record_incomplete": _HELP, "holder_blocked": _HELP,
    "holder_stopped": _TELL, "report_unverified": _TELL, debate.UNANSWERED: _TELL,
    "holder_unreachable": (HUMAN,), "goal_unheld": (HANDOFF, HUMAN),
    debate.REPEATED: (SETTLE, HUMAN), debate.EXCHANGES: (SETTLE, HUMAN),
}

#: What is said, by step and condition; "" for a step that says one thing.
SENTENCES: dict[tuple[str, str], str] = {
    (ASK, "no_evidence"): "{subject} has shown no new evidence for a while. Is it being worked on, blocked, or "
                          "finished? `collab goal progress {subject} working` or `blocked` records it.",
    (ASK, "promise_overdue"): "The evidence promised for {subject} is overdue. Is it still coming? `collab goal "
                              "progress {subject} working` or `blocked` records where it stands.",
    (ASK, "record_incomplete"): "The record of {subject} does not say how it stands. `collab goal progress {subject} "
                                "working` or `blocked` records it.",
    (ASK, "holder_blocked"): "{subject} is reported blocked. What does it wait for, and who could settle that?",
    (ASK, "holder_stopped"): "Work on {subject} is reported stopped. If it will not go on with you, `collab goal "
                             "release {subject}` lets somebody else take it.",
    (ASK, "report_unverified"): "{subject} is reported complete and nobody has verified it. Can you check its "
                                "evidence? `collab goal verify {subject} --result verified` or `rejected` records it.",
    (ASK, debate.UNANSWERED): "Message {seq} asks a question and waits for your answer.",
    (OFFER, ""): "{subject} is somebody else's and is not moving ({condition}). Can you help? It stays theirs: ask "
                 "them what is needed before you change anything. `collab goal show {subject}` says whose it is.",
    (HANDOFF, ""): "Nobody held {subject}, and it is given to somebody who can take it.",
    (HUMAN, ""): "{subject} needs a person: {condition}. {reason}.",
    **dict.fromkeys(((HUMAN, debate.REPEATED), (HUMAN, debate.EXCHANGES)),
                    "a debate needs a person \u00b7 collab dispute list \u00b7 thread {subject}. {reason}."),
}

_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}\Z")

#: How many participants a line for a person names with their reasons.
NAMED = 8


@dataclass(frozen=True)
class Person:
    """One participant, as far as the caller knows."""

    present: bool | None = None         # None: cannot tell
    removed: bool = False               # removed from the session, known and not guessed
    reviews: bool = False
    #: Its `parties.standing`: whose party, and who asked for it; "" and () for
    #: one that nobody brought in.
    party: str = ""
    asked: tuple[str, ...] = ()
    #: Whom it is drawn with where that is not its party (`review_rule.Member.counted`).
    counted: str = ""
    #: Here, and nothing has come from it since this time of the hub's (`unheard`); None for one that is heard. NEVER A REASON
    #: TO TAKE ANYTHING FROM IT: only for whom something is put to next, where somebody else could as well be asked.
    unheard: float | None = None


@dataclass(frozen=True)
class Step:
    do: str                             # one of STEPS
    why: str                            # one of WHY
    to: str = ""                        # whom it is put to; "" for a person or for nothing
    text: str = ""
    until: float | None = None          # with `waiting`: when to look again
    chosen: Row | None = None           # with HANDOFF: the scheduler's row for `to`
    among: int = 0                      # and out of how many


def ladder(condition: str) -> tuple[str, ...]:
    """The steps for a condition; `promise_overdue.test` is `promise_overdue`."""
    return LADDER.get(condition.partition(".")[0], ())


def issue_of(finding: Finding, issues: Iterable[Mapping[str, Any]]) -> Mapping[str, Any] | None:
    """This finding's row in the hub's `GET /review`."""
    family = "recovery" if finding.kind == "recovery.attempt" else "finding"
    key = (family, finding.subject_kind, finding.subject, finding.condition)
    return next((i for i in issues if tuple(i.get(k) for k in ("issue", "subject_kind", "subject", "condition"))
                 == key), None)


def _time(value: Any, now: float) -> float | None:
    """A time that can be counted from. One further ahead than a whole wait is a
    clock that was wrong when it was written: counted from, it would hold the
    ladder until that day came."""
    number = checkpoints._number(value)
    return None if number is None or number > now + WAIT else number


def _say(do: str, finding: Finding, *, reason: str = "") -> str:
    base = finding.condition.partition(".")[0]
    sentence = SENTENCES.get((do, base)) or SENTENCES[(do, "")]

    def name(value: str) -> str:
        return value if _ID.match(value) else "somebody"
    return sentence.format(subject=name(finding.subject), holder=name(finding.about.holder),
                           condition=base.replace("_", " "), seq=finding.about.seq, reason=reason)


def _who_cannot(choice: Choice | None) -> str:
    rows = choice.others if choice is not None else ()
    named = [f"{row.id} ({', '.join(dict.fromkeys(r.code for r in row.reasons))})" for row in rows[:NAMED]
             if _ID.match(row.id)]
    more = len(rows) - len(named)
    return "; ".join(named) + (f"; and {more} more" if more and named else "")


def next_step(finding: Finding, issue: Mapping[str, Any] | None, *, me: str, people: Mapping[str, Person],
              choice: Choice | None, policy: Mapping[str, Any], taken: Mapping[str, float], now: float) -> Step:
    """The one step due on `finding` at the hub's time `now`.

    `issue` is `issue_of(finding, …)`; `people` the roster, with whoever is known
    to have been removed; `choice` the scheduler's answer, or None if it was not
    asked – `choice_needed` says when it has to be, so that most passes do not;
    `policy` the session's; `taken` the steps taken for this key, with their times."""
    about, steps = finding.about, ladder(finding.condition)
    if finding.condition in debate.CONDITIONS and not steps:
        return Step(NOTHING, "debate")
    if not steps:
        return Step(NOTHING, "unknown_condition")
    if about.private:
        return Step(NOTHING, "private_thread")

    # WHOSE IT IS, as the hub decides it (`server/review.py`): asked otherwise,
    # it would refuse the same question at every pass.
    row = issue or {}
    subject = about.holder or row.get("about")
    reviewer, handler, revision = row.get("reviewer"), row.get("handler"), row.get("evidence_revision")
    if finding.condition == "goal_unheld" and not about.holder:
        # A RELEASED GOAL IS WHOSE WE ELECTED (`review_loop.one_pass`), and that is us. The hub names the
        # reviewer of whoever LET IT GO, who looks at that participant and not at this goal any more:
        # where the two were not one, each left it to the other, and no person was ever told.
        reviewer = None
    if reviewer and reviewer not in (me, subject):
        return Step(NOTHING, "not_ours")
    same = type(revision) is int and revision == finding.evidence_revision
    if type(revision) is int and revision > finding.evidence_revision:
        if finding.subject_kind == "goal" or not reviewer == me != handler:
            return Step(NOTHING, "behind")
    # What the one it is about did with its own issue holds nobody else back.
    own = bool(handler) and handler == subject and handler != me
    removed = finding.subject_kind == "goal" and (
        about.gone == REMOVED or people.get(about.holder, Person()).removed)
    free = removed or (finding.condition == "goal_unheld" and not about.holder)
    # A DEBATE IS WHOSE IT IS FOUND BY NOW, whoever told the hub of it. One finder is drawn at every reading, outside the two who go back and forth most;
    # with three going round those two change, and the finder with them. The one of a minute ago had told the hub, this one was told «not ours», and
    # nobody put it to anybody: 21 rounds in a traced run, 31 of 1,500 drawn ones for good. TWICE IS NOTHING: the hub keeps one dispute for a thread.
    # NOR DOES ONE WHO IS NOT HERE HOLD IT, no more than one who was removed: it told the hub, went, and the question was never asked. «Here» is the hub's
    # `present`, its feed open or a moment ago, as for a reviewer; NOT «not heard from», which takes nothing away from anybody. Cannot tell: it holds.
    # NOR IS A GOAL THAT NOBODY HOLDS held by one who is here and reviews no more: whoever is drawn in its place read «not ours», and no person was told.
    # AND ONLY THE QUESTION IS HELD. Once it was asked it is asked for everybody, and what is left is to wait and to tell a person.
    debated, holds = steps[0] == SETTLE, people.get(handler, Person())
    idle = free and holds.present is True and not holds.reviews
    if (same and handler and handler != me and not own and reviewer != me and not debated
            and not holds.removed and holds.present is not False and not idle and row.get("state") != "asked"):
        return Step(NOTHING, "not_ours")

    if removed and finding.condition != "report_unverified":
        steps = LADDER["goal_unheld"]

    done = {step: _time(taken[step], now) for step in STEPS if step in taken}
    if same and row.get("state") == "asked" and not own and ASK not in done:
        asked = _time(row.get("asked_at"), now) or _time(taken.get(SEEN), now)
        # NOBODY KNOWS WHEN: from now, and the caller notes it as `SEEN`.
        done[ASK] = now if asked is None and SEEN not in taken else asked
    if HUMAN in done:
        return Step(NOTHING, "done")        # a person has it: nothing goes on behind their back
    last = max((at for at in done.values() if at is not None), default=None)
    if last is not None and now - last < WAIT and NOT_TAKEN not in taken:
        return Step(NOTHING, "waiting", until=last + WAIT)

    absent = removed or people.get(about.holder, Person()).present is False
    escalate = policy.get("escalate") if isinstance(policy.get("escalate"), Mapping) else {}
    # why the steps before a person were passed over
    instead = "choice_refused" if NOT_TAKEN in taken else ""
    for step in steps:
        if step in done:
            continue
        if step == ASK:
            to = _whom(finding, people)
            if to:
                return Step(ASK, "first_question", to, _say(ASK, finding))
            if finding.condition == "report_unverified" and any(_may_be_back(people[pid], now) for pid in _could_look(finding, people)):
                return Step(NOTHING, "not_heard_from")
            somebody = about.waiting_for if finding.subject_kind == "thread" else about.holder
            instead = "unreachable" if somebody and finding.condition != "report_unverified" else "nobody_to_ask"
        elif step == SETTLE:
            return Step(SETTLE, "circular")
        elif step == OFFER and (absent or not about.holder):
            instead = instead or "nobody_to_ask"        # help for somebody who is not there
        elif step in (OFFER, HANDOFF):
            if step == HANDOFF:
                if not free:
                    instead = "nobody_can"
                    continue
                limit = escalate.get("after_failed_reassignments", 2)
                if type(limit) is int and about.generation > limit:
                    # The first holder is not a reassignment; each one after it
                    # is there because the one before did not finish.
                    instead = "reassigned_enough"
                    continue
                if about.left:
                    instead = "left_for_a_person"
                    continue
                if not about.choosable or policy.get("assign") == "off":
                    instead = "assigning_off" if about.choosable else "hub_cannot"
                    continue
                if policy.get("paused") is True:
                    return Step(NOTHING, "paused")
                # A REMOVAL has no time on the goal's record: from when the hub first heard of it.
                since = _time(about.released_at if not removed else row.get("at"), now)
                if since is not None and now - since < CHOICE_WAIT:
                    return Step(NOTHING, "left_to_a_person", until=since + CHOICE_WAIT)
            if choice is None:
                return Step(NOTHING, "choice_needed")
            asks = escalate.get("on_unknown_capacity") != "small_budget"
            rows = [r for r in choice.ranked if r.id != about.holder]
            if step == HANDOFF:
                # NOT TO WHOEVER LET IT GO, which the hub refuses too. And after everybody whose figures
                # are known, those kept out by a missing one alone: agents that have just started.
                rows = [r for r in (*rows, *(r for r in choice.unsure if r.id != about.holder)) if r.id not in about.former]
            best = next(iter(rows), None)
            unknown = best is not None and asks and (best.reasons or any(w.code == "account_unknown" for w in best.warnings))
            if best is None or unknown:
                # LOOKED AT AGAIN AT THE NEXT PASS: by then it is heard, or gone, or has been silent for long.
                silent = [r for r in choice.others if r.id != about.holder and (step == OFFER or r.id not in about.former)
                          and _only_silent(r, guess=step == HANDOFF and not asks, account=not asks)]
                if any(_may_be_back(people.get(r.id, Person()), now) for r in silent):
                    return Step(NOTHING, "not_heard_from")
                instead = "nobody_can" if best is None else "capacity_unknown"
            else:
                why = "no_answer" if step == OFFER else "holder_removed" if removed else "unheld"
                return Step(step, why, best.id, _say(step, finding), chosen=best if step == HANDOFF else None, among=len(rows))
        else:
            if choice is None and finding.condition == "holder_unreachable":
                return Step(NOTHING, "choice_needed")   # who else there is belongs in what the person reads
            why = "unreachable" if finding.condition == "holder_unreachable" else instead or (
                "undecided" if SETTLE in done else "no_answer")
            who = _who_cannot(choice)
            could = [r.id for r in choice.ranked if r.id != about.holder and _ID.match(r.id)][:NAMED] if choice else []
            withheld = START_WITHHELD if why == "nobody_can" and policy.get("start_withheld") is True else ""
            reason = WHY[why][0].upper() + WHY[why][1:] + (f". Could take it: {', '.join(could)}" if could else "")
            return Step(HUMAN, why, text=_say(HUMAN, finding, reason=reason + withheld + (f". Could not: {who}" if who else "")))
    return Step(NOTHING, "done")


def _only_silent(row: Row, *, guess: bool, account: bool) -> bool:
    """Whether it could take the step but for its silence. ITS FIGURES GROW OLD WITH IT, and are new again when it is back;
    one that is missing would be missing then too: enough only where the step goes to a `guess`, and the same of its `account`."""
    codes = {r.code for r in row.reasons}
    return ("not_heard_from" in codes and codes <= {"not_heard_from", "quota_stale", "context_stale", *(UNSURE if guess else ())}
            and (account or all(w.code != "account_unknown" for w in row.warnings)))


def _may_be_back(one: Person, now: float) -> bool:
    """Whether a step waits for this one. With no time here it was heard at this pass, and fell silent since."""
    return one.unheard is None or now - one.unheard < QUIET_FOR


def _could_look(finding: Finding, people: Mapping[str, Person]) -> list[str]:
    """Who may look at a report, silent or not: somebody else than its holder, AND SOMEBODY WHO MAY: one of the holder's own
    party would be refused."""
    about = finding.about
    held = people.get(about.holder, Person())
    return [pid for pid, one in people.items()
            if pid != about.holder and one.present is True and one.reviews and not one.removed
            and apart(pid, (one.party or pid, one.asked), about.holder, (held.party or about.holder, held.asked))]


def _whom(finding: Finding, people: Mapping[str, Person]) -> str:
    """Whom the question is put to: nobody who is known to be away or gone, since
    a question that is not read is not one step taken."""
    about = finding.about
    if finding.condition == "report_unverified":
        # The same one whichever reviewer asks.
        others = [pid for pid in _could_look(finding, people) if people[pid].unheard is None]
        return lowest_by_party(others, lambda pid: people[pid].party or people[pid].counted, finding.subject) or ""
    # THE HOLDER IS ASKED ALL THE SAME where nothing was heard from it. Passed over, the next step would be to give its goal
    # to somebody else, for having been quiet for a minute; the question waits in its feed.
    to = about.waiting_for if finding.subject_kind == "thread" else about.holder
    one = people.get(to, Person())
    return "" if one.removed or one.present is False else to


__all__ = ["ASK", "HANDOFF", "HUMAN", "LADDER", "NOTHING", "NOT_TAKEN", "OFFER", "PUT", "SETTLE", "Person", "REFUSED",
           "REFUSED_FOR", "SEEN", "SENTENCES", "STEPS", "Step", "WAIT", "WHY", "issue_of", "ladder", "next_step"]
