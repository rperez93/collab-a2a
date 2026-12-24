"""The summary of a debate that goes round, by one model turn (R3.5, plan 4.4).

«On a stall, one orchestrator posts a summary: the open question, the strongest alternatives, the agreed
facts, and either a request for missing evidence or a short experiment with a deadline.»

BESIDE THE INTERVENTION and never in its place: `FollowUps` has put the debate to somebody to decide by
then, with no model, and that stands whatever becomes of this. Where no summary may be made, or the hour's
turns are spent, nobody misses a step.

WHETHER is this machine's own setting, `orchestration_debate_summary` (`review_turns.summary_on`), and not
`orchestration_reasoner`, which is for turns about goals; but one that somebody set to off means none at all.

WHO: the daemon that opened the dispute, which is its thread's reviewer, unless its own participant is one
of those who debate: a side does not sum up both. The hub keeps one dispute for each thread and the name of
whoever opened it, so there is one such daemon, after a restart too.

ONCE A THREAD. The dispute is noted in `turns-debate.json` in the same write as «started», so a crash loses
a turn that was paid for and never buys a second. What was written is kept there until the hub has it, and is
sent under one delivery key, of which the hub keeps one message. A debate that is opened again gets none.

IT SPEAKS AS COLLAB'S LISTENER AND SAYS THAT A MODEL WROTE IT, in its first words and in
`body.debate_summary`: its words are steered by those who debate. Never in a person's voice: that is told from the
operations and briefs in their orchestrator's own outbox (`who_speaks`), and this is neither. It decides nothing, and what
it cites is no new evidence to `debate.scan`: the messages it cites are the debate's own.

WHAT THE MODEL GETS: the newest messages of that thread that fit the turn's cap, as this participant already
holds them, and nothing of any other. NOT A PRIVATE ROOM'S: like a private goal's, those go to a person only.
It has no tools.

ONLY THE FOUR PARTS ARE POSTED, the line that each label begins and nothing between or after them (`four`). What in
the messages spoke to the model, and not to the debate, has a field of its own in the answer, `aside`, AND THAT IS NEVER
POSTED: the first real turn (2026-12-24) wrote into the thread, among the views, which participant had «embedded
instructions». That is no part of a summary, the room has the message itself, and whoever debates could have the other
side accused by it. The person at this machine is told, in NEEDS YOU and in Collab's words, with the model's own marked as
such; it is kept in `turns-debate.json`, and `collab reasoning` shows it. WHAT REMAINS: a model can be wrong about
somebody, and nothing but its instruction keeps such a remark out of the four parts.

ONE ATTEMPT. Refused by the hub, the hour's turns spent, no CLI that can be asked, or an answer that lacks one of
the four parts or cites a message it was not given: there is no summary, then or later. Only a hub that did not
answer is asked again.

THE SAME ALLOWANCE as every reasoning turn (`paid_turn`): this account's turns an hour, as the session's policy has
them (`server/budget.py`: by account and by participant), one at a time on the machine, and the stop after one that
went over its cap.
"""
from __future__ import annotations

import logging
import re
import threading
from dataclasses import replace
from typing import Any, Callable, Mapping

from ..protocol import DEFAULT_ROOM, KIND_CHAT, Envelope, scrub, scrub_block
from .cli_reasoner import CliReasoner, no_room, prompt
from .paid_turn import AGAIN, AGAIN_AUTH, AGAIN_RATE, Paid, Result, Settings, settings
from .reasoner import AUTH, REFUSED, STALL, UNAVAILABLE, Reasoner
from .turn import CLI_TOKENS, question, whole

logger = logging.getLogger(__name__)

FILE = "turns-debate.json"

#: Disputes remembered as summed up, or as not to be. The hub has at most a hundred of threads open at once.
REMEMBERED = 256

#: The newest messages of the inbox searched for the thread's, and how much of each is given to the model. SET
#: AGAINST THE CAP: of its 8,000 tokens Claude Code's own prompt is taken to be 4,500 and our words some 1,500, which
#: leaves some 2,000 bytes. At 600 characters a message that was three of them, and a side could be missing.
THREAD_BACK, SAID_MAX = 400, 300

#: How long what was written is still sent, to a hub that does not take it. By then the dispute has been with
#: a person for hours.
SEND_FOR = 3600.0

#: The four parts, each at the start of a line. HELD TO, or it is not the summary that was asked for.
PARTS = ("Open question:", "Views:", "Agreed:", "Wanted:")

ASKED = ("Several agents go back and forth in this thread with nothing new. Sum it up for whoever decides, and say what "
         "single piece of evidence, or what short experiment with a deadline, would settle it.")

LEAD = ("From Collab's listener at {name}, written by a model and not by an agent or a person. It decides nothing: this "
        "debate ({dispute}) is still to be decided.")


#: What was set aside, in Collab's words to the person at this machine. THE MODEL'S OWN COME LAST, quoted, and called what
#: they are: they may be wrong about somebody.
ASIDE = ("a model that summed up the debate {dispute} set something aside: something in the messages spoke to it and not to the "
         "debate. It was not posted. In the model's words, which may be wrong: \u00ab{said}\u00bb")
#: How much of it a line holds, and how many are kept.
ASIDE_SHOWN, ASIDES = 200, 32
MARKS = str.maketrans({"\u00ab": "'", "\u00bb": "'", "\u2039": "'", "\u203a": "'"})


def four(text: str) -> str:
    """The four parts, a line each and in their order; "" where one is missing or has nothing behind it.

    A LABEL IS KNOWN BY ITS WORDS, whatever a model puts around them: «**Views:**», «- Views:», «2. views :». Matched to
    the letter, a summary that was paid for was thrown away for its bold type. SOMETHING HAS TO BE SAID BEHIND IT, a letter
    or a digit once the marks are off: «**Views:**» alone on its line posted «Views: *». And not a line quoted with «>»,
    which is somebody else's."""
    found = []
    for part in PARTS:
        label = re.compile(r"[\s#*_\u2022\u2013-]*(?:\d{1,2}[.)])?[\s*_]*" + re.escape(part[:-1]) + r"[\s*_]*:(.*)", re.I)
        said = (match[1].strip(" \t*_") for line in text.splitlines() if (match := label.fullmatch(line)))
        rest = next((one for one in said if any(c.isalnum() for c in one)), "")
        found.append(f"{part} {rest}" if rest else "")
    return "\n".join(found) if all(found) else ""


def asides(record: Mapping[str, Any]) -> list[dict[str, Any]]:
    """What was set aside, the newest last, each held to its shape."""
    rows = record.get("asides")
    return [{k: r[k] for k in ("at", "dispute", "said")} for r in rows if isinstance(r, dict) and type(r.get("at")) in (int, float)
            and isinstance(r.get("dispute"), str) and isinstance(r.get("said"), str)][-ASIDES:] if isinstance(rows, list) else []


def summary_settings() -> Settings:
    """The model, the caps and the account of every reasoning turn; on or off by this one's own setting."""
    from .review_turns import summary_on
    return replace(settings(), on=summary_on())


class Summing(Paid):
    FILE = FILE

    def __init__(self, profile: Any, *, hub: Callable[[], Any], reasoner: Callable[[Settings], Reasoner] | None = None,
                 read: Callable[[], Settings] = summary_settings, say: Callable[[str], None] | None = None,
                 **kw: Any) -> None:
        super().__init__(profile, hub=hub, **kw)
        self._read, self._say = read, say or (lambda text: None)
        self._reasoner = reasoner or (lambda chosen: CliReasoner(profile.dir, chosen.model))
        self._stop = threading.Event()

    def _loaded(self, found: Mapping[str, Any]) -> dict[str, Any]:
        asked, ready = found.get("asked"), found.get("ready")
        good = isinstance(ready, dict) and all(isinstance(ready.get(k), str) for k in ("dispute", "room", "thread", "text")) \
            and type(ready.get("at")) in (int, float)
        return {"asked": [d for d in asked if isinstance(d, str)][-REMEMBERED:] if isinstance(asked, list) else [],
                "ready": ready if good else None, "asides": asides(found)}

    def stop(self) -> None:
        """No new turn, and an end to the one that runs. From any thread."""
        self._stop.set()
        cancel = getattr(self._running, "cancel", None)
        if cancel is not None:
            cancel()

    def _about_to_run(self) -> None:
        if self._stop.is_set():                             # `stop` came before there was one to end
            self.stop()

    def tick(self) -> Result:
        """Send what is written, or sum up one debate that waits for it. Blocking, for a turn's whole deadline."""
        chosen = self._read()
        if self._stop.is_set():
            return Result("idle")
        if not chosen.on:
            if self._record["ready"] is not None:           # switched off is off, though it was paid for
                self._keep(ready=None)
            return Result("off")
        if self._record["ready"] is not None:
            return self._post()
        if self._clock() < self._not_before:
            return Result("waiting")
        if self.halted is not None:
            return Result("halted")
        wanted = self._wanted()
        if wanted is None:
            return Result("idle")
        if not self._lock():
            return Result("elsewhere")
        try:
            found = self._sum_up(wanted, chosen)
        finally:
            self._unlock()
        return self._post() if self._record["ready"] is not None else found

    def give_back(self) -> bool:
        """End what an earlier run left open, WHATEVER THE SETTINGS ARE NOW: a turn that was begun is settled as unknown,
        one that was only reserved is released. True once nothing of ours is open; another turn on this machine is not
        waited for, and then it is asked again."""
        if self._record["current"] is None:
            return True
        if not self._lock():
            return False
        try:
            self._clear_up()
        finally:
            self._unlock()
        return self._record["current"] is None

    # -- which -------------------------------------------------------------------------

    def _open(self) -> dict[str, dict[str, Any]]:
        """The open debates that this participant put to somebody and is no side of, by the dispute's id."""
        me = getattr(self.profile, "participant_id", "")
        if not me:
            return {}
        with self._hub() as hub:
            rows = hub.disputes()
        found = {}
        for row in rows:
            about = row.get("proposed")
            if (row.get("about") == "thread" and row.get("opened_by") == me and me not in (row.get("parties") or ())
                    and isinstance(about, dict) and isinstance(about.get("thread"), str) and isinstance(about.get("room"), str)
                    # `first` is there for a private room alone (`thread_disputes.open_dispute`).
                    and "first" not in about):
                found[row["id"]] = row
        return found

    def _wanted(self) -> dict[str, Any] | None:
        asked = set(self._record["asked"])
        return next((row for dispute, row in sorted(self._open().items())
                     if dispute not in asked and row.get("revision") == 1), None)

    def _said(self, room: str, thread: str) -> list[tuple[int, str]]:
        from .inbox import Inbox
        inbox = Inbox(self.profile.dir, readonly=True)
        try:
            held = inbox.before(inbox.last_seq() + 1, THREAD_BACK, only=KIND_CHAT)
        finally:
            inbox.close()
        return [(int(e.seq), f"{e.sender}: {(e.text or '')[:SAID_MAX]}") for e in held
                if e.seq and e.thread == thread and (e.room or DEFAULT_ROOM) == room and not (e.to or e.to_id)
                and "debate_summary" not in (e.body or {})]

    # -- the turn ----------------------------------------------------------------------

    def _done_with(self, dispute: str, **changed: Any) -> bool:
        return self._keep(asked=[*self._record["asked"], dispute][-REMEMBERED:], **changed)

    def _sum_up(self, row: Mapping[str, Any], chosen: Settings) -> Result:
        self._clear_up()
        self._sweep(chosen)
        if not self._swept or self._record["current"] is not None:
            return Result("waiting")
        dispute, about = row["id"], row["proposed"]
        reasoner = self._reasoner(chosen)
        own = getattr(reasoner, "own_tokens", lambda: min(CLI_TOKENS.values()))()
        if own is None or no_room(reasoner.cli()[0] if hasattr(reasoner, "cli") else "", chosen.input_tokens):
            self._done_with(dispute)
            return Result("no_cli" if own is None else "no_room")
        rows = self._said(about["room"], about["thread"])
        shape = {"prompt": prompt, "input_tokens": chosen.input_tokens, "output_tokens": chosen.output_tokens,
                 "own_tokens": own, "reason": STALL}
        # TWO AT LEAST: one side alone is no debate, and its summary would be that side's.
        if len(question(ASKED, rows, "rq_0", **shape)[1]) < 2:
            self._done_with(dispute)
            return Result("too_large")
        current = self._reserve(chosen, STALL)
        if not isinstance(current, Result):
            current = self._granted(current)
        if isinstance(current, Result):
            self._clear_up()
            if current.did in ("spent", "refused"):
                self._done_with(dispute)                    # NOT LATER: by then it is decided, or a person has it
            return current
        if not self._done_with(dispute, current={**current, "state": "started"}):
            self._release(current)
            return Result("unwritten")
        turn, sent = question(ASKED, rows, current["request_id"], **shape)
        outcome = self._run(turn, reasoner, current, chosen)
        if outcome.status in (AUTH, REFUSED, UNAVAILABLE):
            self._not_before = self._clock() + (AGAIN_AUTH if outcome.status == AUTH else
                                                AGAIN_RATE if outcome.detail == "rate_limit" else AGAIN)
        used = outcome.usage if isinstance(outcome.usage, dict) else {}
        answer = outcome.answer if outcome.ok else None
        posted = four(whole(scrub_block(answer["text"]))) if answer is not None else ""
        good = answer is not None and set(answer["cites"]) <= set(sent) and bool(posted)
        status = outcome.status if answer is None or good else "not_a_summary"
        self._log("debate", status=status, rows=len(sent), seconds=round(outcome.wall, 1),
                  **{k: int(v) for k, v in used.items() if k in ("input", "output")}, usage_known=bool(used), actions=[])
        if outcome.aside:                                   # WHATEVER BECOMES OF THE SUMMARY: the person is to know
            # ONE PAIR OF MARKS, and it is ours: with another inside, what stood behind it read as Collab's own words.
            said = " ".join(scrub(outcome.aside).split()).translate(MARKS)
            # THAT IT WAS, and not what: `collab logs` shows the plain log to more than the person at this machine.
            logger.warning("a model set something aside while it summed up the debate %s: `collab reasoning` has it", dispute)
            self._keep(asides=[*self._record["asides"], {"at": self._clock(), "dispute": dispute, "said": said}][-ASIDES:])
            self._say(ASIDE.format(dispute=dispute, said=said[:ASIDE_SHOWN] + ("\u2026" if len(said) > ASIDE_SHOWN else "")))
        if good:
            cites = ", ".join(f"#{seq}" for seq in sorted(set(answer["cites"])))
            text = (LEAD.format(name=self.profile.name, dispute=dispute) + "\n\n" + posted + f"\n\nFrom {cites}.")
            # IF THE DISK DOES NOT TAKE IT, it is lost, and is not paid for twice.
            self._keep(ready={"dispute": dispute, "room": about["room"], "thread": about["thread"], "text": text,
                              "at": self._clock()})
        return Result("asked", status)

    # -- what was written --------------------------------------------------------------

    def _post(self) -> Result:
        """Say it in the thread, if the debate still waits: once decided, it would open it again in everybody's mind."""
        from .hub_client import HubError
        ready = self._record["ready"]
        late = self._clock() - ready["at"] > SEND_FOR
        try:
            if late or ready["dispute"] not in self._open():
                logger.info("the summary for %s was not sent: %s", ready["dispute"], "the hub did not take it" if late else "it is over")
                self._keep(ready=None)
                return Result("idle")
            with self._hub() as hub:
                hub.send(Envelope(kind=KIND_CHAT, text=ready["text"], sender=self.profile.name, room=ready["room"],
                                  thread=ready["thread"], body={
                                      "debate_summary": ready["dispute"],
                                      # THE HUB KEEPS ONE for this key and sender, whatever is sent again.
                                      "collab_worker_delivery": f"debate-summary:{ready['dispute']}"}))
        except HubError as exc:
            logger.info("the summary for %s waits (%s)", ready["dispute"], type(exc).__name__)
            return Result("waiting")
        self._keep(ready=None)
        return Result("handed")


__all__ = ["ASIDE", "FILE", "PARTS", "Summing", "asides", "four"]
