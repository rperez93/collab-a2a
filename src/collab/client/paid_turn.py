"""One turn that is paid for: reserved, asked, settled – once, whatever dies when (R3.7).

What the review's turns (`turn_runner`) and a person's question (`explain`) have in
common, and the only code that may call a reasoner. OFF unless `orchestration_reasoner` is
switched on. That is a setting and not a guard: any program running as you can switch it
on, and what it can spend then is bounded by the session's reasoning turns an hour, and by
the most that this machine lets its account spend, whatever the session says
(`machine_budget`): asked before the hub is, and again as the turn starts.

WHAT IS ON DISK, a file for each of the two, is what a restart must know, and it is
written before the thing it speaks of: a reservation asked for, a turn started, how it
ended. A turn that was started and has no end is settled with no figures, which the hub
charges in full.

ONE AT A TIME ON THE MACHINE. A lock is held from the reservation to its settlement, by
whichever of the two it is, so that they never both hold a reservation. It is the
system's own (`flock`): a process that dies lets go of it, and what it left behind is
then settled by the next that takes it.

STOPPED BY ITS OWN MISTAKE. A turn that took more input than its cap shows that the
allowance for the CLI is wrong (`turn.CLI_TOKENS`), and every later one would be over it
too. No other runs, of either kind, until a person has seen it (`collab reasoning
resume`). THE STOP IS A FILE OF ITS OWN, and its being there is the stop: it is looked
for before every turn, the command takes it away, and neither ever writes what the other
keeps. One that cannot be read is still a stop.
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
from typing import Any, Callable, Mapping

from .. import logcap
from ..orchestration_schema import TURN_INPUT_TOKENS, TURN_OUTPUT_TOKENS, Invalid, new_op_id, validate
from . import operations
from .machine_budget import FILE as HOUR, INPUT_TOKENS, OUTPUT_TOKENS, Hour
from .reasoner import UNAVAILABLE, Outcome, Reasoner, Turn
from .turn import Case, over_cap
from ..private_dirs import open_a_person_named, private_folder, private_text

STOPPED = "turns-stopped.json"
LOCK = "reasoning-turn.lock"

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


def _write(path: Path, found: Mapping[str, Any]) -> bool:
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{os.urandom(4).hex()}.tmp")
    try:
        private_text(tmp, json.dumps(found))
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
    hour_input: int = INPUT_TOKENS                          # the machine's own, for all its turns together
    hour_output: int = OUTPUT_TOKENS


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

    def an_hour(name: str, otherwise: int) -> int:
        found = of(name, otherwise)
        return max(0, found) if type(found) is int else otherwise   # 0 is none at all, and not «as shipped»
    return Settings(of("orchestration_reasoner", "off") == "cli", str(of("orchestration_model", "") or ""),
                    tokens("orchestration_turn_input_tokens", TURN_INPUT_TOKENS),
                    tokens("orchestration_turn_output_tokens", TURN_OUTPUT_TOKENS), str(of("orchestration_account", "") or ""),
                    an_hour("orchestration_hour_input_tokens", INPUT_TOKENS), an_hour("orchestration_hour_output_tokens", OUTPUT_TOKENS))


@dataclass(frozen=True)
class Result:
    """What a step did. `did` is one of: off, busy, idle, halted, waiting, elsewhere, no_cli, no_room,
    spent, refused, unwritten, released, too_large, asked, handed."""

    did: str
    status: str = ""                                        # of the reasoner's outcome, with `asked`
    actions: tuple[tuple[dict[str, Any], str], ...] = ()    # each with its code (`turn.CODES`, or `state_unread`)
    cases: tuple[Case, ...] = field(default=(), repr=False)


def lock_path() -> Path:
    from ..config import state_root
    return state_root() / LOCK


class Paid:
    """The record of one kind of turn, and the steps that cost something."""

    FILE = ""

    def __init__(self, profile: Any, *, hub: Callable[[], Any], clock: Callable[[], float] = time.time,
                 lock: Path | None = None) -> None:
        self.profile, self.path = profile, Path(profile.dir) / self.FILE
        self._hub, self._clock, self._lock_at, self._locked = hub, clock, lock, None
        self._writing = threading.RLock()                   # the record: two threads may write it
        self._unsaved: dict[str, Any] | None = None         # a stop the disk did not take
        self._running: Reasoner | None = None
        self._record = self._load()
        self._inherited = self._record["current"] is not None
        self._not_before, self._swept = 0.0, False

    # -- one at a time -----------------------------------------------------------------

    def _lock(self) -> bool:
        """Take the machine's one turn, if nobody has it."""
        if self._locked is not None:
            return True
        try:
            import fcntl
        except ImportError:                                 # no lock, no turn: the CLIs need POSIX as it is
            return False
        path = self._lock_at or lock_path()
        try:
            private_folder(path.parent)
            held = open_a_person_named(path, "a")
        except OSError:
            return False
        try:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            held.close()
            return False
        self._locked = held
        return True

    def _unlock(self) -> None:
        """Let go of it, once no reservation of ours is open."""
        if self._locked is not None and self._record["current"] is None:
            self._locked.close()
            self._locked = None

    # -- the record --------------------------------------------------------------------

    def _load(self) -> dict[str, Any]:
        found: Any = {}
        # One that cannot be read is an empty one: a turn it spoke of is still open at
        # the hub, and `_sweep` settles it as unknown.
        with contextlib.suppress(OSError, ValueError, RecursionError):
            with self.path.open("rb") as fh:
                found = json.loads(fh.read(1024 * 1024))
        found = found if isinstance(found, dict) else {}
        current = found.get("current")
        if not (isinstance(current, dict) and isinstance(current.get("request_id"), str)
                and current.get("state") in ("reserving", "reserved", "started", "ended")):
            current = None
        return {**self._loaded(found), "current": current}

    def _loaded(self, found: Mapping[str, Any]) -> dict[str, Any]:
        """The rest of the record, each part held to its shape."""
        return {}

    def _keep(self, **changed: Any) -> bool:
        """Write the record with these changes, and only then hold them to be so."""
        with self._writing:
            record = {**self._record, **changed}
            if not _write(self.path, record):
                return False
            self._record = record
            return True

    @property
    def halted(self) -> dict[str, Any] | None:
        """The stop on disk, asked each time: a person may have taken it away meanwhile."""
        if self._unsaved is not None and _write(self.path.with_name(STOPPED), self._unsaved):
            self._unsaved = None
        return self._unsaved if self._unsaved is not None else stopped(self.path.parent)

    # -- the budget --------------------------------------------------------------------

    def _hour(self, chosen: Settings) -> Hour:
        """This machine's own, beside its lock. For whoever holds that."""
        return Hour((self._lock_at or lock_path()).with_name(HOUR), (chosen.hour_input, chosen.hour_output))

    @staticmethod
    def _at_most(chosen: Settings) -> tuple[int, int]:
        """What one turn can use: of output, what it is held to and not what it is asked for."""
        from .cli_reasoner import OUTPUT_CEILING
        return chosen.input_tokens, max(chosen.output_tokens, OUTPUT_CEILING)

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

    def _reserve(self, chosen: Settings, reason: str) -> dict[str, Any] | Result:
        # THE FULL CAPS, always: what the CLI adds is not known, and what is left over is
        # given back when the turn is settled.
        if not self._hour(chosen).has_room(self._at_most(chosen), self._clock()):
            self._not_before = self._clock() + AGAIN
            self._log("not_reserved", code="machine_hour_spent")
            self._spent()
            return Result("spent")
        request_id = f"rq_{uuid.uuid4().hex}"
        op = self._op("budget.reserve", request_id=request_id, reason=reason, input_tokens=chosen.input_tokens,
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
            self._spent()
            return Result("spent")
        return Result("refused", status=code)

    def _spent(self) -> None:
        """The hub, or this machine, has no turn left this hour."""

    def _release(self, current: dict[str, Any]) -> Result:
        self._end(self._op("budget.release", request_id=current["request_id"]))
        return Result("released")

    def _end(self, op: dict[str, Any]) -> None:
        """Settle or release, once: the operation is written down with its id before it
        is queued, so a crash between the two queues the same one again.

        AND HERE THE TURN'S RECORD IS WRITTEN (`turn_trace`), for one that somebody else's death left open too: it is the
        one place that every turn comes by, once, whoever asked it."""
        was, came_to = self._record["current"] or {}, self._came_to
        self._came_to = None
        current = {**was, "state": "ended", "end": op}
        self._keep(current=current)
        if was.get("state") == "started" and op["kind"] == "budget.settle":
            from .turn_trace import paid
            paid(self.profile, str(was.get("op_id") or ""), came_to)
        try:
            self._send(op)
        except operations.Backpressure:
            return                                          # «ended» stays, and the next tick queues it
        self._keep(current=None)

    def _clear_up(self) -> None:
        """End what is open: of a run that died, or of this one when the hub did not answer. For
        whoever asks and does not come back to a reservation later (`explain`, `refine`).

        IT IS NOT WAITED FOR, so a reservation not yet answered is withdrawn here before it is
        sent again, and given back in case it had been recorded."""
        current = self._record["current"]
        if current is None:
            return
        if current["state"] == "reserving":
            box = operations.Outbox(self.profile.dir)
            if (box.get(current.get("op_id") or "") or {}).get("state") == "queued":
                box.settle(current["op_id"], "expired", {"code": "withdrawn", "detail": "it was not waited for"})
        kind = "budget.settle" if current["state"] == "started" else "budget.release"
        self._end(current.get("end") or self._op(kind, request_id=current["request_id"]))

    def _sweep(self, chosen: Settings) -> None:
        """Once in this process, WITH THE LOCK: a reservation the hub holds open for us and that
        we know nothing of was made by a run that is dead, since a living one has the lock. Its
        turn may have been asked.

        And one that we inherited is ours only while the hub holds it: whoever had the lock in
        between has settled it, and a turn run on it would be one that nobody pays for."""
        from .hub_client import HubError
        current = self._record["current"]
        mine = (current or {}).get("request_id")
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
        if self._inherited and current is not None and current["state"] == "reserved" and mine not in {
                row.get("request_id") for row in held if isinstance(row, dict)}:
            self._keep(current=None)
        self._inherited = False

    # -- the turn ----------------------------------------------------------------------

    #: How the turn that is about to be settled ended; None where nobody saw it.
    _came_to: Outcome | None = None

    def _run(self, turn: Turn, reasoner: Reasoner, current: dict[str, Any], chosen: Settings) -> Outcome:
        """Ask it and end its reservation. The record already says «started»."""
        hour, request_id = self._hour(chosen), current["request_id"]
        # AGAIN HERE: a reservation that outlived its run may have waited while others used the hour.
        if hour.begin(request_id, self._at_most(chosen), self._clock()):
            self._running = reasoner
            self._about_to_run()
            try:
                outcome = self._came_to = reasoner.run(turn)
            finally:
                self._running = None
        else:
            outcome = Outcome(UNAVAILABLE, detail="this machine's hour is spent, or could not be written down", sent=False)
        used = outcome.usage if isinstance(outcome.usage, Mapping) else {}
        hour.end(request_id, self._clock(), sent=outcome.sent, used={
            k: int(used[k]) for k in ("input", "output") if type(used.get(k)) in (int, float) and used[k] >= 0})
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
        return outcome

    def _about_to_run(self) -> None:
        """The reasoner can be reached from now on."""

    def _log(self, did: str, **said: Any) -> None:
        """One line in `worker.log`, which its readers count as an event of another kind."""
        logcap.append_line(Path(self.profile.dir) / "worker.log", json.dumps({
            "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self._clock())), "event": "reasoning", "did": did, **said}))


__all__ = ["LOCK", "Paid", "Result", "STOPPED", "Settings", "lock_path", "resume", "settings", "stopped"]
