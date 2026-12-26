"""`collab resume` with no id: a picker, and a match on a few words (plan M5.4).

Plan §«Resume»: «`collab resume` with no ID – picker with project, goal, last
activity and host or guest status»; «“Resume yesterday's authentication work”
– matched on project, goal text and date; if two match, asks».

Everything here is read from THIS machine's saved state – `saved_sessions`
(no invites, no tokens), and the roster the session's listener last wrote
(`snapshot.json`) for the goal's objective – and nothing is resumed by this
module. It names candidates; the caller resumes the one chosen.

THE MATCH IS KEYWORDS, NOT A MODEL. Words of the request are compared with
each session's project, title and goal objective; a date word («today»,
«yesterday», a weekday, «last week», 2026-12-18) keeps only sessions last
active then. When more than one session scores best the caller must ASK: this
module never picks between equals, because resuming the wrong session starts
agents in the wrong repository.

The words of a goal are somebody's: they are shown through `scrub` and cut,
and never used for anything but this comparison.
"""
from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Callable

#: Words that say «resume» rather than which session.
STOP = frozenset({"resume", "continue", "the", "a", "an", "my", "our", "on", "of", "to", "with",
                  "work", "working", "session", "sessions", "back", "please", "s", "from", "and",
                  "that", "this", "where", "we", "left", "off", "i", "was", "were", "go"})

WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")

#: The most of a goal's objective shown in the picker.
GOAL_CHARS = 60


@dataclass(frozen=True)
class Candidate:
    session_id: str
    project: str
    title: str
    goal: str
    last_active: float          # epoch seconds; 0 when unknown
    role: str                   # "host" | "guest"
    path_exists: bool


def _goal_of(directory: Path) -> str:
    """The goal's objective from the roster snapshot; "" for anything unreadable.

    BOUNDED BEFORE IT IS PARSED (4 MiB), and a file nested past the parser's
    depth (RecursionError) is unreadable like any other: a hostile snapshot on
    disk crashed `collab resume` here before (A1)."""
    try:
        snapshot = json.loads((directory / "snapshot.json").read_bytes()[:4 * 1024 * 1024])
    except (OSError, ValueError, RecursionError, MemoryError):
        return ""
    goal = snapshot.get("goal") if isinstance(snapshot, dict) else None
    return str(goal.get("objective") or "") if isinstance(goal, dict) else ""


def _last_active(directory: Path) -> float:
    stamps = []
    for name in ("snapshot.json", "status.json", "hub.json", "profile.json", "inbox.jsonl"):
        try:
            stamps.append((directory / name).stat().st_mtime)
        except OSError:
            continue
    return max(stamps, default=0.0)


def candidates(home: Path | str | None = None) -> list[Candidate]:
    """The saved sessions of this home, newest activity first."""
    from .protocol import scrub
    from .saved_sessions import saved_sessions
    rows = saved_sessions(Path(home) if home else None)
    out = []
    for row in rows:
        directory = Path(row["home"]) / "sessions" / row["session_id"]
        # EVERY STRING A FILE NAMED IS CLEANED, the folder and the id included:
        # a working folder called «proj\x1b[2J…» reached the terminal (A2).
        out.append(Candidate(
            session_id=" ".join(scrub(str(row["session_id"])).split())[:64],
            project=" ".join(scrub(Path(str(row.get("working_path") or "")).name).split())[:60] or "?",
            title=" ".join(scrub(str(row.get("title") or "")).split())[:60],
            goal=" ".join(scrub(_goal_of(directory)).split()),
            last_active=_last_active(directory), role=str(row.get("role") or "guest"),
            path_exists=bool(row.get("path_exists"))))
    return sorted(out, key=lambda c: c.last_active, reverse=True)


def _ago(seconds: float) -> str:
    if seconds < 90:
        return "just now"
    for unit, size in (("d", 86400), ("h", 3600), ("min", 60)):
        if seconds >= size:
            return f"{int(seconds // size)}{unit} ago"
    return "just now"


def line(index: int, c: Candidate, now: float | None = None) -> str:
    """One picker row: project, goal, last activity, host or guest."""
    now = time.time() if now is None else now
    goal = (c.goal[:GOAL_CHARS - 1] + "…") if len(c.goal) > GOAL_CHARS else c.goal
    when = _ago(now - c.last_active) if c.last_active else "activity unknown"
    parts = [f"{index}. {c.project}", f"goal «{goal}»" if goal else "no goal",
             f"last active {when}", c.role]
    if c.title:
        parts.insert(1, c.title)
    if not c.path_exists:
        parts.append("working folder missing")
    return " · ".join(parts) + f"   [{c.session_id}]"


# --- the match ------------------------------------------------------------------------------

def _words(text: str) -> list[str]:
    return [w for w in re.findall(r"[a-z0-9]+", text.lower()) if w not in STOP]


def _day_window(words: list[str], text: str, today: date) -> tuple[date, date] | None:
    """The inclusive date range a request names, or None."""
    if "today" in words:
        return today, today
    if "yesterday" in words:
        day = today - timedelta(days=1)
        return day, day
    if "last" in text.lower().split() and "week" in words:
        return today - timedelta(days=7), today
    for index, name in enumerate(WEEKDAYS):
        if name in words:
            back = (today.weekday() - index) % 7 or 7
            day = today - timedelta(days=back)
            return day, day
    found = re.search(r"\b(\d{4})-(\d{2})-(\d{2})\b", text)
    if found:
        try:
            day = date(int(found.group(1)), int(found.group(2)), int(found.group(3)))
            return day, day
        except ValueError:
            return None
    return None


def match(found: list[Candidate], request: str, *, now: float | None = None) -> list[Candidate]:
    """The sessions that best fit `request`: one, several (ASK), or none.

    Score: how many of the request's words appear in a session's project,
    title and goal (as whole words or word prefixes of four letters and more,
    so «auth» finds «authentication»). A date word filters first. Only the
    best score is returned; ties are all returned, for the caller to ask.
    """
    now = time.time() if now is None else now
    words = _words(request)
    today = datetime.fromtimestamp(now).date()
    window = _day_window(words, request, today)
    date_words = {"today", "yesterday", "week", "last", *WEEKDAYS}
    keys = [w for w in words if w not in date_words and not re.fullmatch(r"\d{4}|\d{2}", w)]
    pool = found
    if window is not None:
        pool = [c for c in found if c.last_active
                and window[0] <= datetime.fromtimestamp(c.last_active).date() <= window[1]]
    if not keys:
        return pool if window is not None else []
    scored = []
    for c in pool:
        haystack = _words(" ".join((c.project, c.title, c.goal)))
        score = sum(1 for k in keys if any(h == k or (len(k) >= 4 and h.startswith(k))
                                           or (len(h) >= 4 and k.startswith(h)) for h in haystack))
        if score:
            scored.append((score, c))
    if not scored:
        return []
    best = max(score for score, _ in scored)
    return [c for score, c in scored if score == best]


def pick(found: list[Candidate], *, request: str = "", ask: Callable[[str], str] = input,
         out: Callable[[str], None] = print, now: float | None = None) -> str | None:
    """The session id to resume, or None. Never guesses between equals.

    With `request`: one best match is chosen; several are listed and the person
    asked; none says so. Without: the picker lists every saved session and asks.
    An empty or unrecognised answer resumes nothing.
    """
    shown = match(found, request, now=now) if request else found
    if not shown:
        out("no saved session matches that" if request else "no saved sessions here")
        return None
    if request and len(shown) == 1:
        out("resuming " + line(1, shown[0], now))
        return shown[0].session_id
    if request:
        out(f"{len(shown)} sessions match equally – which one?")
    for index, c in enumerate(shown, 1):
        out(line(index, c, now))
    try:
        answer = ask("number or session id (Enter: none): ").strip()
    except (EOFError, KeyboardInterrupt):
        return None
    if answer.isdigit() and 1 <= int(answer) <= len(shown):
        return shown[int(answer) - 1].session_id
    return next((c.session_id for c in shown if c.session_id == answer), None)


__all__ = ["Candidate", "candidates", "line", "match", "pick"]
