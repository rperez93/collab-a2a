"""Key `p` on the dashboard: pause new work for everybody, or let it start again.

ASKED BACK, since it is everybody's work: a pause wants its reason, which stands beside this person's name on every
dashboard; it is shown back in quotes, and Ctrl-X pauses. A pause that stands is lifted by the same key, and the question
says whose it is, why and since when. Which of the two is asked, and WHICH PAUSE is meant, is fixed AS THE LINE OPENS: one
that somebody makes meanwhile is not lifted by a yes to another (`goal_cli.pause`, `only`; the hub compares).

THE YES IS A KEY THAT NO MESSAGE HOLDS. It was `y`, as the first key after the question. In a paused session `p` `y` was
then the whole of it: «python tests fail on main», typed by hand into the wrong window, lifted somebody else's pause, and
«please stop», then «yes, now», paused everybody for the reason «lease stop» (review, M1). No letter will do, nor Enter,
with which a message ends. Ctrl-X is of no terminal's own: not Ctrl-C, -Z, -S, -Q, -\\ or -V, nor -Y, -O, -T and -R, which macOS
and the BSDs take; and the composer has -G, -K and -R. It counts only by itself, where the question was in sight.

ONE THAT WAITS FOR THE HUB COMES LATER, and is said to: for as long as it may still be sent, `p` asks whether to take it back.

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
#: Ctrl-X, and how the question names it.
YES, ANSWERS = 24, "Ctrl-X: yes · Esc: no"


def paused(tui: Any) -> bool | None:
    """Is new work paused, as the hub last said; None where it does not say."""
    snapshot, (at, now, _which) = tui.model.snapshot, tui.dash.pause_told
    if not isinstance(snapshot, dict) or "paused" not in snapshot:
        return None
    return now if time.monotonic() - at < ANSWER_S else isinstance(snapshot["paused"], dict)


def standing(tui: Any) -> dict[str, Any]:
    """The pause that stands, as `paused` knows of it: `{"by", "at", "reason"}`, {} where nothing more is known."""
    at, now, which = tui.dash.pause_told
    if now and time.monotonic() - at < ANSWER_S:
        return which
    found = tui.model.snapshot.get("paused")
    return found if isinstance(found, dict) else {}


def _when(which: dict[str, Any]) -> float | None:
    at = which.get("at")
    return float(at) if type(at) in (int, float) and 0 < at < 1e11 else None


def waiting(tui: Any) -> dict[str, Any] | None:
    """A pause of this person's own, or its lifting, that the hub has not answered and that will still be sent."""
    from .operations import Outbox
    try:
        return Outbox(tui.model.profile.dir).pause_waits()
    except Exception:  # noqa: BLE001 – an outbox that cannot be read says so elsewhere, and is not in the way of a pause
        return None


def begin(tui: Any) -> None:
    dash, now = tui.dash, paused(tui)
    if dash.going:
        dash.notice = "still at the last one"
        return
    waits = waiting(tui)
    if waits is None and now is None:
        dash.notice = "this hub does not say whether work is paused, so nothing was asked of it"
        return
    dash.pausing = "withdraw" if waits else "resume" if now else "pause"
    dash.pause_asked = waits or (standing(tui) if now else {})
    dash.pause_anew = False
    dash.prompt, dash.prompt_kind = "", "p"
    dash.decoder = codecs.getincrementaldecoder("utf-8")("ignore")


def close(dash: Any) -> None:
    dash.prompt, dash.prompt_kind = None, ":"


def _asked(tui: Any, width: int) -> str:
    """The question, with somebody's words cut to where its answers are still on the screen."""
    from ..columns import width as columns
    from .panels.told import _quote
    dash, which = tui.dash, tui.dash.pause_asked
    words, after = str(which.get("reason") or ""), ""
    if dash.pausing == "sure":
        before, words = "pause for everybody: ", dash.prompt or ""
    elif dash.pausing == "withdraw":
        before = ("your pause" if which["kind"] == "assignments.pause" else "your lifting of the pause") + " waits for the hub"
        after = " – take it back"
    else:
        from ..names import label
        snapshot = tui.model.snapshot
        by = next((str(p.get("name") or "") for p in snapshot.get("participants") or [] if isinstance(p, dict) and which.get("by") and p.get("id") == which["by"]), "")
        me = which.get("by") and which["by"] == getattr(tui.model.profile, "participant_id", None)
        before = ("ANOTHER PAUSE NOW: " if dash.pause_anew else "") + "lift " + ("your" if me else f"{label(by[:24])}'s" if by else "the") + " pause"
        if (at := _when(which)) is not None:
            began = time.localtime(at)
            before += time.strftime(" of %H:%M" if began[:3] == time.localtime()[:3] else " of %Y-%m-%d %H:%M", began)
    most = MAX_REASON + 1

    def line() -> str:
        said = _quote(words, most) if most > 1 else ""
        return before + (": " if said and dash.pausing != "sure" else "") + said + after + "? " + ANSWERS
    while columns(line()) > width - 2 and most > 1:
        most -= 1                                           # its beginning, with «…» where it is cut
    return line()


def foot(tui: Any, width: int) -> str:
    """WHAT IT STOPS, in the words of `cli.PAUSE_STOPS`: «new work» promised more, a task can still be proposed and claimed."""
    from ..columns import width as columns
    dash = tui.dash
    if dash.notice:
        return dash.notice
    if dash.pausing != "pause":
        if dash.yes_missed:
            return answering.not_taken(lambda room: _asked(tui, room), width, whole=True)
        return "that was no answer · Enter or Esc: nothing changes" if dash.prompt and dash.pausing != "sure" else _asked(tui, width)
    before, after = "pause new goals, launches and wakes for everybody – why? ", "▏ · Enter · Esc"
    if width < 100:                                         # room for the reason; what it stops is in the answer
        before = "pause for everybody – why? "
    text = dash.prompt or ""
    while columns(before + text + after) > width - 2 and text:
        text = text[1:]                                     # its end stays in sight, where the writing is
    return before + text + after


def handle(tui: Any, key: int, by_itself: bool) -> None:
    dash = tui.dash
    covered, dash.notice = bool(dash.notice), ""            # a notice has the foot, so the question was not to be read
    asks = dash.pausing == "sure" or dash.pausing != "pause" and not dash.prompt
    dash.yes_missed = key == YES and not by_itself and asks
    unchanged = "it still waits, and goes when the hub is back" if dash.pausing == "withdraw" else "nothing was changed"
    if key == 27:
        close(dash)
        dash.notice = unchanged
    elif key in answering.ENTER:
        if asks:
            pass                                            # the question stays: Enter is no answer to it
        elif not by_itself:
            dash.prompt = (dash.prompt or "") + " "         # a line of a paste ends here, and not the reason
        elif dash.pausing != "pause":
            close(dash)                                     # the end of a line that was no answer
            dash.notice = unchanged
        elif (dash.prompt or "").strip():
            dash.pausing = "sure"
        else:
            dash.notice = "say why: every dashboard shows it beside your name · Esc: do not pause"
    elif key == YES:
        if by_itself and not covered and dash.in_sight and asks:
            _yes(tui)
    else:
        if dash.pausing == "sure":
            dash.pausing = "pause"                          # any other key goes on writing the reason
        answering.typed(dash, key, MAX_REASON)


def _yes(tui: Any) -> None:
    dash = tui.dash
    if dash.pausing == "sure":
        send(tui, "pause", " ".join((dash.prompt or "").split()))
    elif dash.pausing == "withdraw":
        take_back(tui, dash.pause_asked)
    elif not paused(tui):
        close(dash)
        dash.notice = "it was lifted meanwhile"
    elif _when(now := standing(tui)) != _when(dash.pause_asked):
        dash.pause_asked, dash.pause_anew = now, True       # asked again, of the one that stands now
    else:
        send(tui, "resume", "", only=_when(dash.pause_asked))


def take_back(tui: Any, waits: dict[str, Any]) -> None:
    """ONE THAT MAY HAVE ARRIVED IS NOT CALLED UNDONE: it was sent once and nobody answered."""
    from .operations import Outbox
    dash = tui.dash
    close(dash)
    what = "pause" if waits["kind"] == "assignments.pause" else "request to start again"
    try:
        taken = Outbox(tui.model.profile.dir).take_back(waits["op_id"])
    except Exception as exc:  # noqa: BLE001 – the reason, on the foot
        dash.notice = f"NOT taken back: {type(exc).__name__}"
        return
    if not taken:
        dash.notice = f"too late: that {what} is on its way or answered; NEEDS YOU says whether work is paused"
    elif waits["attempts"]:
        dash.notice = f"that {what} is not sent again, but it may have arrived: NEEDS YOU says whether work is paused"
    else:
        dash.notice = f"taken back: that {what} was never sent"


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


def queued(action: str, left: float) -> str:
    """IT COMES LATER, so it is not «NOT paused»: that was said of one that paused everybody four minutes after (review, M4)."""
    minutes = max(1, round(left / 60))
    if action == "pause":
        return f"queued: pauses once the hub is back, within {minutes} min · undo: p, or collab unpause"
    return f"queued: work starts again once the hub is back, within {minutes} min · undo: p"


def send(tui: Any, action: str, reason: str, only: float | None = None) -> None:
    """Off the UI thread, as everything that asks the hub. Refused, a reason is back in its line."""
    dash, profile = tui.dash, tui.model.profile
    close(dash)
    dash.going, dash.notice = True, "pausing…" if action == "pause" else "asking for it to start again…"

    def go() -> None:
        heard: list[str] = []
        outcome: dict[str, Any] = {}
        waits = None
        try:
            from ..goal_cli import pause
            done = pause(profile, action, reason if action == "pause" else "", heard.append, heard.append, heard.append, only=only, heard=outcome) == 0
            # WITHOUT ITS ID, which is for `--request` on a command line and under key `4`.
            heard = [re.sub(r"\s*\[op_[^\]]*\]\s*$", "", " ".join(line.split())) for line in heard]
            said = answered(action, heard) if done else " · ".join(heard)
            if not done and (waits := waiting(tui)) is not None and waits["op_id"] != outcome.get("op_id"):
                waits = None
        except Exception as exc:  # noqa: BLE001 – the reason, never a dead thread's silence
            done, said = False, type(exc).__name__
        if done:
            mine = getattr(profile, "participant_id", None) if outcome.get("result") == "paused" else None
            dash.pause_told = (time.monotonic(), action == "pause", {"by": mine, "at": outcome.get("at"), "reason": reason if mine else ""})
            dash.notice = said
        elif outcome.get("result") == "another_pause":
            dash.notice = "NOT lifted: that pause is over, and the session was paused again since · p asks about that one"
        elif waits is not None:
            dash.notice = queued(action, waits["left"])
        else:
            if action == "pause" and dash.prompt is None:
                dash.pausing, dash.prompt, dash.prompt_kind = "pause", reason, "p"
            dash.notice = f"NOT {'paused' if action == 'pause' else 'started again'}: {said}"
        dash.going = False
    threading.Thread(target=go, name="collab-dashboard-pause", daemon=True).start()
