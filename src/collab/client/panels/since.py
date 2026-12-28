"""SINCE YOU LEFT: a recap of what happened between this viewer's last close and now.

The «last seen» cursor is a file of its own in the participant's state
directory (``dashboard-seen.json``), separate from the inbox's read marks:
opening the dashboard, or reading the recap, moves no read position, so a
worker or `collab inbox` still sees every message as unread that was.
The cursor moves only when the dashboard closes.

AND WHAT THE SESSION'S RECORD SAYS, per user (M5.3). The hub keeps a timeline
of what happened to the work – goals revised, reported, verified, cancelled,
released; tasks reported, verified, handed off; pauses; blocked goals;
launches or wakes that failed – and counts it for THIS reader, over the rows
it may read, after the visit mark this machine keeps (`memory_cli.visit_mark`;
the mark lives here, never at the hub). Fetched once when the dashboard opens,
OFF the UI thread (`start_hub_fetch`); when it closes, the mark moves to the
`complete_to_seq` of that answer – what was shown, never further and never
back (`memory_cli.mark_visit`). An older hub without the route, a hub that
cannot be reached, or a mark the hub does not hold yet: «not read (hub did not
answer)» – never zeros that mean «unknown». Read and empty: «nothing new». A
first visit (no mark yet) shows no record lines: the whole record is not
«since» anything.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
import json
import os
from pathlib import Path
import time

from . import Context, Line, flow, private_to_others
from ...private_dirs import private_text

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
    #: The hub's per-reader counts since this machine's visit mark (M5.3), or
    #: None when they were not (yet) read; `record_to` is the answer's
    #: `complete_to_seq` – where the mark moves when the dashboard closes.
    record: dict[str, int] | None = None
    record_from: int | None = None
    record_to: int | None = None
    #: The record was asked for and could not be read.
    record_failed: bool = False
    #: Said once with the record: a mark that was ahead of it and was reset.
    record_note: str = ""


#: The longest record label drawn; the hub's are a fixed vocabulary well under it.
LABEL_CHARS = 40


#: Said once, when a visit mark found ahead of the session's record is reset.
RESET_NOTE = "your since-you-left marker was ahead of the session's record and was reset"


def _head(profile) -> int | None:
    """The committed head this reader already holds: the roster snapshot's `seq`."""
    import json
    from pathlib import Path
    try:
        seq = json.loads((Path(profile.dir) / "snapshot.json").read_bytes()[:4 * 1024 * 1024]).get("seq")
    except (OSError, ValueError, RecursionError, AttributeError):
        return None
    return seq if type(seq) is int and seq >= 0 else None


def _reset_mark(profile, seq: int) -> None:
    """Put the visit mark AT `seq`, backwards included – only for a mark the hub has
    said is past its record (`mark_visit` never moves back, by design)."""
    import json
    import time as clock
    from pathlib import Path
    from ... import memory_cli
    from ...atomic import discard, scratch
    path = Path(profile.dir) / memory_cli.VISIT_FILE
    tmp = scratch(path)
    try:
        private_text(tmp, json.dumps({"seq": int(seq), "at": clock.time()}))
        tmp.replace(path)
    finally:
        discard(tmp)


def fetch_record(profile) -> dict | None:
    """`{counts, from, to, note}` from the hub's «since:<visit mark>», or None when it
    cannot be told.

    `to` – where the mark moves at close – is the answer's `complete_to_seq`, but
    never below `from` and never past the committed head this reader holds (the
    snapshot's `seq`): a hub answering 10**12 moved the mark there, every later
    visit asked past the record, and the panel said «not read» for ever (A3).
    A mark ALREADY past the record – the hub refuses it, naming its head – is
    reset to that head once and the read retried; `note` says so, once.
    """
    import re
    from ... import memory_cli
    from ..light_http import LightError, get_json   # not HubClient: see light_http
    mark, note = memory_cli.visit_mark(profile), ""

    def summary(seq: int) -> Any:
        return get_json(profile, "/ext/collab/v1/memory/summary", params={"scope": f"since:{seq}"},
                        maximum=1024 * 1024)
    try:
        try:
            answer = summary(mark)
        except LightError as exc:
            found = re.search(r"invalid_since.*?seq from 0 to (\d+)", str(exc))
            if not found or int(found.group(1)) >= mark:
                raise
            mark, note = int(found.group(1)), RESET_NOTE
            _reset_mark(profile, mark)
            answer = summary(mark)
    except Exception:  # noqa: BLE001 – an older hub, no route, a silent hub: «not read»
        return None
    counts = answer.get("counts") if isinstance(answer, dict) else None
    to = answer.get("complete_to_seq") if isinstance(answer, dict) else None
    if not isinstance(counts, dict) or type(to) is not int:
        return None
    head = _head(profile)
    to = max(mark, to if head is None else min(to, head))
    clean = {str(k)[:LABEL_CHARS]: int(v) for k, v in counts.items()
             if isinstance(k, str) and type(v) is int and v > 0}
    return {"counts": clean, "from": mark, "to": to, "note": note}


def start_hub_fetch(tui) -> None:
    """Read the record on a thread; the recap is REPLACED when it lands, so the
    frame key (its id) moves exactly once."""
    import dataclasses
    import threading
    dash, profile = tui.dash, tui.model.profile
    if dash is None or not getattr(profile, "url", "") or not getattr(profile, "token", ""):
        return

    def go() -> None:
        found = fetch_record(profile)
        base = dash.recap if isinstance(dash.recap, Recap) else Recap(None, None)
        if found is None:
            dash.recap = dataclasses.replace(base, record_failed=True)
            return
        dash.recap = dataclasses.replace(base, record=found["counts"], record_from=found["from"],
                                         record_to=found["to"], record_note=found.get("note", ""))

    threading.Thread(target=go, daemon=True, name="collab-dashboard-record").start()


def close_record(profile, rc) -> None:
    """Move the visit mark to what was shown; never further, never back."""
    if isinstance(rc, Recap) and type(rc.record_to) is int:
        from ... import memory_cli
        memory_cli.mark_visit(profile, rc.record_to)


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
    private_text(tmp, json.dumps({"seq": int(seq), "at": time.time() if now is None else now}))
    os.replace(tmp, path)


def recap(directory: Path, inbox, ctx_like) -> Recap:
    """Count what arrived after the cursor, without marking anything read."""
    from ...protocol import KIND_CHAT, KIND_HELLO, KIND_OP, KIND_TASK
    seq, at = read_cursor(directory)
    if seq is None:
        return Recap(None, None)
    events = inbox.after(seq, limit=MAX_EVENTS)
    counts = {"messages": 0, "done": 0, "failed": 0, "claimed": 0, "questions to you": 0, "new tasks": 0, "joined": 0}
    for env in events:
        if private_to_others(env, ctx_like):
            continue
        if env.kind == KIND_CHAT:
            counts["messages"] += 1
        elif env.kind == KIND_HELLO:
            counts["joined"] += 1
        elif env.kind == KIND_OP:
            op = env.body.get("op") if isinstance(env.body, dict) else None
            if isinstance(op, dict) and op.get("kind") == "intake.clarify" and env.to_id and env.to_id == ctx_like.me_id:
                counts["questions to you"] += 1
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


#: One of each. The hub's labels are its own few, all in the plural («goals verified or rejected»).
ONE = {"messages": "message", "questions": "question", "goals": "goal", "tasks": "task", "launches": "launch", "wakes": "wake",
       "pauses": "pause", "decisions": "decision", "disputes": "dispute", "edits": "edit"}


def counted(n: int, name: str) -> str:
    """«1 question to you», «2 questions to you»: it said «1 questions to you»."""
    return f"{n} " + (" ".join(ONE.get(word, word) for word in name.split(" ")) if n == 1 else name)


def _record_words(rc: Recap | None) -> list[str]:
    if rc is None or rc.record is None or not rc.record_from:
        return []          # not read, or a first visit: the whole record is not «since» anything
    return [counted(n, label) for label, n in rc.record.items() if n]


def summary(rc: Recap | None) -> str:
    if rc is None or rc.since_seq is None:
        return "first visit – nothing to compare with yet"
    words = [counted(n, name) for name, n in rc.counts.items() if n] + _record_words(rc)
    when = time.strftime("%H:%M", time.localtime(rc.since_at)) if rc.since_at else "last close"
    body = " · ".join(words) if words else "nothing new"
    return f"since {when}: {'at least ' if rc.truncated else ''}{body}"


def render(ctx: Context, width: int, height: int) -> list[Line]:
    rc = ctx.recap
    if rc is None or rc.since_seq is None:
        return flow([(summary(rc), "dim")], width, height)
    when = time.strftime("%H:%M", time.localtime(rc.since_at)) if rc.since_at else "last close"
    lines: list[Line] = [(f"since {when}", "accent")]
    shown = [(counted(n, name), "bad" if name == "failed" else "text") for name, n in rc.counts.items() if n]
    apart = rc.record_failed or bool(rc.record is not None and rc.record_from and (rc.record_note or _record_words(rc)))
    # ONCE, where there is nothing in either: a heading over a second «nothing new» said it again.
    lines += shown or ([] if apart and not rc.record_failed else [("nothing new", "dim")])
    if rc.record_failed:
        lines.append(("on the session's record: not read (hub did not answer)", "dim"))
    elif apart:
        if rc.record_note:
            lines.append((rc.record_note, "warn"))
        record = _record_words(rc)
        lines.append(("on the session's record:", "accent"))
        lines += [(text, "bad" if "fail" in text or "blocked" in text else "text") for text in record] \
            or [("nothing new", "dim")]
    if rc.truncated:
        lines.append((f"(at least: only the last {MAX_EVENTS} events were read)", "dim"))
    return flow(lines, width, height)
