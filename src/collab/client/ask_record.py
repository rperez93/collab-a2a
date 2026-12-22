"""`?` in the dashboard: a question to the session's record, answered with its rows (M5.2).

WHAT `collab ask` DOES, with its own functions (`memory_cli.answer`, `line`, `notes`): no
model, and rows this participant may read, as the hub decides at that moment. Here they
take the dashboard's body while the question is open.

IT LEAVES NO TRACE. No read position moves, the «since you left» mark neither; no file is
written; closed, the question and its rows are gone.

READ OFF THE DRAWING THREAD, one at a time, by the dashboard's own reader (`light_http`:
no httpx, a ceiling on a page, a deadline for it) – and nothing is read while no question
is asked. FEWER PAGES than the command: the rows of a whole record are held while they
are picked from, and forty pages of them are more than this viewer may weigh in all. A
longer record is said to be longer.
"""
from __future__ import annotations

import curses
import threading
from typing import Any

#: Pages read for a question, of 500 ordinary rows each: some 6 MiB, of the 10 between what the
#: viewer weighs and its bound (tests/test_the_plans_budgets_hold_together.py: 35 of 45).
PAGES = 10

#: Commas and brackets on a page, counted BEFORE it is parsed (`light_http.get_json`). THE CEILING
#: ON A PAGE IS ON ITS TEXT, and small values take many times their text once parsed: one page of
#: `{"a":0}` rows took a bare process from 20 to 76 MiB before it could be counted (R13-9). Now it is
#: refused with nothing parsed, and what stays under takes 22 to 29 MiB more, for a moment (the most: a page of short names). The
#: heaviest honest record, nothing but disputes with every list full, takes 20 (2026-12-22).
PAGE_MARKS = 120_000

#: Values held for a question, of all its pages: each may be under its own ceiling, and ten
#: such pages took 199 MiB. The heaviest rows the hub's builder makes, sixteen
#: dissents and sixteen pieces of evidence in every one, come to 275,000 (2026-12-22).
VALUES = 300_000

#: For one page. The whole read is ended by `memory_cli.DEADLINE` between pages.
PAGE_SECONDS = 5.0


def _values(found: Any, most: int) -> int:
    """How many values `found` holds, counted no further than just past `most`."""
    count, inside = 0, [found]
    while inside and count <= most:
        held = inside.pop()
        count += len(held)
        inside += [v for v in (held.values() if isinstance(held, dict) else held) if isinstance(v, (dict, list))]
    return count


MORE = "it holds more than this view may read – `collab ask` reads further"


class _Reader:
    """What `memory_cli.read_rows` needs of a `HubClient`, without one."""

    def __init__(self, profile: Any) -> None:
        self.profile, self.checked, self.room = profile, False, VALUES

    def memory_timeline(self, after: int = 0, limit: int = 500) -> dict[str, Any]:
        from .light_http import LightError, get_json
        found = get_json(self.profile, "/ext/collab/v1/memory/timeline", params={"after": int(after), "limit": int(limit)},
                         maximum=1024 * 1024, deadline=PAGE_SECONDS, checked=self.checked, marks=PAGE_MARKS)
        self.checked = True                                 # the host, before the first page: not before each
        if not isinstance(found, dict):
            raise LightError("the hub's record is malformed")
        self.room -= _values(found, self.room)
        if self.room < 0:
            raise LightError(MORE)
        return found


def _read(profile: Any, question: str) -> dict[str, Any]:
    from .. import memory_cli
    from .light_http import TOO_MANY, LightError
    try:
        read = memory_cli.read_rows(_Reader(profile), pages=PAGES)
        found = memory_cli.answer(question, read)
    except LightError as exc:
        why = ("this hub keeps no record to ask" if exc.status == 404 else
               f"the record could not be read: {MORE if str(exc) == TOO_MANY else exc}")
        return {"question": question, "head": why, "lines": [], "notes": []}
    except (TypeError, ValueError, KeyError, AttributeError, RecursionError):
        return {"question": question, "head": "the record could not be read: the hub's answer is malformed", "lines": [], "notes": []}
    notes = [n.strip() for n in memory_cli.notes(read, found)]
    if found["stopped_at"] is not None:
        notes.append("`collab ask` reads further")
    # THE LINES ALONE ARE KEPT: every row that was read goes with this call.
    return {"question": question, "head": found["head"], "lines": found["lines"] or ["nothing in the record answers that"],
            "notes": notes}


def ask(tui: Any, text: str) -> str:
    """Open the question and read for it. Returns a notice, or ""."""
    dash, profile = tui.dash, tui.model.profile
    if dash.asking:
        return "still reading the record for the last question"
    if not getattr(profile, "url", "") or not getattr(profile, "token", ""):
        return "there is no hub to ask"
    mine = {"question": text.strip(), "head": "reading the record…", "lines": [], "notes": []}
    dash.asked, dash.asked_up, dash.asking = mine, 0, True

    def read() -> None:
        try:
            found = _read(profile, mine["question"])
        except Exception as exc:  # noqa: BLE001 – said, never a dead thread's silence
            found = {**mine, "head": f"the record could not be read ({type(exc).__name__})"}
        finally:
            dash.asking = False
        if dash.asked is mine:                              # closed meanwhile: nobody is waiting
            dash.asked = found
    threading.Thread(target=read, daemon=True, name="collab-dashboard-ask").start()
    return ""


def handle(dash: Any, key: int) -> bool:
    """The keys an open question takes; every other is the dashboard's."""
    step = {curses.KEY_UP: 1, ord("k"): 1, curses.KEY_DOWN: -1, ord("j"): -1, curses.KEY_PPAGE: 10, curses.KEY_NPAGE: -10}.get(key)
    if key == 27:
        dash.asked, dash.asked_up = None, 0
    elif step is not None:
        dash.asked_up = max(0, min(dash.asked_up + step, dash.asked.get("above", 0)))
    else:
        return False
    return True


def _wrapped(text: str, width: int) -> list[str]:
    """`text` over as many lines as it takes, by columns and at spaces where there is one."""
    from ..columns import width as columns
    out, line = [], ""
    for word in text.split():
        while word:
            room = width - columns(line) - (1 if line else 0)
            if columns(word) <= room:
                line, word = (f"{line} {word}" if line else word), ""
            elif line:
                out.append(line)
                line = ""
            else:                                           # longer than a whole line
                cut = 1
                while cut < len(word) and columns(word[:cut + 1]) <= width:
                    cut += 1
                out.append(word[:cut])
                word = word[cut:]
    return [*out, line] if line else out


def render(asked: dict[str, Any], up: int, width: int, height: int) -> list[tuple[str, str]]:
    """The question, how it was read, and the end of its rows, `up` lines back."""
    from ..terminal_text import display_line
    head = [(f"? {asked['question']}", "accent"), (asked["head"], "dim")]
    width = max(width, 8)
    body = [(("  " if n else "") + part, "text") for said in asked["lines"]
            for n, part in enumerate(_wrapped(display_line(said), width - 2))]
    body += [(part, "dim") for said in asked["notes"] for part in _wrapped(display_line(said), width)]
    room = max(height - len(head), 0)
    asked["above"] = max(len(body) - room, 0)               # how far back there is to go
    end = len(body) - min(up, asked["above"])
    return [*head, *body[max(end - room, 0):end]]


__all__ = ["PAGES", "ask", "handle", "render"]
