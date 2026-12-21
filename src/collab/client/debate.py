"""Has this thread stopped getting anywhere? Four cheap checks, no model (R3.5).

Plan 4.4, «Discussions and ties»: a reviewer scans every authorised message,
and most of the time no judgment is needed – so most of the time no model may
be called. What CAN be told from the record alone is not who is right but
whether a thread has stopped MOVING, and moving has one meaning here: somebody
brought an evidence pointer the thread had not seen. The four checks, each on
one thread's messages in order:

    debate_repeated    a participant sends again, word for word, something it
                       already said in the thread, with no new pointer
    debate_unanswered  the last message waits for one other participant and
                       has waited longer than `unanswered_after`
    debate_ack_loop    the last several messages are short replies passed back
                       and forth between two participants, none with a pointer
    debate_exchanges   two participants have gone back and forth
                       `exchange_limit` times since the thread last saw a new
                       pointer

A FINDING IS A PROMPT TO LOOK, never a verdict: «a threshold prompts a review
rather than ending a productive debate». What is done about one – a summary,
a tie-breaker, a decision – is the reasoner's and the tie-breaker's, not this
module's. It never reads a message for its MEANING: it compares texts for
equality, measures their length, and looks for pointers by shape.

WHAT COUNTS AS A POINTER is a closed list of shapes (`POINTERS`): a commit id,
a link, an event or pull-request number, an evidence id, and anything in a
message's own `body.evidence`. A shape, not a check that the thing exists: a
made-up commit id resets the count once, and the same one never again –
only a pointer NEW to the thread counts, so a debate cannot be kept «moving»
by citing the same report at every turn.

Every text is untrusted and is only measured: at most `TEXT_MAX` characters of
each are looked at, and at most `WINDOW` messages of a thread, so a peer that
floods a thread costs a bounded scan and nothing else.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Iterable

#: Plan 4.4's defaults (`debate_unanswered_seconds`, `debate_exchange_limit`).
UNANSWERED_AFTER = 600.0
EXCHANGE_LIMIT = 6

#: How many short replies in a row make a loop. Four: A, B, A, B – two each;
#: one «thanks» and one «you're welcome» is manners, not a loop.
ACK_LOOP = 4
#: What «short» means for that check, in characters after trimming. Set
#: against real acknowledgements («ok», «thanks, will do», «agreed – go
#: ahead», «ok sounds good to me»): none over twenty. At forty, the first
#: value tried, «my point number 3 stands as stated» counted as one, and a
#: real disagreement was filed as politeness.
ACK_MAX = 24

#: Bounds on what is read: the newest messages of a thread, and the head of
#: each text. 200 messages is more than thirty times the exchange limit; the
#: checks only ever need the tail.
WINDOW = 200
TEXT_MAX = 2000

POINTERS = (
    re.compile(r"\b(?=[0-9a-f]*[0-9])(?=[0-9a-f]*[a-f])[0-9a-f]{7,40}\b"),   # a commit id
    re.compile(r"https?://[^\s<>\"']{4,200}"),                               # a link
    re.compile(r"(?<![\w#])#\d{1,9}\b"),                                     # an event or PR number
    re.compile(r"\b[a-z]{1,6}_[0-9a-zA-Z]{2,40}\b"),                         # an id: tr_88, op_…, d_12
)

REPEATED, UNANSWERED = "debate_repeated", "debate_unanswered"
ACK_LOOPING, EXCHANGES = "debate_ack_loop", "debate_exchanges"
CONDITIONS = (REPEATED, UNANSWERED, ACK_LOOPING, EXCHANGES)


@dataclass(frozen=True)
class Stall:
    thread: str
    condition: str
    #: The participants it is between, sorted – the two parties of a dispute.
    parties: tuple[str, ...]
    #: The seq of the newest message the finding was read from: what it is
    #: «as of», and what a later scan compares to know whether anything moved.
    seq: int
    #: For `debate_unanswered`: who is waited for. "" otherwise.
    waiting_for: str = ""
    #: The seq of the newest message that ADDED a pointer, or of the thread's
    #: first message if none did: what a finding is keyed by as its evidence
    #: revision. Not `seq` – every new message moves that, and a question
    #: keyed by it would be asked again after each «as I said».
    evidence_seq: int = 0


def pointers(message: dict[str, Any]) -> frozenset[str]:
    """The evidence pointers one message carries, by shape."""
    found: set[str] = set()
    text = message.get("text")
    if isinstance(text, str):
        head = text[:TEXT_MAX]
        for shape in POINTERS:
            found.update(match.group(0).lower() for match in shape.finditer(head))
    body = message.get("body")
    evidence = body.get("evidence") if isinstance(body, dict) else None
    if isinstance(evidence, list):
        for item in evidence[:16]:
            ident = item.get("id") if isinstance(item, dict) else None
            if isinstance(ident, str) and ident:
                found.add(ident[:80].lower())
    return frozenset(found)


def _said(message: dict[str, Any]) -> str:
    """A text as it is compared for «the same thing again»: case and spacing
    folded, nothing else. Not a paraphrase detector, on purpose."""
    text = message.get("text")
    return " ".join(text[:TEXT_MAX].lower().split()) if isinstance(text, str) else ""


def _when(message: dict[str, Any]) -> float | None:
    stamp = message.get("ts")
    if isinstance(stamp, (int, float)) and not isinstance(stamp, bool):
        return float(stamp)
    if not isinstance(stamp, str):
        return None
    try:
        return datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def scan(thread: str, messages: Iterable[dict[str, Any]], *, now: float,
         unanswered_after: float = UNANSWERED_AFTER,
         exchange_limit: int = EXCHANGE_LIMIT) -> list[Stall]:
    """The stalls one thread shows, at most one per condition.

    `messages` are the thread's chat events as the hub serves them (`fromId`,
    `toId`, `text`, `ts`, `seq`, `body`), in any order; anything that is not a
    message from an identified participant is skipped. Reads the newest
    `WINDOW` of them.
    """
    usable = [m for m in messages
              if isinstance(m, dict) and isinstance(m.get("fromId"), str) and m["fromId"]
              and isinstance(m.get("seq"), int) and not isinstance(m.get("seq"), bool)]
    usable.sort(key=lambda m: m["seq"])
    usable = usable[-WINDOW:]
    if not usable:
        return []
    last = usable[-1]
    found: list[Stall] = []

    # What each message ADDED: pointers the thread had not seen before it.
    seen: set[str] = set()
    added: list[frozenset[str]] = []
    for message in usable:
        new = pointers(message) - seen
        seen |= new
        added.append(frozenset(new))

    moved = next((m["seq"] for m, new in zip(reversed(usable), reversed(added)) if new),
                 usable[0]["seq"])

    # 1. The same words again from the same participant, with nothing new.
    said: dict[tuple[str, str], int] = {}
    for message, new in zip(usable, added):
        key = (message["fromId"], _said(message))
        if key[1] and key in said and not new and len(key[1]) > ACK_MAX:
            others = sorted({m["fromId"] for m in usable} - {message["fromId"]})
            found.append(Stall(thread, REPEATED,
                               tuple(sorted({message["fromId"], *others[:1]})), message["seq"], evidence_seq=moved))
            break
        said.setdefault(key, message["seq"])

    # 2. The last message waits for ONE other participant, and has waited.
    speakers = {m["fromId"] for m in usable}
    owed = last.get("toId") if isinstance(last.get("toId"), str) and last.get("toId") else ""
    if not owed and len(speakers) == 2:
        owed = next(iter(speakers - {last["fromId"]}))
    at = _when(last)
    if owed and owed != last["fromId"] and at is not None and now - at >= unanswered_after:
        found.append(Stall(thread, UNANSWERED, tuple(sorted({last["fromId"], owed})),
                           last["seq"], waiting_for=owed, evidence_seq=moved))

    # 3 and 4 read the tail back to the last message that added a pointer.
    tail: list[dict[str, Any]] = []
    for message, new in zip(reversed(usable), reversed(added)):
        if new:
            break
        tail.append(message)
    tail.reverse()
    pair = {m["fromId"] for m in tail}
    if len(pair) == 2:
        parties = tuple(sorted(pair))
        turns = sum(1 for before, after in zip(tail, tail[1:])
                    if before["fromId"] != after["fromId"])
        recent = tail[-ACK_LOOP:]
        if (len(recent) == ACK_LOOP
                and all(a["fromId"] != b["fromId"] for a, b in zip(recent, recent[1:]))
                and all(0 < len(_said(m)) <= ACK_MAX and "?" not in _said(m) for m in recent)):
            found.append(Stall(thread, ACK_LOOPING, parties, last["seq"], evidence_seq=moved))
        elif turns >= max(2, int(exchange_limit)):
            found.append(Stall(thread, EXCHANGES, parties, last["seq"], evidence_seq=moved))
    return found


__all__ = ["ACK_LOOP", "ACK_LOOPING", "ACK_MAX", "CONDITIONS", "EXCHANGES", "EXCHANGE_LIMIT",
           "POINTERS", "REPEATED", "Stall", "TEXT_MAX", "UNANSWERED", "UNANSWERED_AFTER",
           "WINDOW", "pointers", "scan"]
