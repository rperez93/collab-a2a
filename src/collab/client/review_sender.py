"""What becomes of a review pass: the reviewer confirmed, the findings sent, each once (R3.1, R3.2).

`review_wiring` finds; this tells the hub. Two kinds of operation, both through
the OUTBOX, on disk before they leave and the same operation again where no
answer came:

* `review.assign` – «I review this participant». The rule that says so is
  computed here and by the hub alike, but a daemon computes it from a roster a
  few seconds old, and the hub confirms it from its own. Sent for everybody
  this participant reviews, not only when something is wrong with one: that is
  how a reviewer that stopped is replaced. A refusal means the roster is not
  what was thought: it is read again and the rule asked again, never the same
  claim repeated.
* `review.finding`, `recovery.attempt` – about a goal somebody holds, only by
  the confirmed reviewer of its holder. A goal nobody holds and a thread have
  no reviewer the hub can confirm: the hash that chose this daemon stands.

WHAT THE HUB HOLDS IS READ BEFORE ANYTHING IS SAID (`GET /review`), once a pass
that leaves something to say: who is confirmed for whom, and the open issues.
Guessed from our own sends alone, a daemon started again claimed everybody it
had been confirmed for, and one whose file was lost told every finding again.
A read that fails changes nothing: the hub refuses or coalesces a repeat.

ONCE. What the hub answered for a (kind, subject, condition, evidence revision)
is kept on disk, and not sent again: the hub coalesces a repeat, but it costs
an operation of the 24 a minute that the person's own requests share.

A SESSION WITH NOTHING TO SAY SENDS NOTHING: everybody confirmed, nothing found,
no request is made and no connection opened.

Blocking: a thread. There is no model below here either.
"""
from __future__ import annotations

import contextlib
import json
import logging
import threading
import time
from collections import OrderedDict, deque
from dataclasses import replace
from pathlib import Path
from typing import Any, Callable, Iterable

from ..protocol import EXT_PREFIX
from ..private_dirs import private_text

logger = logging.getLogger(__name__)

#: Operations sent a minute, assignments and findings together. The hub takes 24
#: a minute from one participant, a full team start needs 16 of them
#: (`server/operations.REQUESTS_PER_MINUTE`), and a session where everything is
#: on fire is told so as well by eight.
SENDS_PER_MINUTE = 8

#: Answers kept: a pass returns at most 64 findings, so this is many passes of a
#: bad day. The oldest forgotten costs one coalesced operation.
KEPT = 500

#: How long an assignment may wait for a hub that is away. It is computed from
#: the roster as it is: minutes later it is a new question.
ASSIGN_TTL = 60

#: The most of `GET /review` that is read: 200 assignments and 200 issues at some
#: 300 bytes each are 120 KB. As the dashboard has it.
LIST_MAX = 512 * 1024

#: Passes after which a refused claim is made again though nothing seems to have
#: changed. What the hub refused it on may have, where we cannot see it; a
#: participant nobody reviews for good is worse than one refusal in ten passes.
FORGIVE_AFTER = 10

FILE = "review-sent.json"

#: Refusals that say our picture is behind: of the roster, or of the goal.
ROSTER_MOVED = ("stale_roster", "presence_changed", "not_selected", "uncovered", "unknown_reviewer")
GOAL_MOVED = ("stale_evidence", "unknown_evidence", "unknown_subject")


class ReviewSender:
    def __init__(self, me: str, profile: Any) -> None:
        self.me, self.profile = me, profile
        self._path = Path(profile.dir) / FILE
        self._lock = threading.Lock()
        #: Findings to be sent, by key; a thread's stay until they are, since the
        #: thread is not read again for them.
        self._waiting: "OrderedDict[str, Any]" = OrderedDict()
        #: Threads' findings as they were sent, for one whose sending expires: the
        #: key alone does not say who the stall is between, or how it is keyed.
        self._threads: "OrderedDict[str, Any]" = OrderedDict()
        #: Key → the hub's word (`recorded`, a refusal's code) or {"op": id} while
        #: there is none yet.
        self._answers: "OrderedDict[str, Any]" = OrderedDict(self._load())
        #: Participants the hub has confirmed us for, and those whose claim it
        #: refused: subject → the picture it was refused on.
        self._confirmed: set[str] = set()
        self._claims: dict[str, str] = {}
        self._refused: dict[str, Any] = {}
        self._takes = 0
        self._now: Callable[[], float] = time.monotonic
        self._read_for = -1             # the pass the hub's list was last read for
        self._answer: dict[str, Any] | None = None      # and what it said
        self._sent: deque = deque(maxlen=SENDS_PER_MINUTE)
        self.mine: frozenset = frozenset()
        self.holders: dict[str, str] = {}
        self.picture: Any = None
        self.generation = 0

    # -- what is kept ------------------------------------------------------------------

    def _load(self) -> list[tuple[str, Any]]:
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
            return [(k, v) for k, v in data.items() if _sound(k, v)][-KEPT:]
        except (OSError, ValueError, AttributeError, RecursionError):
            return []

    def _save(self) -> None:
        from ..atomic import discard, scratch
        while len(self._answers) > KEPT:
            self._answers.popitem(last=False)
        tmp = scratch(self._path)
        try:
            with contextlib.suppress(OSError):
                private_text(tmp, json.dumps(self._answers), encoding="utf-8")
                tmp.replace(self._path)
        finally:
            discard(tmp)

    # -- what the pass and the feed say --------------------------------------------------

    def take(self, found: Any, *, mine: frozenset, holders: dict[str, str], generation: int,
             picture: Any) -> None:
        """A pass that saw everything. `mine`: the participants we review;
        `holders`: goal → who holds it; `picture`: what the rule was computed
        from, to tell a new roster from the one a claim was refused on."""
        with self._lock:
            self.mine, self.holders = mine, holders
            self.generation, self.picture = generation, picture
            self._confirmed &= mine
            self._takes += 1
            if self._takes % FORGIVE_AFTER == 0:
                self._refused.clear()
            now = {_key(f): f for f in found.findings}
            for key in [k for k, f in self._waiting.items() if f.subject_kind != "thread" and k not in now]:
                del self._waiting[key]              # it moved, or it is somebody else's now
            for key, finding in now.items():
                if key not in self._answers:
                    self._waiting.setdefault(key, finding)
                elif finding.subject_kind == "thread" and isinstance(self._answers[key], dict):
                    self._threads[key] = finding    # sent before a restart, and may yet expire
            while len(self._waiting) > KEPT:
                self._waiting.popitem(last=False)

    def note(self, env: Any) -> None:
        """Somebody else confirmed for a participant of ours, off the feed."""
        body = env.body if isinstance(env.body, dict) else {}
        op, outcome = body.get("op"), body.get("outcome")
        if (isinstance(op, dict) and op.get("kind") == "review.assign" and isinstance(outcome, dict)
                and outcome.get("result") == "assigned" and outcome.get("handler") != self.me):
            named = op.get("body") if isinstance(op.get("body"), dict) else {}
            with self._lock:
                self._confirmed.discard(str(named.get("subject") or ""))

    def due(self) -> bool:
        """Is there anything to send, or to hear about? Asked on the beat."""
        with self._lock:
            return bool(self._claims or any(isinstance(a, dict) for a in self._answers.values())
                        or self._to_claim() or self._to_send())

    @property
    def waiting(self) -> int:
        """Findings the hub has not taken yet, sent or not."""
        with self._lock:
            return len(self._waiting) + sum(isinstance(a, dict) for a in self._answers.values())

    def _to_claim(self) -> list[str]:
        return [who for who in sorted(self.mine) if who not in self._confirmed and who not in self._claims
                and self._refused.get(who) != self.picture]

    def _to_send(self) -> list[tuple[str, Any]]:
        return [(key, f) for key, f in self._waiting.items()
                if not (holder := self.holders.get(f.subject) if f.subject_kind == "goal" else None)
                or holder in self._confirmed]

    # -- the round --------------------------------------------------------------------------

    def round(self, now: Callable[[], float]) -> tuple[bool, list[str]]:
        """Hear what became of what was sent, claim, send. (is the roster to be
        read again, the goals to be read again)."""
        self._now = now
        roster, goals = self._hear()
        self._read_what_is_held()
        with self._lock:
            claims, generation = self._to_claim(), self.generation
        for who in claims:
            if not self._room(now()):
                return roster, goals
            roster |= self._claim(who, generation)
        with self._lock:
            ready = self._to_send()
        for key, finding in ready:
            if finding.about.floor_keyed and self._answer is None:
                continue                    # the hub may hold it under another number: ask first
            if not self._room(now()):
                break
            goals += self._send(key, finding)
        return roster, goals

    def _read_what_is_held(self) -> None:
        """Only with something to claim or to send."""
        with self._lock:
            idle = self._read_for == self._takes or not (self._to_claim() or self._to_send())
        if not idle and (answer := self.held()) is not None:
            self._learn(answer)

    def held(self) -> dict[str, Any] | None:
        """`GET /review`, once a pass however many ask; None with no answer."""
        from .light_http import LightError, get_json
        with self._lock:
            if self._read_for == self._takes:
                return self._answer
            self._read_for, self._answer = self._takes, None
        try:
            answer = get_json(self.profile, f"{EXT_PREFIX}/review", maximum=LIST_MAX)
        except LightError as exc:
            logger.info("the review goes on without the hub's own list (%s)", exc)
            return None
        self._answer = answer if isinstance(answer, dict) else {}
        return self._answer

    def _learn(self, answer: dict[str, Any]) -> None:
        def rows(name: str) -> list[dict[str, Any]]:
            found = answer.get(name)
            # An id that is no string is no row of ours, and could not be looked up.
            return [row for row in found if isinstance(row, dict) and all(
                row.get(k) is None or isinstance(row[k], (str, int))
                for k in ("subject", "issue", "subject_kind", "condition", "evidence_revision"))] \
                if isinstance(found, list) else []

        with self._lock:
            for row in rows("assignments"):
                who = row.get("subject")
                # `counts`: that reviewer still reviews, by the hub's own rule. One
                # that does not is nobody's confirmation, ours included.
                if row.get("reviewer") != self.me or row.get("counts") is not True:
                    self._confirmed.discard(who)
                elif who in self.mine:
                    self._confirmed.add(who)
                    self._refused.pop(who, None)
            issues = {(i.get("issue"), i.get("subject_kind"), i.get("subject"), i.get("condition"),
                       i.get("evidence_revision")): i for i in rows("issues")}
            known = False
            for key, f in list(self._waiting.items()):
                if (one := adopted(f, issues.values())) is not f:
                    # THE HUB'S KEY FOR IT, and so its issue: said already.
                    del self._waiting[key]
                    self._answers[key] = self._answers[_key(one)] = "recorded"
                    known = True
                    continue
                row = issues.get(("recovery" if f.kind == "recovery.attempt" else "finding",
                                  f.subject_kind, f.subject, f.condition, f.evidence_revision))
                # WHAT THE ONE IT IS ABOUT recorded of itself is not our word: the
                # hub lets ours take its place.
                if row is not None and (row.get("handler") == self.me or row.get("handler") != row.get("about")):
                    del self._waiting[key]
                    self._answers[key], known = "recorded", True
            if known:
                self._save()

    def _room(self, now: float) -> bool:
        while self._sent and now - self._sent[0] >= 60.0:
            self._sent.popleft()
        return len(self._sent) < SENDS_PER_MINUTE

    def told(self, finding: Any) -> bool:
        """Does the hub have this one, by its own answer to us?"""
        with self._lock:
            return self._answers.get(_key(finding)) == "recorded"

    def can_send(self, now: float) -> bool:
        """Is there room for one more, in the minute's share and in the outbox?"""
        from .operations import Outbox
        return self._room(now) and not Outbox(self.profile.dir).figures()["full"]

    def submit(self, kind: str, body: dict[str, Any], *, to: str = "", **extra: Any) -> tuple[str, dict]:
        """(op id, what is known of it), through the outbox; ("", {}) if it took
        nothing – full, or not an operation – and it is to be tried later."""
        from . import operations
        from .intake import IntakeError, build
        try:
            op = {**build(self.profile, kind, body, target=to), **extra}
            outcome = operations.submit(self.profile, op)
        except (operations.Backpressure, IntakeError) as exc:
            logger.info("%s about %s was not taken (%s)", kind, body.get("subject"), type(exc).__name__)
            return "", {}
        self._sent.append(self._now())
        return op["op_id"], outcome

    def _hear(self) -> tuple[bool, list[str]]:
        """What the outbox has learned of the operations that had no answer."""
        from .operations import Outbox
        box = Outbox(self.profile.dir)
        with self._lock:
            claims = dict(self._claims)
            open_ones = {key: a["op"] for key, a in self._answers.items() if isinstance(a, dict)}
        roster, goals = False, []
        for who, op_id in claims.items():
            roster |= self._claimed(who, op_id, _known(box, op_id))
        for key, op_id in open_ones.items():
            goals += self._answered(key, op_id, _known(box, op_id))
        return roster, goals

    def _claim(self, who: str, generation: int) -> bool:
        op_id, outcome = self.submit("review.assign", {
            "subject": who, "subject_kind": "participant", "reviewer": self.me,
            "roster_generation": generation}, ttl_seconds=ASSIGN_TTL)
        return bool(op_id) and self._claimed(who, op_id, outcome)

    def _claimed(self, who: str, op_id: str, outcome: dict[str, Any]) -> bool:
        """True when the refusal says that the roster is to be read again."""
        state, code = outcome.get("state"), str(outcome.get("code") or "")
        with self._lock:
            if state not in ("recorded", "refused", "expired", "withdrawn", "unknown"):
                self._claims[who] = op_id
                return False
            self._claims.pop(who, None)
            if state == "recorded" and (outcome.get("operation") or {}).get("handler") == self.me:
                self._confirmed.add(who)
                self._refused.pop(who, None)
            elif state == "refused":
                # NOT THE SAME CLAIM AGAIN on the same picture: what it was
                # computed from is what the hub says is wrong.
                self._refused[who] = self.picture
                return code in ROSTER_MOVED
        return False

    def _send(self, key: str, finding: Any) -> list[str]:
        op_id, outcome = self.submit(finding.kind, {
            "subject": finding.subject, "subject_kind": finding.subject_kind,
            "condition": finding.condition, "evidence_revision": finding.evidence_revision,
            "note": f"coverage: {finding.coverage}"})
        if not op_id:
            return []
        with self._lock:
            self._waiting.pop(key, None)
            if finding.subject_kind == "thread":
                self._threads[key] = finding
                while len(self._threads) > KEPT:
                    self._threads.popitem(last=False)
        return self._answered(key, op_id, outcome)

    def _answered(self, key: str, op_id: str, outcome: dict[str, Any]) -> list[str]:
        """Keep the hub's word; the goal to read again, if that is what it says."""
        state, code = outcome.get("state"), str(outcome.get("code") or "refused")
        with self._lock:
            before = self._answers.get(key)
            if state == "recorded":
                self._answers[key] = "recorded"
            elif state == "refused":
                self._answers[key] = code
            elif state in ("expired", "withdrawn", "unknown"):
                # NOT HEARD OF BY THE HUB, or not known to be. The next pass
                # finds a goal's again, if it is still so; a thread is read once,
                # so that one goes back to be sent.
                self._answers.pop(key, None)
                if (again := self._threads.pop(key, None)) is not None:
                    self._waiting[key] = again
            else:
                self._answers[key] = {"op": op_id}
            if self._answers.get(key) != before:
                self._save()
        subject_kind, subject = json.loads(key)[1:3]
        return [subject] if state == "refused" and code in GOAL_MOVED and subject_kind == "goal" else []


def _sound(key: str, value: Any) -> bool:
    """A row this module wrote: a key of five, and a word or the operation it
    waits for. One that is not raised at every round, and nothing was sent again."""
    try:
        parts = json.loads(key)
    except (ValueError, RecursionError):
        return False
    return (isinstance(parts, list) and len(parts) == 5
            and (isinstance(value, str) or (isinstance(value, dict) and isinstance(value.get("op"), str))))


def _key(finding: Any) -> str:
    return json.dumps([finding.kind, finding.subject_kind, finding.subject, finding.condition,
                       finding.evidence_revision])


def adopted(finding: Any, issues: Iterable[dict[str, Any]]) -> Any:
    """This finding under the HUB'S evidence revision, where ours is only where
    our record of the thread begins (`About.floor_keyed`) and the hub holds an
    open issue for the same thread and condition: another reviewer's, or our own
    from before a restart whose record begins later. Under our number it was new
    evidence to the hub, and the same stall was raised again (review R10C-2)."""
    if not finding.about.floor_keyed:
        return finding
    for row in issues:
        if (row.get("issue") == "finding" and row.get("subject_kind") == finding.subject_kind
                and row.get("subject") == finding.subject and row.get("condition") == finding.condition):
            held = row.get("evidence_revision")
            if type(held) is int and held > 0 and held != finding.evidence_revision:
                return replace(finding, evidence_revision=held)
    return finding


def _known(box: Any, op_id: str) -> dict[str, Any]:
    row = box.get(op_id)
    if row is None:
        return {"state": "unknown"}
    from .operations import FORMER_HOST
    if row["state"] == FORMER_HOST:
        # TO A LOOP IT STAYS «recorded»: one that found it to be neither that nor waiting could send it again by itself. Its
        # person has been told, and decides (`Outbox.again`).
        return {"state": "recorded"}
    return {"state": row["state"], **(row.get("answer") or {})}


__all__ = ["ReviewSender"]
