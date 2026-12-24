"""The review's reasoning turns, run by the daemon (R3.7). OFF unless the owner sets `orchestration_reasoner`; but for
the summary of a debate, which has a setting of its own (`summary_on`).

`turn_runner.TurnRunner` does the turns; this gives it what it needs and nothing more:

* THE CASES. Of a goal that the follow-up ladder has put to a person (`FollowUps.with_a_person`), and only
  where `turn.worth_a_turn` agrees: the goal as the hub has it now, who could take it, its holder's tasks.
  All of those that stand are offered after each pass, since what a pass no longer raises is over.
* THE SUMMARY of a debate that this daemon has put to somebody (`debate_summary`), looked for once a pass while one stands.
* A THREAD, one step at a time: a turn may take its whole deadline.
* A PLACE FOR WHAT IT SAYS to this machine's person: NEEDS YOU, and the log.

THE PERSON HAS BEEN TOLD ALREADY. A turn is asked beside that and never instead of it, and nothing is done
with its answer: it is judged, and its kinds and codes are in the log (`turn_runner`).

SWITCHED OFF, this module loads none of those a turn is made of (`turn_runner`, `cli_reasoner`, `reasoner`)
– unless an earlier run left a turn reserved, which is given back once. IT SAYS THAT OF ITSELF AND NOT OF
THE DAEMON: others in the same process load what starts programs, the conversation worker among them.
"""
from __future__ import annotations

import json
import logging
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any, Callable

logger = logging.getLogger(__name__)

#: How long a line of the runner's own (a spent budget, a stop) stays under NEEDS YOU. The
#: goals themselves have theirs from the follow-up, for as long as they stand.
SHOWN_FOR = 3600.0

FILE = "turns.json"                     # `turn_runner.FILE`, asked for without loading it
DEBATE_FILE = "turns-debate.json"       # `debate_summary.FILE`, the same


def _reserved(path: Path) -> bool:
    """Did an earlier run leave a turn open? Read here, so as to load nothing for a no."""
    try:
        found = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return False
    except (OSError, ValueError, RecursionError):
        return True                         # the runner knows what to make of it
    return isinstance(found, dict) and found.get("current") is not None


def summary_on() -> bool:
    """May this machine pay for a debate's summary? ONLY ITS OWN SETTINGS SAY SO (`orchestration_debate_summary`): it is
    this machine's CLI and account. What a session says can only forbid it, by its policy's reasoning turns an hour or
    the kinds it leaves out, and the hub then refuses the reservation.

    A SAID OFF WINS, whatever the default is: `orchestration_reasoner` set to off by somebody means no model, and so does
    COLLAB_NO_WORKER. Left alone, it says nothing about this."""
    from .. import worker
    from ..config import load_config
    from ..runtime_settings import get
    try:
        return (get("orchestration_debate_summary") == "on" and not worker.no_worker()
                and ("orchestration_reasoner" not in load_config() or get("orchestration_reasoner") == "cli"))
    except KeyError:                                        # a build whose settings have none
        return False


class ReviewTurns:
    def __init__(self, profile: Any, followups: Any, *, hub: Callable[[], Any],
                 make: Callable[..., Any] | None = None) -> None:
        self.profile, self.followups, self._hub, self._make = profile, followups, hub, make
        self._runner: Any = None
        #: The debates' summaries, and the pass after which one was last looked for.
        self._summing: Any = None
        self._summed = 0
        self._cases: dict[tuple, Any] = {}
        self._offered = 0
        self._said: deque = deque(maxlen=4)
        self._left_over = _reserved(Path(profile.dir) / FILE)
        #: The same of a summary: a listener that died in the middle of one left its reservation open, and the hub
        #: charges that in full until somebody settles it.
        self._left_summary = _reserved(Path(profile.dir) / DEBATE_FILE)
        self._stopping = threading.Event()
        #: Set while no step runs: what a stop waits for, shortly.
        self.at_rest = threading.Event()
        self.at_rest.set()

    @staticmethod
    def _on() -> bool:
        from ..runtime_settings import get
        try:
            return get("orchestration_reasoner") == "cli"
        except KeyError:
            return False

    def due(self) -> bool:
        """Asked on the beat. Off, and with nothing left by an earlier run, there is never anything."""
        return not self._stopping.is_set() and (self._on() or self._left_over or self._left_summary or self._runner is not None
                                                or self._debates())

    def _debates(self) -> bool:
        """Does a debate stand that a summary is due to be looked for? ONCE A PASS: a debate may stand for a day, and a
        step was begun for it on a thread every ten seconds that did nothing."""
        stands = getattr(self.followups, "debates", None)
        return stands is not None and self.followups.passes != self._summed and stands() and summary_on()

    def lines(self) -> list[str]:
        until = time.time() - SHOWN_FOR
        return [text for at, text in list(self._said) if at > until]

    def stop(self) -> None:
        """No new step, and an end to the turn that runs. From any thread."""
        self._stopping.set()
        for one in (self._runner, self._summing):
            if one is not None:
                one.stop()

    def _say(self, text: str) -> None:
        self._said.append((time.time(), text))
        logger.warning("%s", text)

    def _show(self, text: str) -> None:
        """A line for the person that is NOT for the log: it holds words of a model about what others wrote."""
        self._said.append((time.time(), text))

    # -- on the thread -------------------------------------------------------------------

    def round(self) -> Any:
        """Offer what the last pass left standing, once a pass, and take one step. Blocking."""
        self.at_rest.clear()
        try:
            if self._stopping.is_set():
                return None
            on = self._on()
            if self._left_summary:
                self._left_summary = not self._the_summing().give_back()
            if not on and self._runner is None and not self._left_over:
                self._sum_up()                              # a debate stands, and that is all there is
                return None
            if self._runner is None:
                from .turn_runner import TurnRunner
                self._runner = (self._make or TurnRunner)(self.profile, hub=self._hub, say=self._say)
                if self._stopping.is_set():
                    self._runner.stop()
            if on and (passes := self.followups.passes) != self._offered:
                self._runner.offer(self._standing())
                self._offered = passes
            found = self._runner.tick()
            if found.did not in ("asked", "waiting", "busy"):
                self._sum_up()                              # ONE TURN A STEP, and a goal's before a debate's
            if not on and found.did == "off":
                # GIVEN BACK, and over: nothing of it is kept until it is switched on.
                self._runner, self._left_over, self._cases = None, False, {}
            return found
        finally:
            self.at_rest.set()

    def _sum_up(self) -> None:
        """Once a pass: a debate is put to somebody after one, and the hub is asked for the list no oftener."""
        if not self._debates():
            return
        passes = self.followups.passes
        if self._worker_off():
            self._summed = passes
            return
        summing = self._the_summing()
        if self._stopping.is_set():
            return
        did = summing.tick().did
        logger.debug("the debates' summary: %s", did)
        if did != "elsewhere":
            self._summed = passes

    def _the_summing(self) -> Any:
        if self._summing is None:
            from .debate_summary import Summing
            self._summing = Summing(self.profile, hub=self._hub, say=self._show)
        return self._summing

    def _worker_off(self) -> bool:
        """Somebody chose that no conversation worker runs here: that no model speaks for this participant by itself."""
        from .. import worker
        store = worker.Store(self.profile.dir)
        return store.path.exists() and store.said_off()

    def _standing(self) -> list[Any]:
        """The cases of the last pass. A goal is read again only for a finding that is new here."""
        from .followup import HUMAN
        from .turn import Case, worth_a_turn
        from .turn_runner import read_state
        wanted = {c.key: c for c in (Case(finding, why, {}, able) for finding, why, able in self.followups.with_a_person()
                                     if worth_a_turn(finding, HUMAN))}
        new = [case for key, case in wanted.items() if key not in self._cases]
        kept = {key: self._cases[key] for key in wanted if key in self._cases}
        if new:
            with self._hub() as hub:
                now = read_state(hub, new)
            for case in new:
                goal = now.goals.get(case.finding.subject)
                # ITS EVIDENCE MOVED since the pass: the finding may be over, and the next
                # pass says so. Not kept, so it is looked at again then.
                if not isinstance(goal, dict) or goal.get("evidence_seq") != case.finding.evidence_revision:
                    continue
                holder = goal.get("holder")
                kept[case.key] = Case(case.finding, case.why, goal, case.candidates, tuple(
                    t for t in now.tasks.values() if holder and t.get("owner_id") == holder))
        self._cases = kept
        return list(kept.values())


__all__ = ["ReviewTurns"]
