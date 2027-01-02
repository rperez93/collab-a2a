"""The sub-agents a coding agent starts itself: how many it may have, how many there are, and which were left (R3.10).

COLLAB STARTS NONE AND ENDS NONE. An agent uses its CLI's own way of starting them, inside its own permissions. To the
session they are nobody. What is here is for the PERSON at this machine: a bound for the agents that collab launched, a
count of what runs, and a line about those that were still running when their agent went.

THE BOUND is set as the agent is launched, and ONLY WHERE SOMEBODY SAID ONE: `children_per_agent` or `delegation_depth` in
the session's policy, or this machine's own `delegation_max_children`; of several the narrowest. Where nobody did, the
CLI's own defaults hold: the owner wants every agent to use its sub-agents if it is asked to. For Claude Code by its two environment variables, which a version that does not know them ignores.
For codex there is a setting of its own, not used yet: a CLI may refuse to start over a setting it does not know, and
only a real start shows that. For the Antigravity CLI none is documented. An agent its person started is left alone.

A BOUND THAT DOES NOT HOLD IS SAID (`state`): whoever set it reads in `collab mode`, and everybody in `collab who`, of which
agents it is «unsupported» and of which it is not applied. It was stated, shown, and in codex silently nothing.

THE COUNT is by the CLI's own hooks (`SubagentStart`, `SubagentStop`), each of which hands its event here on stdin; and by
`Stop`, at the end of each turn, which lists the sub-agents still running: for one that its person stops from `/tasks` no
`SubagentStop` came, and it counted for good (measured with 2.1.355 and a stand-in for the API, 2026-12-22). An agent
that collab launches gets them with `--settings FILE` (`hooked`), a file in its participant's own folder: NOTHING IS WRITTEN
INTO ANYBODY'S SETTINGS, and the person's own hooks and settings hold beside it. So an agent its person started is not counted.
Seen in one turn of Claude Code 2.1.355: both came for each of two sub-agents, with the same `agent_id`, and none for a refused one. A hook
must never hold up or break the agent it runs in: whatever comes, `take` answers nothing and raises nothing.
"""
from __future__ import annotations

import contextlib
import json
import os
import shlex
import sys
import time
from pathlib import Path
from typing import Any, Mapping

from .. import own_python
from ..private_dirs import private_open, private_text

FILE = "own-agents.json"

#: Since when the person at this machine has been shown those that were left, and the seconds they are. NOTHING PUTS A
#: LINE OF NEEDS YOU AWAY, and this one stood there until the agent was started again, which may be never. FROM WHEN IT
#: WAS FIRST SHOWN and not from the agent's end: whoever looks two days later has not seen it yet.
SHOWN, SHOWN_FOR = "own-agents-shown", 24 * 3600.0

#: What one hook may hand over, and how many are remembered: Claude Code runs 64 at once at the most by default. The end
#: of a sub-agent brings the last thing it said: cut at 64 KiB it was no JSON, and the sub-agent counted as running for good.
MAX_INPUT, KEPT = 4 * 1024 * 1024, 256

#: The events that count.
KINDS = ("SubagentStart", "SubagentStop", "Stop")

#: The settings file with the hooks, in the participant's folder, and the seconds Claude Code gives one.
HOOKS, HOOK_SECONDS = "own-agents-hooks.json", 5

#: The environment variables that bound Claude Code's own: how many at once, and how deep.
CLAUDE = {"children_per_agent": "CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS", "delegation_depth": "CLAUDE_CODE_MAX_SUBAGENT_SPAWN_DEPTH"}

#: The bounds that an agent was launched with, in its participant's folder: what holds for it, whatever is said since.
BOUND = "own-agents-bound.json"

#: The CLIs that are known to start sub-agents of their own: Claude Code by a real turn, codex by its documentation, the
#: Antigravity CLI by its tool list; not tried. Of every other collab knows no way, and a goal that asks for some is answered so.
NATIVE = frozenset({"claude-code", "codex", "antigravity"})

#: What becomes of a bound that somebody stated: it holds; there is no way to hand it to that CLI; or there is one and this
#: agent did not get it, since its person started it or it was started before the bound was.
APPLIED, UNSUPPORTED, NOT_APPLIED = "applied", "unsupported", "not_applied"


def bounds(agent: str, limits: Mapping[str, Any], env: Mapping[str, str]) -> dict[str, str]:
    """The environment that bounds the sub-agents of an agent collab launches. What its person set themselves is
    handed on, since a launched agent gets no variable that is not named; and a limit of 0 is not set: whether 0 means
    «none» or «no limit» there, its documentation does not say."""
    if agent != "claude-code":
        return {}
    return {name: env[name] for name in CLAUDE.values() if env.get(name)} | {
        name: str(limits[key]) for key, name in CLAUDE.items()
        if type(limits.get(key)) is int and limits[key] > 0 and not env.get(name)}


def note_bounds(home: Any, env: Mapping[str, str]) -> None:
    """Keep what this agent is launched with, by the figures that are in its environment."""
    from ..atomic import discard, scratch
    path, held = Path(home) / BOUND, {}
    for key, name in CLAUDE.items():
        if str(env.get(name) or "").isdecimal():
            held[key] = int(env[name])
    with contextlib.suppress(OSError):
        tmp = scratch(path)
        try:
            private_text(tmp, json.dumps(held), encoding="utf-8")
            tmp.replace(path)
        finally:
            discard(tmp)


def stated(limits: Any) -> dict[str, int]:
    """The bounds on an agent's own sub-agents that somebody said; a 0 says nothing (`bounds`)."""
    limits = limits if isinstance(limits, dict) else {}
    return {key: n for key in CLAUDE if type(n := limits.get(key)) is int and n > 0}


def state(cli: str, home: Any, limits: Any, lives: bool | None = None) -> str:
    """What becomes of the bounds that are stated now for this agent; "" where nobody stated one.

    `lives`: does the agent that collab launched there still run (`alive`)? THE FILE IS OF THAT PROCESS and of no other: it stays when
    the agent ends, and one that its person then started by hand in the same home was vouched for by it, with neither variable."""
    wanted = stated(limits)
    if not wanted:
        return ""
    if cli != "claude-code":
        return UNSUPPORTED
    held = _read(Path(home) / BOUND) if home and lives is True else {}
    # AS TIGHT OR TIGHTER: its person's own figure is handed on, and one that is wider than the session's is not the session's.
    return APPLIED if all(0 < held.get(key, 0) <= n for key, n in wanted.items()) else NOT_APPLIED


def published(doc: Any) -> str:
    """What a capability document says of the bound, for whoever reads it; "" for one that says nothing that can be so. THEIR OWN WORD:
    `applied` of a CLI that collab hands no bound to is no knowledge."""
    doc = doc if isinstance(doc, dict) else {}
    held = (doc.get("delegation") or {}).get("bound")
    return "" if held == APPLIED and doc.get("cli") != "claude-code" else str(held or "")


def words(limits: Any) -> str:
    """The stated bounds for a person; "" for none."""
    said = stated(limits)
    return ", ".join([*([f"at most {said['children_per_agent']} at once"] if "children_per_agent" in said else []),
                      *([f"at most {said['delegation_depth']} deep"] if "delegation_depth" in said else [])])


def hook_command(home: Any) -> str:
    """The line Claude Code hands to a shell. It runs in the agent's folder, which may hold a `json.py` (`own_python`:
    on 3.10 that one ran in here, and nothing was counted). It says nothing and ends well whatever happens, a collab
    that was moved away too: an exit of 2 would hold a sub-agent up."""
    return f"{shlex.join(own_python.argv('-m', 'collab.client.own_agents', str(home)))} >/dev/null 2>&1 || :"


def hooked(agent: str, argv: list[str], home: Any) -> list[str]:
    """The command line with the hooks. As it is for another CLI, for a command that is not `claude` itself, and
    where its person gives it settings of their own: only one file is taken."""
    if agent != "claude-code" or not argv or os.path.basename(argv[0]) != "claude" or any(
            part == "--settings" or part.startswith("--settings=") for part in argv):
        return argv
    from ..atomic import discard, scratch
    path = Path(home) / HOOKS
    one = [{"hooks": [{"type": "command", "command": hook_command(home), "timeout": HOOK_SECONDS}]}]
    try:
        tmp = scratch(path)
        try:
            private_text(tmp, json.dumps({"hooks": {kind: one for kind in KINDS}}), encoding="utf-8")
            tmp.replace(path)
        finally:
            discard(tmp)
    except OSError:
        return argv                                         # it starts without a count
    return [argv[0], "--settings", str(path), *argv[1:]]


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
        kind, one, still = event.get("hook_event_name"), event.get("agent_id"), event.get("background_tasks")
        if kind not in KINDS or (not isinstance(still, list) if kind == "Stop" else not isinstance(one, str) or not 0 < len(one) <= 128):
            return
        if kind == "Stop" and not (Path(home) / FILE).exists():
            return                                          # nothing is counted: most turns end here
        from ..atomic import discard, scratch
        path = Path(home) / FILE
        with private_open(path.with_name(FILE + ".lock"), "a") as lock:
            with contextlib.suppress(ImportError, OSError):
                import fcntl
                fcntl.flock(lock, fcntl.LOCK_EX)
            data = _read(path)
            if kind == "Stop":
                there = {row.get("id") for row in still if isinstance(row, dict) and row.get("status") == "running"}
                if data.keys() <= there:
                    return
                data = {k: v for k, v in data.items() if k in there}
            elif kind == "SubagentStart":
                data[one] = round(time.time() if now is None else now, 3)
                data = dict(sorted(data.items(), key=lambda row: row[1])[-KEPT:])
            elif data.pop(one, None) is None:
                return
            tmp = scratch(path)
            try:
                private_text(tmp, json.dumps(data), encoding="utf-8")
                tmp.replace(path)
            finally:
                discard(tmp)


def running(home: Any) -> int:
    """How many this agent started and has not heard the end of."""
    return len(_read(Path(home) / FILE))


def forget(home: Any) -> None:
    """A new start of the agent: what its last process left has been said."""
    for name in (FILE, SHOWN, BOUND):
        with contextlib.suppress(OSError):
            (Path(home) / name).unlink()


def _seen_enough(home: Any, now: float) -> bool:
    """Has the line stood before its person for as long as it is to? The first look notes the time; one that cannot be
    read, or is ahead of the clock, is noted anew, and where none can be written the line stays: said too long is
    better than never said."""
    path = Path(home) / SHOWN
    with contextlib.suppress(OSError, ValueError):
        if (since := float(path.read_text(encoding="utf-8")[:32])) <= now:
            return now - since >= SHOWN_FOR
    with contextlib.suppress(OSError):
        private_text(path, f"{now:.0f}", encoding="utf-8")
    return False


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


def said(profile: Any, now: float | None = None) -> dict[str, Any]:
    """`{"line", "left"}` for this participant's own dashboard, {} where there is nothing to say. Blocking."""
    home = getattr(profile, "home", "")
    count = running(home) if home else 0
    if not count:
        return {}
    lives = alive(profile)
    if lives is False and _seen_enough(home, time.time() if now is None else now):
        return {}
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


def main(argv: list[str], stdin: Any) -> int:
    if len(argv) == 1:
        with contextlib.suppress(Exception):
            take(argv[0], stdin.read(MAX_INPUT + 1))
    return 0


__all__ = ["APPLIED", "NATIVE", "NOT_APPLIED", "UNSUPPORTED", "alive", "bounds", "forget", "hook_command", "hooked", "line", "main",
           "note_bounds", "published", "running", "said", "state", "stated", "take", "words"]


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:], sys.stdin.buffer))
