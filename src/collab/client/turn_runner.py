"""The review's reasoning turns: which findings are asked about, and what the answer is worth (R3.7).

OFF unless `orchestration_reasoner` is switched on (`paid_turn` says what that is worth); off, this starts no program,
reserves nothing and keeps nothing. On, `offer` takes the findings of a review pass
that are worth a turn, and each `tick` takes the one step that is due:

    preflight → reserve → «started» on disk → ask → settle or release → read the state
    again → judge each action → hand them back

What costs something – the reservation, the call, its settlement, the lock that lets one
turn run on the machine, the stop after a turn over its cap – is `paid_turn.Paid`.

NOTHING IS DONE WITH AN ACTION. They are returned with a code each, and the log has
their kinds and codes, the status and the figures – never a reason or a text.

A FINDING IS ASKED ABOUT ONCE on its evidence, and is marked as asked in the same write as
«started» (`turns.json`). So a crash can lose a turn that was paid for, and can never ask
one twice.

DISCONNECTED, only a turn already reserved may run, within the hub's ten minutes; the
settlement then waits in the outbox like any operation.

ON A THREAD: a tick may take the turn's whole deadline. `offer` may be called from
another; `stop` ends the turn that runs.
"""
from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any, Callable, Iterable

from .. import unheard
from .cli_reasoner import CliReasoner, prompt
from .followup import Person
from .paid_turn import AGAIN, AGAIN_AUTH, AGAIN_RATE, START_WITHIN, Paid, Result, Settings, settings
from .reasoner import AUTH, REFUSED, UNAVAILABLE, Reasoner
from .turn import CLI_TOKENS, Batch, Case, Queue, State, batch, revalidate, room

FILE = "turns.json"

#: Findings remembered as asked, and as told: more than one pass can raise twice over.
REMEMBERED = 256


def read_state(hub: Any, cases: Iterable[Case]) -> State:
    """What the cases rest on, asked of the hub now. A goal that is refused is gone."""
    from .hub_client import OpRefused
    from .review_wiring import _present
    goals, cases = {}, list(cases)
    for goal_id in dict.fromkeys(c.finding.subject for c in cases):
        try:
            goals[goal_id] = hub.goal(goal_id)
        except OpRefused:
            continue
    snapshot = hub.bounded_snapshot()
    tasks = {t["id"]: t for t in snapshot.get("tasks") or [] if isinstance(t, dict) and isinstance(t.get("id"), str)}
    if snapshot.get("tasks_more"):
        # NOT LISTED IS NOT GONE: the roster has the last changed of a large board, and a hand-over of an older one was dropped.
        for missing in dict.fromkeys(t["id"] for c in cases for t in c.tasks if t["id"] not in tasks):
            if (found := hub.task(missing)) is not None:
                tasks[missing] = found
    return State(goals, tasks,
                 {p["id"]: Person(_present(p), unheard=unheard.since(p) is not None) for p in snapshot.get("participants") or []
                  if isinstance(p, dict) and isinstance(p.get("id"), str)})


class TurnRunner(Paid):
    """`hub()` gives a `HubClient` as a context; `say(text)` puts a line to this machine's person."""

    FILE = FILE

    def __init__(self, profile: Any, *, hub: Callable[[], Any], say: Callable[[str], None],
                 reasoner: Callable[[Settings], Reasoner] | None = None,
                 read: Callable[[], Settings] = settings, clock: Callable[[], float] = time.time,
                 state: Callable[[Any, Iterable[Case]], State] = read_state, lock: Path | None = None) -> None:
        super().__init__(profile, hub=hub, clock=clock, lock=lock)
        self._say, self._read, self._state = say, read, state
        self._reasoner = reasoner or (lambda chosen: CliReasoner(profile.dir, chosen.model))
        self._stop = threading.Event()
        self._one, self._guard = threading.Lock(), threading.Lock()     # one tick; the queue
        self.queue = Queue(tuple(k) for k in self._record["told"])

    def _loaded(self, found: Any) -> dict[str, Any]:
        def keys(name: str) -> list[list[Any]]:
            return [k for k in found.get(name) or [] if isinstance(k, list) and len(k) == 3 and type(k[2]) is int
                    and isinstance(k[0], str) and isinstance(k[1], str)][-REMEMBERED:] if isinstance(found.get(name), list) else []
        return {"asked": keys("asked"), "told": keys("told"), "waiting": []}

    def _show_waiting(self) -> None:
        """What waits, for `collab reasoning`: written when it changed, read back by nothing here."""
        with self._guard:
            waits = [[*c.key, c.since] for c in self.queue.cases]
        if waits != self._record["waiting"]:
            self._keep(waiting=waits)

    # -- what is offered ---------------------------------------------------------------

    def offer(self, cases: Iterable[Case], *, whole: bool = True) -> None:
        """The findings of a pass that `turn.worth_a_turn` let through. `whole`: the pass saw
        everything, so what it no longer raises is over."""
        if not self._read().on:
            return
        cases, now = list(cases), self._clock()
        asked = {tuple(k) for k in self._record["asked"]}
        with self._guard:
            if whole:
                self.queue.keep_only(c.key for c in cases)
            for case in cases:
                # ONCE ON ITS EVIDENCE, whatever came of it: a turn that failed was paid for,
                # and the same question a minute later would be paid for again.
                if case.key not in asked:
                    self.queue.offer(case, now)
        self._show_waiting()

    def stop(self) -> None:
        """No new turn, and an end to the one that runs."""
        self._stop.set()
        cancel = getattr(self._running, "cancel", None)
        if cancel is not None:
            cancel()

    # -- one step ----------------------------------------------------------------------

    def tick(self) -> Result:
        if not self._one.acquire(blocking=False):
            return Result("busy")
        try:
            chosen = self._read()
            found = self._step(chosen)
            if chosen.on:
                self._show_waiting()
            return found
        finally:
            self._unlock()
            self._one.release()

    def _step(self, chosen: Settings) -> Result:
        now, current = self._clock(), self._record["current"]
        if current is not None and not self._lock():
            return Result("elsewhere")                      # left by an earlier run, and somebody's turn runs
        if current is not None and current["state"] in ("started", "ended"):
            # OF AN EARLIER RUN: within one, `_ask` leaves neither behind.
            self._end(current.get("end") or self._op("budget.settle", request_id=current["request_id"]))
            current = self._record["current"]
        if not chosen.on:
            if current is not None:                         # switched off with a turn reserved
                return self._release(current)
            return Result("off")
        if self._stop.is_set():
            return Result("idle")
        if self.halted is not None:
            return self._release(current) if current is not None else Result("halted")
        if current is None:
            self._inherited = False                         # what an earlier run left is ended
        if not self._swept and self._lock():
            self._sweep(chosen)
            current = self._record["current"]
        if current is not None and self._inherited:
            return Result("waiting")                        # not known to be ours still
        if current is None:
            if now < self._not_before:
                return Result("waiting")
            with self._guard:
                waits = self.queue.cases
            if not waits:
                return Result("idle")
            # BEFORE anything is reserved or marked: neither is the findings' fault.
            own = self._own_tokens(chosen)
            if own is None or room(prompt, chosen.input_tokens, own) <= 0:
                self._not_before = now + AGAIN
                return Result("no_cli" if own is None else "no_room")
            made = self._batch(waits, "rq_0", chosen)
            if made.turn is None:
                return self._too_large(made)
            if not self._lock():
                return Result("elsewhere")
            current = self._reserve(chosen, "review.finding")
            if isinstance(current, Result):
                return current
        if current["state"] == "reserving":
            current = self._granted(current)
            if isinstance(current, Result):
                return current
        asked_at = current.get("asked_at")
        if type(asked_at) not in (int, float) or not 0 <= self._clock() - asked_at < START_WITHIN:
            return self._release(current)
        with self._guard:
            waits = self.queue.cases
        made = Batch() if self._own_tokens(chosen) is None else self._batch(waits, current["request_id"], chosen)
        if made.turn is None or self._stop.is_set():
            return self._release(current)                   # what it was for is over
        return self._ask(made, current, chosen)

    def _own_tokens(self, chosen: Settings) -> int | None:
        """The CLI's own prompt, asked of the reasoner: which CLI it is may change between turns."""
        own = getattr(self._reasoner(chosen), "own_tokens", None)
        return own() if own is not None else min(CLI_TOKENS.values())

    def _batch(self, waits: Iterable[Case], request_id: str, chosen: Settings) -> Batch:
        version = max((c.finding.evidence_revision for c in waits), default=0)
        return batch(waits, request_id, version, prompt=prompt, input_tokens=chosen.input_tokens,
                     output_tokens=chosen.output_tokens, own_tokens=self._own_tokens(chosen) or 0)

    def _too_large(self, made: Batch) -> Result:
        self._mark(made.never)
        with self._guard:
            self.queue.take(made.never)
        self._log("too_large", findings=len(made.never))
        return Result("too_large", cases=made.never)

    def _mark(self, cases: Iterable[Case], **changed: Any) -> bool:
        return self._keep(asked=[*self._record["asked"], *(list(c.key) for c in cases)][-REMEMBERED:], **changed)

    def _tell(self) -> None:
        """The budget is spent: the oldest finding that stops work goes to a person."""
        with self._guard:
            found = self.queue.blocker(self._clock())
            if found is None:
                return
            case, text = found
            # REMEMBERED FIRST: said twice after a crash is a nuisance, and at every
            # tick is what a full disk would make of it.
            if not self._keep(told=[*self._record["told"], list(case.key)][-REMEMBERED:]):
                return
            self.queue.was_told(case)
        self._say(text)

    # -- the turn ----------------------------------------------------------------------

    def _spent(self) -> None:
        self._tell()

    def _about_to_run(self) -> None:
        if self._stop.is_set():                             # `stop` came before there was one to end
            self.stop()

    def _ask(self, made: Batch, current: dict[str, Any], chosen: Settings) -> Result:
        if not self._mark(made.cases, current={**current, "state": "started"}):
            self._release(current)
            return Result("unwritten")
        outcome = self._run(made.turn, self._reasoner(chosen), current, chosen)
        if outcome.sent:
            with self._guard:
                self.queue.take(made.cases)
        else:                                               # nobody was asked: they keep their place
            keys = {c.key for c in made.cases}
            self._keep(asked=[k for k in self._record["asked"] if tuple(k) not in keys])
        if outcome.status in (AUTH, REFUSED, UNAVAILABLE):
            self._not_before = self._clock() + (AGAIN_AUTH if outcome.status == AUTH else
                                                AGAIN_RATE if outcome.detail == "rate_limit" else AGAIN)
        used = outcome.usage if isinstance(outcome.usage, dict) else {}
        judged = self._judge(outcome.actions, made.cases) if outcome.ok else ()
        self._log("asked", status=outcome.status, findings=len(made.cases), seconds=round(outcome.wall, 1),
                  **{k: int(v) for k, v in used.items() if k in ("input", "output")}, usage_known=bool(used),
                  actions=[{"kind": a["kind"], "code": code} for a, code in judged])
        if (stop := self.halted) is not None:
            self._say(f"reasoning turns are stopped: one took {stop.get('input', 'more')} input tokens and its cap is "
                      f"{stop.get('cap', 'lower')} · collab reasoning")
        return Result("asked", outcome.status, judged, made.cases)

    def _judge(self, actions: Iterable[dict[str, Any]], cases: tuple[Case, ...]) -> tuple[tuple[dict[str, Any], str], ...]:
        from .hub_client import HubError
        actions = tuple(actions)
        if not actions:
            return ()
        try:
            with self._hub() as hub:
                after = self._state(hub, cases)
        except HubError:
            return tuple((a, "state_unread") for a in actions)      # not known to stand is not standing
        return tuple((a, revalidate(a, cases, after)) for a in actions)


__all__ = ["FILE", "TurnRunner", "read_state"]
