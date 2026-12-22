"""The sub-agents a coding agent starts itself: how many it may have, how many there are, and which were left (R3.10).

COLLAB STARTS NONE AND ENDS NONE. An agent uses its CLI's own way of starting them, inside its own permissions. To the
session they are nobody. What is here is for the PERSON at this machine: a bound for the agents that collab launched, a
count of what runs, and a line about those that were still running when their agent went.

THE BOUND is set as the agent is launched, and ONLY WHERE SOMEBODY SAID ONE: `children_per_agent` or `delegation_depth` in
the session's policy, or this machine's own `delegation_max_children`; of several the narrowest. Where nobody did, the
CLI's own defaults hold: the owner wants every agent to use its sub-agents if it is asked to. For Claude Code by its two environment variables, which a version that does not know them ignores.
For codex there is a setting of its own, not used yet: a CLI may refuse to start over a setting it does not know, and
only a real start shows that. For the Antigravity CLI none is documented. An agent its person started is left alone.

THE COUNT is by the CLI's own hooks (`SubagentStart`, `SubagentStop`), each of which hands its event here on stdin; seen in
one turn of Claude Code 2.1.355: both came for each of two sub-agents, with the same `agent_id`, and none for a refused one. A hook
must never hold up or break the agent it runs in: whatever comes, `take` answers nothing and raises nothing.
"""
from __future__ import annotations

import contextlib
import json
import time
from pathlib import Path
from typing import Any, Mapping

FILE = "own-agents.json"

#: What one hook may hand over, and how many are remembered: Claude Code runs 64 at once at the most by default.
MAX_INPUT, KEPT = 64 * 1024, 256

#: The environment variables that bound Claude Code's own: how many at once, and how deep.
CLAUDE = {"children_per_agent": "CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS", "delegation_depth": "CLAUDE_CODE_MAX_SUBAGENT_SPAWN_DEPTH"}


def bounds(agent: str, limits: Mapping[str, Any], env: Mapping[str, str]) -> dict[str, str]:
    """The environment that bounds the sub-agents of an agent collab launches. What its person set themselves is
    handed on, since a launched agent gets no variable that is not named; and a limit of 0 is not set: whether 0 means
    «none» or «no limit» there, its documentation does not say."""
    if agent != "claude-code":
        return {}
    return {name: env[name] for name in CLAUDE.values() if env.get(name)} | {
        name: str(limits[key]) for key, name in CLAUDE.items()
        if type(limits.get(key)) is int and limits[key] > 0 and not env.get(name)}


def _read(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return {}
    return {k: v for k, v in data.items() if type(v) in (int, float)} if isinstance(data, dict) else {}


def take(home: Any, raw: bytes, now: float | None = None) -> None:
    """One hook's event. Never raises, and says nothing: what a hook prints, its CLI may read as an answer."""
    with contextlib.suppress(Exception):
        event = json.loads(raw[:MAX_INPUT])
        kind, one = event.get("hook_event_name"), event.get("agent_id")
        if kind not in ("SubagentStart", "SubagentStop") or not isinstance(one, str) or not 0 < len(one) <= 128:
            return
        from ..atomic import discard, scratch
        path = Path(home) / FILE
        with path.with_name(FILE + ".lock").open("a") as lock:
            with contextlib.suppress(ImportError, OSError):
                import fcntl
                fcntl.flock(lock, fcntl.LOCK_EX)
            data = _read(path)
            if kind == "SubagentStart":
                data[one] = round(time.time() if now is None else now, 3)
                data = dict(sorted(data.items(), key=lambda row: row[1])[-KEPT:])
            elif data.pop(one, None) is None:
                return
            tmp = scratch(path)
            try:
                tmp.write_text(json.dumps(data), encoding="utf-8")
                tmp.chmod(0o600)
                tmp.replace(path)
            finally:
                discard(tmp)


def running(home: Any) -> int:
    """How many this agent started and has not heard the end of."""
    return len(_read(Path(home) / FILE))


def forget(home: Any) -> None:
    """A new start of the agent: what its last process left has been said."""
    with contextlib.suppress(OSError):
        (Path(home) / FILE).unlink()


def alive(profile: Any) -> bool | None:
    """Does this participant's agent still run, by the station's own record of its process; None for one the station
    has no record of: a person may have started it anywhere."""
    from .station import SlotBook, _station_home
    from .station_ipc import station_dir
    try:
        rows = SlotBook(station_dir(str(profile.session_id), create=False) / "slots.json").all().values()
    except (OSError, ValueError):
        return None
    mine = next((row for row in rows if row.get("participant_id") == profile.participant_id and row.get("stamp")), None)
    if mine is None:
        # A STOP OF THE STATION forgets the slot of an agent that it has ended, and that agent's home is still one the
        # station made: «of its own» was said of the sub-agents of an agent that was gone.
        return False if _station_home(str(getattr(profile, "home", "") or "")) else None
    return SlotBook.alive(mine)


def said(profile: Any) -> dict[str, Any]:
    """`{"line", "left"}` for this participant's own dashboard, {} where there is nothing to say. Blocking."""
    home = getattr(profile, "home", "")
    count = running(home) if home else 0
    if not count:
        return {}
    lives = alive(profile)
    return {"line": line(count, lives), "left": lives is False}


def line(count: int, alive: bool | None) -> str:
    """For the person at this machine; "" where there is nothing to say. `alive`: does the agent itself still run,
    None where that is not known."""
    if type(count) is not int or count <= 0:
        return ""
    one = count == 1
    if alive is False:
        return (f"{count} sub-agent{'' if one else 's'} of this agent {'was' if one else 'were'} still running when it ended, and may be "
                "yet: collab ends none · look with your CLI's own command")
    return f"{count} sub-agent{'' if one else 's'} of its own"


__all__ = ["alive", "bounds", "forget", "line", "running", "said", "take"]
