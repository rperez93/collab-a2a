"""What may wake the agent of a team slot that names it: `wake_on`.

IT ONLY NARROWS, and only where somebody wrote the list. A slot without one, a participant whose slot cannot be told, a
list that cannot be read: as before. What does not wake is kept where it always was – a message in the
queue, a goal in its store, a line in its file – and goes along once something has woken the agent: when a delivery that
BEGAN after it came has arrived (`wake.Waker.came_through`). Not «ended»: some deliveries last the whole turn, and all that
a room said meanwhile would have woken the agent again as it ended.

ONE THING IS DROPPED: a question about its work goes after a day, as it always did (`followup_notices.WAITS`), and one held
back here may never have been seen. The person is told of it (`left_waiting`).

BY FORM ALONE, asked of no model:

    direct   a message addressed to this participant
    mention  one to the room with `@` and this participant's whole name in it
    goal     a goal it is given: new work
    review   that a report of its own was rejected
    blocker  what stands in the way: a question about its work, a dispute it is in or is to decide, a goal left waiting
             for one that was cancelled, a decision its conversation worker needs

WHAT ALWAYS WAKES, whatever the list, has the kind "" here: the hub's security alarm, a remote request and its outcome, a
private request and its questions, that work under way is to STOP OR HAS CHANGED (a goal cancelled, given to somebody else,
split; a new revision of one that the agent was given: it went on by the old words), that somebody changed the words of
a goal it had settled, changed or reported, and whatever is not known. IN DOUBT IT WAKES: a turn too many costs a turn, and one too few costs what somebody waited for."""
from __future__ import annotations

import json
import re
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ..atomic import to_read
from .. import attention

#: What is said to everybody there, where neither of the two below holds. Not in the setting: it is what a list leaves out.
ROOM = "room"

#: How long a goal may wait for something else to wake its agent before the person here is told (NEEDS YOU).
TOLD_AFTER = 15 * 60.0

MANY = 50

#: The events that are somebody's talk. Another kind is not known here, and wakes.
_TALK = ("chat", "task", "project", "excerpt")


@dataclass(frozen=True)
class Rule:
    kinds: frozenset[str]
    name: str = ""

    def holds(self, kind: str) -> bool:
        """Does something of this kind wait for another to wake the agent?"""
        return bool(kind) and kind not in self.kinds

    def said(self) -> str:
        return ", ".join(sorted(self.kinds)) or "none"


def _lists() -> dict[str, frozenset[str]]:
    from ..runtime_settings import get
    return {slot["slot"]: frozenset(slot["wake_on"]) for slot in get("team") if "wake_on" in slot}


def _slots(session_id: str) -> dict[str, dict[str, Any]]:
    from .station_ipc import station_dir
    found = json.loads((station_dir(session_id, create=False) / "slots.json").read_text(encoding="utf-8"))
    return {name: row for name, row in found.items() if isinstance(row, dict)}


def rule(directory: Path | str, session_id: str) -> Rule | None:
    """What the slot of the participant kept in `directory` says; None: nothing is held back. READ ANEW each time, so that
    a changed list holds at once; without any list only the settings are looked at. Blocking, and raises nothing."""
    try:
        lists = _lists()
        if not lists:
            return None
        me = json.loads((Path(directory) / "profile.json").read_text(encoding="utf-8"))
        mine = [name for name, row in _slots(session_id).items() if me["participant_id"] and row.get("participant_id") == me["participant_id"]]
        return Rule(lists[mine[0]], str(me.get("name") or "")) if len(mine) == 1 and mine[0] in lists else None
    except Exception:                                         # noqa: BLE001 – whatever it is: as without a list
        return None


#: What `held_back` says where an agent that was started by itself is not woken by another side's messages.
FROM_OTHERS = "from others than this machine's own side, which wake no agent that was started by itself"

#: Who is of our side, by session, and when that was found. Asked at every beat while something is unread, and it looks
#: through this user's homes: a tenth of a second for 2,000 of them.
_sides: dict[str, tuple[float, frozenset[str]]] = {}
SIDE_KEPT = 30.0


def side(directory: Path | str, session_id: str) -> frozenset[str] | None:
    """The participants whose messages may wake the agent of `directory`, where it was STARTED BY ITSELF (`auto_start`); None
    for every other agent, which anybody's wake. Its turns are spent with nobody looking, and a guest's message began one.

    THE SENDER IS THE HUB'S WORD, and a message is in no outbox to compare it with: this keeps guests out, and not a host
    that lies. Blocking; whatever cannot be read holds nothing back."""
    from . import auto_start, own_side
    try:
        me = json.loads((Path(directory) / "profile.json").read_text(encoding="utf-8"))["participant_id"]
        if not me or not any(row.get("participant_id") == me and auto_start.started(row) for row in _slots(session_id).values()):
            return None
        at, found = _sides.get(session_id, (0.0, frozenset()))
        if not at or time.monotonic() - at >= SIDE_KEPT:
            found = frozenset(own_side.members(session_id))
            _sides[session_id] = (time.monotonic(), found)
        return found
    except Exception:                                         # noqa: BLE001
        return None


def of_others(line: str, ours: frozenset[str]) -> bool:
    """Is this line of the queue somebody's talk, and nobody's of ours? What is not talk – the alarm, the outcome of a request –
    wakes as ever; and so does a line from before a sender was written down."""
    try:
        event = json.loads(line)
        if attention.for_main(event.get("kind"), event.get("body")):
            return False
        if event.get("dropped"):
            senders = event.get("senders")
            return isinstance(senders, list) and all(isinstance(one, str) and one and one not in ours for one in senders)
        return event.get("kind") in _TALK and isinstance(event.get("by"), str) and event["by"] not in ours
    except (ValueError, AttributeError, TypeError, RecursionError):
        return False


def mentioned(text: str, name: str) -> bool:
    """`@` and the whole name. Not by `\\b`: names have dashes in them, and «@ann-2» is not «ann».

    ONLY WHAT STANDS BEHIND AN `@` IS CLEANED for the comparison. The whole of each message was, at every beat for as long as
    it was held: 25 ms for forty of 4,000 characters (2026-12-24). More than MANY of them are not looked through: it wakes."""
    from ..names import key
    name = key(name).casefold()
    if not name or "@" not in text:
        return False
    if text.count("@") > MANY:
        return True
    whole = re.compile(re.escape(name) + r"(?![\w-])")
    return any(whole.match(key(text[at.end():at.end() + 4 * len(name) + 16]).casefold()) for at in re.finditer(r"(?<![\w@])@", text))


def message(line: str, name: str) -> str:
    """The kind of one line of the wake's queue."""
    try:
        event = json.loads(line)
        if attention.for_main(event.get("kind"), event.get("body")):
            return ""
        if event.get("direct") is True:
            return "direct"
        if event.get("dropped"):
            return ROOM                     # «earlier messages not shown»: of `system`, and yet no news of its own
        if event.get("kind") not in _TALK:
            return ""
        return "mention" if mentioned(str(event.get("text") or ""), name) else ROOM
    except (ValueError, AttributeError, TypeError, RecursionError):
        return ""


def line(row: dict[str, Any]) -> str:
    """The kind of a row of `followup_notices`, whose line is not made yet: making it marks it as shown."""
    from . import followup_notices as notices
    # THAT WORDS IT HAD SETTLED WERE CHANGED stands in nobody's way, and is none of the five: it was held back as a «blocker».
    if row.get("kind") in (notices.CANCELLED, notices.MOVED, notices.SPLIT, notices.CHANGED):
        return ""
    return "review" if row.get("kind") in (notices.SENT_BACK, notices.NOT_MADE) else "blocker"


def fresh(goal: dict[str, Any]) -> bool:
    """That it is no new revision of work the agent has is asked beside this (`Deliveries.was_typed`). Has nobody tried to give this goal, nor asked for it again? EACH WAY BACK to «pending» leaves its reason in the row, and
    the time of the row moves with it: a goal that was let through and met a pane that was not free was new again, and
    waited for the next wake after the one it had."""
    return not goal.get("reason")


def goals(directory: Path | str) -> list[dict[str, Any]]:
    """The goals here that nobody tried to give yet, in any revision, and that wait for nothing else. Creates nothing."""
    path = Path(directory) / "goal-deliveries.db"
    if not path.exists():
        return []
    db = sqlite3.connect(to_read(path), uri=True, timeout=2)
    try:
        rows = db.execute("SELECT goal_id, revision, brief, updated_at FROM goals WHERE state='pending' AND reason=''"
                          " AND goal_id NOT IN (SELECT goal_id FROM typed UNION SELECT goal_id FROM goals WHERE state IN ('typing','delivered','uncertain'))"
                          " ORDER BY seq LIMIT 64").fetchall()
    finally:
        db.close()
    waiting = [(goal, revision, json.loads(brief), at) for goal, revision, brief, at in rows]
    return [{"goal_id": goal, "revision": revision, "at": at} for goal, revision, brief, at in waiting
            if not (brief.get("waits") or brief.get("unbound"))]


def held_goals(directory: Path | str, session_id: str, waker: Any = None) -> list[dict[str, Any]]:
    """Those of them that `wake_on` holds back now. Blocking, and raises nothing."""
    try:
        found = rule(directory, session_id)
        if found is None or not found.holds("goal"):
            return []
        if waker is None:
            from ..wake import Waker
            waker = Waker(Path(directory), session_id)
        return [goal for goal in goals(directory) if not waker.came_through(goal["at"])] if waker.config().enabled else []
    except Exception:                                         # noqa: BLE001 – a figure, and nothing hangs on it
        return []


def _directory(session_id: str, participant: str) -> Path | None:
    from .who_speaks import _homes, _own
    for home in _homes(session_id, participant):
        record = home / "sessions" / session_id / "profile.json"
        if record.is_file() and _own(record) and json.loads(record.read_text(encoding="utf-8")).get("participant_id") == participant:
            return record.parent
    return None


def left_waiting(profile: Any, now: float | None = None) -> list[dict[str, Any]]:
    """For NEEDS YOU: the goals that have waited for TOLD_AFTER in ANY slot of this machine, `{"goal_id", "revision",
    "name"}`, and the questions that were dropped after a day of it, `{"question", "name"}`. Not only in this participant's own: the dashboard a person has open is seldom that of the agent that sleeps.
    One whose agent has gone is left out, since nothing will wake that. Blocking."""
    now = time.time() if now is None else now
    try:
        lists = _lists()
        if all({"goal", "blocker"} <= kinds for kinds in lists.values()):
            return []                       # no list, or none that holds back either: no other file is opened
        from .followup_notices import lost
        from .station import SlotBook
        session_id, out = str(profile.session_id), []
        for slot, row in _slots(session_id).items():
            if slot not in lists or not row.get("participant_id") or not SlotBook.alive(row):
                continue
            where = _directory(session_id, row["participant_id"])
            called = str(row.get("name") or slot)
            out += [{"question": about, "name": called} for about in (lost(where, now) if where else [])]
            out += [{"goal_id": goal["goal_id"], "revision": goal["revision"], "name": called}
                    for goal in (held_goals(where, session_id) if where else []) if now - goal["at"] >= TOLD_AFTER]
        return out
    except Exception:                                         # noqa: BLE001 – the same
        return []


__all__ = ["FROM_OTHERS", "ROOM", "Rule", "TOLD_AFTER", "fresh", "goals", "held_goals", "left_waiting", "line", "mentioned", "message", "of_others",
           "rule", "side"]
