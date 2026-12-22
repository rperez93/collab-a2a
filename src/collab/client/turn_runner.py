"""One reasoning turn at a time: reserved, asked, settled, judged (R3.7, the client half).

OFF unless the owner sets `orchestration_reasoner`; off, this starts no program,
reserves nothing and keeps nothing. On, `offer` takes the findings of a review pass
that are worth a turn, and each `tick` takes the one step that is due:

    preflight → reserve → «started» on disk → ask → settle or release → read the state
    again → judge each action → hand them back

NOTHING IS DONE WITH AN ACTION. They are returned with a code each, and the log has
their kinds and codes, the status and the figures – never a reason or a text.

WHAT IS ON DISK (`turns.json`) is what a restart must know, and it is written before
the thing it speaks of: a reservation asked for, a turn started, how it ended. So a
crash can lose a turn that was paid for, and can never ask one twice: a finding is
marked as asked together with «started». A turn that was started and has no end is
settled with no figures, which the hub charges in full.

DISCONNECTED, only a turn already reserved may run, within the hub's ten minutes; the
settlement then waits in the outbox like any operation.

STOPPED BY ITS OWN MISTAKE. A turn that took more input than its cap shows that the
preflight's figure for the CLI is wrong (`turn.CLI_TOKENS`), and every later one
would be over it too. No other turn runs until a person has seen it (`collab
reasoning resume`). THE STOP IS A FILE OF ITS OWN, and its being there is the stop:
this looks for it at every tick, the command takes it away, and neither ever writes
what the other keeps. One that cannot be read is still a stop.

ON A THREAD: a tick may take the turn's whole deadline. `offer` may be called from
another; `stop` ends the turn that runs.
"""
from __future__ import annotations

import contextlib
import json
import os
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

from .. import logcap
from ..orchestration_schema import TURN_INPUT_TOKENS, TURN_OUTPUT_TOKENS, Invalid, new_op_id, validate
from . import operations
from .cli_reasoner import CliReasoner, prompt
from .followup import Person
from .reasoner import AUTH, REFUSED, UNAVAILABLE, Reasoner
from .turn import CLI_TOKENS, Batch, Case, Queue, State, batch, over_cap, revalidate, room

FILE = "turns.json"
STOPPED = "turns-stopped.json"

#: Before a budget that was spent, or a CLI that could not be used, is tried again. The
#: hub knows to the second when there is room, but its refusal reaches us as a code.
AGAIN = 300.0
#: The same after a login that has ended or a rate limit: what the worker waits.
AGAIN_AUTH, AGAIN_RATE = 3600.0, 900.0

#: How long a granted turn may wait to start: the hub's `START_WITHIN_SECONDS`. Counted
#: here from when we ASKED, on this machine's clock, which is never later than the grant.
#: The hub also gives the moment, on its own clock: held against ours, a machine ten
#: minutes fast gave every reservation back unused.
START_WITHIN = 600.0

#: Findings remembered as asked, and as told: more than one pass can raise twice over.
REMEMBERED = 256


def _write(path: Path, found: Mapping[str, Any]) -> bool:
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{os.urandom(4).hex()}.tmp")
    try:
        tmp.write_text(json.dumps(found))
        os.replace(tmp, path)
        return True
    except OSError:
        return False
    finally:
        with contextlib.suppress(OSError):
            tmp.unlink()


def stopped(directory: Path | str) -> dict[str, Any] | None:
    """Why no turn runs – when, and the figures of the turn that did it – or None."""
    try:
        with (Path(directory) / STOPPED).open("rb") as fh:
            found = json.loads(fh.read(4096))
    except FileNotFoundError:
        return None
    except (OSError, ValueError, RecursionError):
        return {}
    return found if isinstance(found, dict) else {}


def resume(directory: Path | str, seen: Mapping[str, Any]) -> bool:
    """Take the stop away, if it is still the one whose figures were `seen`."""
    if stopped(directory) != seen:
        return False
    try:
        (Path(directory) / STOPPED).unlink()
        return True
    except OSError:
        return False


@dataclass(frozen=True)
class Settings:
    on: bool = False
    model: str = ""
    input_tokens: int = TURN_INPUT_TOKENS
    output_tokens: int = TURN_OUTPUT_TOKENS
    account: str = ""


def settings() -> Settings:
    """As they are now. A build whose registry has none of them is off."""
    from ..runtime_settings import get

    def of(name: str, otherwise: Any) -> Any:
        try:
            return get(name)
        except KeyError:
            return otherwise

    def tokens(name: str, most: int) -> int:
        found = of(name, most)
        return min(found, most) if type(found) is int and found > 0 else most
    return Settings(of("orchestration_reasoner", "off") == "cli", str(of("orchestration_model", "") or ""),
                    tokens("orchestration_turn_input_tokens", TURN_INPUT_TOKENS),
                    tokens("orchestration_turn_output_tokens", TURN_OUTPUT_TOKENS), str(of("orchestration_account", "") or ""))


@dataclass(frozen=True)
class Result:
    """What a tick did. `did` is one of: off, busy, idle, halted, waiting, no_cli, no_room, spent,
    refused, unwritten, released, too_large, asked."""

    did: str
    status: str = ""                                        # of the reasoner's outcome, with `asked`
    actions: tuple[tuple[dict[str, Any], str], ...] = ()    # each with its code (`turn.CODES`, or `state_unread`)
    cases: tuple[Case, ...] = field(default=(), repr=False)


def read_state(hub: Any, cases: Iterable[Case]) -> State:
    """What the cases rest on, asked of the hub now. A goal that is refused is gone."""
    from .hub_client import OpRefused
    from .review_wiring import _present
    goals = {}
    for goal_id in dict.fromkeys(c.finding.subject for c in cases):
        try:
            goals[goal_id] = hub.goal(goal_id)
        except OpRefused:
            continue
    snapshot = hub.bounded_snapshot()
    return State(goals, {t["id"]: t for t in snapshot.get("tasks") or [] if isinstance(t, dict) and isinstance(t.get("id"), str)},
                 {p["id"]: Person(_present(p)) for p in snapshot.get("participants") or []
                  if isinstance(p, dict) and isinstance(p.get("id"), str)})


class TurnRunner:
    """`hub()` gives a `HubClient` as a context; `say(text)` puts a line to this machine's person."""

    def __init__(self, profile: Any, *, hub: Callable[[], Any], say: Callable[[str], None],
                 reasoner: Callable[[Settings], Reasoner] | None = None,
                 read: Callable[[], Settings] = settings, clock: Callable[[], float] = time.time,
                 state: Callable[[Any, Iterable[Case]], State] = read_state) -> None:
        self.profile, self.path = profile, Path(profile.dir) / FILE
        self._hub, self._say, self._read, self._clock, self._state = hub, say, read, clock, state
        self._reasoner = reasoner or (lambda chosen: CliReasoner(profile.dir, chosen.model))
        self._running: Reasoner | None = None
        self._stop = threading.Event()
        # One tick; the queue; the record, which `offer` and a tick may both write.
        self._one, self._guard, self._writing = threading.Lock(), threading.Lock(), threading.RLock()
        self._unsaved: dict[str, Any] | None = None         # a stop the disk did not take
        self._record = self._load()
        self.queue = Queue(tuple(k) for k in self._record["told"])
        self._not_before, self._swept = 0.0, False

    # -- the record --------------------------------------------------------------------

    def _load(self) -> dict[str, Any]:
        found: Any = {}
        # One that cannot be read is an empty one: a turn it spoke of is still open at
        # the hub, and `_sweep` settles it as unknown.
        with contextlib.suppress(OSError, ValueError, RecursionError):
            with self.path.open("rb") as fh:
                found = json.loads(fh.read(1024 * 1024))
        found = found if isinstance(found, dict) else {}

        def keys(name: str) -> list[list[Any]]:
            return [k for k in found.get(name) or [] if isinstance(k, list) and len(k) == 3 and type(k[2]) is int
                    and isinstance(k[0], str) and isinstance(k[1], str)][-REMEMBERED:] if isinstance(found.get(name), list) else []
        current = found.get("current")
        if not (isinstance(current, dict) and isinstance(current.get("request_id"), str)
                and current.get("state") in ("reserving", "reserved", "started", "ended")):
            current = None
        return {"current": current, "asked": keys("asked"), "told": keys("told"), "waiting": []}

    def _keep(self, **changed: Any) -> bool:
        """Write the record with these changes, and only then hold them to be so."""
        with self._writing:
            record = {**self._record, **changed}
            if not _write(self.path, record):
                return False
            self._record = record
            return True

    def _show_waiting(self) -> None:
        """What waits, for `collab reasoning`: written when it changed, read back by nothing here."""
        with self._guard:
            waits = [[*c.key, c.since] for c in self.queue.cases]
        if waits != self._record["waiting"]:
            self._keep(waiting=waits)

    @property
    def halted(self) -> dict[str, Any] | None:
        """The stop on disk, asked each time: a person may have taken it away meanwhile."""
        if self._unsaved is not None and _write(self.path.with_name(STOPPED), self._unsaved):
            self._unsaved = None
        return self._unsaved if self._unsaved is not None else stopped(self.path.parent)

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
            self._one.release()

    def _step(self, chosen: Settings) -> Result:
        now, current = self._clock(), self._record["current"]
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
        if not self._swept:
            self._sweep(chosen)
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
            current = self._reserve(chosen)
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

    # -- the budget --------------------------------------------------------------------

    def _op(self, kind: str, **body: Any) -> dict[str, Any]:
        """Without a policy revision: what was used is used under any policy."""
        return validate({"op_id": new_op_id(), "kind": kind, "session": self.profile.session_id, "body": body})

    def _send(self, op: dict[str, Any]) -> dict[str, Any]:
        """On disk first, then this one attempt; the daemon sends it again."""
        from .hub_client import HubError
        box = operations.Outbox(self.profile.dir)
        box.enqueue(op)
        try:
            with self._hub() as hub:
                return operations.send(box, op["op_id"], hub)
        except HubError as exc:                             # no client could be made
            box.unanswered(op["op_id"], may_be_recorded=False)
            return {"state": "queued", "error": type(exc).__name__}

    def _reserve(self, chosen: Settings) -> dict[str, Any] | Result:
        # THE FULL CAPS, always: what the CLI adds is not known, and what is left over is
        # given back when the turn is settled.
        request_id = f"rq_{uuid.uuid4().hex}"
        op = self._op("budget.reserve", request_id=request_id, reason="review.finding", input_tokens=chosen.input_tokens,
                      output_tokens=chosen.output_tokens, **({"account": chosen.account} if chosen.account else {}))
        current = {"request_id": request_id, "state": "reserving", "op_id": op["op_id"], "asked_at": self._clock()}
        if not self._keep(current=current):
            return Result("unwritten")
        try:
            self._send(op)
        except operations.Backpressure:
            self._keep(current=None)
            self._not_before = self._clock() + AGAIN
            return Result("waiting")
        return current

    def _granted(self, current: dict[str, Any]) -> dict[str, Any] | Result:
        """What became of the reservation we asked for: the row of it in the outbox."""
        row = operations.Outbox(self.profile.dir).get(current.get("op_id") or "")
        if row is None:                                     # written down here and never queued
            self._keep(current=None)
            return Result("waiting")
        if row["state"] == "queued":
            return Result("waiting")                        # DISCONNECTED: no turn without a yes
        answer = row.get("answer") or {}
        if row["state"] == "recorded":
            held = {**current, "state": "reserved"}
            return held if self._keep(current=held) else Result("unwritten")
        if row["state"] == "expired":
            # It may have been recorded with the answer lost: given back in case it was.
            return self._release(current)
        self._keep(current=None)
        self._not_before = self._clock() + AGAIN
        code = str(answer.get("code") or "refused")
        self._log("not_reserved", code=code)
        if code == "budget_exhausted":
            self._tell()
            return Result("spent")
        return Result("refused", status=code)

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

    def _release(self, current: dict[str, Any]) -> Result:
        self._end(self._op("budget.release", request_id=current["request_id"]))
        return Result("released")

    def _end(self, op: dict[str, Any]) -> None:
        """Settle or release, once: the operation is written down with its id before it
        is queued, so a crash between the two queues the same one again."""
        current = {**(self._record["current"] or {}), "state": "ended", "end": op}
        self._keep(current=current)
        try:
            self._send(op)
        except operations.Backpressure:
            return                                          # «ended» stays, and the next tick queues it
        self._keep(current=None)

    def _sweep(self, chosen: Settings) -> None:
        """Once in this process: a reservation the hub holds open for us and that we know
        nothing of was made by a run whose record is lost. Its turn may have been asked."""
        from .hub_client import HubError
        mine = (self._record["current"] or {}).get("request_id")
        try:
            with self._hub() as hub:
                held = hub.budget(chosen.account)["open"]
        except HubError:
            return                                          # asked again at the next tick
        for row in held:
            if isinstance(row, dict) and isinstance(row.get("request_id"), str) and row["request_id"] != mine:
                with contextlib.suppress(Invalid, operations.Backpressure):
                    self._send(self._op("budget.settle", request_id=row["request_id"]))
        self._swept = True

    # -- the turn ----------------------------------------------------------------------

    def _ask(self, made: Batch, current: dict[str, Any], chosen: Settings) -> Result:
        if not self._mark(made.cases, current={**current, "state": "started"}):
            self._release(current)
            return Result("unwritten")
        self._running = self._reasoner(chosen)
        if self._stop.is_set():                             # `stop` came before there was one to end
            self.stop()
        try:
            outcome = self._running.run(made.turn)
        finally:
            self._running = None
        used = outcome.usage if isinstance(outcome.usage, Mapping) else {}
        if not outcome.sent:
            end = self._op("budget.release", request_id=current["request_id"])
        else:
            end = self._op("budget.settle", request_id=current["request_id"], **{
                f"{k}_tokens": int(used[k]) for k in ("input", "output") if type(used.get(k)) in (int, float) and used[k] >= 0})
        if over_cap(outcome, chosen.input_tokens):
            # BEFORE the end is sent, and held here if the disk will not take it.
            self._unsaved = {"at": self._clock(), "input": int(used["input"]), "cap": chosen.input_tokens}
            _ = self.halted                                 # writes it
        self._end(end)
        if outcome.sent:
            with self._guard:
                self.queue.take(made.cases)
        else:                                               # nobody was asked: they keep their place
            keys = {c.key for c in made.cases}
            self._keep(asked=[k for k in self._record["asked"] if tuple(k) not in keys])
        if outcome.status in (AUTH, REFUSED, UNAVAILABLE):
            self._not_before = self._clock() + (AGAIN_AUTH if outcome.status == AUTH else
                                                AGAIN_RATE if outcome.detail == "rate_limit" else AGAIN)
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

    def _log(self, did: str, **said: Any) -> None:
        """One line in `worker.log`, which its readers count as an event of another kind."""
        logcap.append_line(Path(self.profile.dir) / "worker.log", json.dumps({
            "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self._clock())), "event": "reasoning", "did": did, **said}))


__all__ = ["FILE", "Result", "STOPPED", "Settings", "TurnRunner", "read_state", "resume", "settings", "stopped"]
