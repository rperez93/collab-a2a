"""How long a message waited on its sender's machine, and the words that say so.

A HUB STAMPS A MESSAGE WHEN IT ARRIVES. One that was typed while the host was out of reach and went out when it was back had
nothing in it that said so: written at 01:24:46, stored as 01:26:07, and after a cut of three hours it would have read as said
that minute. Whoever acts on words takes old ones for new, and that is the harm.

WHAT TRAVELS IS A LENGTH AND NOT A TIME OF DAY. Two machines' clocks differ, and a time of day that a sender claims may be wrong
by as much; how long something lay here, this machine can measure by itself. The hub takes it as the sender's word, bounded
(`refusal`), and the message keeps the place and the stamp of its arrival.
"""
from __future__ import annotations

import sys
import time
from typing import Any

#: Under a minute says nothing: that is a busy hub or a listener between two looks, and not a cut.
SAID_FROM = 60

#: The longest wait the hub believes. NO BOUND OF THE HUB'S FITS: it keeps a session's messages until somebody purges the session,
#: and no setting shortens that. A conversation worker's own answer has no lifetime (a late answer to a question that still
#: stands is better than none), so the hour that typed words live cannot be the bound; past a month it is a broken clock or a
#: store put back from a copy. One held longer is refused and its sender told.
HELD_MAX = 30 * 86_400

#: How long words that somebody TYPED may wait for the host: the longest an operation may live, and no number of its own.
#: Held equal to `orchestration_schema.TTL_MAX` by a test, since that module is not loaded by a listener that does not need it.
TYPED_LIFETIME = 3600


def clock() -> float:
    """Seconds since boot, the time asleep INCLUDED where the system can say. Linux's `time.monotonic()` stands still while a
    laptop's lid is closed: words typed before it was closed for the night read as written a minute ago.

    ON macOS that clock is CLOCK_MONOTONIC, which Apple documents to go on during sleep, where Python's `time.monotonic()`
    does not. By its documentation: nobody here has run it."""
    which = _asleep_too()
    return time.monotonic() if which is None else time.clock_gettime(which)


def _asleep_too() -> int | None:
    """The clock that counts the time asleep, or None where this system has none that is known to."""
    return getattr(time, "CLOCK_BOOTTIME", None) or (getattr(time, "CLOCK_MONOTONIC", None) if sys.platform == "darwin" else None)


def stamp() -> dict[str, Any]:
    """Written beside the words the moment they are kept; `waited` reads it back, in another process."""
    from .client.exclusive import boot_id
    return {"boot": boot_id(), "at": clock(), "wall": time.time()}


def _number(value: Any) -> float | None:
    return float(value) if type(value) in (int, float) and value == value and abs(value) < 1e12 else None


def waited(kept: Any, created_at: Any = None) -> tuple[int, bool]:
    """(whole seconds, only a minimum?) since `stamp`.

    IN THE SAME BOOT the clock that nobody can set answers. AFTER A RESTART it has begun again, and the difference of this
    machine's own time of day is the best there is – never less than this boot has lasted, since the words are older than it. A
    record of collab 2.5 has no stamp and the time of day it was kept (`created_at`). Where the time of day went BACKWARDS
    meanwhile, no more is known than that minimum, and it is said as one."""
    from .client.exclusive import boot_id, boots_differ
    kept = kept if isinstance(kept, dict) else {}
    now, at, boot = clock(), _number(kept.get("at")), kept.get("boot")
    if at is not None and isinstance(boot, str) and 0 <= now - at and not boots_differ(boot, boot_id()):
        # WHERE THE TIME OF DAY SAYS A MINUTE MORE, the clock stood still for a while or somebody set the time of day, and nobody
        # can tell which: what is known is a minimum, and is said as one. ON EVERY SYSTEM: a clock that counts sleep counts the
        # sleep that its own system knows of, and a virtual machine that is stopped from outside may know of none.
        return int(now - at), _by_the_day(kept, created_at) > now - at + SAID_FROM
    wall = _number(kept.get("wall"))
    wall = _number(created_at) if wall is None else wall
    # Older than this boot only if it says which boot it was of; a record of 2.5 may be of this one.
    least = now if isinstance(boot, str) else 0.0
    passed = None if wall is None else time.time() - wall
    if passed is None or passed < least:
        return max(int(least), SAID_FROM), True
    return int(passed), False


def _by_the_day(kept: dict[str, Any], created_at: Any) -> float:
    """The same wait by this machine's time of day; 0 where it is not known, or went backwards."""
    wall = _number(kept.get("wall"))
    wall = _number(created_at) if wall is None else wall
    return 0.0 if wall is None else max(time.time() - wall, 0.0)


def longest(kept: Any, created_at: Any = None) -> int:
    """The LONGER of the two, for ending what was typed (`TYPED_LIFETIME`). Words typed before a machine stood still for the
    night went out eight hours later as a few minutes old. A time of day set forward by an hour ends them early, and that is the
    cheaper mistake: their author has them back whole and says them again."""
    return max(waited(kept, created_at)[0], int(_by_the_day(kept if isinstance(kept, dict) else {}, created_at)))


def refusal(value: Any) -> str:
    """Why the hub does not take this as a time that a message was held, or ""."""
    if type(value) is bool or not isinstance(value, (int, float)) or value != value:
        return "held_s must be a number of seconds"
    if value < 0:
        return "held_s may not be negative"
    if value > HELD_MAX:
        return f"held_s is over the {HELD_MAX // 86_400} days that a message may have waited"
    return ""


def length(seconds: float) -> str:
    """Rounded DOWN: a reader is never told more than was measured."""
    minutes = int(seconds) // 60
    if minutes < 60:
        return f"{minutes} min"
    hours, rest = divmod(minutes, 60)
    if hours < 48:
        return f"{hours} h {rest} min" if rest else f"{hours} h"
    return f"{hours // 24} days"


def unmarked(text: str, seconds: Any, least: bool = False) -> str:
    """The words as they were written, of a text that `mark` stands before. For whoever compares them: a brief is known for the
    user's own word for word. Only the very mark of THIS wait is taken off, so that one a sender typed stays part of the words."""
    waited = mark(seconds, least) if seconds is not None else ""
    return text[len(waited) + 1:] if waited and text.startswith(f"{waited} ") else text


def mark(seconds: Any, least: bool = False) -> str:
    """«[written 22 min before it reached the session]», or "" for one that did not wait."""
    if refusal(seconds) or seconds < SAID_FROM:
        return ""
    return f"[written {'more than ' if least else ''}{length(seconds)} before it reached the session]"
