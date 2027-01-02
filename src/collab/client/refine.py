"""The first pass over a request: settled, or asked about once, without waking its handler's agent (R3.13).

OFF unless `orchestration_refine` AND `orchestration_reasoner` are switched on. Those are settings and
not guards: any program running as you can switch them on. What it can spend is then bounded by the
session's reasoning turns an hour; what it can start is a goal for this participant's own agent, from
the request of somebody who could have set it. With either
off the handler's agent is told of every request and refines it, as it always was. This
is a first pass for SHORT requests: the agent has its whole thread and its tools, and
whatever is not settled here goes to it.

WHAT CODE DOES, AND WHAT IS ASKED OF A MODEL. Code claims a request addressed to this
participant – never one for the team – asks one turn, reads the request again, and carries
out what is left: one question to the requester, or the settled brief and then its goal,
unchanged, for this participant. The model fills in one of two forms, `intake.clarify` or
`intake.ready`. It names nobody, launches nothing and wakes nobody; more than one action,
another one, or a field it was not asked for, and the turn is thrown away.

WHOSE REQUEST MAY BE SETTLED WITH NOBODY LOOKING: only that of somebody who could have
committed the goal themselves under the session's policy, so that a turn gives nobody
anything they did not have. Any other gets a question or the agent. It is the rule here with
the most risk, and the owner confirmed it on 2026-12-22, with the first pass off by default.

BOUNDS. Two turns for a request as it came, the second on an answer, with one question; one for each
change of it; `IN_ALL` for all its revisions together. A request that does not fit in a turn
goes to the agent whole: it is never cut. What costs something is `paid_turn.Paid`.

WHERE THE WORDS GO. The request, its question and answer, and the session's goal go to
this participant's own provider, where its agent sends them by reading them. None is kept
here: `turns-refine.json` has ids, counts and a digest of the brief, `worker.log` codes and figures.
The question or the brief it sends is in the outbox (`operations.db`), as every operation's words are.

NOT CAUGHT BY ANYTHING HERE: a model that misreads a clear request, and settles what was
not asked. The requester is told what it was settled as, and nothing waits for them.
"""
from __future__ import annotations

import hashlib
import json
import threading
import time
from typing import Any, Callable, Mapping

from . import intake, intake_notices
from .cli_reasoner import CliReasoner, prompt
from .operations import Backpressure, Outbox
from .paid_turn import AGAIN, AGAIN_AUTH, AGAIN_RATE, Paid, Result, Settings, settings
from .reasoner import AUTH, REFUSED, UNAVAILABLE, Reasoner, Turn
from .turn import CLI_TOKENS, preflight, whole

REASON = "intake.refine"
CLARIFY, READY = "intake.clarify", "intake.ready"

#: What the model may fill in of each. `ownership` would name somebody, and a budget, a
#: scope or a dependency is nobody's to add to what was asked.
FIELDS = {CLARIFY: {"intake", "question_id", "question", "known", "recommendation"}, READY: {"intake", "objective", "acceptance"}}

#: What is asked, by what may be proposed: a turn is not told of a form it may not use.
ASK_ONE = ("If different answers would materially change its target, outcome, cost, safety or definition of done, "
           "ask ONE question.")
SETTLE = "settle it: the outcome asked for, and checks that show it is done, adding nothing that was not said."
ASKED = {frozenset({CLARIFY, READY}): f"Can this request be started as it stands? {ASK_ONE} Otherwise {SETTLE}",
         frozenset({CLARIFY}): f"Is anything missing from this request? {ASK_ONE} Otherwise propose nothing.",
         frozenset({READY}): f"If this request can now be started, {SETTLE} Otherwise propose nothing."}

#: How long the agent's line about a request waits for this. The turn itself has 45 s; past
#: this the hub is away or another turn runs on the machine, and the agent should have it.
HOLD = 180.0

TURNS, QUESTIONS = 2, 1
#: And for one request, however often it is changed. With two turns for each revision and no end to those, one request
#: changed after every question took 12 turns of the hour's 12, and an honest one after it went without (review R26-7).
#: LEFT: many short requests by one member, which only the hour's own cap ends.
IN_ALL = 3
REMEMBERED = 64
#: Requests under way at a time, most of them waiting for somebody's answer. A quarter of what
#: is kept of all requests on this machine (`intake.MAX_KEPT`), so that they have their place.
UNDER_WAY = 16


def _bounded(rows: dict[str, Any]) -> dict[str, Any]:
    """The oldest of the agent's go first: one under way is not forgotten for a newer one."""
    over = len(rows) - REMEMBERED
    drop = set([k for k, r in rows.items() if r["with"] == "agent"][:max(over, 0)])
    return {k: r for k, r in rows.items() if k not in drop}


def first_pass() -> bool:
    from ..runtime_settings import get
    try:
        return get("orchestration_refine") == "first-pass"
    except KeyError:                                        # a build that does not have it yet
        return False


def may_commit(snapshot: Mapping[str, Any], who: str) -> bool:
    """Could `who` have committed the goal themselves, as the session's policy stands?"""
    from ..server.permissions import Actor, Policy, allowed
    here = {p.get("id") for p in snapshot.get("participants") or [] if isinstance(p, dict)}
    mode = snapshot.get("mode")
    return who in here and mode in ("shared", "single") and bool(allowed("goal.change", Actor(who), Policy(
        mode=mode, orchestrator_id=str(snapshot.get("orchestrator_id") or ""))))


def request_turn(row: Mapping[str, Any], goal: Any, allowed: frozenset[str], request_id: str, *,
                 prompt: Callable[[Turn], str], input_tokens: int, output_tokens: int, own_tokens: int) -> Turn | None:
    """The turn for one request, WHOLE, or None where it does not fit. The session's goal goes
    with it where there is room."""
    from ..protocol import scrub_block

    def said(text: Any) -> str:
        return whole(scrub_block(str(text or "")))
    context: dict[str, Any] = {
        "intake": {"id": row["id"], "revision": row["revision"]}, "text": said(row.get("text")), "question": ASKED[allowed]}
    if row.get("questions"):
        context["asked"] = [{"question": said(q.get("question")), "answer": said(q.get("answer"))} for q in row["questions"]]
    with_goal = {**context, "session_goal": {"objective": said(goal.get("objective")), "checks": [
        said(c.get("text")) for c in goal.get("checks") or [] if isinstance(c, dict)]}} if isinstance(goal, dict) else context
    for held in (with_goal, context):
        turn = Turn(request_id, REASON, int(row["revision"]), held, allowed, output_tokens=output_tokens)
        if preflight(prompt(turn), input_tokens, own_tokens) >= 0:
            return turn
    return None


def _stands(row: Mapping[str, Any]) -> tuple[Any, ...]:
    """What an action was decided on: moved in any of it, the action is worth nothing."""
    return (row.get("revision"), row.get("state"), row.get("handler_id"), row.get("text"),
            tuple((q.get("question_id"), q.get("answer")) for q in row.get("questions") or []))


def _digest(brief: Mapping[str, Any]) -> str:
    """Which brief it was, without its words: to know the one settled here again."""
    return hashlib.sha256(json.dumps([brief.get("objective"), brief.get("acceptance")]).encode()).hexdigest()[:24]


def made_as(revision: Any, brief: Mapping[str, Any]) -> str:
    """What `intakes.json` keeps of a goal that was made here: of which revision, and which words."""
    return f"{revision}:{_digest(brief)}"


def _gone(exc: Any) -> bool:
    """No longer ours to read, by the hub's status AND its code (as `intake_notices.pass_once`)."""
    return exc.status == 404 and exc.code == "unknown_intake"


class Refining(Paid):
    """`wanted()`, asked at a heartbeat; `holds(id)`, asked before a line about a request is put to the agent; `tick()`, on a thread:
    at most one turn; `stop()` ends one that runs."""

    FILE = "turns-refine.json"

    def __init__(self, profile: Any, *, hub: Callable[[], Any], reasoner: Callable[[Settings], Reasoner] | None = None,
                 read: Callable[[], Settings] = settings, first: Callable[[], bool] = first_pass,
                 steady: Callable[[], float] = time.monotonic, **kw: Any) -> None:
        super().__init__(profile, hub=hub, **kw)
        self._steady = steady
        self._read, self._first = read, first
        self._reasoner = reasoner or (lambda chosen: CliReasoner(profile.dir, chosen.model))
        self._me = str(getattr(profile, "participant_id", "") or "")
        self._one, self._stop = threading.Lock(), threading.Event()
        self._since: dict[tuple[str, int], float] = {}

    def _loaded(self, found: Mapping[str, Any]) -> dict[str, Any]:
        rows = found.get("requests")
        good = {k: r for k, r in rows.items() if isinstance(k, str) and isinstance(r, dict) and r.get("with") in ("pass", "agent")
                and all(type(r.get(n, 0 if n == "before" else None)) is int for n in ("revision", "turns", "questions", "settled", "before"))} if isinstance(rows, dict) else {}
        return {"requests": _bounded(good)}

    # -- whose a request is ------------------------------------------------------------

    def _on(self, chosen: Settings) -> bool:
        """AND WHERE A GOAL CAN REACH THE AGENT (review R26-5). Its wake a command of its own, a request became a goal that
        was `unsupported`: a turn was paid for, its requester read that it will be done, and the agent had neither. The
        line about a request goes through any wake."""
        from .goal_delivery import never_typed_into
        return chosen.on and self._first() and bool(self._me) and not never_typed_into(self.profile)

    @staticmethod
    def _new(row: Any) -> bool:
        """Addressed to us, not claimed, and not yet put to the agent."""
        return (isinstance(row, dict) and set(row.get("roles") or []) == {"candidate"} and row.get("state") == "received"
                and f"new:{int(row.get('revision') or 1)}" not in (row.get("notified") or []))

    #: The request that a step is at work on now, and since when. IN THIS PROCESS ALONE, so that neither outlives a listener that is killed.
    _at, _began = "", 0.0

    def _in_time(self, intake_id: str, turns: int) -> bool:
        now = self._clock()
        if len(self._since) > 4 * REMEMBERED:
            self._since.clear()
        return 0 <= now - self._since.setdefault((intake_id, turns), now) < HOLD

    def holds(self, intake_id: str) -> bool:
        """Should the agent's line about this request wait? False with the pass off, unless a step is at work on it; for every
        request that is not its own; and once `HOLD` has gone by.

        SWITCHED OFF IN THE MIDDLE OF A STEP, the line went out at once and the step went on to its end: the agent was told to claim the request, and had the goal
        of it as well, or the person had the question. So the step is asked for first. IT ENDS THE WAIT BY ITSELF, in its six minutes: whoever switches the pass
        off because a step hangs has the line then, and not at once.

        NOT IN THE MIDDLE OF A STEP. One that had begun in time, late, went on past it: the agent was told to claim the request, or to settle it, and the
        same step then asked its question or made the goal. A STEP HAS TWICE `HOLD`, from its own beginning. It needs
        some seconds as a rule: one that needs more hangs, or its hub hardly answers. The agent is told then WHERE THERE IS A LINE FOR IT: that a
        request came, until the step has claimed it; that it was changed; and what was answered. Of one that the pass claimed there is otherwise none before
        the step has ended and hands it over.

        NO FIGURE FOR THE LONGEST. A step makes 28 requests of the hub (counted; 13 before its turn, in the plain case), each of which may take 15 seconds,
        and begins the time anew for the one after it; and a request that is claimed waits for those before it. With a hub that hardly answers, or
        several requests at once, it can be a quarter of an hour or more.

        TWO CLOCKS. Until a step may begin the time is the machine's (`_clock`): put forward, the agent has the request early; put back, early as well, or
        later by what it was put back, less than `HOLD`. A step's own is `_steady`, which nobody can set: put back by two seconds in the middle of a
        turn, the other said that the time was over. (On Linux it stands while the machine sleeps: a step that slept has its time still.)

        PAST ITS SIX MINUTES THE SAME WORK MAY BE DONE TWICE, known and left: the agent has been told, and a step that wakes up after all asks its question or
        makes the goal. Never two goals: the hub takes one from a revision. To have the step look again before each write was built and taken out: it could
        leave a request that nobody was told of, for good, which is worse."""
        at_work = self._at == intake_id
        if not at_work and not self._on(self._read()) and self._at != intake_id:
            return False                                    # and none has begun on it while the setting was read
        kept = self._record["requests"].get(intake_id)
        if kept is None and not self._new(intake.known(self.profile).get(intake_id)):
            return False
        if kept is not None and kept["with"] != "pass":
            return False
        in_time = self._in_time(intake_id, kept["turns"] if kept else 0)
        # LOOKED AT TWICE, before the record is read and behind the time: a step may begin between the two, and one that asked its question may end there.
        # Each look alone let the line out for one of them. (Only a goal marks its line as shown, so that the listener's second look finds it.)
        if at_work or self._at == intake_id:
            return self._steady() - self._began < 2 * HOLD
        return in_time

    def _put(self, intake_id: str, **changed: Any) -> bool:
        rows = dict(self._record["requests"])
        row = {"with": "pass", "revision": 1, "turns": 0, "questions": 0, "settled": 0, "brief": "", "claimed": False, **rows.pop(intake_id, {}), **changed}
        rows[intake_id] = row
        return self._keep(requests=_bounded(rows))

    def _shown(self, intake_id: str, row: Mapping[str, Any] | None, *more: str, **fields: Any) -> None:
        """What the agent need not be told any more: that it came, and what was answered."""
        kept = intake.known(self.profile).get(intake_id, {})
        revision = int((row or kept).get("revision") or 1)
        keys = {f"{word}:{n}" for n in range(1, revision + 1) for word in ("new", "changed")} | {
            f"a:{revision}:{q.get('question_id')}" for q in (row or {}).get("questions") or [] if q.get("answer")}
        intake.remember(self.profile, intake_id, notified=sorted(set(kept.get("notified") or []) | keys | set(more)), **fields)

    def _handles(self, hub: Any, intake_id: str) -> bool:
        """Is it this participant's, by the hub? Then it is so here too."""
        from .hub_client import OpRefused
        try:
            row = hub.intake(intake_id)
        except OpRefused as exc:
            if _gone(exc):                                  # not claimed, or not open to us
                return False
            raise
        if row.get("handler_id") != self._me:
            return False
        intake.remember(self.profile, intake_id, role="handler", revision=int(row["revision"]), state=str(row["state"]))
        return True

    def _hand(self, intake_id: str, why: str, row: Mapping[str, Any] | None = None) -> Result:
        """It is the agent's. Claimed here, the agent has never heard of it: it gets a line of its own
        (`intake_notices`). Not claimed, it gets the line that every request has."""
        kept = self._record["requests"].get(intake_id)
        if kept and row is None:
            # ONE REVISION FOR `handed` AND FOR WHAT IS MARKED AS SAID, the newest that is known here. This record learns of a change only when a step reads
            # the hub, `intakes.json` by its event or by our own claim. Taken from one each, a request changed before it was handed over had «changed» marked
            # as said and the line of its own refused for an old revision: its agent was told by neither, for good (28 of 28, 2026-12-31).
            row = {"revision": max(kept["revision"], int(intake.known(self.profile).get(intake_id, {}).get("revision") or 0))}
        if kept and kept.get("claimed"):
            # THE LINE FIRST: a crash between the two tells the agent twice, and not never.
            self._shown(intake_id, row, handed=int(row["revision"]))
        elif kept:
            # MEANT TO BE CLAIMED, and nobody knows here whether it was. The line of its own is
            # given only where the hub says that it is ours; where it is not, the one for every request.
            intake.remember(self.profile, intake_id, handed=int(row["revision"]))
        self._put(intake_id, **{"with": "agent"})
        self._log("handed", code=why)
        return Result("handed", why)

    def _over(self, intake_id: str, row: Mapping[str, Any] | None, *more: str, **fields: Any) -> None:
        self._shown(intake_id, row, *more, **fields)
        self._keep(requests={k: r for k, r in self._record["requests"].items() if k != intake_id})

    # -- one step ----------------------------------------------------------------------

    def wanted(self) -> bool:
        """Is there any use in a tick? Off, with nothing left from when it was on: no, and the
        daemon starts no thread for it."""
        return self._on(self._read()) or self._record["current"] is not None or any(
            r["with"] == "pass" for r in self._record["requests"].values())

    def stop(self) -> None:
        """No new turn, and an end to the one that runs."""
        self._stop.set()
        cancel = getattr(self._running, "cancel", None)
        if cancel is not None:
            cancel()

    def _about_to_run(self) -> None:
        if self._stop.is_set():
            self.stop()

    def tick(self) -> Result:
        if not self._one.acquire(blocking=False):
            return Result("busy")
        try:
            return self._step(self._read())
        finally:
            self._unlock()
            self._one.release()

    def _step(self, chosen: Settings) -> Result:
        ours = {k: r for k, r in self._record["requests"].items() if r["with"] == "pass"}
        if not self._on(chosen):
            if self._record["current"] is not None and self._lock():
                self._clear_up()
            for intake_id in ours:                          # switched off with some of them claimed
                self._hand(intake_id, "off")
            return Result("off")
        if self._stop.is_set():
            return Result("idle")
        rows = intake.known(self.profile)
        for intake_id in ours:
            if intake_id not in rows:
                # PUSHED OUT THERE BY NEWER ONES, not over: put back, and its state asked for.
                kept = ours[intake_id]
                intake.remember(self.profile, intake_id, role="handler", revision=kept["revision"],
                                state="awaiting_clarification" if kept["questions"] else "refining")
                rows = intake.known(self.profile)
            state = (rows.get(intake_id) or {}).get("state")
            if state in ("refining", "ready", "received"):
                return self._work(intake_id, chosen)
            # THE PERSON'S TIME IS NOT OURS: `HOLD` runs from the answer, which may take a day. A
            # step that found the request in an old state had started it with the question.
            self._since.pop((intake_id, ours[intake_id]["turns"]), None)
            if state != "awaiting_clarification":           # over, by somebody else's hand
                # ITS CANCELLATION IS NO NEWS to an agent that never heard of it.
                self._over(intake_id, None, "cancelled")
        for intake_id, row in rows.items():
            if intake_id not in self._record["requests"] and self._new(row):
                if len(ours) >= UNDER_WAY:
                    return self._hand(intake_id, "enough_under_way")
                return self._work(intake_id, chosen)
        return Result("idle")

    def _work(self, intake_id: str, chosen: Settings) -> Result:
        self._began = self._steady()
        self._at = intake_id                                # before its time is looked at: `holds` asks from another thread
        try:
            return self._work_on(intake_id, chosen)
        finally:
            self._at = ""

    def _work_on(self, intake_id: str, chosen: Settings) -> Result:
        from .hub_client import HubError, OpRefused
        kept = self._record["requests"].get(intake_id)
        if not self._in_time(intake_id, kept["turns"] if kept else 0):
            return self._hand(intake_id, "too_long")
        settled = bool(kept and kept["settled"])
        reasoner = self._reasoner(chosen)
        own = getattr(reasoner, "own_tokens", lambda: min(CLI_TOKENS.values()))()
        if not settled:
            # BEFORE it is claimed: what makes every turn impossible leaves the request as it was.
            why = ("stopped" if self.halted is not None else "no_cli" if own is None else
                   "no_room" if own >= chosen.input_tokens else "waiting" if self._clock() < self._not_before else "")
            if why:
                return self._hand(intake_id, why)
            if not self._lock():
                return Result("elsewhere")
            self._clear_up()
            self._sweep(chosen)
            if not self._swept or self._record["current"] is not None:
                return Result("waiting")
        try:
            with self._hub() as hub:
                snapshot = hub.bounded_snapshot()
                if not settled and snapshot.get("paused"):
                    return self._hand(intake_id, "paused")
                if not (kept and kept.get("claimed")):
                    # WRITTEN DOWN FIRST, and with that there the HUB is asked whose it is: a run that
                    # died after its claim landed left it claimed and nobody told.
                    if kept is None and not self._put(intake_id):
                        return Result("unwritten")
                    if kept is None or not self._handles(hub, intake_id):
                        try:
                            intake.claim(self.profile, intake_id)
                        except intake.IntakeError:
                            if not self._handles(hub, intake_id):       # nor was it only the answer that was lost
                                return self._hand(intake_id, "not_claimed")
                    if not self._put(intake_id, claimed=True):
                        return Result("unwritten")
                row = hub.intake(intake_id)
        except HubError as exc:
            if isinstance(exc, OpRefused) and _gone(exc):
                self._over(intake_id, None)
                return Result("idle")
            # ANY OTHER REFUSAL IS «NOT NOW», as no answer is: tried again, and past `HOLD` the
            # agent has it. Taken for the end, one 429 left a request claimed and told to nobody.
            return Result("waiting")
        if row.get("handler_id") != self._me or row.get("state") in intake.FINAL:
            self._over(intake_id, row, "cancelled")
            return Result("idle")
        kept = self._record["requests"][intake_id]
        if kept["revision"] != row["revision"]:             # changed by its requester: another request
            self._put(intake_id, revision=int(row["revision"]), turns=0, questions=0, settled=0,
                      before=kept.get("before", 0) + kept["turns"])
            kept = self._record["requests"][intake_id]
        if row.get("goal_id"):
            return self._hand(intake_id, "has_a_goal", row)
        if row["state"] == "awaiting_clarification":
            intake.remember(self.profile, intake_id, state=row["state"], revision=int(row["revision"]))
            return Result("waiting")
        if intake_notices.on_its_way(self.profile, intake.known(self.profile).get(intake_id, {}), []) == row["revision"]:
            # SENT BY A LISTENER THAT WAS KILLED, or before the outbox failed. As the step itself does with no answer: a second one beside it could land too.
            return self._hand(intake_id, "unanswered", row)
        if row["state"] == "ready":
            return self._commit(intake_id)
        questions = row.get("questions") or []
        before = kept.get("before", 0)
        if kept["turns"] >= (1 if before else TURNS) or before + kept["turns"] >= IN_ALL or (kept["turns"] and not (kept["questions"] and questions)):
            return self._hand(intake_id, "enough", row)
        allowed = frozenset(({READY} if may_commit(snapshot, str(row.get("requester_id"))) else set())
                            | ({CLARIFY} if len(questions) < QUESTIONS else set()))
        if not allowed:
            return self._hand(intake_id, "not_theirs_to_commit", row)
        return self._ask(intake_id, row, snapshot.get("goal"), allowed, reasoner, own, chosen)

    # -- the turn ----------------------------------------------------------------------

    def _ask(self, intake_id: str, row: dict[str, Any], goal: Any, allowed: frozenset[str], reasoner: Reasoner, own: int,
             chosen: Settings) -> Result:
        shape = {"prompt": prompt, "input_tokens": chosen.input_tokens, "output_tokens": chosen.output_tokens, "own_tokens": own}
        if request_turn(row, goal, allowed, "rq_" + "0" * 32, **shape) is None:
            return self._hand(intake_id, "too_large", row)
        current = self._reserve(chosen, REASON)
        if not isinstance(current, Result):
            current = self._granted(current)
        if isinstance(current, Result):
            self._clear_up()
            # NOT ANSWERED: tried again, for as long as the agent's line may wait.
            return current if current.did == "waiting" else self._hand(intake_id, current.did, row)
        turn = request_turn(row, goal, allowed, current["request_id"], **shape)
        kept = self._record["requests"][intake_id]
        # COUNTED IN THE SAME WRITE AS «started»: a crash can lose a turn that was paid for, and
        # never asks for a third.
        if turn is None or not self._keep(current={**current, "state": "started"}, requests={
                **self._record["requests"], intake_id: {**kept, "turns": kept["turns"] + 1}}):
            self._release(current)
            return Result("unwritten")
        outcome = self._run(turn, reasoner, current, chosen)
        if outcome.status in (AUTH, REFUSED, UNAVAILABLE):
            self._not_before = self._clock() + (AGAIN_AUTH if outcome.status == AUTH else
                                                AGAIN_RATE if outcome.detail == "rate_limit" else AGAIN)
        action, code = self._judge(outcome, row) if outcome.ok else (None, outcome.status)
        used = outcome.usage if isinstance(outcome.usage, dict) else {}
        self._log("refined", status=outcome.status, seconds=round(outcome.wall, 1),
                  **{k: int(v) for k, v in used.items() if k in ("input", "output")}, usage_known=bool(used),
                  actions=[{"kind": action["kind"], "code": "ok"}] if action else [], code=code)
        if action is None:
            return self._hand(intake_id, code, row)
        return self._do(intake_id, row, action)

    @staticmethod
    def _judge(outcome: Any, row: Mapping[str, Any]) -> tuple[dict[str, Any] | None, str]:
        """The one action, if it is one of the two forms and about this request as it was asked."""
        if len(outcome.actions) != 1:
            return None, "nothing_proposed" if not outcome.actions else "too_many"
        action = outcome.actions[0]
        body = action["body"]
        if set(action) - {"action_id", "kind", "body"} or set(body) - FIELDS.get(action["kind"], set()):
            return None, "not_asked_for"                    # a target, an owner, a budget
        if body.get("intake") != {"id": row["id"], "revision": row["revision"]}:
            return None, "another_request"
        if action["kind"] == READY and not body["acceptance"]:
            return None, "no_checks"
        return action, "ok"

    def _do(self, intake_id: str, asked: dict[str, Any], action: dict[str, Any]) -> Result:
        """Carry it out, if all it was decided on still stands."""
        from .hub_client import HubError
        try:
            with self._hub() as hub:
                row, snapshot = hub.intake(intake_id), hub.bounded_snapshot()
        except HubError:
            return self._hand(intake_id, "state_unread", asked)
        kind, body = action["kind"], action["body"]
        if _stands(row) != _stands(asked) or (kind == READY and not may_commit(snapshot, str(row.get("requester_id")))):
            self._log("dropped", code="moved")
            return Result("asked", "moved")                 # the next tick sees what it has become
        # THE REVISION THAT WAS JUDGED, and not whichever is current: `intake.ready()` reads that
        # itself, and would settle a request changed this moment with the brief of the old one.
        ref = {"id": intake_id, "revision": row["revision"]}
        try:
            if kind == CLARIFY:
                if not self._put(intake_id, questions=1):
                    return Result("unwritten")
                extra = {k: body[k] for k in ("known", "recommendation") if body.get(k)}
                self._submit(CLARIFY, {"intake": ref, "question_id": intake.new_question_id(), "question": body["question"], **extra})
                # MARKED AS A GOAL MARKS IT: with the pass off nothing holds the listener's list any more, which was made before the step, and «take it with
                # claim» was typed from it while the person had the question.
                self._shown(intake_id, row, state="awaiting_clarification", revision=ref["revision"])
                return Result("asked", CLARIFY)
            if not self._put(intake_id, settled=int(row["revision"]), brief=_digest(body)):
                return Result("unwritten")
            self._submit(READY, {"intake": ref, "objective": body["objective"], "acceptance": body["acceptance"]})
        except intake.IntakeError:
            return self._hand(intake_id, "not_recorded", row)
        intake.remember(self.profile, intake_id, state="ready", revision=ref["revision"])
        return self._commit(intake_id)

    def _commit(self, intake_id: str) -> Result:
        """The goal, holding the settled brief and nothing else, for this participant. Asked of no
        model. Once: the hub takes one goal from a revision.

        EVERYTHING IS READ AGAIN, for this is what runs: whether its requester could still set it –
        the hub has nothing to object to an operation that is the handler's own – and whether the
        brief is the one settled here, and not one its agent settled, perhaps for somebody else.
        What changes after this the hub refuses in its own commit: another policy, by its number, a
        request changed or cancelled, and a requester who was removed."""
        from ..goal_cli import _binding
        from .hub_client import HubError
        try:
            with self._hub() as hub:
                snapshot, row = hub.bounded_snapshot(), hub.intake(intake_id)
                bound = _binding(hub, self._me)
        except HubError:
            return Result("waiting")                        # settled: the next tick commits it
        kept = self._record["requests"][intake_id]
        if row.get("state") != "ready" or row.get("handler_id") != self._me:
            return Result("asked", "moved")                 # the next tick sees what it has become
        if kept["settled"] != row["revision"] or kept.get("brief") != _digest(row.get("brief") or {}):
            return self._hand(intake_id, "settled_elsewhere", row)
        if not may_commit(snapshot, str(row.get("requester_id"))):
            return self._hand(intake_id, "not_theirs_to_commit", row)
        target = {"participant": self._me, **({"thread": bound["handle"], "generation": bound["generation"]} if bound else {})}
        # UNDER THE POLICY JUST READ, by its number: the hub refuses the goal in its own commit if
        # another applies by then. So does it a request changed or cancelled meanwhile.
        policy = snapshot.get("policy_revision")
        # BEFORE IT IS SENT: the goal's event may be handed to the agent before the answer to this is here.
        intake.remember(self.profile, intake_id, first_pass=made_as(row["revision"], row["brief"]))
        try:
            self._submit("goal.set", dict(row["brief"]), target=target, intake={"id": intake_id, "revision": row["revision"]},
                         **({"policy_revision": policy} if type(policy) is int else {}))
        except intake.IntakeError as exc:
            # ITS REQUESTER WAS REMOVED after the look above: nobody's to settle now, and said so.
            return self._hand(intake_id, "requester_gone" if "requester_gone" in str(exc) else "not_committed", row)
        self._over(intake_id, row, state="committed")
        return Result("asked", "goal.set")

    def _submit(self, kind: str, body: dict[str, Any], **envelope: Any) -> dict[str, Any]:
        from ..orchestration_schema import Invalid, new_op_id, validate
        try:
            op = validate({"op_id": new_op_id(), "kind": kind, "session": self.profile.session_id, "body": body, **envelope})
        except Invalid as exc:
            raise intake.IntakeError(f"not sent: {exc}") from None
        # ON DISK BEFORE IT GOES, with the time and the revision: with no answer the agent has the request at once, and its line waits for as long as this
        # may still arrive (`intake_notices.on_its_way`). A listener that is killed meanwhile leaves it to the next one.
        about = op.get("intake") or op["body"]["intake"]
        intake.remember(self.profile, about["id"], sent={"op": op["op_id"], "at": time.time(), "revision": about["revision"]})
        try:
            Outbox(self.profile.dir).enqueue(op, told=True)     # how it ends is no news to the agent, which never asked for it
        except Backpressure as full:
            raise intake.IntakeError(str(full)) from None
        return intake._submitted(self.profile, op)


__all__ = ["HOLD", "REASON", "Refining", "first_pass", "made_as", "may_commit", "request_turn"]
