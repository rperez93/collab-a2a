"""SINCE YOU LEFT: a recap of what happened between this viewer's last close and now.

The «last seen» cursor is a file of its own in the participant's state
directory (``dashboard-seen.json``), separate from the inbox's read marks:
opening the dashboard, or reading the recap, moves no read position, so a
worker or `collab inbox` still sees every message as unread that was.
The cursor moves only when the dashboard closes.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import time

from . import Context, Line, private_to_others

CURSOR = "dashboard-seen.json"
#: Events read for one recap. A week of a busy session is a few thousand; the
#: recap says «at least» past this rather than reading without end.
MAX_EVENTS = 2000


@dataclass
class Recap:
    since_seq: int | None
    since_at: float | None
    counts: dict[str, int] = field(default_factory=dict)
    truncated: bool = False


def read_cursor(directory: Path) -> tuple[int | None, float | None]:
    try:
        raw = (Path(directory) / CURSOR).read_bytes()[:4096]
        data = json.loads(raw)
        seq, at = data.get("seq"), data.get("at")
        return (seq if type(seq) is int and seq >= 0 else None,
                float(at) if isinstance(at, (int, float)) else None)
    except (OSError, ValueError, AttributeError):
        return None, None


def write_cursor(directory: Path, seq: int, now: float | None = None) -> None:
    """Atomically: a crash mid-write must not leave a cursor that reads as «never»."""
    path = Path(directory) / CURSOR
    tmp = path.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps({"seq": int(seq), "at": time.time() if now is None else now}))
    os.replace(tmp, path)


def recap(directory: Path, inbox, ctx_like) -> Recap:
    """Count what arrived after the cursor, without marking anything read."""
    from ...protocol import KIND_CHAT, KIND_HELLO, KIND_TASK
    seq, at = read_cursor(directory)
    if seq is None:
        return Recap(None, None)
    events = inbox.after(seq, limit=MAX_EVENTS)
    counts = {"messages": 0, "done": 0, "failed": 0, "claimed": 0, "new tasks": 0, "joined": 0}
    for env in events:
        if private_to_others(env, ctx_like):
            continue
        if env.kind == KIND_CHAT:
            counts["messages"] += 1
        elif env.kind == KIND_HELLO:
            counts["joined"] += 1
        elif env.kind == KIND_TASK:
            body = env.body or {}
            state = str(body.get("state", ""))
            if state.endswith("COMPLETED"):
                counts["done"] += 1
            elif state.endswith("FAILED") or state.endswith("REJECTED"):
                counts["failed"] += 1
            elif body.get("action") == "claim":
                counts["claimed"] += 1
            elif body.get("action") in ("create", "propose", "add"):
                counts["new tasks"] += 1
    return Recap(seq, at, counts, truncated=len(events) >= MAX_EVENTS)


def summary(rc: Recap | None) -> str:
    if rc is None or rc.since_seq is None:
        return "first visit – nothing to compare with yet"
    words = [f"{n} {name}" for name, n in rc.counts.items() if n]
    when = time.strftime("%H:%M", time.localtime(rc.since_at)) if rc.since_at else "last close"
    body = " · ".join(words) if words else "nothing new"
    return f"since {when}: {'at least ' if rc.truncated else ''}{body}"


def render(ctx: Context, width: int, height: int) -> list[Line]:
    rc = ctx.recap
    if rc is None or rc.since_seq is None:
        return [(summary(rc), "dim")]
    when = time.strftime("%H:%M", time.localtime(rc.since_at)) if rc.since_at else "last close"
    lines: list[Line] = [(f"since {when}", "accent")]
    shown = [(f"{n} {name}", "bad" if name == "failed" else "text") for name, n in rc.counts.items() if n]
    lines += shown or [("nothing new", "dim")]
    if rc.truncated:
        lines.append((f"(at least: only the last {MAX_EVENTS} events were read)", "dim"))
    return lines
