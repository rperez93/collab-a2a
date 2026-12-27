"""Key `p` on the dashboard: pause new work for everybody, or let it start again.

ASKED BACK ONCE, since it is everybody's work: a pause wants its reason, which stands beside this person's name on every
dashboard, and the line it is typed on is that question; letting work start again is asked in as many words. Which of the
two is fixed AS THE LINE OPENS, from what the hub last said: somebody else's pause that arrives meanwhile does not turn an
Enter for the one into the other.

SENT AS `collab pause` AND `collab unpause` SEND IT (`goal_cli.pause`), with the same refusals, by whom a session lets do it.
From the keyboard and by itself, as key `a` is (`answering`).
"""
from __future__ import annotations

import codecs
import re
import threading
import time
from typing import Any

from . import answering

#: The contract's own limit of a reason (`assignments.pause`).
MAX_REASON = 300
#: For how long the hub's answer to this very key goes before what the roster file says. The listener writes that file some
#: seconds later: pressed again meanwhile, `p` asked for the reason of a second pause.
ANSWER_S = 15.0


def paused(tui: Any) -> bool | None:
    """Is new work paused, as the hub last said; None where it does not say."""
    snapshot, (at, now) = tui.model.snapshot, tui.dash.pause_told
    if not isinstance(snapshot, dict) or "paused" not in snapshot:
        return None
    return now if time.monotonic() - at < ANSWER_S else isinstance(snapshot["paused"], dict)


def begin(tui: Any) -> None:
    dash, now = tui.dash, paused(tui)
    if now is None:
        dash.notice = "this hub does not say whether work is paused, so nothing was asked of it"
    elif dash.going:
        dash.notice = "still at the last one"
    else:
        dash.pausing, dash.prompt, dash.prompt_kind = "resume" if now else "pause", "", "p"
        dash.decoder = codecs.getincrementaldecoder("utf-8")("ignore")


def close(dash: Any) -> None:
    dash.prompt, dash.prompt_kind = None, ":"


def foot(dash: Any, width: int) -> str:
    """WHAT IT STOPS, in the words of `cli.PAUSE_STOPS`: «new work» promised more, a task can still be proposed and claimed."""
    from ..columns import width as columns
    if dash.notice:
        return dash.notice
    if dash.pausing == "resume":
        return "let new goals, launches and wakes start again? Enter: yes · Esc: no"
    before, after = "pause new goals, launches and wakes for everybody – why? ", "▏ · Enter · Esc"
    if width < 100:                                         # room for the reason; what it stops is in the answer
        before = "pause for everybody – why? "
    text = dash.prompt or ""
    while columns(before + text + after) > width - 2 and text:
        text = text[1:]                                     # its end stays in sight, where the writing is
    return before + text + after


def handle(tui: Any, key: int, by_itself: bool) -> None:
    dash = tui.dash
    dash.notice = ""
    if key == 27:
        close(dash)
        dash.notice = "nothing was changed"
    elif key in answering.ENTER:
        if not by_itself:
            dash.prompt = (dash.prompt or "") + " "         # a line of a paste ends here, and not the reason
        elif dash.pausing == "resume" or (dash.prompt or "").strip():
            send(tui, dash.pausing, " ".join((dash.prompt or "").split()))
        else:
            dash.notice = "say why: everybody's dashboard shows the reason beside your name · Esc: do not pause"
    elif dash.pausing == "pause":
        answering.typed(dash, key, MAX_REASON)


def answered(action: str, heard: list[str]) -> str:
    """What the foot says of an answer of yes. SHORTER THAN THE COMMAND'S, whose sentence goes past a screen of 120: what the
    key does next was the end of it, and cut off. What else was said, an unsent one that is withdrawn, follows."""
    from ..cli import PAUSE_STOPS
    last = heard[-1] if heard else ""
    if action == "pause":
        word = "it was paused already" if "already paused" in last else f"paused for everybody: {PAUSE_STOPS.split(';')[0]}"
        word += " · p lifts it"
    else:
        word = "it was not paused" if "not paused" in last else "new goals, launches and wakes may start again"
    return " · ".join([word, *heard[:-1]])


def send(tui: Any, action: str, reason: str) -> None:
    """Off the UI thread, as everything that asks the hub. Refused, a reason is back in its line."""
    dash, profile = tui.dash, tui.model.profile
    close(dash)
    dash.going, dash.notice = True, "pausing…" if action == "pause" else "asking for it to start again…"

    def go() -> None:
        heard: list[str] = []
        try:
            from ..goal_cli import pause
            done = pause(profile, action, reason if action == "pause" else "", heard.append, heard.append, heard.append) == 0
            # WITHOUT ITS ID, which is for `--request` on a command line and under key `4`.
            heard = [re.sub(r"\s*\[op_[^\]]*\]\s*$", "", " ".join(line.split())) for line in heard]
            said = answered(action, heard) if done else " · ".join(heard)
        except Exception as exc:  # noqa: BLE001 – the reason, never a dead thread's silence
            done, said = False, type(exc).__name__
        if done:
            dash.pause_told = (time.monotonic(), action == "pause")
            dash.notice = said
        else:
            if action == "pause" and dash.prompt is None and "stays queued" not in said:
                dash.pausing, dash.prompt, dash.prompt_kind = "pause", reason, "p"
            dash.notice = f"NOT {'paused' if action == 'pause' else 'started again'}: {said}"
        dash.going = False
    threading.Thread(target=go, name="collab-dashboard-pause", daemon=True).start()
