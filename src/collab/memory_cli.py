"""`collab ask`: answer a question about the session from its timeline rows alone.

    collab ask "why did the plan change?" [--goal ID] [--since-last] [--json]

READ-ONLY AND ROWS-ONLY (M5.2, the read path). There is no model here: the
plan's reasoner (R3.6, R3.7) does not exist yet, so this does not phrase an
answer, it SELECTS one. It picks an intent from the question's words and says
which on its first line («reading this as: what is blocked»); when no rule
matches it says so and shows the rows that mention the question's words,
rather than answering something adjacent. What it cannot know it says it
cannot: decisions and dissent (no such kinds yet), test runs and reasoning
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

#: The answer's excerpt budget: about 8,000 tokens at 4 bytes a token.
EXCERPT_BYTES = 32 * 1024
#: Pages read at most, of `PAGE` rows each, and the whole read's deadline.
PAGE = 500
MAX_PAGES = 40
DEADLINE = 10.0

VISIT_FILE = "memory_visit.json"

#: (intent, its words, the sentence that says it was picked).
INTENTS = (
    ("changes", ("why", "chang", "revis", "revers", "plan"), "why the plan changed"),
    ("blocked", ("block", "stuck", "wait", "paus"), "what is blocked or paused"),
    ("unfinished", ("unfinish", "open", "left", "remain", "pending", "outstanding"),
     "what is unfinished"),
    ("done", ("verif", "done", "report", "finish", "complet"), "what was reported and verified"),
    ("holders", ("who", "hold", "assign", "own", "handoff", "hand"), "who holds what"),
)

CANNOT = ("rows only: decisions and dissent, test runs, reasoning turns and chat are not in "
          "the timeline")


def add_parser(sub: Any, add_session_flag: Any, func: Any) -> None:
    ask = sub.add_parser("ask", help="answer a question about the session from its record:"
                                     " read-only, no model")
    ask.add_argument("question", nargs="+", help="e.g. «why did the plan change?», «what is blocked?»")
    ask.add_argument("--goal", metavar="ID", help="only this goal's record")
    ask.add_argument("--since-last", action="store_true",
                     help="only what happened since you last asked with --since-last")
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
        tmp.write_text(json.dumps({"seq": int(seq), "at": time.time()}))
        tmp.replace(path)
    finally:
        discard(tmp)


# --- reading -------------------------------------------------------------------

def read_rows(hub, *, after: int = 0) -> dict[str, Any]:
    """Every timeline row this reader may read after `after`, within the bounds.
    `{rows, names, complete_to_seq, full, stopped_at}` — `stopped_at` is the
    last seq read when a bound stopped the read early, else None."""
    began = time.monotonic()
    rows: list[dict[str, Any]] = []
    names: dict[str, str] = {}
    cursor, complete, full, stopped = after, after, False, None
    for _ in range(MAX_PAGES):
        page = hub.memory_timeline(after=cursor, limit=PAGE)
        rows.extend(r for r in page.get("rows") or [] if isinstance(r, dict))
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
            "stopped_at": stopped}


def pick(question: str) -> tuple[str, str]:
    """(intent, its sentence) for the question, or ("", "") when none matches."""
    words = question.lower()
    for intent, keys, sentence in INTENTS:
        if any(k in words for k in keys):
            return intent, sentence
    return "", ""


def _words(question: str) -> list[str]:
    stop = {"the", "and", "what", "why", "who", "did", "was", "were", "has", "have", "for",
            "with", "about", "this", "that", "are", "our", "how"}
    return [w for w in re.findall(r"[a-z0-9_]{3,}", question.lower()) if w not in stop][:8]


def select(intent: str, rows: list[dict[str, Any]], question: str) -> list[dict[str, Any]]:
    if intent == "changes":
        return [r for r in rows if r["kind"] == "goal.revise"]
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
    for key in ("objective", "title", "reason", "note"):
        if d.get(key):
            bits.append(f"{key}: {d[key]}")
    if d.get("notice"):
        bits.append("(the log went quiet after this)")
    rev = f" r{row['revision']}" if row.get("revision") else ""
    text = (f"{str(row.get('at', ''))[:16]} {who(row.get('actor'))} {row.get('kind')} "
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
    found = answer(question, read, args.goal)
    if args.since_last:
        mark_visit(profile, read["stopped_at"] or read["complete_to_seq"])
    if args.json:
        print(json.dumps({k: found[k] for k in ("intent", "rows", "left_out", "complete_to_seq",
                                                 "full", "stopped_at")}
                         | {"names": read["names"], "since": after if args.since_last else None,
                            "counts": counts}))
        return 0
    print(f"{scrub(question)[:200]}   (record complete to seq {found['complete_to_seq']})")
    print(dim(found["head"]))
    if counts is not None:
        print(dim("since you last asked: " + (", ".join(f"{n} {label}" for label, n in counts.items())
                                              or "nothing new")))
    for said in found["lines"] or ["nothing in the record answers that"]:
        print(f"  {said}")
    if found["left_out"]:
        print(dim(f"  … {found['left_out']} earlier row(s) left out to keep the answer short"))
    if found["stopped_at"] is not None:
        print(dim(f"stopped reading at seq {found['stopped_at']}: the record is longer than one "
                  "question reads"))
    if found["full"]:
        print(dim(f"the record ends at seq {found['complete_to_seq']}: the timeline is full"))
    print(dim(f"Coverage through seq {found['complete_to_seq']} for events available to you; "
              f"{CANNOT}."))
    return 0
