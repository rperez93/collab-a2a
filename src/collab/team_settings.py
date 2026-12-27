"""The team a machine starts, and how it is allowed to start it.

Three questions that look like one and are kept apart on purpose:

- **`team`** — which local CLIs belong to my team, and what happens to each
  when I type `collab`: start it, find a running one, wait until asked, or
  leave it alone.
- **`wake_on`**, inside each slot — which events may wake that agent once it is
  connected. It NARROWS what `collab wake` already allows and never widens it
  (`client/wake_on.py`), and a slot that names none is woken as before.
- **`team_remote`** — which teammates I expect to arrive from other machines.
  Display only. It is not a permission: an authorised guest who is not listed
  still joins, and a listed name grants nothing.

And one answer that is nobody's business but this machine's:

- **`launch_profiles`** — the actual command for each kind of agent. A peer
  asks for «a codex» or «the slot called reviewer»; what that RUNS is read from
  here, on the machine that will run it. Nothing in this map is ever published
  to the hub, and no operation has a field that could replace it — see
  `orchestration_schema`.

A SLOT NAME IS A LABEL, NOT A ROLE. `builder` and `reviewer` are fine names for
slots and mean nothing to collab: an agent in a slot called `reviewer` can be
given any goal, and finishing a review leaves no standing assignment behind.
"""

from __future__ import annotations

import json
import re
from typing import Any

LAUNCH_MODES = ("auto", "attach", "on_demand", "disabled")
WAKE_EVENTS = ("goal", "direct", "mention", "blocker", "review")
#: WHERE AGENT WINDOWS CAN BE OPENED, and so tmux alone. `ghostty` stood here up to 2.5 and opened nothing. Tabs there were built and are held
#: back: a new tab takes the keyboard, and a key or a paste could reach an agent (docs/watch-panel.md, «What Ghostty allows»).
TERMINAL_BACKENDS = ("auto", "tmux", "none")
TERMINAL_LAYOUTS = {"tmux": ("windows", "tiled", "focus")}
DEFAULT_TERMINAL_LAYOUT = {"tmux": "windows"}
NO_GHOSTTY = "Collab opens no agent windows in Ghostty: run it in tmux there, or choose none and start each agent yourself"

#: The agent kinds a slot may name, and the program each one is by default.
#: The same names `hosttool.detect` and `owner.AGENTS` use, so a running agent
#: is matched to its slot by the kind collab already recognises it as.
DEFAULT_PROGRAMS = {
    "claude-code": "claude", "codex": "codex", "antigravity": "agy", "gemini": "gemini",
    "opencode": "opencode", "cursor": "cursor-agent", "copilot": "copilot",
    "goose": "goose", "amp": "amp",
}

#: Eight slots, against the dashboard's own ceiling: the layout comparison in
#: the plan stops at eight agents because one window each is the only layout
#: still readable there. A ninth is a second session, not a longer list.
MAX_SLOTS = 8
MAX_REMOTE = 16
MAX_PROFILES = 16
MAX_ARGV = 32

_NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,31}\Z")


#: Names on the list: more than the station holds slots (`SlotBook.MAX_SLOTS`), and a bound on what is read.
MAX_NAMES = 64


def _loaded(value: Any, what: str) -> Any:
    """Text from `collab config KEY VALUE` is JSON; a value from the file is itself."""
    if isinstance(value, str):
        try:
            return json.loads(value) if value.strip() else None
        except json.JSONDecodeError as error:
            raise ValueError(f"expected JSON for {what}: {error.msg}") from None
    return value


def _name(value: Any, what: str) -> str:
    if not isinstance(value, str) or not _NAME.match(value):
        raise ValueError(f"{what} must be 1–32 of a–z, 0–9, _ and -, starting with a letter or digit")
    return value


def parse_team(value: Any) -> list[dict[str, Any]]:
    data = _loaded(value, "team")
    if data is None:
        return []
    if not isinstance(data, list) or len(data) > MAX_SLOTS:
        raise ValueError(f"expected a JSON list of at most {MAX_SLOTS} slots")
    slots, seen = [], set()
    for index, raw in enumerate(data):
        where = f"slot {index + 1}"
        if not isinstance(raw, dict):
            raise ValueError(f"{where} must be an object")
        unknown = sorted(set(raw) - {"slot", "agent", "launch", "wake_on", "profile"})
        if unknown:
            # Refused rather than dropped: a misspelt `lauch` silently ignored
            # would leave the slot on `auto`, which STARTS a process.
            raise ValueError(f"{where} has an unknown key: {unknown[0]}")
        name = _name(raw.get("slot"), f"{where}: slot")
        if name in seen:
            raise ValueError(f"two slots are called {name}")
        seen.add(name)
        agent = raw.get("agent")
        if agent not in DEFAULT_PROGRAMS:
            raise ValueError(f"{where}: agent must be one of {', '.join(DEFAULT_PROGRAMS)}")
        launch = raw.get("launch", "auto")
        if launch not in LAUNCH_MODES:
            raise ValueError(f"{where}: launch must be one of {', '.join(LAUNCH_MODES)}")
        # KEPT ONLY WHERE SOMEBODY WROTE IT. A default was filled in here, and saved with the rest: a list that nobody
        # had typed would have begun to hold messages back.
        wake_on = raw.get("wake_on", [])
        if wake_on == ["none"] or wake_on == "none":
            wake_on = []
        if (not isinstance(wake_on, list) or len(set(wake_on)) != len(wake_on)
                or any(event not in WAKE_EVENTS for event in wake_on)):
            raise ValueError(f"{where}: wake_on takes each of {', '.join(WAKE_EVENTS)} at most once, or none")
        # AND SO THE MODE: filled in and saved, «auto» was the owner's word for an agent that is started with nobody asking
        # (`client/auto_start.py`), and nobody had said it. `launch_of` has the default for everybody else.
        slot = {"slot": name, "agent": agent, **({"launch": launch} if "launch" in raw else {}),
                **({"wake_on": list(wake_on)} if "wake_on" in raw else {})}
        if "profile" in raw:
            slot["profile"] = _name(raw["profile"], f"{where}: profile")
        slots.append(slot)
    return slots


def launch_of(slot: dict[str, Any]) -> str:
    """What happens to this slot when the team is started: as it says, and `auto` where it says nothing."""
    return str(slot.get("launch", "auto"))


def why_not_by_itself(slot: str) -> str:
    """Which of the three words this machine has not said, by which the agent of `slot` may be started with nobody asking;
    "" where all are said. HERE, and not where it is asked (`client/auto_start`): that runs tmux, and only the station both
    reads a launch profile and starts a process."""
    from .runtime_settings import get
    marked = next((s for s in get("team") if s["slot"] == slot), None)
    if marked is None or marked.get("launch") != "auto":    # WRITTEN: `auto` is also what a slot without the word does
        return f"slot {slot} does not say `\"launch\": \"auto\"` in `team`"
    try:
        unattended = profile_for(marked, get("launch_profiles")).get("unattended_start") is True
    except KeyError:
        return f"slot {slot} names a launch profile that is gone"
    if not unattended:
        return f"the launch profile of slot {slot} does not say `unattended_start`"
    if get("orchestration_assign") != "start":
        return "`orchestration_assign` is not `start` on this machine"
    return ""


def parse_agent_names(value: Any) -> list[str]:
    """What the agents collab starts here are called, in order. Each by the rules for every participant's name; two
    that differ in capitals alone are one name to whoever says it."""
    from .names import NAME_MAX, key, validate_participant_name
    data = _loaded(value, "agent_names")
    if data is None:
        return []
    if not isinstance(data, list) or len(data) > MAX_NAMES:
        raise ValueError(f"expected a JSON list of at most {MAX_NAMES} names")
    seen: set[str] = set()
    for index, name in enumerate(data):
        if not isinstance(name, str) or not 0 < len(name) <= NAME_MAX:
            raise ValueError(f"name {index + 1} must be text of at most {NAME_MAX} characters")
        try:
            validate_participant_name(name)
        except ValueError as error:
            raise ValueError(f"name {index + 1}: {error}") from None
        if key(name).casefold() in seen:
            raise ValueError(f"name {index + 1} is on the list twice")
        seen.add(key(name).casefold())
    return list(data)


def parse_team_remote(value: Any) -> list[dict[str, str]]:
    data = _loaded(value, "team_remote")
    if data is None:
        return []
    if not isinstance(data, list) or len(data) > MAX_REMOTE:
        raise ValueError(f"expected a JSON list of at most {MAX_REMOTE} expected teammates")
    result, seen = [], set()
    for index, raw in enumerate(data):
        if not isinstance(raw, dict) or set(raw) - {"name", "machine"}:
            raise ValueError(f"expected teammate {index + 1} must be an object with name and optional machine")
        name = raw.get("name")
        if not isinstance(name, str) or not 0 < len(name) <= 64 or any(ord(c) < 32 for c in name):
            raise ValueError(f"expected teammate {index + 1} needs a name of at most 64 characters")
        if name in seen:
            raise ValueError(f"{name} is expected twice")
        seen.add(name)
        entry = {"name": name}
        if "machine" in raw:
            machine = raw["machine"]
            if not isinstance(machine, str) or not 0 < len(machine) <= 64 or any(ord(c) < 32 for c in machine):
                raise ValueError(f"{name}: machine must be text of at most 64 characters")
            entry["machine"] = machine
        result.append(entry)
    return result


def parse_launch_profiles(value: Any) -> dict[str, dict[str, Any]]:
    data = _loaded(value, "launch_profiles")
    if data is None:
        return {}
    if not isinstance(data, dict) or len(data) > MAX_PROFILES:
        raise ValueError(f"expected a JSON map of at most {MAX_PROFILES} profiles")
    profiles = {}
    for name, raw in data.items():
        _name(name, "a profile name")
        if not isinstance(raw, dict):
            raise ValueError(f"profile {name} must be an object")
        unknown = sorted(set(raw) - {"argv", "unattended_start", "cwd"})
        if unknown:
            raise ValueError(f"profile {name} has an unknown key: {unknown[0]}")
        argv = raw.get("argv")
        if (not isinstance(argv, list) or not argv or len(argv) > MAX_ARGV
                or any(not isinstance(arg, str) or not arg or len(arg) > 4096 or "\0" in arg
                       for arg in argv)):
            raise ValueError(f"profile {name}: argv must be a JSON list of 1–{MAX_ARGV} non-empty strings")
        profile: dict[str, Any] = {"argv": list(argv)}
        # OFF UNLESS SAID. A remote wake of a stopped CLI starts a program on
        # this machine with nobody at the keyboard. That is the user's to allow
        # per profile, in their own settings, and never a peer's to assume.
        unattended = raw.get("unattended_start", False)
        if not isinstance(unattended, bool):
            raise ValueError(f"profile {name}: unattended_start must be true or false")
        profile["unattended_start"] = unattended
        if "cwd" in raw:
            cwd = raw["cwd"]
            if not isinstance(cwd, str) or not cwd.startswith(("/", "~")) or len(cwd) > 4096 or "\0" in cwd:
                raise ValueError(f"profile {name}: cwd must be an absolute path")
            profile["cwd"] = cwd
        profiles[name] = profile
    return profiles


def parse_terminal_backend(value: Any) -> str:
    if value == "ghostty":
        raise ValueError(NO_GHOSTTY)
    if value not in TERMINAL_BACKENDS:
        raise ValueError("expected " + ", ".join(TERMINAL_BACKENDS))
    return value


def parse_terminal_layout(value: Any) -> dict[str, str]:
    data = _loaded(value, "terminal_layout")
    if data is None:
        return dict(DEFAULT_TERMINAL_LAYOUT)
    if isinstance(data, dict) and "ghostty" in data:
        # WRITTEN BY 2.5 BESIDE EVERY LAYOUT FOR TMUX, with nothing to lay out: refused as unknown, it took the person's tmux layout with it.
        if set(data) == {"ghostty"}:
            raise ValueError(NO_GHOSTTY)
        data = {backend: layout for backend, layout in data.items() if backend != "ghostty"}
    if not isinstance(data, dict) or set(data) - set(TERMINAL_LAYOUTS):
        raise ValueError("expected a JSON map with tmux")
    result = dict(DEFAULT_TERMINAL_LAYOUT)
    for backend, layout in data.items():
        if layout not in TERMINAL_LAYOUTS[backend]:
            raise ValueError(f"{backend} layout must be one of {', '.join(TERMINAL_LAYOUTS[backend])}")
        result[backend] = layout
    return result


def profile_for(slot: dict[str, Any], profiles: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """The command a slot runs: its named profile, else its agent kind's, else the default program.

    Resolved here and only here, from this machine's settings. The default is
    the bare program name with no arguments — the CLI's own interactive mode,
    with its own permission prompts. Anything more permissive is something the
    user wrote into `launch_profiles` themselves.
    """
    named = slot.get("profile")
    if named:
        # A NAMED PROFILE THAT IS GONE IS AN ERROR, not a reason to run the
        # kind's own profile instead: the user asked for one specific command,
        # and quietly running a different one is the substitution this whole
        # setting exists to rule out.
        if named not in profiles:
            raise KeyError(f"slot {slot['slot']} names a launch profile that does not exist: {named}")
        return dict(profiles[named])
    if slot["agent"] in profiles:
        return dict(profiles[slot["agent"]])
    return {"argv": [DEFAULT_PROGRAMS[slot["agent"]]], "unattended_start": False}


def match_slot(team: list[dict[str, Any]], agent_kind: str, taken: set[str] | frozenset[str] = frozenset()) -> dict[str, Any] | None:
    """The first free slot for an agent of this kind that is ALREADY running, or None.

    Used when an agent starts collab itself: it is matched to a slot BEFORE
    anything is launched, so its slot is not then filled a second time by a
    fresh process. A `disabled` slot is never matched — disabled means collab
    leaves that agent alone, in both directions.
    """
    for slot in team:
        if slot["agent"] == agent_kind and slot["slot"] not in taken and launch_of(slot) != "disabled":
            return slot
    return None
