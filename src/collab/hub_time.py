"""What time it is at the hub, for whoever judges a time that the hub gave.

A request from another person lasts fifteen minutes and carries the hub's times. Its end was judged by the receiver's own
clock: on a machine 20 minutes ahead it was over as it came, was dropped, and nobody was told (run between two machines,
2026-12-26). So the listener writes down the hub's time each time it reads the roster, BESIDE A CLOCK THAT NOBODY SETS, the
time since this machine started; what it is there now follows from that alone. This machine's own date is never asked, so
it may be wrong, or be put right in between.

NOT KNOWN IS SAID AS THAT: before the first roster, after a restart of the machine, five minutes after the last reading, and WHERE
THIS MACHINE'S OWN DATE AND THAT CLOCK DISAGREE ON HOW LONG IT HAS BEEN: one of them stood still or was set, a machine that slept
say, on a system whose clock does not count sleep. The date is asked for that doubt alone and never for the time. Then there is None,
nobody may take their own clock instead, and nothing is approved, handed over or run until the listener has read the next roster.

OUT OF THE BODY OF AN ANSWER AND NEVER ITS `Date`: whoever is on the way may add one. Through the shared proxy an answer had two, the
two read as one were taken for local time, and every request that waited was over by as many hours as this machine is from Greenwich.
"""
from __future__ import annotations

import json
import math
import time
from pathlib import Path
from typing import Any

from .private_dirs import private_text

FILE = "hub-time.json"
#: Written again where it differs by more, or is older: each roster is a few milliseconds late, and one every nine seconds would be a file every nine seconds.
WORTH, FRESH = 1.0, 60.0
#: For how long a reading is good, by the clock that nobody sets. Longer than any pause between two readings of a listener that is connected.
GOOD = 300.0
#: By how much the two clocks here may differ on the time between two looks.
AGREE = 5.0


def _since_boot() -> float:
    """Seconds since this machine started, asleep or awake where the system can say so."""
    try:
        return time.clock_gettime(time.CLOCK_BOOTTIME)
    except (AttributeError, OSError):
        return time.monotonic()


def _date() -> float:
    return time.time()


def _boot() -> str:
    from .client.exclusive import boot_id
    return boot_id()


def _kept(directory: Path | str | None) -> tuple[float, float] | None:
    """(the hub's time as it was read, how long ago that is), or None where it says nothing of now."""
    if not directory:
        return None
    try:
        with (Path(directory) / FILE).open("rb") as fh:
            kept = json.loads(fh.read(1024))
        hub, at, date = (float(kept[name]) for name in ("hub", "since_boot", "date"))
        if not all(map(math.isfinite, (hub, at, date))) or hub <= 0 or kept["boot"] != _boot():
            return None
        passed = _since_boot() - at
    except (OSError, ValueError, KeyError, TypeError, RecursionError, OverflowError):
        return None
    # A machine that names no start of its own is held by the second half: after a restart the two do not agree.
    return (hub, passed) if 0 <= passed <= GOOD and abs(_date() - date - passed) <= AGREE else None


def now(directory: Path | str | None) -> float | None:
    """The time at the hub, by what the listener of the membership in `directory` last read; None where that is not known."""
    kept = _kept(directory)
    return kept[0] + kept[1] if kept else None


def fresh(directory: Path | str | None) -> bool:
    """Is it known, and read not long ago? Where not, the next roster is asked for whole: «unchanged» carries no time."""
    kept = _kept(directory)
    return kept is not None and kept[1] <= FRESH


def note(directory: Path | str, body: Any) -> None:
    """Keep the hub's time out of the body of an answer that has it, `server_time`. Never raises."""
    try:
        told = body.get("server_time") if isinstance(body, dict) else None
        if type(told) not in (int, float) or not 0 < (told := float(told)) < 2 ** 40:
            return
        before = now(directory)
        if before is not None and abs(before - told) <= WORTH and fresh(directory):
            return
        from .atomic import discard, scratch
        path = Path(directory) / FILE
        temporary = scratch(path)
        try:
            private_text(temporary, json.dumps({"hub": told, "since_boot": _since_boot(), "date": _date(), "boot": _boot()}))
            temporary.replace(path)
        finally:
            discard(temporary)
    except (OSError, ValueError, OverflowError):
        pass                                    # a folder that cannot be written, or no number: it stays as it was


def learn(directory: Path | str, hub: Any) -> float | None:
    """The same, for a command that needs it and finds none or an old one: the listener may not run. Asks the hub for the roster; None where it does not say."""
    if not fresh(directory):
        from .client.hub_client import HubError
        try:
            note(directory, hub.participants())
        except HubError:
            pass
    return now(directory)
