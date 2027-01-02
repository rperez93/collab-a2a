"""«Not heard from for 75 s»: the words for a member whose feed is open and from whom nothing comes, and whether it may be
given something new.

THREE WORDS, AND ONE PLACE FOR THEM (`docs/concepts.md`). «Online»: its listener's connection is open. «Not heard from for N s»: it is
open, and nothing has come over it for longer than that listener lets pass by its own word. «Offline»: the connection has closed.
The middle one is what the hub knows and not that somebody is gone (`server/last_heard.py`).

IT CHOOSES NOBODY NEW AND TAKES NOTHING AWAY. Whoever asks «may this member be given something that begins now» asks here; whoever
asks «is it gone, so that somebody else may have what it holds» asks `present` or `connected`, as before.
"""
from __future__ import annotations

import time
from typing import Any, Mapping


def since(person: Any) -> float | None:
    """The hub's word for one row of a roster or of the capabilities, or None. From a hub, so of any type."""
    said = person.get("not_heard_since") if isinstance(person, Mapping) else None
    return float(said) if type(said) in (int, float) and 0 < said < 1e11 else None


def counted(people: Any) -> tuple[int, int]:
    """(online, not heard from) among the rows of a roster. The second are in neither «online» nor «offline»: said beside it."""
    here = [p for p in people if isinstance(p, Mapping) and p.get("connected")]
    quiet = sum(since(p) is not None for p in here)
    return len(here) - quiet, quiet


def hub_now(snapshot: Any, now: float | None = None) -> float:
    """What the hub's clock says now: by the time it wrote into this roster, and how long ago that was fetched. The moment above is
    by that clock, and two machines' clocks may lie minutes apart."""
    now = time.time() if now is None else now
    snapshot = snapshot if isinstance(snapshot, Mapping) else {}
    served, fetched = snapshot.get("server_time"), snapshot.get("fetched_at")
    if type(served) not in (int, float) or not 0 < served < 1e11:
        return now
    return served + (max(0.0, now - fetched) if type(fetched) in (int, float) else 0.0)


def by_our_clock(answer: Any) -> Any:
    """The rows of a roster that was fetched this moment, with the moment above put onto this machine's clock: for whoever hands the
    rows on without the hub's time."""
    rows = answer.get("participants") if isinstance(answer, Mapping) else None
    ahead = hub_now(answer) - time.time()
    return [{**row, "not_heard_since": since(row) - ahead} if since(row) is not None else row for row in rows] if isinstance(rows, list) else rows


def said(person: Any, hub_time: float) -> str:
    """«not heard from for 75 s», "" for one that is. In seconds up to two minutes, since that is where it matters which."""
    at = since(person)
    if at is None:
        return ""
    for_ = max(1, int(hub_time - at))
    return "not heard from for " + (f"{for_} s" if for_ < 120 else f"{for_ // 60} min" if for_ < 7200 else f"{for_ // 3600} h")


__all__ = ["by_our_clock", "counted", "hub_now", "said", "since"]
