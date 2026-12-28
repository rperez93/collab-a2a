"""What a review pass found, followed up one step at a time (R3.4).

`followup.next_step` decides and `followup_taken.Taken` remembers; both ask
nobody. This stands between them and the daemon, once a complete pass that has
something standing: the hub's open issues are read (`ReviewSender.held`, the
same read the sender makes), each finding's row is put beside what this reviewer
has already done about it, and the one step due is taken.

* `ask` is `followup.sent` through the outbox, a fixed sentence, to one participant.
* `offer` is `followup.sent` too, to one teammate who has room, under a condition of its own (`help.…`): once for a
  stall and its evidence, whoever reviews. It gives nobody the goal; its holder has it, and is not asked again.
* `handoff` says to the hub who was chosen for a goal nobody holds (`_give`).
* `settle` puts a debate that goes round to whoever the hub has decide it: `dispute.open`, a fixed question and
  two options. ONCE A THREAD: the hub keeps one dispute for each, and one that was decided is not opened again
  by a daemon. Where nobody outside the debate is here to decide, a person is told at once.
* `human` is a line under NEEDS YOU on this machine and an entry in its log. The
  line is made again from `Taken` after a restart, without its reason: that was
  about who could take the work then.

REMEMBERED FIRST, as `followup_taken` says, so what can be known to stop a
question – no room in the outbox, the minute's share spent – is asked before
that. A crash in between loses the question and not the step after it.

NOTHING IS DONE ABOUT A FINDING THE HUB DOES NOT LIST AS OPEN: it is not there
yet, or it was resolved and the question would be refused. (Where the hub's list
was cut short, its own answer to our finding stands in for the row.)

Blocking: a thread, the sender's own. No model below here either.
"""
from __future__ import annotations

import logging
import time
from collections import OrderedDict
from dataclasses import replace
from typing import Any, Callable, Mapping

from .. import diagnostics
from . import followup, turn_trace
from .followup import ASK, HANDOFF, HELP, HUMAN, NOT_TAKEN, NOTHING, OFFER, PUT, SEEN, SETTLE, WHY, Person, Step, issue_of, next_step
from .followup_taken import Taken
from .review_loop import Finding
from .review_sender import GOAL_MOVED, ReviewSender, adopted

logger = logging.getLogger(__name__)

#: Threads whose findings are kept: as many as open issues the hub lists.
MAX_THREADS = 200

#: Lines for the person. NEEDS YOU is a strip, and what is past this is counted.
LINES = 4


#: Seconds a choice may wait for a hub that does not answer.
CHOICE_TTL = 120

#: What is asked of whoever decides a debate, and its answers. OURS, and the names cleaned: what the two said is
#: theirs, and is in the thread.
QUESTION = "This thread has gone back and forth with nothing new. Whose view stands?"
OPTION = "as {name} has it"

#: Seconds in which a dispute the hub has recorded may not have been on a list read before.
SETTLING = 120.0

#: The newest messages searched for the two names.
THREAD_BACK = 400


def assign_here() -> str:
    """This machine's own setting for goals nobody holds: `session` (as its policy says), or a word of its
    own. A build whose settings do not know it leaves them to a person: nobody could turn it off there."""
    from ..runtime_settings import get
    try:
        return str(get("orchestration_assign"))
    except (KeyError, ValueError):
        return "off"


def assigning(session: Any, here: str) -> str:
    """What this daemon does about a goal nobody holds: `off`, `running` or `start`.

    OFF UNTIL SOMEBODY SWITCHES IT ON, the owner's word of 2026-12-22: the session for everybody, or one
    machine for what its own daemon does. An `off` that was SAID, by either, is stronger than any `on`; of two
    that say how far, the narrower counts.

    BUT NO POLICY STARTS ANYTHING ON A MACHINE THAT DID NOT SAY `start` ITSELF. Whom a goal is given to is
    any member's to say today; opening an agent spends somebody's subscription, and the host who writes the
    policy is not that somebody. So a machine at `session` follows the policy up to `running`."""
    from ..server.policy import ASSIGN
    said = [word for word in (session, here if here in ASSIGN else "running" if session == "start" else here) if word in ASSIGN]
    return min(said, key=ASSIGN.index) if said else "off"


class FollowUps:
    """`take` runs on the loop, `round` on the sender's thread, one at a time;
    what they share is replaced whole and never changed in place."""

    def __init__(self, profile: Any, sender: ReviewSender) -> None:
        self.profile, self.sender = profile, sender
        self.taken = Taken(profile.dir)
        self._goals: tuple[Finding, ...] = ()
        #: A THREAD IS READ ONCE for a finding that stands for hours: subject →
        #: its findings, until a pass that reads the thread again.
        self._threads: "OrderedDict[str, tuple[Finding, ...]]" = OrderedDict()
        self._people: Mapping[str, Person] = {}
        #: Who may be given a goal, as last read; None: nobody is known who may not.
        self._targets: frozenset[str] | None = None
        self._pass = self._done = 0
        self._said: dict[tuple, str] = {}
        #: Why each went to a person, and who could take it: for `with_a_person`.
        self._why: dict[tuple, tuple[str, tuple[str, ...]]] = {}
        self._disputes: tuple[int, dict[str, str] | None] = (-1, None)
        #: Finding → the operation that put it to somebody, "" where there was nothing left to put. NOT KEPT over a
        #: restart: one that was never seen open is then taken for not put, and a person hears of it.
        self._put: dict[tuple, str] = {}
        #: Finding → since when it stands here, by the hub's clock, of those another took a step on (`_not_yet`).
        self._since: dict[tuple, float] = {}

    def take(self, found: Any, *, people: Mapping[str, Person], looked: frozenset[str]) -> None:
        """A pass that saw everything. `looked`: the threads it read, by subject."""
        threads = OrderedDict((s, f) for s, f in self._threads.items() if s not in looked)
        # UNDER THE NUMBER THE HUB HAS, if that was learnt (`_adopt`): the pass
        # gives ours again each time the thread moves.
        held = {(f.subject, f.condition): f.evidence_revision for some in self._threads.values() for f in some
                if f.about.floor_keyed}
        for one in found.findings:
            if one.subject_kind == "thread":
                if one.about.floor_keyed and (one.subject, one.condition) in held:
                    one = replace(one, evidence_revision=held[one.subject, one.condition])
                threads[one.subject] = (*threads.get(one.subject, ()), one)
        while len(threads) > MAX_THREADS:
            threads.popitem(last=False)
        self._goals = tuple(f for f in found.findings if f.subject_kind != "thread")
        self._threads, self._people = threads, dict(people)
        self._pass += 1

    def _standing(self) -> list[Finding]:
        return [*self._goals, *(f for some in self._threads.values() for f in some)]

    def _open(self) -> list[Finding]:
        """Those a step may yet be due on: with a person told, nothing more is."""
        return [f for f in self._standing() if followup.ladder(f.condition) and HUMAN not in self.taken.of(f)]

    def due(self) -> bool:
        return self._done != self._pass and bool(self._open())

    @property
    def passes(self) -> int:
        """Whole passes taken in: a reader knows by it that there is news."""
        return self._pass

    def with_a_person(self) -> list[tuple[Finding, str, tuple[str, ...]]]:
        """What stands and was put to a person: the finding, why, and who could take it, in the
        scheduler's order. After a restart neither is known: that nobody answered is what is left."""
        return [(f, *self._why.get(_key(f), ("no_answer", ()))) for f in self._standing() if HUMAN in self.taken.of(f)]

    def debates(self) -> bool:
        """Does a debate stand that this daemon put to somebody? ASKED ON THE BEAT, of what is held here, so that
        nothing of a summary is loaded and nobody is asked where there is no debate."""
        return any(f.subject_kind == "thread" and SETTLE in self.taken.of(f) for f in self._standing())

    def lines(self) -> list[str]:
        """What waits for the person at this machine, newest evidence first."""
        told = [f for f in self._standing() if HUMAN in self.taken.of(f)]
        told.sort(key=lambda f: -f.evidence_revision)
        return [self._said.get(_key(f)) or f"{f.subject} needs a person: "
                f"{f.condition.partition('.')[0].replace('_', ' ')}." for f in told]

    # -- the round ---------------------------------------------------------------------

    def round(self, now: Callable[[], float]) -> list[str]:
        """The step due on each finding, once a pass; the goals to be read again."""
        if not self.due():
            return []
        self._done = self._pass
        answer = self.sender.held()
        served, issues = (answer or {}).get("served_at"), (answer or {}).get("issues")
        if type(served) not in (int, float) or not isinstance(issues, list):
            return []                       # no answer: the next pass asks again
        issues = [i for i in issues if isinstance(i, dict)]
        cut = answer.get("more") if isinstance(answer.get("more"), dict) else {}
        more = cut.get("issues") is not False
        self._adopt(issues)
        self.taken.prune(issues, more=more, served_at=float(served))
        policy, asked = self._policy(), _Once(self._candidates)
        moved: list[str] = []
        standing = {_key(f) for f in self._open() if f.about.whose not in ("", self.sender.me)}
        self._since = {key: self._since.get(key, float(served)) for key in standing}
        for finding in self._open():
            row = issue_of(finding, issues)
            if row is None and not (more and self.sender.told(finding)):
                continue
            if row is not None and _changed_hands(finding, row):
                continue                    # the next pass has it as it is now
            step = self._step(finding, row, policy, asked, float(served))
            if step.why == "not_ours" and _only_one_finds(finding) and _long_open(row, float(served)):
                # THE FLOOR, WHICH RESTS ON NOBODY'S MEMORY. Whoever raised it looks after it (`review_loop.finder`), by what each listener remembers of the
                # feed; where that is forgotten this one is drawn, and the other finds it no more. A person may then hear of it twice, and hears of it.
                step = self._step(finding, {**row, "handler": None}, policy, asked, float(served))
            if step.do == NOTHING or step.do == HUMAN and self._not_yet(finding, float(served)):
                continue
            if step.do in (ASK, OFFER, SETTLE) and not self.sender.can_send(now()):
                continue                    # before it is remembered: the next pass asks
            if self.taken.take(finding, step.do, float(served)):
                moved += self._do(finding, step, float(served), self._able(finding, asked, float(served), step, policy))
            if step.do == HANDOFF and NOT_TAKEN in self.taken.of(finding):
                # REFUSED FOR THE LAST TIME. The person hears it now: the next pass can be fifteen minutes away.
                step = self._step(finding, row, policy, asked, float(served))
                if step.do == HUMAN and self.taken.take(finding, HUMAN, float(served)):
                    self._do(finding, step, float(served), self._able(finding, asked, float(served), step, policy))
        return moved

    def _not_yet(self, finding: Finding, now: float) -> bool:
        """ONE PERSON IS TOLD. Another put this debate to somebody, or asked, and its machine tells its own person. We have it because that one is not
        here: away for a minute it may have told somebody already, and is back at once. So a person hears of it here only where that one has been away for a whole wait."""
        return finding.about.whose not in ("", self.sender.me) and now - self._since.get(_key(finding), now) < followup.WAIT

    def _adopt(self, issues: list[dict[str, Any]]) -> None:
        """The steps go on under the number the hub has (`review_sender.adopted`):
        under our own the ladder found no issue, and stopped in silence."""
        self._threads = OrderedDict((subject, tuple(adopted(f, issues) for f in some))
                                    for subject, some in self._threads.items())

    #: What the scheduler answered for the step now being taken, and how long it took: for its trace record.
    _scheduled: tuple[Any, float] | None = None

    def _step(self, finding: Finding, row: Mapping[str, Any] | None, policy: Mapping[str, Any],
              asked: "_Once", now: float) -> Step:
        taken = self.taken.of(finding)
        if (row is not None and row.get("state") == "asked" and row.get("asked_at") is None
                and ASK not in taken and SEEN not in taken and self.taken.take(finding, SEEN, now)):
            taken = self.taken.of(finding)
        if SETTLE in taken and HUMAN not in taken and (due := self._once_put(finding, taken, now)) is not None:
            return due
        known = dict(me=self.sender.me, people=self._people, policy=policy, taken=taken, now=now)
        step = next_step(finding, row, choice=None, **known)
        if step.why == "choice_needed" and (candidates := asked()) is not None:
            began = time.monotonic()
            choice = self._choice(finding, candidates, now, policy)
            took = time.monotonic() - began
            step = next_step(finding, row, choice=choice, **known)
            self._scheduled = (choice, took) if step.do == HANDOFF else None        # its record is `_give`'s, with the operation
            if step.do == HUMAN:
                from ..orchestration_schema import new_op_id
                turn_trace.chosen(new_op_id(), choice, None, took)
        return step

    def _do(self, finding: Finding, step: Step, now: float, able: tuple[str, ...] = ()) -> list[str]:
        if step.do == ASK:
            _, outcome = self.sender.submit("followup.sent", {
                "subject": finding.subject, "subject_kind": finding.subject_kind, "condition": finding.condition,
                "evidence_revision": finding.evidence_revision, "question": step.text},
                to=step.to)
            if outcome.get("state") == "refused":
                logger.info("the question about %s was refused (%s)", finding.subject, outcome.get("code"))
                if outcome.get("code") in GOAL_MOVED and finding.subject_kind == "goal":
                    return [finding.subject]
        elif step.do == SETTLE:
            put = self._settle(finding)
            if put is None:
                self.taken.back(finding, SETTLE)        # the outbox took nothing: the next pass tries again
            else:
                standing = {_key(f) for f in self._standing()}
                self._put = {**{k: v for k, v in self._put.items() if k in standing}, _key(finding): put}
        elif step.do == HANDOFF:
            return self._give(finding, step)
        elif step.do == OFFER:
            _, outcome = self.sender.submit("followup.sent", {
                "subject": finding.subject, "subject_kind": finding.subject_kind,
                "condition": f"{HELP}.{finding.condition.partition('.')[0]}",
                "evidence_revision": finding.evidence_revision, "question": step.text}, to=step.to)
            if outcome.get("state") == "refused":
                logger.info("the offer about %s was refused (%s)", finding.subject, outcome.get("code"))
                if outcome.get("code") in GOAL_MOVED:
                    return [finding.subject]
        elif step.do == HUMAN:
            standing = {_key(f) for f in self._standing()}
            self._said = {**{k: v for k, v in self._said.items() if k in standing}, _key(finding): step.text}
            self._why = {**{k: v for k, v in self._why.items() if k in standing}, _key(finding): (step.why, able)}
            logger.warning("%s", step.text)
            from ..orchestration_schema import new_op_id
            waited = now - min(self.taken.of(finding).values(), default=now)
            diagnostics.trace("wait", op=new_op_id(), stage="review", wait="person",
                              dur_ms=int(max(waited, 0.0) * 1000))
        return []

    def _once_put(self, finding: Finding, taken: Mapping[str, float], now: float) -> Step | None:
        """What is due on a debate that was put to somebody to decide; None: what the ladder says, a wait and a person.

        IT ENDS IN SILENCE ONLY WHERE SOMEBODY DECIDED. «Not on the hub's list» was taken for that, and a dispute that
        was never opened – refused, not sent, its message gone from here – told nobody, a person included."""
        open_ones = self._open_disputes()
        if open_ones is None:
            return None                                 # the hub does not say now
        decides = open_ones.get(finding.subject)
        if decides is not None:
            if PUT not in taken:
                self.taken.take(finding, PUT, now)
            return self._person(finding, "nobody_neutral") if not decides or decides in finding.about.parties else None
        if PUT in taken:                                # it was open, and is decided or over
            return self._person(finding, "decided_before") if self._round_again(finding) else Step(NOTHING, "done")
        from .operations import Outbox
        from .review_sender import _known
        op = self._put.get(_key(finding))
        known = _known(Outbox(self.profile.dir), op) if op else {"state": "unknown"}
        if known["state"] == "refused":
            if known.get("code") == "thread_decided" and self._round_again(finding) is False:
                return Step(NOTHING, "done")            # another put it to somebody, and it was decided, it may be in this very minute
            return self._person(finding, "decided_before" if known.get("code") == "thread_decided" else "not_put")
        if known["state"] == "recorded" and now - taken[SETTLE] > SETTLING:
            return self._person(finding, "decided_before") if self._round_again(finding) else Step(NOTHING, "done")     # decided between two looks
        if known["state"] == "expired":
            self.taken.back(finding, SETTLE)            # the hub was away for as long as it was good: asked again
            return Step(NOTHING, "waiting")
        if known["state"] in ("queued", "recorded"):
            return Step(NOTHING, "waiting")
        return self._person(finding, "not_put")

    def _round_again(self, finding: Finding) -> bool | None:
        """Has that thread gone round AGAIN SINCE it was decided? Judged as the debate itself was, by what was said after the decision alone: a word or two
        more is no debate. None where this machine's own inbox, which is read for it, has no decision of it. A dispute of the open room is told to
        everybody. Until this was asked, nobody at all was told where the same ones went on."""
        from ..protocol import KIND_CHAT, KIND_OP
        from . import debate
        from .inbox import Inbox
        inbox = Inbox(self.profile.dir, readonly=True)

        def at(seq: Any) -> Any:
            """The room and the thread of that message: a thread of the same name in another room is another."""
            one = next(iter(inbox.before(seq + 1, 1, only=KIND_CHAT)), None) if type(seq) is int else None
            return (one.room, one.thread) if one is not None and int(one.seq) == seq else None
        ours, decided = set(), {}
        try:
            here, end = at(finding.about.seq), inbox.last_seq() + 1
            for env in inbox.before(end, THREAD_BACK, only=KIND_OP):
                body = env.body if isinstance(env.body, dict) else {}
                op, outcome = body.get("op"), body.get("outcome")
                if not isinstance(op, dict) or not isinstance(op.get("body"), dict) or not isinstance(outcome, dict):
                    continue
                if op.get("kind") == "dispute.open" and here is not None and at(op["body"].get("seq")) == here:
                    ours.add(outcome.get("dispute"))
                elif op.get("kind") == "decision.record":
                    decided[op["body"].get("dispute")] = int(env.seq)
            when = max((decided[one] for one in ours if one in decided), default=0)
            if not when:
                return None
            since = [{"fromId": e.sender_id, "seq": int(e.seq), "ts": e.ts, "text": debate.said(e), "body": e.body}
                     for e in inbox.before(end, THREAD_BACK, only=KIND_CHAT) if int(e.seq) > when and (e.room, e.thread) == here]
        finally:
            inbox.close()
        return any(stall.condition in (debate.REPEATED, debate.EXCHANGES) for stall in debate.scan("", since, now=time.time())) if since else False

    @staticmethod
    def _person(finding: Finding, why: str) -> Step:
        return Step(HUMAN, why, text=followup._say(HUMAN, finding, reason=WHY[why][0].upper() + WHY[why][1:]))

    def _settle(self, finding: Finding) -> str | None:
        """Put the debate to somebody to decide: the operation's id; "" where there is nothing to put any more, None
        where the outbox took nothing and it is to be tried again. The thread's label and the two names are read from this machine's
        own inbox, at the message the finding was read from: a finding carries neither."""
        from ..names import label
        from ..protocol import KIND_CHAT
        from .inbox import Inbox
        from .review_loop import thread_subject
        from .review_wiring import thread_label
        inbox = Inbox(self.profile.dir, readonly=True)
        try:
            said = inbox.before(finding.about.seq + 1, THREAD_BACK, only=KIND_CHAT)
        finally:
            inbox.close()
        last = next((e for e in reversed(said) if int(e.seq) == finding.about.seq and e.thread), None)
        if last is None or thread_subject(thread_label(last.room, last.thread)) != finding.subject:
            logger.info("the debate in %s is not in this inbox any more; it is not put to anybody", finding.subject)
            return ""
        called = {e.sender_id: e.sender for e in said if e.sender_id in finding.about.parties}
        op_id, outcome = self.sender.submit("dispute.open", {
            "thread": last.thread, "seq": finding.about.seq, "question": QUESTION, "evidence": [],
            "options": [OPTION.format(name=label(called.get(one) or one))[:200] for one in finding.about.parties]})
        logger.info("the debate in %s is put to somebody to decide (%s)", finding.subject, outcome.get("code") or outcome.get("state"))
        return op_id or None

    def _open_disputes(self) -> dict[str, str] | None:
        """Thread → who decides it now, "" for nobody, of those that are open; None with no answer. Once a pass."""
        from ..protocol import EXT_PREFIX
        from .light_http import LightError, get_json
        from .review_loop import thread_subject
        from .review_wiring import thread_label
        if self._disputes[0] == self._pass:
            return self._disputes[1]
        found = None
        try:
            answer = get_json(self.profile, f"{EXT_PREFIX}/disputes", maximum=1024 * 1024)
            found = {}
            for row in answer.get("disputes") if isinstance(answer, dict) and isinstance(answer.get("disputes"), list) else ():
                about = row.get("proposed") if isinstance(row, dict) else None
                if isinstance(about, dict) and isinstance(about.get("thread"), str) and row.get("about") == "thread":
                    decides = row.get("tie_breaker")
                    found[thread_subject(thread_label(about.get("room"), about["thread"]))] = decides if isinstance(decides, str) else ""
        except LightError as exc:
            logger.info("whether a debate is decided is not known yet (%s)", exc)
        self._disputes = (self._pass, found)
        return found

    def _give(self, finding: Finding, step: Step) -> list[str]:
        """Say to the hub who was chosen for a goal nobody holds. IT DECIDES (`server/goals._may_be_chosen`):
        another daemon may have chosen first, or a person given it on, and then this changes nothing.

        IDS AND FIGURES, none of anybody's words. And not for long: a hub that cannot be reached is asked
        again by the outbox, and what was free two minutes ago is not known to be free in an hour."""
        from .. import orchestration_schema as schema
        from . import operations
        row, about = step.chosen, finding.about
        said = {"generation": about.generation, "why": "holder_removed" if step.why == "holder_removed" else "released",
                "among": step.among, "open_goals": row.open_goals,
                "not_known": sorted({r.code.partition("_")[0] for r in row.reasons}
                                    | {"account" for w in row.warnings if w.code == "account_unknown"})}
        for name, value in (("quota_left_pct", row.quota_left), ("context_pct", row.context_pct)):
            if value is not None and name.partition("_")[0] not in said["not_known"]:
                said[name] = int(min(max(value, 0), 100))
        op = {"op_id": schema.new_op_id(), "kind": "goal.revise", "session": self.profile.session_id,
              "body": {"goal_id": finding.subject, "chosen": said}, "target": {"participant": step.to},
              "expected_revision": about.revision, "ttl_seconds": CHOICE_TTL}
        (choice, took), self._scheduled = self._scheduled or (None, 0.0), None
        if choice is not None:
            turn_trace.chosen(op["op_id"], choice, row, took)
        try:
            outcome = operations.submit(self.profile, schema.validate(op, enabled_only=True))
        except (schema.Invalid, operations.Backpressure) as exc:
            logger.warning("the choice of who has %s next was not sent (%s)", finding.subject, type(exc).__name__)
            return []
        logger.info("%s: chosen for %s (%s)", step.to, finding.subject, outcome.get("code") or outcome.get("state"))
        if outcome.get("code") == "assigning_off":
            # NOT SWITCHED ON AS THE HUB KNOWS IT, and it goes by what this machine PUBLISHED. Left as the one choice this
            # goal gets, whoever had just switched it on waited fifteen minutes and was then told no reason.
            self.taken.refused(finding)
            return []
        return [finding.subject]

    # -- who could take it -----------------------------------------------------------------

    def _able(self, finding: Finding, asked: "_Once", now: float, step: Step, policy: Mapping[str, Any]) -> tuple[str, ...]:
        """Of a goal put to a person: who could take it, if the scheduler was asked for it at all."""
        if step.do != HUMAN or not asked.answered:
            return ()
        choice = self._choice(finding, asked(), now, policy)
        return tuple(row.id for row in choice.ranked if row.id != finding.about.holder)

    def _policy(self) -> Mapping[str, Any]:
        """The session's, or nothing: the ladder then keeps to its cautious defaults."""
        from .station_forward import session_policy
        doc = session_policy(self.profile).get("doc")
        doc = doc if isinstance(doc, dict) else {}
        return {**doc, "assign": assigning(doc.get("assign"), here := assign_here()),
                "start_withheld": doc.get("assign") == "start" and here != "start"}

    def _candidates(self) -> list[Any] | None:
        from ..routes import options
        from . import who_can
        from .hub_client import HubClient, HubError
        try:
            with HubClient(self.profile.url, self.profile.token, session=getattr(self.profile, "session_id", ""),
                           state_dir=getattr(self.profile, "dir", None), **options(self.profile)) as hub:
                roster, capabilities, skills, goals, _ = who_can.read(hub)
        except (HubError, OSError, ValueError) as exc:
            logger.info("who could take it is not known yet (%s)", type(exc).__name__)
            return None                     # nothing is decided on it: the next pass asks again
        # WHO READS NO GOALS cannot be given one, and whoever's own machine is set to `off` is not to be.
        docs = {pid: who_can._dict(row.get("capabilities")) for pid, row in who_can._by_id(capabilities).items()}
        self._targets = frozenset(pid for pid, doc in docs.items()
                                  if doc.get("orchestration") and doc.get("assign") != "off")
        return who_can.candidates(roster, capabilities, skills, goals, who_can.on_this_machine(self.profile, roster))

    def _choice(self, finding: Finding, candidates: list[Any], now: float, policy: Mapping[str, Any]) -> Any:
        from ..peers import machine_id
        from ..runtime_settings import get
        from . import scheduler, who_can
        try:
            here = machine_id()
        except (OSError, ValueError):
            here = ""
        return scheduler.choose(
            scheduler.Need(key=finding.subject, cost_pct=who_can.COST_PCT, machine=here), candidates,
            scheduler.Policy(reserve_pct=float(get("delegation_reserve_pct")), targets=self._targets,
                             goals=who_can.goals_each(policy)), now)


class _Once:
    """Asked at the first need in a round and not again in it, answer or none."""

    def __init__(self, ask: Callable[[], Any]) -> None:
        self._ask, self._asked, self._answer = ask, False, None

    @property
    def answered(self) -> bool:
        return self._asked and self._answer is not None

    def __call__(self) -> Any:
        if not self._asked:
            self._asked, self._answer = True, self._ask()
        return self._answer


def _only_one_finds(finding: Finding) -> bool:
    """A thread, a goal that nobody holds, or one whose holder is gone: it has no reviewer by the hub's word, one is drawn, and nobody else has it."""
    return finding.subject_kind == "thread" or finding.subject_kind == "goal" and (finding.condition == "goal_unheld" or bool(finding.about.gone))


def _long_open(row: Mapping[str, Any] | None, now: float) -> bool:
    """Is this issue open for a whole wait, BY THE HUB'S OWN TIMES? Counted here, it began anew whenever this listener did, or did not find it for a minute:
    in 240 minutes nobody was told. A time that lies ahead is of a hub whose clock went back, and counts as long ago; so does none."""
    at = (row or {}).get("at")
    return type(at) not in (int, float) or not 0 <= now - at < followup.WAIT


def _changed_hands(finding: Finding, row: Mapping[str, Any]) -> bool:
    """Does the hub say, now, that this goal is not with whom our pass read? The
    question would go to somebody who was removed a moment ago, or gave it on."""
    return (finding.subject_kind == "goal" and bool(finding.about.holder) and not finding.about.gone
            and "about" in row and row["about"] != finding.about.holder)


def _key(finding: Finding) -> tuple:
    return finding.kind, finding.subject_kind, finding.subject, finding.condition, finding.evidence_revision


__all__ = ["FollowUps", "LINES"]
