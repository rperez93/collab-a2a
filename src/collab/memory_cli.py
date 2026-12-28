"""`collab ask`: answer a question about the session from its timeline rows alone.

    collab ask "why did the plan change?" [--goal ID] [--since-last] [--json] [--explain]

READ-ONLY AND ROWS-ONLY (M5.2, the read path). There is no model here: this does
not phrase an answer, it SELECTS one. `--explain` puts the rows it selected to a
model, for a person at their own terminal who asks for it (`client/explain.py`);
the rows are printed all the same. It picks an intent from the question's words and says
which on its first line («reading this as: what is blocked»); when no rule
matches it says so and shows the rows that mention the question's words,
rather than answering something adjacent. What it cannot know it says it
cannot: test runs and reasoning
turns (not rows), anything said in chat.

ASKING IS A READ. No outbox, no operation, no cursor: the inbox's read
position, the feed's, and the «since you left» visit mark are all unchanged —
unless `--since-last` is given, which reads from the visit mark and then
moves it to what was read. The mark lives in this profile's directory, never
on the hub: nobody learns when somebody else last looked.

EVERY STRING FROM A ROW IS DATA, cleaned for the terminal at print time by
`protocol.scrub` (controls and the contract's reshaping characters), never
interpreted. Names are the hub's, cleaned there and again here.

BOUNDED, three ways: one page is the client's bounded read (1 MiB, 15 s, 5 s
between bytes); the whole exchange is `MAX_PAGES` pages and `DEADLINE`
seconds, checked between pages, and it says «stopped reading at seq N» when it
hits either; the answer printed is at most `EXCERPT_BYTES`, about the 8,000
tokens the plan allows, and it says how many rows it left out.
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any
from .private_dirs import private_text

#: The answer's excerpt budget: about 8,000 tokens at 4 bytes a token.
EXCERPT_BYTES = 32 * 1024
#: Pages read at most, of `PAGE` rows each, and the whole read's deadline.
PAGE = 500
MAX_PAGES = 40
DEADLINE = 10.0

VISIT_FILE = "memory_visit.json"

#: (intent, its words, the sentence that says it was picked).
#: (intent, its words, the sentence that says it was picked) — MOST SPECIFIC
#: FIRST, matched as WHOLE WORDS or word stems (review r3 client F11): «why is
#: the goal blocked?» is about what is blocked, not about plan changes; and
#: «shown» is not «own». A stem ends in «*»; anything else must be the word.
INTENTS = (
    ("decided", ("decid*", "decision*", "dissent*", "disput*"), "what was decided, and who disagreed"),
    ("blocked", ("block*", "stuck", "wait*", "paus*"), "what is blocked or paused"),
    ("done", ("verif*", "done", "report*", "finish*", "complet*"), "what was reported and verified"),
    ("holders", ("who", "hold*", "assign*", "own", "owns", "owner*", "handoff*", "hand*"),
     "who holds what"),
    ("unfinished", ("unfinish*", "open", "left", "remain*", "pending", "outstanding"),
     "what is unfinished"),
    ("changes", ("why", "chang*", "revis*", "revers*", "plan*"), "why the plan changed"),
)

CANNOT = "rows only: test runs, reasoning turns and chat are not in the timeline"

#: Rows of a dispute and of what was decided about it.
DECIDED = ("dispute.open", "decision.record", "decision.reopen", "dispute.expired")


def add_parser(sub: Any, add_session_flag: Any, func: Any) -> None:
    ask = sub.add_parser("ask", help="answer a question about the session from its record:"
                                     " read-only, no model")
    ask.add_argument("question", nargs="+", help="e.g. «why did the plan change?», «what is blocked?»")
    ask.add_argument("--goal", metavar="ID", help="only this goal's record")
    ask.add_argument("--since-last", action="store_true",
                     help="only what happened since you last asked with --since-last")
    ask.add_argument("--explain", action="store_true",
                     help="for a person at their own terminal: also have this participant's own CLI answer in a few"
                          " sentences from those rows; it costs a reasoning turn, and is off unless"
                          " orchestration_reasoner is on")
    ask.add_argument("--json", action="store_true", help="print the rows used and the coverage")
    add_session_flag(ask)
    ask.set_defaults(func=func)


# --- the visit mark: this machine's, never the hub's --------------------------

def visit_mark(profile: Any) -> int:
    """The timeline seq this participant last looked at here; 0 if never."""
    try:
        value = json.loads((Path(profile.dir) / VISIT_FILE).read_text()).get("seq", 0)
    except (OSError, ValueError, AttributeError):
        return 0
    return value if type(value) is int and value >= 0 else 0


def mark_visit(profile: Any, seq: int) -> None:
    """Move the visit mark to `seq` (never backwards)."""
    from .atomic import discard, scratch
    if seq <= visit_mark(profile):
        return
    path = Path(profile.dir) / VISIT_FILE
    tmp = scratch(path)
    try:
        private_text(tmp, json.dumps({"seq": int(seq), "at": time.time()}))
        tmp.replace(path)
    finally:
        discard(tmp)


# --- reading -------------------------------------------------------------------

def read_rows(hub, *, after: int = 0, pages: int | None = None) -> dict[str, Any]:
    """Every timeline row this reader may read after `after`, within the bounds.
    `{rows, names, complete_to_seq, full, stopped_at}` — `stopped_at` is the
    last seq read when a bound stopped the read early, else None. `pages`: fewer
    than `MAX_PAGES`, for a reader that cannot hold so many."""
    began = time.monotonic()
    rows: list[dict[str, Any]] = []
    names: dict[str, str] = {}
    cursor, complete, full, stopped = after, after, False, None
    strange = 0
    for _ in range(MAX_PAGES if pages is None else pages):
        page = hub.memory_timeline(after=cursor, limit=PAGE)
        for r in page.get("rows") or [] if isinstance(page.get("rows"), list) else []:
            if _understood(r):
                rows.append(r)
            else:
                strange += 1
        names.update({k: v for k, v in (page.get("names") or {}).items()
                      if isinstance(k, str) and isinstance(v, str)})
        complete, full = int(page.get("complete_to_seq") or 0), bool(page.get("full"))
        moved = int(page.get("cursor") or cursor)
        if moved <= cursor or moved >= complete:
            cursor = max(cursor, moved)
            break
        cursor = moved
        if time.monotonic() - began > DEADLINE:
            stopped = cursor
            break
    else:
        stopped = cursor
    return {"rows": rows, "names": names, "complete_to_seq": complete, "full": full,
            "stopped_at": stopped, "not_understood": strange}


def pick(question: str) -> tuple[str, str]:
    """(intent, its sentence) for the question, or ("", "") when none matches."""
    words = re.findall(r"[a-z]+", question.lower())

    def said(key: str) -> bool:
        if key.endswith("*"):
            return any(w.startswith(key[:-1]) for w in words)
        return key in words
    for intent, keys, sentence in INTENTS:
        if any(said(k) for k in keys):
            return intent, sentence
    return "", ""


def _understood(row: Any) -> bool:
    """A row of the shape this reads: anything else is skipped and counted,
    never a traceback (review r3 client F11)."""
    return (isinstance(row, dict) and isinstance(row.get("kind"), str)
            and isinstance(row.get("subject", ""), str)
            and isinstance(row.get("detail", {}), dict)
            and all(isinstance((row.get("detail") or {}).get(k, ""), str)
                    for k in ("target", "to", "owner", "result", "stage", "state", "action")))


def _words(question: str) -> list[str]:
    stop = {"the", "and", "what", "why", "who", "did", "was", "were", "has", "have", "for",
            "with", "about", "this", "that", "are", "our", "how"}
    return [w for w in re.findall(r"[a-z0-9_]{3,}", question.lower()) if w not in stop][:8]


def select(intent: str, rows: list[dict[str, Any]], question: str) -> list[dict[str, Any]]:
    if intent == "changes":
        # A plan changes by a revision, and by a decision about one: the revision that was
        # refused as going round in circles has its reason there and nowhere else.
        return [r for r in rows if r["kind"] == "goal.revise" or r["kind"] in DECIDED]
    if intent == "decided":
        return [r for r in rows if r["kind"] in DECIDED
                or (r["kind"] == "goal.revise" and r["detail"].get("result") == "dispute")]
    if intent == "blocked":
        return [r for r in rows if (r["kind"] == "goal.progress"
                                    and r["detail"].get("stage") == "blocked")
                or r["kind"] in ("assignments.pause", "assignments.resume")]
    if intent == "done":
        return [r for r in rows if r["kind"] in ("goal.complete", "goal.verify", "task.report",
                                                 "task.verify")]
    if intent == "holders":
        return [r for r in rows if (r["kind"] in ("goal.set", "goal.revise")
                                    and r["detail"].get("target"))
                or r["kind"] in ("goal.release", "task.handoff", "task.accept", "task.release")]
    if intent == "unfinished":
        closed = {r["subject"] for r in rows
                  if (r["kind"] == "goal.verify" and r["detail"].get("result") == "verified")
                  or r["kind"] == "goal.cancel"}
        ended = {r["subject"] for r in rows if r["kind"] in ("launch.status", "wake.status")}
        return [r for r in rows if (r["kind"] == "goal.set" and r["subject"] not in closed)
                or (r["kind"] in ("launch.request", "wake.request") and r["subject"] not in ended)]
    words = _words(question)
    return [r for r in rows if words and any(w in json.dumps(r).lower() for w in words)]


def line(row: dict[str, Any], names: dict[str, str]) -> str:
    """One row as one line: data, cleaned, never interpreted."""
    from .protocol import scrub
    who = lambda pid: names.get(pid or "", pid or "")       # noqa: E731
    d = row.get("detail") or {}
    bits = []
    for key in ("result", "stage", "state", "action"):
        if d.get(key):
            bits.append(str(d[key]))
    for key in ("target", "to", "owner"):
        if d.get(key):
            bits.append(f"{key} {who(d[key])}")
    for key in ("dispute", "question", "chosen", "objective", "title", "reason", "note"):
        if d.get(key):
            bits.append(f"{key}: {d[key]}")
    for key, said in (("dissent", who), ("evidence", str)):
        if isinstance(d.get(key), list) and d[key]:
            bits.append(f"{key} " + ", ".join(str(said(one)) for one in d[key][:16] if isinstance(one, str)))
    if d.get("notice"):
        bits.append("(the log went quiet after this)")
    rev = f" r{row['revision']}" if row.get("revision") else ""
    # OF THE HUB'S RECORD, and said to be: beside the local time that every other line of the dashboard has, 21:28 read as five hours on.
    at = str(row.get("at", ""))[:16]
    text = (f"{at + ' UTC' if at else ''} {who(row.get('actor'))} {row.get('kind')} "
            f"{row.get('subject')}{rev}: {' · '.join(bits)} [seq {row.get('seq')}]")
    return scrub(text)


def answer(question: str, read: dict[str, Any], goal: str | None = None) -> dict[str, Any]:
    """The answer, as data: what `run` prints, and what `--json` prints."""
    rows = read["rows"]
    if goal:
        rows = [r for r in rows if r.get("subject") == goal]
    intent, sentence = pick(question)
    chosen = select(intent, rows, question)
    head = (f"reading this as: {sentence}" if intent else
            "no rule matched – showing rows that mention: " + (", ".join(_words(question)) or "nothing"))
    lines, used, size = [], [], 0
    for row in reversed(chosen):                       # newest first into the budget
        said = line(row, read["names"])
        if size + len(said.encode()) + 1 > EXCERPT_BYTES:
            break
        lines.append(said)
        used.append(row)
        size += len(said.encode()) + 1
    lines.reverse()
    used.reverse()
    left_out = len(chosen) - len(used)
    return {"intent": intent or None, "head": head, "lines": lines, "rows": used,
            "left_out": left_out, "complete_to_seq": read["complete_to_seq"],
            "full": read["full"], "stopped_at": read["stopped_at"]}


def notes(read: dict[str, Any], found: dict[str, Any]) -> list[str]:
    """What an answer has to say about itself: what it left out and how far it read."""
    said = []
    if found["left_out"]:
        said.append(f"  … {found['left_out']} earlier row(s) left out to keep the answer short")
    if read["not_understood"]:
        said.append(f"  {read['not_understood']} row(s) not understood, left out")
    if found["stopped_at"] is not None:
        said.append(f"stopped reading at seq {found['stopped_at']}: the record is longer than one "
                    "question reads")
    if found["full"]:
        said.append(f"the record ends at seq {found['complete_to_seq']}: the timeline is full")
    said.append(f"Coverage through seq {found['complete_to_seq']} for events available to you; {CANNOT}.")
    return said


def a_person() -> bool:
    """Is this at a terminal, with no coding agent above it?

    A CONVENTION AGAINST ACCIDENTS, NOT A PROOF of a person: an agent reads the rows itself, and one
    in a loop would spend the hour's turns. A pane of a tmux server that an agent started passes, and
    so does a detached terminal (review R13-6). Panes are not refused, since people work in them and
    who started their server cannot be told for certain. What passing for a person buys is at most
    half of the hour's reasoning turns (`client/explain.py`)."""
    from . import owner
    from .launch_cli import stdio_is_a_terminal
    # `nobody_above` AND NOT `current() is None`: that is also the answer where one above did not say what it is, and in a turn
    # that a daemon of ours started.
    return all(stdio_is_a_terminal()) and owner.nobody_above()


def explain(question: str, found: dict[str, Any], profile: Any) -> Any:
    """The rows of an answer, in a model's sentences, or why not (`client/explain.py`)."""
    from .cli import _client
    from .client.explain import Asking, ends_with_its_asker
    rows = [(row["seq"], said) for row, said in zip(found["rows"], found["lines"]) if type(row.get("seq")) is int]
    with ends_with_its_asker():
        return Asking(profile, hub=lambda: _client(profile)).ask(question, rows)


def run(args: Any, profile: Any) -> int:
    from .cli import _client, dim, fail
    from .client.hub_client import HubError, OpRefused
    from .protocol import scrub

    question = " ".join(args.question)
    after = visit_mark(profile) if args.since_last else 0
    try:
        with _client(profile) as hub:
            read = read_rows(hub, after=after)
            counts = hub.memory_summary(f"since:{after}").get("counts") if args.since_last else None
    except (HubError, OpRefused) as exc:
        fail(f"no answer from the hub, so nothing to read: {scrub(str(exc))[:200]}")
        return 1
    if counts is not None and not (isinstance(counts, dict) and all(
            isinstance(k, str) and type(v) is int for k, v in counts.items())):
        counts, read["not_understood"] = {}, read["not_understood"] + 1
    found = answer(question, read, args.goal)
    if args.since_last:
        mark_visit(profile, read["stopped_at"] or read["complete_to_seq"])
    explained, why_not = None, ""
    if getattr(args, "explain", False):
        if a_person():
            explained = explain(question, found, profile)
            why_not = explained.reason()
        else:
            why_not = "--explain is for a person at their own terminal; read the rows"
    if args.json:
        print(json.dumps({k: found[k] for k in ("intent", "rows", "left_out", "complete_to_seq",
                                                 "full", "stopped_at")}
                         | {"names": read["names"], "since": after if args.since_last else None,
                            "counts": counts, "not_understood": read["not_understood"]}
                         | ({"explained": {"text": explained.text, "cites": list(explained.cites)} if explained and explained.text
                             else None, "not_explained": why_not} if getattr(args, "explain", False) else {})))
        return 0
    print(f"{scrub(question)[:200]}   (record complete to seq {found['complete_to_seq']})")
    print(dim(found["head"]))
    if counts is not None:
        print(dim("since you last asked: " + (", ".join(f"{n} {scrub(label)}" for label, n in counts.items())
                                              or "nothing new")))
    if explained is not None and explained.text:
        # A MODEL'S WORDS, cleaned like any peer's, and said to be that; the rows stay under them.
        print("  " + " ".join(scrub(explained.text).split()))
        print(dim(f"  in the words of a model, from the row{'s' if len(explained.cites) > 1 else ''} at seq "
                  f"{', '.join(map(str, explained.cites))}"
                  + (f"; it was given the newest {len(explained.sent)} of these {len(found['rows'])}"
                     if len(explained.sent) < len(found["rows"]) else "") + ":"))
    elif why_not:
        print(dim(f"  {scrub(why_not)}"))
    for said in found["lines"] or ["nothing in the record answers that"]:
        print(f"  {said}")
    for said in notes(read, found):
        print(dim(said))
    return 0
