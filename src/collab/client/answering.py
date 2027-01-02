"""Key `a` on the dashboard: the person's answer to a question about THEIR OWN request, typed under NEEDS YOU.

It approves nothing and decides nothing for anybody else. The question is the first that NEEDS YOU shows, FIXED AS THE LINE
OPENS: one that arrives while the answer is being written does not take it. The question stands there whole, with whom the
answer goes to, before anything can be sent; a screen too small for that is told so, and the command is there.

SENT AS `collab intake answer` SENDS IT (`intake_cli.answered`), with the same refusals.

NO ENTER SENDS IT. Enter shows it once more, with whom it goes to, and Ctrl-X sends it: the yes of a pause too, a key that no
message holds (`pausing`). One Enter sent it, and in tmux an Esc takes the `m` with it that comes within half a second: what was
typed then as a message opened this form by its first `a`, and «ll of it can go» went to «Delete the archive?», 3 of 3
(2027-01-02). «Enter again» would have been walked through: by a second one 0.2 s later, and by one that was held down, which repeats.

FROM THE KEYBOARD. Collab types lines into panes, and a person pastes into the wrong window: such a line comes all at once,
and its Enter with it or a moment later. «all tests pass, go on and push it» opened the form by its first letter and was sent
as the answer to «Delete the archive?» (review, M1). So a line that comes all at once
- opens nothing with an `a` inside it, and what its FIRST letter opened is closed by the second, and the rest dropped
  (`opened_by_a_line`, for this key and any other that acts for the person);
- is never sent from the form, whether it came there whole or in pieces, and however many Enters it brings.
That is as far as it goes: a program of the same user that types one key at a time, as a hand does, cannot be told from one,
and could as well run the command.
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
#: What a key opened is not yet the person's for this long: until then a key with another right behind it closes it again
#: (`just_opened`). Above it, since a line that comes in pieces was sent to the room with 25 ms after its first letter; below
#: it, since nobody has a paste ready that soon after the key that opens the place for it.
OPENING_S = 0.2
#: More than a question or a recommendation can hold: they stand here whole.
WHOLE = 4000
ENTER = (10, 13, curses.KEY_ENTER)
#: Rows of the answer kept in sight while it is written: its end, where the writing is.
ROWS = 3


def alone(tui: Any) -> bool:
    """Did this key come by itself? Asked once for every key, since it is measured from the one before. By the loop, which
    found it waiting behind another, and by the time between the two WHERE A LOOP READS THEM (`Tui.timed`): whoever calls
    the handler key after key, as a test does, types faster than any hand and is no line that arrived."""
    now, before = time.monotonic(), tui.dash.key_at
    tui.dash.key_at = now
    return not getattr(tui, "together", False) and (now - before >= APART_S or not getattr(tui, "timed", False))


def opened(tui: Any, undo: Any) -> None:
    """The key just pressed has opened something that acts for the person; `undo()` closes it again. Every such key says so."""
    tui.dash.undo_open = undo


def just_opened(dash: Any, waited: bool = False) -> bool:
    """Is what stands open that of the last key, moments ago? `waited`: the key that comes now was there already when the frame
    behind that one was done. By the time alone a line cut in two was sent where that one frame took 0.3 s (review, M4)."""
    return dash.undo_open is not None and (waited or time.monotonic() - dash.key_at < OPENING_S)


def opened_by_a_line(tui: Any, by_itself: bool) -> bool:
    """True where this key is not the person's: the rest of a line whose first letter opened something, which is closed.
    Asked by `dashboard.handle` of every key, before anything else has it."""
    dash = tui.dash
    undo, dash.undo_open = dash.undo_open, None
    if by_itself:
        dash.dropping = False
        return False
    if undo is not None:
        undo()
        drop(dash)
    return dash.dropping


def drop(dash: Any) -> None:
    """The rest of the line goes too, whatever its letters are keys for, and the person is told once."""
    dash.dropping = True
    dash.notice = "a line came all at once, typed or pasted: nothing was opened by it, and nothing sent"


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
    dash.answer, dash.prompt, dash.prompt_kind, dash.answer_asked = waiting[0], "", "a", False
    opened(tui, lambda: close(dash))
    dash.decoder = codecs.getincrementaldecoder("utf-8")("ignore")
    height, width = dash.size
    if len(form(dash.answer, "", width - 2)) + ROWS + 3 > height:
        close(dash)
        dash.notice = f"this screen is too small to show the question whole: collab intake show {waiting[0]['intake'][:40]}"


def close(dash: Any) -> None:
    dash.answer = dash.prompt = None
    dash.prompt_kind, dash.answer_asked = ":", False


#: What the foot says while the answer is written, the longest that has room.
WRITING = ("Enter: show it once more, and Ctrl-X sends it · Esc: send nothing", "Enter, then Ctrl-X sends it", "Enter, then Ctrl-X")


def foot(dash: Any, width: int) -> str:
    """Which key sends, at any width that the dashboard draws: where there is no room the words go first, then the name, which stands in
    the form above too, and never the keys."""
    from ..columns import width as columns
    from ..names import label
    from .panels.told import _quote
    from .pausing import ANSWERS
    if dash.notice:
        return dash.notice
    if not dash.answer_asked:
        return next((said for said in WRITING if columns(said) <= width - 2), WRITING[-1])
    to, text = f"to {label(dash.answer['asker'])}", " ".join((dash.prompt or "").split())
    for most in range(min(len(text), width), 0, -1):
        if columns(line := f"{to}: {_quote(text, most)}? {ANSWERS}") <= width - 2:
            return line
    return line if columns(line := f"{to}? {ANSWERS}") <= width - 2 else ANSWERS


def form(asked: dict[str, str], text: str, width: int) -> list[tuple[str, str]]:
    """What stands in NEEDS YOU's place while the answer is written."""
    from ..names import label
    from .panels import wrap
    from .panels.told import _quote
    rows = [(row, "warn") for row in wrap(f"NEEDS YOU: {label(asked['asker'])} asks about your request, and your answer goes to them:", width)]
    rows += [(row, "text") for row in wrap(f"  {_quote(asked['question'], WHOLE)}", width)]
    if asked["recommended"]:
        rows += [(row, "dim") for row in wrap(f"  they would say: {_quote(asked['recommended'], WHOLE)}", width)]
    return rows + [(row, "accent") for row in wrap(f"  › {text}▏", width, "    ")[-ROWS:]]


def handle(tui: Any, key: int, by_itself: bool) -> None:
    from .pausing import YES
    dash = tui.dash
    covered, dash.notice = bool(dash.notice), ""            # a notice has the foot, so the question was not to be read
    if key == 27:
        close(dash)
        dash.notice = "nothing was sent"
    elif key in ENTER:
        if not by_itself:
            dash.prompt = (dash.prompt or "") + " "     # a line of a paste ends here, and not the answer
        elif (dash.prompt or "").strip():
            dash.answer_asked = True
    elif key == YES:
        if by_itself and not covered and dash.answer_asked:
            send(tui, dict(dash.answer), " ".join(dash.prompt.split()))
    else:
        dash.answer_asked = False                           # other words than those that were shown
        typed(dash, key, MAX_ANSWER)


def typed(dash: Any, key: int, most: int) -> None:
    """One key of a line that a person writes, at most `most` letters of it."""
    if key in (8, 127, curses.KEY_BACKSPACE):
        dash.prompt = (dash.prompt or "")[:-1]
    elif key == 9 or 32 <= key < 256:
        letter = " " if key == 9 else dash.decoder.decode(bytes([key]))
        dash.prompt = ((dash.prompt or "") + "".join(c for c in letter if c.isprintable()))[:most]


def said(asked: dict[str, str], text: str) -> str:
    """«answered claude-1: “The sum once.”», which the foot cuts to its row."""
    from ..names import label
    from .panels.told import _quote
    return f"answered {label(asked['asker'])}: {_quote(text)}"


def send(tui: Any, asked: dict[str, str], text: str) -> None:
    """Off the UI thread, as everything that asks the hub. Refused, the answer is back in its line with the reason."""
    from ..names import label
    from .intake import AnsweredAlready, IntakeError, StillQueued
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
        except StillQueued as exc:
            # IT GOES OUT BY ITSELF, so it is not «not sent» and its words do not come back: Esc then said «nothing was
            # sent» of an answer that the hub had a minute later (review, M2). NEEDS YOU says it until the hub has it.
            dash.queued_answers = {**dash.queued_answers, (asked["intake"], asked["question_id"]): (asked["asker"], text, exc.op_id)}
            dash.notice = f"queued, not lost: your answer goes to {label(asked['asker'])} when the hub takes it"
        except AnsweredAlready as exc:
            dash.notice = f"NOT sent: {exc}"
            dash.intakes_at = float("-inf")                 # what is on the screen is old: ask again now
        except Exception as exc:  # noqa: BLE001 – the reason, never a dead thread's silence
            why = str(exc) if isinstance(exc, IntakeError) else type(exc).__name__
            if dash.prompt is None:
                dash.answer, dash.prompt, dash.prompt_kind, dash.answer_asked = asked, text, "a", False
            dash.notice = f"NOT sent: {why}"
        finally:
            dash.going = False
    threading.Thread(target=go, name="collab-dashboard-answer", daemon=True).start()


def settle_queued(dash: Any, profile: Any) -> None:
    """Let go of the answers that wait no more: recorded, refused or run out. On the poll's thread; a file is read only
    while one waits. Refused, its question is under NEEDS YOU again as it was."""
    if not dash.queued_answers:
        return
    from .operations import FINISHED, Outbox
    box = Outbox(profile.dir)
    left = {key: row for key, row in dash.queued_answers.items() if ((box.get(row[2]) or {}).get("state") if row[2] else "") not in (*FINISHED, None)}
    if left != dash.queued_answers:
        dash.queued_answers = left
        dash.intakes_at = float("-inf")
