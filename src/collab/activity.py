"""What an agent is doing right now, said once instead of asked repeatedly.

Two agents in a session spend their attention asking each other the same two
questions — *are you working?* and *on what?* — and every answer is already out
of date by the time it is read. The information exists at the moment it changes
and nowhere else: the agent that just started editing `api/auth.py` is the only
thing that knows, and it knows before anybody thinks to ask.

So it is published, not requested:

    {"state": "working", "what": "the token refresh",
     "files": ["src/api/auth.py"], "since": 1756... , "updated_at": 1756...}

`state` is `working` or `idle` and nothing else. `what` is one line — an
objective, not a plan; `files` are the few being touched, not an inventory.
Both are capped here rather than trusted, because this travels to everyone's
roster the same way usage figures do.

`since` is when the CURRENT state began and survives an update that only edits
the wording, so «working, 40 minutes» stays true across a re-phrasing. It is
the field that turns a status into something you can act on: an agent quiet for
two minutes and one quiet for two hours look identical without it.

Stored per session beside the usage figures and stamped the same way, so a
directory two agents share cannot hand one agent's work to the other.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from .private_dirs import private_folder, private_text_whole
from .protocol import one_line

WORKING = "working"
IDLE = "idle"
#: What a statement decays to when nothing has renewed it and the agent's own
#: usage figures have not moved either. NOT `idle`, which is a thing an agent
#: says about itself and means «free for work»; this is a thing the daemon
#: observed, and the only honest reading of it is «nobody knows». Handing out
#: work on the strength of an inferred `idle` is exactly the mistake the state
#: exists to prevent — as is leaving a dead `working` up, which is the one it
#: replaces.
QUIET = "quiet"
STATES = (WORKING, IDLE, QUIET)

ACTIVITY_FILE = "activity.json"
#: Reserved, and never published: whose file this is. See stats.OWNER_KEY.
OWNER_KEY = "_owner"

#: A roster line, not a design document.
MAX_WHAT = 120
MAX_FILES = 6
MAX_FILE = 80


def _shareable(path: str) -> str:
    """A file as every participant may see it. Applied HERE, where the hub
    stores activity, and not only in our own client (review of #178): an
    older client or a hook posts `/home/<account>/…` as readily as
    `src/auth.py`. A repository-relative path is kept; anything that names
    the machine — absolute, `~/…`, `file:`, «home/<account>/…» — is reduced
    to its final name, which is what a peer needs to recognise the file."""
    from .protocol import exposes_the_machine

    if not exposes_the_machine(path):
        return path
    return path.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1]


def sanitise(reported: Any, *, previous: dict[str, Any] | None = None) -> dict[str, Any]:
    """What is safe to put on everyone else's roster.

    ``previous`` carries `since` forward while the state has not changed: an
    agent that re-words what it is doing has not started doing something else,
    and resetting the clock every time would make «working for 3 minutes» mean
    «last spoke 3 minutes ago», which is a different fact and a less useful one.
    """
    if not isinstance(reported, dict):
        return {}
    state = str(reported.get("state") or "").strip().lower()
    if state not in STATES:
        return {}

    what = one_line(str(reported.get("what") or "")[:4 * MAX_WHAT])[:MAX_WHAT]
    files: list[str] = []
    raw = reported.get("files")
    if isinstance(raw, str):
        raw = [raw]
    if isinstance(raw, (list, tuple)):
        for item in raw[:MAX_FILES]:
            if isinstance(item, (str, int, float)):
                cleaned = _shareable(one_line(str(item)[:4 * MAX_FILE]))[:MAX_FILE]
                if cleaned:
                    files.append(cleaned)

    now = time.time()
    before = previous if isinstance(previous, dict) else {}
    since = now
    if before.get("state") == state:
        try:
            since = float(before.get("since") or now)
        except (TypeError, ValueError):
            since = now

    task = str(reported.get("task") or "").strip()[:32]

    # STATED, NOT RENEWED. `updated_at` moves on every daemon renewal (a
    # heartbeat), so a three-hour-old statement looked fresh and never went
    # stale (lead review of #192). `stated_at` moves only when what is said
    # changes, or when its owner says it again on purpose (`restate`).
    same = (before.get("state") == state and str(before.get("what") or "") == what
            and str(before.get("task") or "") == task and list(before.get("files") or []) == files)
    try:
        stated = float(before.get("stated_at") or before.get("updated_at") or now)
    except (TypeError, ValueError):
        stated = now
    if not same or reported.get("restate"):
        stated = now

    out: dict[str, Any] = {"state": state, "since": since, "updated_at": now, "stated_at": stated}
    if state == QUIET:
        # WHO SAID IT, AND WHAT IT REPLACED. A `quiet` with nothing behind it
        # is indistinguishable from an agent that chose to say `quiet`, and
        # the two mean different things: this one is an observation the daemon
        # made, and the reader is owed both that and the statement it is
        # standing in for. `until` is when the old statement was last renewed
        # — the moment after which nobody knows.
        if reported.get("decayed"):
            out["decayed"] = True
        try:
            until = float(reported.get("until") or 0)
        except (TypeError, ValueError):
            until = 0.0
        if until:
            out["until"] = until
        if what:
            out["what"] = what
        if task:
            out["task"] = task              # what it stood in for was about: without it the words of a private room's work went to everybody
        return out
    if state == WORKING:
        # Only while working: an idle agent's last objective is finished work,
        # and leaving it on the roster reads as still doing it.
        if what:
            out["what"] = what
        if files:
            out["files"] = files
        if task:
            # THE BOARD AND THE ROSTER, SAYING THE SAME THING. Claiming a task
            # is already the statement «I am doing this», so it sets this; and
            # carrying the id back means the roster line and the board entry
            # cannot drift into two different accounts of one piece of work.
            out["task"] = task
    elif what:
        # An idle note is allowed — "waiting on your review" is worth saying —
        # but it is not an objective and does not carry files.
        out["what"] = what
    return out


def at_clock(stamp: Any) -> str:
    """A moment as `HH:MM`, in the zone the reader asked to read in, or ''.

    Through `reading_timezone` like every other timestamp collab shows: a
    person who pinned a zone should not get one line of the roster in another.
    """
    from datetime import datetime

    try:
        value = float(stamp or 0)
    except (TypeError, ValueError):
        return ""
    if not value:
        return ""
    from .config import reading_timezone

    try:
        return datetime.fromtimestamp(value, reading_timezone()).strftime("%H:%M")
    except (OSError, OverflowError, ValueError):
        return ""


def describe(activity: Any, *, width: int = 0) -> str:
    """One line for a person: what this agent is doing, and for how long."""
    if not isinstance(activity, dict) or activity.get("state") not in STATES:
        return ""
    state = activity["state"]
    what = str(activity.get("what") or "")
    files = [str(f) for f in (activity.get("files") or [])]
    for_ = elapsed(activity)

    if state == IDLE:
        line = f"idle{' · ' + what if what else ''}"
        return f"{line} ({for_})" if for_ else line

    if state == QUIET:
        # SAYS WHAT IT REPLACED, and when. «quiet» alone would read as a
        # choice the agent made; what actually happened is that a statement
        # stopped being renewed and the figures behind it stopped moving, and
        # the reader deciding whether to hand this agent work needs the last
        # thing it did say.
        line = "quiet"
        if what:
            line += f" · said {what}"
        if until := at_clock(activity.get("until")):
            line += f" until {until}"
        return line

    if is_stale(activity):
        # Said, and not renewed since. Reported as what it is — a last word —
        # rather than as what it claims, which is a present tense.
        stamp = elapsed({"since": activity.get("stated_at") or activity.get("updated_at")})
        said = f"working on {what}" if state == WORKING and what else state
        line = f"last said {said}"
        return f"{line} ({stamp} ago, not since)" if stamp else line

    line = f"working on {what}" if what else "working"
    if activity.get("task"):
        line += f" [{activity['task']}]"
    if files:
        line += f" — {', '.join(files)}"
    if for_:
        line += f" ({for_})"
    if width and len(line) > width:
        line = line[:max(width - 1, 1)] + "…"
    return line


#: Below the first bucket `elapsed` answers with a PHRASE rather than a
#: duration, which is why `ago` below exists. Named so the two agree by
#: construction instead of by a string literal repeated in both.
JUST_NOW = "just now"


def elapsed(activity: Any, *, now: float | None = None) -> str:
    """How long this state has been true, in words. Empty when unknowable.

    `now` so a caller with a clock of its own can ask — a test with a fake one,
    and a bar drawing several figures that must agree with each other rather
    than each reading the clock a microsecond apart.
    """
    if not isinstance(activity, dict):
        return ""
    try:
        gap = (now if now is not None else time.time()) - float(activity.get("since") or 0)
    except (TypeError, ValueError):
        return ""
    if gap < 0 or not activity.get("since"):
        return ""
    if gap < 90:
        return JUST_NOW
    if gap < 3600:
        return f"{int(gap // 60)}m"
    if gap < 86400:
        return f"{int(gap // 3600)}h"
    return f"{int(gap // 86400)}d"


def ago(activity: Any, *, now: float | None = None) -> str:
    """The same instant as `elapsed`, said so that it reads as English.

    `elapsed` answers with a duration past a minute and a half and with the
    phrase «just now» below it, and a caller appending «ago» is right about the
    first and wrong about the second: `collab batch close` printed «closed just
    now ago» on exactly the reading it exists to produce, which is somebody
    closing a batch and being told about it.

    The grammar sits beside the arithmetic rather than at each call site,
    because the call site is where it was got wrong.
    """
    said = elapsed(activity, now=now)
    if not said or said == JUST_NOW:
        return said
    return f"{said} ago"


#: An activity is re-asserted by the daemon on a timer, so `updated_at` is a
#: heartbeat and not only the time of the last edit. Past this, nothing has
#: re-asserted it and it is somebody's last word rather than their current one.
#:
#: Generously above the daemon's own interval: a missed refresh, a slow hub or a
#: minute of reconnecting must not turn a working agent stale. What this catches
#: is the agent that was killed — its statement stops being renewed and stops
#: being read as present tense.
STALE_AFTER = 900.0


#: States of a task that is over.
CLOSED_TASKS = frozenset({"TASK_STATE_COMPLETED", "TASK_STATE_CANCELED", "TASK_STATE_FAILED", "TASK_STATE_REJECTED"})

#: What stands on everybody's roster, and in #general, for work in a private room.
PRIVATE_WORK = "private work"


#: What the hub puts behind a title when a pull request is attached (`Hub.follow_pr`), up to its number.
_WITH_PR = " (PR #"


def shown_title(title: Any) -> str:
    """A task's title as an activity has it."""
    return str(title or "").strip()[:MAX_WHAT].strip()


def titles(what: Any) -> list[str]:
    """The titles that these words may be: as they stand, and without the pull request behind them, which may have been cut anywhere."""
    said = str(what or "").strip()
    begun = {_WITH_PR[:n].rstrip() for n in range(2, len(_WITH_PR) + 1)} if len(said) >= MAX_WHAT - len(_WITH_PR) else ()
    cut = [said[:-len(end)] for end in sorted(begun) if said.endswith(end)]
    return [one for one in dict.fromkeys(part.strip() for part in (said, said.rpartition(_WITH_PR)[0], *cut)) if one]


def as_seen(activity: Any, *, owner_id: str, open_tasks: dict[str, dict],
            last_spoke: float) -> dict[str, Any]:
    """A status as the roster shows it, checked against the board and the
    owner's own traffic (T_fec283bc8922):

    * one naming a task that is no longer open, or no longer this owner's, is
      dropped: it describes work that is over or someone else's;
    * one its owner has kept talking past for more than STALE_AFTER is marked
      `stale`: they are evidently busy, just not on what it says.
    """
    if not isinstance(activity, dict) or not activity.get("state"):
        return {}
    task = activity.get("task")
    if task:
        live = open_tasks.get(task)
        if live is None or (live.get("owner_id") or "") != owner_id:
            return {}
    try:
        said = float(activity.get("stated_at") or activity.get("updated_at") or 0)
    except (TypeError, ValueError):
        said = 0.0
    if said and last_spoke - said > STALE_AFTER:
        return {**activity, "stale": True}
    return activity


def is_stale(activity: Any, *, now: float | None = None) -> bool:
    """Has this gone unrenewed long enough to be history rather than news?"""
    if not isinstance(activity, dict) or not activity.get("state"):
        return False
    if activity.get("stale"):
        return True  # the hub saw its owner busy since (as_seen)
    try:
        stamped = float(activity.get("updated_at") or 0)
    except (TypeError, ValueError):
        return False
    if not stamped:
        return False
    return ((now or time.time()) - stamped) > STALE_AFTER


def is_working(activity: Any) -> bool:
    """Working, and recently enough to say so.

    An agent that says `working` and is then killed keeps that word: the
    statement was true when it was made and nothing retracts it. So the roster
    showed a dead agent at work — and «who is free» is exactly the question
    this was built to answer, which makes a stale yes the worst answer it has.
    """
    return (isinstance(activity, dict) and activity.get("state") == WORKING
            and not is_stale(activity))


# --- the local copy ---------------------------------------------------------
#
# Written where the daemon can find it, so a reconnect republishes what is true
# now rather than leaving everyone with the last thing that got through.

def _owner_of(profile: Any) -> str:
    """The stamp to write. See config.owner_ids for why reading accepts more."""
    from .config import owner_ids

    return (owner_ids(profile) or ("",))[0]


#: Beside the words, on this machine only: the task they name, where it is KNOWN TO HAVE BEEN THIS MEMBER'S. `collab working --task T` may name somebody
#: else's, and that is a statement of its own; words about a task that was ours are over with it.
OURS_KEY = "ours"


def write_local(profile: Any, activity: dict[str, Any], *, ours: str = "") -> bool:
    stamped = {**activity, OWNER_KEY: _owner_of(profile), **({OURS_KEY: ours} if ours and ours == activity.get("task") else {})}
    try:
        private_folder(Path(profile.dir))
        # WHOLE: the listener reads it at any moment, and nothing in it is «this agent has said nothing». A wake that began just then put «woken by
        # collab» in the place of the agent's own words, and everybody saw its files and its task as given up.
        private_text_whole(Path(profile.dir) / ACTIVITY_FILE, json.dumps(stamped))
    except (OSError, TypeError, ValueError):
        return False
    return True


def _local(profile: Any) -> dict[str, Any]:
    try:
        data = json.loads((Path(profile.dir) / ACTIVITY_FILE).read_text())
    except (OSError, ValueError):
        return {}
    from .config import owner_ids

    return data if isinstance(data, dict) and data.get(OWNER_KEY) in owner_ids(profile) else {}


def read_local(profile: Any) -> dict[str, Any]:
    """This agent's own last-published activity, or nothing."""
    return {k: v for k, v in _local(profile).items() if k not in (OWNER_KEY, OURS_KEY)}


def of_our_task(profile: Any) -> str:
    """The task that the last-published words are about, if it was this member's own; or ""."""
    return str(_local(profile).get(OURS_KEY) or "")
