"""PAUSED HERE: what a member's machine says while it cannot reach the session's host (H6.5, 4.11).

ONE MACHINE KNOWS ONLY WHAT IT SEES. That it cannot reach the host is not that the host is lost: a tunnel may be
down, or this machine's own network. So every line says «this machine», and since when, and no line says that the
host is gone. The session is not decided anew from here either: nobody takes it over because a clock ran out
(`server/quorum.py` has what would have to be true first, and is switched on by nothing).

ONE SET OF WORDS, for the dashboard, `collab status` and what a standby's address answers (`standby_main.Door`).
Said by a member's listener alone, in the status it writes; the host's own machine brings its hub back instead.

IT CHANGES NOTHING FOR A HOST THAT ANSWERS. A standby that went away is no reason to say any of this, on any machine.
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

#: Seconds without the host before it is said. A listener comes back from an ordinary drop within half a minute.
AFTER = 60.0


def noted(directory: Path | str, *, gone: float, since: float, ever: bool, seq: int) -> dict[str, Any] | None:
    """What the listener writes into its status: `gone` seconds without the host, `since` a wall-clock time. `ever`: it
    had reached the host in this life; otherwise `since` is when it began to try, and nobody knows of the time before."""
    if gone < AFTER:
        return None
    said: dict[str, Any] = {"since": since, "ever": ever, "last_seq": seq}
    try:
        copy = json.loads((Path(directory) / "standby" / "replica.json").read_text(encoding="utf-8"))
        if copy.get("snapshot"):
            said["copy"] = {"seq": int(copy["seq"]), "taken_at": float(copy["taken_at"])}
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        pass                                    # nearly no machine is a standby
    return said


def seen(status: dict[str, Any] | None, *, state: str = "") -> dict[str, Any] | None:
    """What a status file says of it, if it is to be believed NOW. `state`: `effective_state`, where the caller has it:
    a listener that has ended left its last word standing."""
    from .daemon_files import effective_state
    said = (status or {}).get("away")
    if not isinstance(said, dict) or (state or effective_state(status or {})) != "reconnecting":
        return None
    since, seq = said.get("since"), said.get("last_seq")
    if type(since) not in (int, float) or not 0 < since < 1e11:
        return None
    copy = said.get("copy")
    good = isinstance(copy, dict) and type(copy.get("seq")) is int and type(copy.get("taken_at")) in (int, float) \
        and 0 < copy["taken_at"] < 1e11
    return {"since": float(since), "ever": said.get("ever") is True, "last_seq": seq if type(seq) is int else 0,
            **({"copy": {"seq": copy["seq"], "taken_at": float(copy["taken_at"])}} if good else {})}


def _when(at: float, now: float) -> str:
    return time.strftime("%H:%M" if abs(now - at) < 20 * 3600 else "%d %b %H:%M", time.localtime(at))


def short(said: dict[str, Any], now: float) -> str:
    """The one sentence that is the same everywhere."""
    at = _when(said["since"], now)
    return (f"paused here: this machine cannot reach the host since {at}" if said["ever"] else
            f"paused here: this machine has not reached the host since its listener began at {at}")


def lines(said: dict[str, Any], now: float) -> list[str]:
    """All of it: what is seen, what is held here, and what can be done."""
    found = [short(said, now),
             f"this machine has the session up to event {said['last_seq']}; what is sent from here now does not reach the others",
             "the host brings it back on its own machine with `collab resume ID`; nobody takes it over by itself"]
    if copy := said.get("copy"):
        found.append(f"a copy is kept here, as of {_when(copy['taken_at'], now)} (event {copy['seq']}); this machine does "
                     "not become the host by it")
    return found


__all__ = ["AFTER", "lines", "noted", "seen", "short"]
