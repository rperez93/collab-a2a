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
                       pointer – WHOEVER ELSE SPOKE in between. Only a thread of
                       exactly two was looked at, so one remark by a third hid
                       any debate, and three agents going round were never seen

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

import hashlib
import re
from dataclasses import dataclass
from datetime import datetime
from itertools import combinations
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
#: How far back pointers are REMEMBERED: a pointer cited 300 messages ago is
#: still not new. Wider than `WINDOW` on purpose – with one window for both,
#: a thread past 200 messages forgot its early pointers, every later «see
#: #12» counted as new evidence, and the finding's key moved with each
#: message (R7C-8). Past this many messages a caller that wants a steady key
#: passes `first_seq`.
REMEMBER = 2000
#: How much of each OLDER message is searched for pointers. The newest
#: `WINDOW` are read to `TEXT_MAX`; the 1,800 before them only this far –
#: a pointer is cited near the start of a message far more often than after
#: two thousand characters, and reading them all in full cost 0.49 s of CPU
#: a scan on a flooded thread, for every such thread at every pass (R8C-9).
OLDER_TEXT_MAX = 256

POINTERS = (
    re.compile(r"\b(?=[0-9a-f]*[0-9])(?=[0-9a-f]*[a-f])[0-9a-f]{7,40}\b"),   # a commit id
    re.compile(r"https?://[^\s<>\"']{4,200}"),                               # a link
    re.compile(r"(?<![\w#])#\d{1,9}\b"),                                     # an event or PR number
    # An id: tr_88, d_12, op_3fa9…. With a DIGIT in it: without that every
    # snake_case word was a pointer, and twelve turns of «no, read_turn is
    # wrong» with a new identifier each looked like evidence arriving (R7C-8).
    re.compile(r"\b[a-z]{1,6}_(?=[0-9a-zA-Z]*[0-9])[0-9a-zA-Z]{2,40}\b"),
    # A place in a file: src/collab/cli.py:120. Eight turns each citing a new
    # line were «no new evidence» until this was a shape too.
    re.compile(r"(?<![\w/.-])[\w./-]{1,120}\.[A-Za-z]{1,5}:\d{1,7}\b"),
)

#: And GENEROUSLY, since what follows a stall is an interruption (R3.5): a file by its path, what a test run
#: came to, output pasted between fences. Each with what a text must hold to be searched for it at all: tried
#: on every text they made a scan of a flooded thread half as dear again.
MORE_POINTERS = (
    ("/", re.compile(r"(?<![\w/.~-])(?:~?/)?(?:[\w.-]{1,60}/){1,12}[\w.-]{1,60}\.[A-Za-z]{1,5}(?!:\d|\w)")),
    ("ed", re.compile(r"\b\d{1,7} (?:passed|failed)\b")),
    ("```", re.compile(r"```[^`]{8,400}```")),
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
    #: FOR `debate_unanswered` IT IS THE WAITING MESSAGE'S OWN SEQ: the finding
    #: is «this message waits», and that names itself. Keyed by the thread's
    #: first message, it moved whenever the reader's memory of the thread began
    #: somewhere else – after a restart behind 2,000 other lines the same
    #: question about the same message was put to the same participant a second
    #: time, and the hub took it as new evidence (review R10C-2).
    evidence_seq: int = 0
    #: True when no pointer was ever seen and the key is only where THIS reader's
    #: record of the thread begins: stable while it runs, not across a restart or
    #: between two readers. Whoever sends on such a key should prefer one the hub
    #: already holds for the same thread and condition.
    floor_keyed: bool = False


def said(env: Any) -> str:
    """The text of a message as the checks may read it: NONE of a summary that a model wrote of the debate
    (`debate_summary`). It cites the debate's own messages by number, and each was a pointer that nobody had
    cited before: the thread «moved» by being summed up. Whoever marks a message of their own so only keeps
    what it cites from counting for them."""
    body = env.body if isinstance(env.body, dict) else {}
    return "" if "debate_summary" in body or not isinstance(env.text, str) else env.text[:TEXT_MAX]


def pointers(message: dict[str, Any], *, limit: int = TEXT_MAX) -> frozenset[str]:
    """The evidence pointers one message carries, by shape."""
    found: set[str] = set()
    text = message.get("text")
    if isinstance(text, str):
        head = text[:limit]
        for shape in POINTERS:
            found.update(match.group(0).lower() for match in shape.finditer(head))
        for needle, shape in MORE_POINTERS:
            if needle in head:
                # A long one by its digest: every pointer of a thread is remembered.
                found.update(one if len(one) <= 160 else hashlib.sha256(one.encode("utf-8", "replace")).hexdigest()[:24]
                             for one in (match.group(0).lower() for match in shape.finditer(head)))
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
        try:
            return float(stamp)
        except OverflowError:
            return None
    if not isinstance(stamp, str):
        return None
    try:
        return datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


#: Of a thread with many voices, those that spoke most are looked at two by two.
VOICES = 8


def _back_and_forth(spoke: list[str]) -> tuple[int, tuple[str, ...]]:
    """(how often it went from one to the other, the two), of the two in `spoke` who did so most."""
    most = sorted(sorted(set(spoke)), key=lambda who: -spoke.count(who))[:VOICES]
    best: tuple[int, tuple[str, ...]] = (0, ())
    for one, other in combinations(sorted(most), 2):
        between = [who for who in spoke if who in (one, other)]
        turns = sum(a != b for a, b in zip(between, between[1:]))
        if turns > best[0]:
            best = turns, (one, other)
    return best


def scan(thread: str, messages: Iterable[dict[str, Any]], *, now: float,
         unanswered_after: float = UNANSWERED_AFTER,
         exchange_limit: int = EXCHANGE_LIMIT, first_seq: int | None = None,
         cited_before: Iterable[str] = (), moved_before: int | None = None) -> list[Stall]:
    """The stalls one thread shows, at most one per condition.

    `messages` are the thread's chat events as the hub serves them (`fromId`,
    `toId`, `text`, `ts`, `seq`, `body`), in any order; anything that is not a
    message from an identified participant is skipped. Reads the newest
    `WINDOW` of them.

    A caller that holds only the tail of a thread says what it remembers of the
    rest: `first_seq`, the pointers already cited by messages it no longer
    holds (`cited_before`), and the seq of the last of those that added one
    (`moved_before`). Without them a `#12` repeated after the first one had
    left the caller's 200 messages counted as new evidence, and the key went
    from 1 to 150 (R10C-2) – `REMEMBER` below cannot help a caller that hands
    over fewer messages than it.
    """
    if not isinstance(messages, (list, tuple)):
        return []                               # a hub that sent something else: no thread
    usable = [m for m in messages
              if isinstance(m, dict) and isinstance(m.get("fromId"), str) and m["fromId"]
              and isinstance(m.get("seq"), int) and not isinstance(m.get("seq"), bool)]
    usable.sort(key=lambda m: m["seq"])
    if not usable:
        return []
    # THE KEY'S FLOOR: the thread's first message as far as the caller knows
    # it. Taken BEFORE anything is cut off, so it does not move as the thread
    # grows.
    floor = usable[0]["seq"] if first_seq is None else int(first_seq)
    usable = usable[-REMEMBER:]

    # What each message ADDED: pointers the thread had not seen before it.
    seen: set[str] = {p for p in cited_before if isinstance(p, str)} if not isinstance(cited_before, str) else set()
    added: list[frozenset[str]] = []
    older = len(usable) - WINDOW
    for index, message in enumerate(usable):
        new = pointers(message, limit=OLDER_TEXT_MAX if index < older else TEXT_MAX) - seen
        seen |= new
        added.append(frozenset(new))
    earlier = moved_before if type(moved_before) is int and moved_before > 0 else None
    moved = next((m["seq"] for m, new in zip(reversed(usable), reversed(added)) if new), earlier or floor)
    #: No pointer anywhere this reader knows of: the key is only its own floor.
    floored = earlier is None and not any(added)
    usable, added = usable[-WINDOW:], added[-WINDOW:]
    last = usable[-1]
    found: list[Stall] = []

    # 1. The same words again from the same participant, with nothing new.
    said: dict[tuple[str, str], int] = {}
    for message, new in zip(usable, added):
        key = (message["fromId"], _said(message))
        if key[1] and key in said and not new and len(key[1]) > ACK_MAX:
            others = sorted({m["fromId"] for m in usable} - {message["fromId"]})
            found.append(Stall(thread, REPEATED,
                               tuple(sorted({message["fromId"], *others[:1]})), message["seq"],
                               evidence_seq=moved, floor_keyed=floored))
            break
        said.setdefault(key, message["seq"])

    # 2. The last message waits for ONE other participant, and has waited.
    speakers = {m["fromId"] for m in usable}
    owed = last.get("toId") if isinstance(last.get("toId"), str) and last.get("toId") else ""
    if not owed and len(speakers) == 2:
        owed = next(iter(speakers - {last["fromId"]}))
    at = _when(last)
    # ONLY SOMETHING THAT ASKS. «done, merged» / «thanks!» is the end of a
    # thread, not a message waiting for its answer: without this every closed
    # conversation between two people was raised ten minutes later (R7C-8).
    # A question mark, in any script that has one.
    # NOT «it was addressed to somebody»: a direct message always is, so a
    # closing «thanks!» sent by name was still waiting for its answer (R8C-9).
    asks = any(mark in _said(last) for mark in ("?", "？", "؟", "¿"))
    if (owed and owed != last["fromId"] and asks and at is not None
            and now - at >= unanswered_after):
        found.append(Stall(thread, UNANSWERED, tuple(sorted({last["fromId"], owed})),
                           last["seq"], waiting_for=owed, evidence_seq=last["seq"]))

    # 3 and 4 read the tail back to the last message that added a pointer.
    tail: list[dict[str, Any]] = []
    for message, new in zip(reversed(usable), reversed(added)):
        if new:
            break
        tail.append(message)
    tail.reverse()
    recent = tail[-ACK_LOOP:]
    if (len(recent) == ACK_LOOP and len({m["fromId"] for m in recent}) == 2
            and all(a["fromId"] != b["fromId"] for a, b in zip(recent, recent[1:]))
            and all(0 < len(_said(m)) <= ACK_MAX and "?" not in _said(m) for m in recent)):
        found.append(Stall(thread, ACK_LOOPING, tuple(sorted({m["fromId"] for m in recent})), last["seq"],
                           evidence_seq=moved, floor_keyed=floored))
    else:
        turns, parties = _back_and_forth([m["fromId"] for m in tail])
        if turns >= max(2, int(exchange_limit)):
            found.append(Stall(thread, EXCHANGES, parties, last["seq"], evidence_seq=moved, floor_keyed=floored))
    return found


__all__ = ["ACK_LOOP", "ACK_LOOPING", "ACK_MAX", "CONDITIONS", "EXCHANGES", "EXCHANGE_LIMIT",
           "OLDER_TEXT_MAX", "POINTERS", "REMEMBER", "REPEATED", "Stall", "TEXT_MAX", "UNANSWERED", "UNANSWERED_AFTER",
           "WINDOW", "pointers", "scan"]
