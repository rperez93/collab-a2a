"""Which messages the daemon can answer with no model, and the answer (R3.9, plan 4.8).

«What are you working on?» has its answer on the roster already, and a worker
turn was paid to say it. `answer` gives that answer, or says why the message
goes to the worker, which then does with it what it always did.

NOTHING IS UNDERSTOOD HERE. A question is recognised in two ways, and no third:

* TYPED – `body.ask` names one of `KINDS`;
* its WHOLE text, folded (case, spaces, the final punctuation), is an entry of
  `PHRASES`. One word more – «what are you working on, and can you drop the
  fixture?» – and it is the worker's. The table is English; whoever writes in
  another language has the typed form.

IN A ROOM ONLY THE TYPED FORM COUNTS. Every daemon there answers for its own
participant, and a sentence somebody said to the room would get one answer each.

WHAT AN ANSWER IS MADE OF: ids, states, figures, and one sentence, the
activity's own, quoted as what the agent last said. All of it is on the roster
or on the board for the asker to read already, and all of it has to be fresh: an
old statement is not passed on as an answer. The caller hands over what is
PUBLISHED (this participant's row in the snapshot), never the local file behind
it, which can name this machine's paths.

WHOEVER SENDS THESE ANSWERS (`worker_service.Conversation._recognise`) must let the worker see ONLY
WHAT WAS LOOKED AT HERE. A turn reads its page 150 ms and a delivery after the look that began it: a
message that came in between was answered by the model and then, at the next look, by the
daemon. Two answers under two delivery keys, which the hub rightly keeps. It happened to the
prototype in a full suite, and in 22 of 75 bursts with the look made late; with the worker's page
ending where the look did, in none of 75 (benchmarks/responder_compare.py, `_Inbox`).

NEVER ANSWERED HERE: what asks for a judgment or a promise, and what touches
something this participant has not shared – a private room's task, a private
request, an open decision, a remote offer, a thread's binding, a quota with
sharing off, a goal to somebody who cannot read goals. There is no kind for any
of them, and `Held` has no field to hand most of them over in.

A DAEMON'S ANSWER IS MARKED (`body.daemon_answer`) and is never itself answered
here, or two daemons would talk to each other for as long as both ran. It says
in its first words that no agent wrote it.

`thanks` IS RECOGNISED AND NEVER ACTED ON. Dropping a message nobody needed to
read saves a turn; dropping an «ok» that was the answer to a question loses it,
and nobody sees that happen. It is counted first (`counted_only`).

PURE: no clock, no disk, no network, no settings and no model.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping, Sequence, Union

from ..activity import IDLE, WORKING, elapsed, is_stale
from ..protocol import DEFAULT_ROOM, KIND_CHAT, Envelope, exposes_the_machine, scrub, scrub_free_text
from .checkpoints import _number
from .checkpoints import held as is_held

STATUS, PRESENCE, HOLDING, QUOTA, THANKS = "status", "presence", "held", "quota", "thanks"
#: What `body.ask` may name. Closed: the count in `worker.log` is by these words.
KINDS = (STATUS, PRESENCE, HOLDING, QUOTA)

#: Folded text → kind. The whole message, never part of one.
PHRASES: dict[str, str] = {
    **dict.fromkeys(("what are you working on", "what are you working on now", "what are you working on right now",
                     "what are you doing", "what are you doing now", "what are you doing right now",
                     "are you working on something", "status", "what is your status", "what's your status"), STATUS),
    **dict.fromkeys(("are you there", "are you here", "are you online", "you there", "ping"), PRESENCE),
    **dict.fromkeys(("what do you hold", "what goals do you hold", "what tasks do you hold", "what goals do you have",
                     "what tasks do you have", "which goals do you hold", "which tasks do you hold"), HOLDING),
    **dict.fromkeys(("how much quota do you have left", "how much quota do you have", "what is your quota",
                     "what's your quota", "quota"), QUOTA),
    **dict.fromkeys(("thanks", "thank you", "thx", "ok", "okay", "ok thanks", "ok, thanks", "got it", "noted",
                     "understood", "will do", "sounds good", "great", "perfect"), THANKS),
}

#: Why a message is the worker's. CLOSED, as `KINDS` is.
WHY = {
    "not_recognised": "not one of the questions that need no judgment",
    "not_chat": "not a chat message",
    "not_ours": "from this participant itself, or addressed to another",
    "no_identity": "its sender or whom it is addressed to has no id",
    "daemon_answer": "itself a daemon's answer",
    "more_than_the_ask": "a typed question that carries something else as well",
    "room_free_text": "said to a room; only a typed question is answered there",
    "too_many": "this sender was answered as often as a minute allows",
    "not_known": "what it asks for was not said, or could not be read",
    "not_fresh": "what is known of it is old",
    "not_shared": "this participant does not share it",
    "cannot_read_goals": "the sender's client reads no goals",
    "may_be_an_answer": "an acknowledgement that may answer something we asked",
    "counted_only": "an acknowledgement; counted, and handled as before",
}

#: Longer than any phrase: a message over it is not folded at all.
PHRASE_MAX = 80

#: Answers to one sender in a minute. A person asks once or twice; something that
#: asks on a timer gets no more than this out of a daemon, whoever runs it.
PER_MINUTE = 6

#: The oldest quota reading given as an answer: the roster's own «old»
#: (`stats.STATS_STALE_AFTER`), said here so that `stats` is not loaded for it.
QUOTA_SECONDS = 30 * 60

#: A stamp may be this far ahead and still mean «now» (`stats.CLOCK_SKEW`).
SKEW_SECONDS = 5.0

#: Goals and tasks named in one answer, each kind; the rest are counted.
NAMED = 8

#: The keys a message's body may have beside `ask`: the worker's outbox adds its
#: delivery key to everything it sends.
_CARRIED = frozenset({"ask", "collab_worker_delivery"})

_OVER = frozenset({"TASK_STATE_COMPLETED", "TASK_STATE_CANCELED", "TASK_STATE_FAILED", "TASK_STATE_REJECTED"})

LEAD = "Automatic answer from the listener, not from the agent: "


@dataclass(frozen=True)
class Held:
    """What the caller read. None means it could not be read, never «none»."""

    activity: Mapping[str, Any] = field(default_factory=dict)      # as the roster shows it
    stats: Mapping[str, Any] = field(default_factory=dict)         # as the roster shows them
    shares_stats: bool = False
    goals: Sequence[Mapping[str, Any]] | None = None
    tasks: Sequence[Mapping[str, Any]] | None = None
    sender_reads_goals: bool = False
    decision_open: bool | None = None       # one that waits, and that this sender is part of
    we_asked: bool | None = None            # our last message to this sender asked something
    answered: int = 0                       # answers given to this sender in the last minute


@dataclass(frozen=True)
class Reply:
    kind: str
    text: str
    to_id: str = ""                         # the sender, if the question was to us alone
    room: str = ""                          # or the room it was asked in
    thread: str = ""


@dataclass(frozen=True)
class ToWorker:
    why: str                                # one of WHY
    kind: str = ""                          # what it was recognised as, if it was


class _No(Exception):
    """This one cannot be answered from what is held."""


def fold(text: str) -> str:
    return " ".join(text.replace("\u2019", "'").lower().split()).rstrip(" .!?\u2026")


def recognise(message: Envelope) -> tuple[str, bool]:
    """(kind, typed); ("", …) for anything that is not recognised."""
    body = message.body if isinstance(message.body, dict) else {}
    text = message.text if isinstance(message.text, str) else ""
    said = PHRASES.get(fold(text), "") if len(text) <= PHRASE_MAX else ""
    if "ask" not in body:
        # Whatever else a body carries is for somebody to look at.
        return ("" if set(body) - _CARRIED else said), False
    ask = body["ask"]
    return (ask if isinstance(ask, str) and ask in KINDS else ""), True


def answer(message: Envelope, me: str, held: Held, now: float) -> Union[Reply, ToWorker]:
    """The daemon's answer to `message`, or why it is the worker's."""
    body = message.body if isinstance(message.body, dict) else {}
    if message.kind != KIND_CHAT:
        return ToWorker("not_chat")
    if "daemon_answer" in body:
        return ToWorker("daemon_answer")
    if not me or not message.sender_id or (message.to and not message.to_id):
        return ToWorker("no_identity")
    if message.sender_id == me or message.to_id not in ("", None, me):
        return ToWorker("not_ours")
    kind, typed = recognise(message)
    if not kind:
        return ToWorker("not_recognised")
    if typed and (set(body) - _CARRIED or (message.text and (
            len(message.text) > PHRASE_MAX or PHRASES.get(fold(message.text)) != kind))):
        # Its sentence may come along, for a client that only shows text.
        return ToWorker("more_than_the_ask", kind)
    if not typed and not message.to_id:
        return ToWorker("room_free_text", kind)
    if kind == THANKS:
        quiet = held.decision_open is False and held.we_asked is False
        return ToWorker("counted_only" if quiet else "may_be_an_answer", kind)
    if held.answered >= PER_MINUTE:
        return ToWorker("too_many", kind)
    try:
        said = {STATUS: _status, PRESENCE: _presence, HOLDING: _holding, QUOTA: _quota}[kind](me, held, now)
    except _No as no:
        return ToWorker(str(no), kind)
    # BACK WHERE IT CAME FROM. A message with a room AND an addressee is
    # private: answered in the room, it would tell the room.
    return Reply(kind, LEAD + said, to_id=message.sender_id if message.to_id else "",
                 room="" if message.to_id else message.room or DEFAULT_ROOM, thread=message.thread or "")


def _word(value: Any, limit: int = 64) -> str:
    """One line of clean text: it is read by a model at the other end."""
    return " ".join(scrub(scrub_free_text(str(value))).split())[:limit] if isinstance(value, str) else ""


def _age(stamp: Any, now: float) -> str:
    """«4m ago», «just now»; `_No` for a time that is missing or still to come."""
    at = _number(stamp)
    if at is None or at <= 0 or at > now + SKEW_SECONDS:
        raise _No("not_known")
    said = elapsed({"since": min(at, now)}, now=now)
    return said if said == "just now" else f"{said} ago"


def _stated(held: Held, now: float) -> tuple[str, str]:
    """The state and when it was SAID: a daemon renews `updated_at` on a timer,
    so by that one a statement of this morning is always a moment old."""
    activity = held.activity if isinstance(held.activity, Mapping) else {}
    if activity.get("state") not in (WORKING, IDLE):
        raise _No("not_known")
    if is_stale(dict(activity), now=now) or _number(activity.get("updated_at")) is None:
        raise _No("not_fresh")
    return activity["state"], _age(activity.get("stated_at") or activity["updated_at"], now)


def _status(me: str, held: Held, now: float) -> str:
    state, age = _stated(held, now)
    activity = held.activity
    said = f"the agent said {age} that it is {state}"
    if task := _word(activity.get("task")):
        said += f" on task {task}"
    if what := _word(activity.get("what"), 120):
        said += f"; it last said: «{what}»"
    files = activity.get("files") if state == WORKING else None
    named = [_word(f, 80) for f in files if isinstance(f, str) and not exposes_the_machine(f)][:6] \
        if isinstance(files, (list, tuple)) else []
    return said + (f"; files: {', '.join(filter(None, named))}" if any(named) else "") + "."


def _presence(me: str, held: Held, now: float) -> str:
    # THE LISTENER IS HERE; that is all it can vouch for.
    try:
        state, age = _stated(held, now)
    except _No:
        return "the listener is running; the agent has said nothing recent about itself."
    return f"the listener is running; the agent last said it is {state}, {age}."


def _list(what: str, named: list[str]) -> str:
    more = len(named) - NAMED
    return f"{what}: " + (", ".join(named[:NAMED]) + (f" and {more} more" if more > 0 else "") if named else "none")


def _holding(me: str, held: Held, now: float) -> str:
    if held.goals is None or held.tasks is None:
        raise _No("not_known")
    mine = [g for g in held.goals if isinstance(g, Mapping) and g.get("holder") == me and is_held(g)
            and g.get("state") in ("active", "reported")]
    if mine and not held.sender_reads_goals:
        raise _No("cannot_read_goals")
    goals = []
    for goal in mine:
        stage = "reported complete" if goal["state"] == "reported" else _word(goal.get("stage")) or "not started"
        revision = f" r{goal['revision']}" if type(goal.get("revision")) is int else ""
        goals.append(f"{_word(goal.get('id'))}{revision} ({stage})")
    # ONLY THE OPEN ROOM'S, and it is said: that there is another task, in a room
    # the asker is not in, is that room's to know.
    tasks = [f"{_word(t.get('id'))} ({_word(t['state']).removeprefix('TASK_STATE_').replace('_', ' ').lower()})"
             for t in held.tasks if isinstance(t, Mapping) and t.get("owner_id") == me
             and isinstance(t.get("state"), str) and t["state"] not in _OVER
             and (t.get("room") or DEFAULT_ROOM) == DEFAULT_ROOM]
    return f"{_list('goals held', goals)}; {_list(f'tasks held in #{DEFAULT_ROOM}', tasks)}."


def _quota(me: str, held: Held, now: float) -> str:
    if not held.shares_stats:
        raise _No("not_shared")
    stats = held.stats if isinstance(held.stats, Mapping) else {}
    windows = stats.get("quotas") if isinstance(stats.get("quotas"), Mapping) else {}
    used = []
    for name, figures in windows.items():
        pct = _number(figures.get("used_pct")) if isinstance(figures, Mapping) else None
        if pct is not None and 0 <= pct <= 100 and _word(name):
            used.append((-pct, f"{_word(name, 40)} {pct:.0f}%"))
    if not used:
        raise _No("not_known")
    # THE OLDER OF THE TWO STAMPS: a window read this morning and reported again
    # a minute ago is this morning's.
    stamps = [_number(stats.get(k)) for k in ("quota_observed_at", "reported_at")]
    read = min((s for s in stamps if s is not None), default=None)
    age = _age(read, now)
    if now - read > QUOTA_SECONDS:
        raise _No("not_fresh")
    return f"quota used: {', '.join(text for _, text in sorted(used)[:NAMED])}; read {age}."


__all__ = ["KINDS", "PER_MINUTE", "PHRASES", "THANKS", "WHY", "Held", "Reply", "ToWorker", "answer", "fold", "recognise"]
