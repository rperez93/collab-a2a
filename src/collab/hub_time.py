"""What time it is at the hub, for whoever judges a time that the hub gave.

A request from another person lasts fifteen minutes and carries the hub's times. Its end was judged by the receiver's own
clock: on a machine 20 minutes ahead it was over as it came, was dropped, and nobody was told (run between two machines,
2026-12-26). So the listener writes down the hub's time each time it reads the roster, BESIDE A CLOCK THAT NOBODY SETS, the
time since this machine started; what it is there now follows from that alone. This machine's own date is never asked, so
it may be wrong, or be put right in between.

NOT KNOWN IS SAID AS THAT: before the first roster, after a restart of the machine, or from a listener that did not write it
yet, there is None, and nobody may take their own clock instead.
"""
from __future__ import annotations

import json
import math
import time
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any

FILE = "hub-time.json"
#: Written again only where it differs by more: each roster is a few milliseconds late, and one every nine seconds would be a file every nine seconds.
WORTH = 1.0
#: The `Date` of an answer that carries no roster is a whole second, so less than this says nothing.
WORTH_OF_A_DATE = 2.0


def _since_boot() -> float:
    """Seconds since this machine started, asleep or awake where the system can say so."""
    try:
        return time.clock_gettime(time.CLOCK_BOOTTIME)
    except (AttributeError, OSError):
        return time.monotonic()


def _boot() -> str:
    from .client.exclusive import boot_id
    return boot_id()


def now(directory: Path | str | None) -> float | None:
    """The time at the hub, by what the listener of the membership in `directory` last read; None where that is not known."""
    if not directory:
        return None
    try:
        with (Path(directory) / FILE).open("rb") as fh:
            kept = json.loads(fh.read(1024))
        hub, at = kept["hub"], kept["since_boot"]
        if any(type(one) not in (int, float) or not math.isfinite(one) for one in (hub, at)) or hub <= 0 or kept["boot"] != _boot():
            return None
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        return None
    passed = _since_boot() - at
    return hub + passed if passed >= 0 else None        # before it: another start of the machine, where that cannot be told apart


def note(directory: Path | str, headers: Any, body: Any) -> None:
    """Keep the hub's time out of an answer to the roster: `server_time`, or the `Date` of one that says «unchanged». Never raises."""
    told, worth = body.get("server_time") if isinstance(body, dict) else None, WORTH
    if type(told) not in (int, float) or not math.isfinite(told) or told <= 0:
        try:
            told, worth = parsedate_to_datetime(str(headers.get("date") or "")).timestamp(), WORTH_OF_A_DATE
        except (TypeError, ValueError, AttributeError, OverflowError):
            return
    before = now(directory)
    if before is not None and abs(before - told) <= worth:
        return
    from .atomic import discard, scratch
    path = Path(directory) / FILE
    temporary = scratch(path)
    try:
        temporary.write_text(json.dumps({"hub": float(told), "since_boot": _since_boot(), "boot": _boot()}))
        temporary.chmod(0o600)                          # as every file beside it
        temporary.replace(path)
    except OSError:
        pass
    finally:
        discard(temporary)
