"""`collab ask --explain`: a person's question about the record, put into sentences by a model (M5.2).

ONLY WHEN ASKED FOR, and meant for a person at their own terminal (`memory_cli.a_person` says how far
that is checked). Plain `collab ask` calls no model.

THE ROWS ARE THE ANSWER; the sentences are a reading of them. What the model gets is the
question and the rows that `collab ask` had already chosen and shows below the sentences:
what this participant may read, at that moment, and nothing else. Every row it cites must
be one that it was sent, or its answer is thrown away. It has no tools, and nothing it
says is done.

WHERE THE WORDS GO. The question and the rows go to the asker's own provider, with those
of a private room the asker is in. The answer goes to the asker's screen. None of it goes
to the session, to a log or to a cache, and the question is not kept: `worker.log` has
the status and the figures, `turns-question.json` a reservation's id and when questions
were asked.

IT MOVES NO READ POSITION. What it does write is what paying for a turn takes
(`paid_turn`): two budget operations in the outbox, that small file, one line of the log.

AT MOST HALF THE HOUR'S TURNS, so that questions leave some for the review's. A COURTESY
OF THIS CLIENT and no limit of the session: the hub's ledger does not tell one kind of
turn from another, so it is counted here, for this participant on this machine.
"""
from __future__ import annotations

import contextlib
import signal
import time
from dataclasses import dataclass
from typing import Any, Callable, Iterator, Mapping, Sequence

from . import operations
from .cli_reasoner import CliReasoner, no_room, prompt
from .paid_turn import Paid, Result, Settings, settings
from .reasoner import CUT, QUESTION, Reasoner
from .turn import CLI_TOKENS, question

HOUR = 3600.0

#: Why there are no sentences, in one line each. CLOSED.
WHY = {
    "off": "no model is asked: `orchestration_reasoner` is off on this machine",
    "stopped": "no model is asked: reasoning turns are stopped – `collab reasoning` says why",
    "elsewhere": "no model is asked: another reasoning turn is running on this machine; try again in a minute",
    "no_cli": "no model is asked: this participant's CLI cannot be used for it",
    "no_room": "no model is asked",
    "no_rows": "there is nothing to explain",
    "too_large": "no model is asked: not one row fits beside the question",
    "away": "no model is asked: the hub did not answer about the budget",
    "spent": "no model is asked: this hour's budget for reasoning turns is spent",
    "half": "no model is asked: questions have had their half of this hour's reasoning turns",
    "refused": "no model is asked: the hub refused the turn",
    "unwritten": "no model is asked: the turn could not be written down on this machine",
    "failed": "the model gave no answer that can be used; the turn was paid for",
    "cites": "the model's answer was thrown away: it cites a row it was not given",
}


@dataclass(frozen=True)
class Explained:
    text: str = ""                                          # words of a model: to be cleaned before it is shown
    cites: tuple[int, ...] = ()
    sent: tuple[int, ...] = ()                              # the seqs of the rows it was given
    why: str = ""                                           # one of WHY, where there is no text
    detail: str = ""

    def reason(self) -> str:
        return WHY[self.why] + (f": {self.detail}" if self.detail else "") if self.why else ""


@contextlib.contextmanager
def ends_with_its_asker() -> Iterator[None]:
    """A closed terminal (SIGHUP) or a SIGTERM ends the question as Ctrl-C does.

    THE PROGRAM THAT IS PAID runs in a session of its own, so no signal to the asker reaches it, and
    its deadline is kept by the asker: gone at once, it left the program running with neither. Handed
    on as SIGINT, for that way out ends the program's group and settles its turn. Then this process
    dies of the signal it was sent. Nothing helps against SIGKILL."""
    got: list[int] = []
    held: dict[int, Any] = {}

    def end(number: int, frame: Any) -> None:
        got.append(number)
        # A PROCESS THAT A SCRIPT STARTED WITH «&» IGNORES SIGINT, and what is handed on so was lost: neither SIGTERM nor a
        # closed terminal ended the asker, and the paid program ran to its deadline. Only from here on, for Ctrl-C meant
        # for the others at that terminal is still not for it.
        if signal.getsignal(signal.SIGINT) is signal.SIG_IGN:
            held[signal.SIGINT] = signal.signal(signal.SIGINT, signal.default_int_handler)
        signal.raise_signal(signal.SIGINT)
    try:
        for name in ("SIGHUP", "SIGTERM"):
            number = getattr(signal, name, None)
            # ONE THAT IS IGNORED STAYS SO: under `nohup` the asker lives on, and holds the deadline.
            if number is not None and signal.getsignal(number) is signal.SIG_DFL:
                held[number] = signal.signal(number, end)
    except ValueError:                                      # not the main thread: nobody's terminal
        pass
    try:
        yield
    finally:
        for number, before in list(held.items()):
            signal.signal(number, before)
        if got:
            signal.raise_signal(got[0])


class Asking(Paid):
    FILE = "turns-question.json"

    def __init__(self, profile: Any, *, hub: Callable[[], Any], reasoner: Callable[[Settings], Reasoner] | None = None,
                 read: Callable[[], Settings] = settings, **kw: Any) -> None:
        super().__init__(profile, hub=hub, **kw)
        self._read = read
        self._reasoner = reasoner or (lambda chosen: CliReasoner(profile.dir, chosen.model))

    def _loaded(self, found: Mapping[str, Any]) -> dict[str, Any]:
        times = found.get("asked_at")
        return {"asked_at": [t for t in times if type(t) in (int, float)][-256:] if isinstance(times, list) else []}

    def ask(self, asked: str, rows: Sequence[tuple[int, str]]) -> Explained:
        chosen = self._read()
        if not chosen.on:
            return Explained(why="off")
        if not rows:
            return Explained(why="no_rows")
        if self.halted is not None:
            return Explained(why="stopped")
        if not self._lock():
            return Explained(why="elsewhere")
        try:
            return self._asked(asked, rows, chosen)
        finally:
            self._unlock()

    def _asked(self, asked: str, rows: Sequence[tuple[int, str]], chosen: Settings) -> Explained:
        self._clear_up()
        self._sweep(chosen)
        if not self._swept or self._record["current"] is not None:
            return Explained(why="away")
        reasoner = self._reasoner(chosen)
        own = getattr(reasoner, "own_tokens", lambda: min(CLI_TOKENS.values()))()
        if own is None:
            return Explained(why="no_cli", detail=reasoner.cli()[1])
        if full := no_room(reasoner.cli()[0] if hasattr(reasoner, "cli") else "", chosen.input_tokens):
            return Explained(why="no_room", detail=full)
        shape = {"prompt": prompt, "input_tokens": chosen.input_tokens, "output_tokens": chosen.output_tokens, "own_tokens": own}
        if question(asked, rows, "rq_0", **shape)[0] is None:
            return Explained(why="too_large")
        now = self._clock()
        lately = [t for t in self._record["asked_at"] if 0 <= now - t < HOUR]
        turns = self._turns(chosen)
        if turns is None:
            return Explained(why="away")
        if len(lately) >= turns // 2:
            return Explained(why="half")
        current = self._reserve(chosen, QUESTION)
        if not isinstance(current, Result):
            current = self._granted(current)
        if isinstance(current, Result):
            self._clear_up()
            return Explained(why={"waiting": "away", "spent": "spent", "unwritten": "unwritten"}.get(current.did, "refused"),
                             detail=current.status)
        if not self._keep(current={**current, "state": "started"}, asked_at=[*lately, now]):
            self._release(current)
            return Explained(why="unwritten")
        turn, sent = question(asked, rows, current["request_id"], **shape)
        try:
            outcome = self._run(turn, reasoner, current, chosen)
        except KeyboardInterrupt:                           # the person has had enough; it may have been paid for
            self._end(self._op("budget.settle", request_id=current["request_id"]))
            raise
        used = outcome.usage if isinstance(outcome.usage, dict) else {}
        said = outcome.answer if outcome.ok else None
        good = said is not None and set(said["cites"]) <= set(sent)
        self._log("question", status=outcome.status if said is None or good else "cites", rows=len(sent),
                  seconds=round(outcome.wall, 1), **{k: int(v) for k, v in used.items() if k in ("input", "output")},
                  usage_known=bool(used), actions=[])
        if said is None:
            return Explained(sent=sent, why="failed", detail=outcome.detail if outcome.status == CUT else outcome.status)
        if not good:
            return Explained(sent=sent, why="cites")
        return Explained(said["text"], tuple(sorted(set(said["cites"]))), sent)

    def _turns(self, chosen: Settings) -> int | None:
        """The session's turns an hour, as the hub says; None where it does not."""
        from .hub_client import HubError
        try:
            with self._hub() as hub:
                found = (hub.budget(chosen.account).get("limits") or {}).get("turns")
        except HubError:
            return None
        return found if type(found) is int else None


__all__ = ["Asking", "Explained", "WHY", "ends_with_its_asker"]
