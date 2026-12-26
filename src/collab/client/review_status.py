"""Whom this machine's daemon reviews, and when, for `collab status`.

Read from `status.json`, which the daemon writes: nobody is asked and nothing is
opened. Ids and figures; the names are put in by the caller, who has a roster.
"""
from __future__ import annotations

from typing import Any, Mapping

#: Said for each kind of coverage. `self-review` is not a review by somebody else
#: and is never called one.
WORDS = {"local": "same machine", "cross-machine": "another machine", "self-review": "its own progress only"}

#: Participants named on the line; the rest are counted.
NAMED = 6


def _time(value: Any) -> float | None:
    return float(value) if type(value) in (int, float) and 0 < value < 1e12 else None


def _count(value: Any) -> int:
    return value if type(value) is int and value > 0 else 0


def figures(status: Mapping[str, Any], *, running: bool) -> dict[str, Any] | None:
    """What the daemon says of its review loop; None when there is nothing true to
    say: it is not running, so nobody is reviewed however fresh the file looks, or
    it is a daemon from before it said so."""
    found = status.get("review")
    if not running or not isinstance(found, dict):
        return None
    reviewing = found.get("reviewing") if isinstance(found.get("reviewing"), dict) else {}
    every = found.get("every")
    return {"on": type(every) in (int, float) and every > 0,
            "reviewing": {who: kind for who, kind in reviewing.items() if isinstance(kind, str)},
            "last_pass_at": _time(found.get("began_at")), "saw_everything": found.get("complete"),
            "reviewed_at": _time(found.get("reviewed_at")), "next_pass_at": _time(found.get("due_at")),
            "findings": _count(found.get("found")), "to_send": _count(found.get("waiting"))}


def line(found: Mapping[str, Any], now: float, names: Mapping[str, str] | None = None) -> str:
    """One line for a person, from `figures`. Not cleaned: names are peers' words,
    and the caller prints this through `scrub` as it does every line."""
    from .operations import _duration
    if not found["on"]:
        return "off: this machine reviews nobody (orchestration_review_interval_seconds is 0)"
    people = [f"{(names or {}).get(who) or who} ({WORDS.get(kind, kind)})"
              for who, kind in found["reviewing"].items()]
    said = [("reviews " + ", ".join(people[:NAMED]) + (f" and {len(people) - NAMED} more" if len(people) > NAMED else ""))
            if people else "reviews nobody"]
    last, due = found["last_pass_at"], found["next_pass_at"]
    if last is None:
        said.append("no pass yet")
    else:
        said.append(f"last pass {_duration(max(now - last, 0.0))} ago"
                    + ("" if found["saw_everything"] else ", without seeing everything"))
    if due is not None:
        said.append(f"next in {_duration(due - now)}" if due > now else "next one due now")
    if found["to_send"]:
        said.append(f"{found['to_send']} finding{'' if found['to_send'] == 1 else 's'} not at the hub yet")
    return " · ".join(said)


__all__ = ["figures", "line"]
