"""Key `a` on the dashboard: the person's answer to a question about THEIR OWN request, typed under NEEDS YOU.

It approves nothing and decides nothing for anybody else. The question is the first that NEEDS YOU shows, FIXED AS THE LINE
OPENS: one that arrives while the answer is being written does not take it. The question stands there whole, with whom the
answer goes to, before anything can be sent; a screen too small for that is told so, and the command is there.

SENT AS `collab intake answer` SENDS IT (`intake_cli.answered`), with the same refusals.

FROM THE KEYBOARD. Collab types lines into panes, and a person pastes: such a line comes all at once. An `a` inside one
opens nothing, and an Enter that comes with the letters before it sends nothing. That is as far as it goes: a program of
the same user that types one key at a time, as a hand does, cannot be told from one, and could as well run the command.
"""
from __future__ import annotations

import codecs
import curses
import threading
import time
from typing import Any

#: The contract's own limit of an answer (`intake.respond`).
MAX_ANSWER = 2000
#: Two keys closer than this were not two presses. A fast typist is at some 60 ms between keys, a held key at 30 or more.
APART_S = 0.02
#: Rows of the answer kept in sight while it is written: its end, where the writing is.
ROWS = 3


def alone(tui: Any) -> bool:
    """Did this key come by itself? Asked once for every key, since it is measured from the one before."""
    now, before = time.monotonic(), tui.dash.key_at
    tui.dash.key_at = now
    return not getattr(tui, "together", False) and now - before >= APART_S


def begin(tui: Any) -> None:
    from .dashboard import context
    from .panels import needs_you
    dash = tui.dash
    waiting = needs_you.questions(context(tui))
    if not waiting:
        dash.notice = "no question about a request of yours waits for an answer"
        return
    if dash.going:
        dash.notice = "still at the last one"
        return
    dash.answer, dash.prompt, dash.prompt_kind = waiting[0], "", "a"
    dash.decoder = codecs.getincrementaldecoder("utf-8")("ignore")
    height, width = dash.size
    if len(form(dash.answer, "", width - 2)) + ROWS + 3 > height:
        close(dash)
        dash.notice = f"this screen is too small to show the question whole: collab intake show {waiting[0]['intake'][:40]}"


def close(dash: Any) -> None:
    dash.answer = dash.prompt = None
    dash.prompt_kind = ":"


def form(asked: dict[str, str], text: str, width: int) -> list[tuple[str, str]]:
    """What stands in NEEDS YOU's place while the answer is written."""
    from .panels import wrap
    rows = [(row, "warn") for row in wrap(f"NEEDS YOU: {asked['asker']} asks about your request, and your answer goes to them:", width)]
    rows += [(row, "text") for row in wrap(f"  “{asked['question']}”", width)]
    if asked["recommended"]:
        rows += [(row, "dim") for row in wrap(f"  they would say: “{asked['recommended']}”", width)]
    return rows + [(row, "accent") for row in wrap(f"  › {text}▏", width, "    ")[-ROWS:]]


def handle(tui: Any, key: int, by_itself: bool) -> None:
    dash = tui.dash
    dash.notice = ""
    if key == 27:
        close(dash)
        dash.notice = "nothing was sent"
    elif key in (10, 13, curses.KEY_ENTER):
        if not by_itself:
            dash.prompt = (dash.prompt or "") + " "     # a line of a paste ends here, and not the answer
        elif (dash.prompt or "").strip():
            send(tui, dict(dash.answer), " ".join(dash.prompt.split()))
    elif key in (8, 127, curses.KEY_BACKSPACE):
        dash.prompt = (dash.prompt or "")[:-1]
    elif key == 9 or 32 <= key < 256:
        letter = " " if key == 9 else dash.decoder.decode(bytes([key]))
        dash.prompt = ((dash.prompt or "") + "".join(c for c in letter if c.isprintable()))[:MAX_ANSWER]


def said(asked: dict[str, str], text: str) -> str:
    """«answered claude-1: “The sum once.”», which the foot cuts to its row."""
    from ..names import label
    from .panels.told import _quote
    return f"answered {label(asked['asker'])}: {_quote(text)}"


def send(tui: Any, asked: dict[str, str], text: str) -> None:
    """Off the UI thread, as everything that asks the hub. Refused, the answer is back in its line with the reason."""
    dash, profile = tui.dash, tui.model.profile
    close(dash)
    dash.going, dash.notice = True, "sending your answer…"

    def go() -> None:
        try:
            from ..intake_cli import answered
            answered(profile, asked["intake"], asked["question_id"], text)
            # WHAT AND TO WHOM, and not the command's «answered q_ee9c7f52… on in_175bec7d…»: its ids are under key `4`.
            dash.notice = said(asked, text)
            # NOT ASKED AGAIN MEANWHILE: the next poll is up to ten seconds away, and the question stood there answered.
            mine = [{**one, "questions": [q for q in one.get("questions") or [] if not isinstance(q, dict)
                                          or q.get("question_id") != asked["question_id"]]} if one.get("id") == asked["intake"] else one
                    for one in dash.intakes.get("mine") or [] if isinstance(one, dict)]
            dash.intakes = {**dash.intakes, "mine": mine}
        except Exception as exc:  # noqa: BLE001 – the reason, never a dead thread's silence
            from .intake import IntakeError
            why = str(exc) if isinstance(exc, IntakeError) else type(exc).__name__
            if dash.prompt is None:
                dash.answer, dash.prompt, dash.prompt_kind = asked, text, "a"
            dash.notice = f"NOT sent: {why}"
        finally:
            dash.going = False
    threading.Thread(target=go, name="collab-dashboard-answer", daemon=True).start()
