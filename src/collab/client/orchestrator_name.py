"""What a user calls their own orchestrator (the owner's request, 2026-12-22): «jarvis», though the session knows it as «ann».

A NAME OF THE USER'S OWN, AND NO IDENTITY. It is a setting of that one agent, in that agent's own file on this
machine. It is never sent to the hub, so no peer sees it and none can claim it. WHO speaks for the user is decided
as before, by `who_speaks.orchestrator`, from this machine's files; this only says how that one is called, and only
on the user's own machine. A list that shows it shows the participant's real name beside it: the two words are about
one participant, and everybody else in the session knows only the second.

A MEMBER'S NAME IS STRONGER. Setting a name that somebody in the session has is refused. If somebody comes later who
has it, it means THEM where a command names somebody, and the lines for the user's agents say the real name again: a
stranger called «jarvis» must not be taken for the user's own.

Everything that cannot be read is «no such name», and nothing here raises for it.
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Iterable, Mapping

from ..names import NAME_MAX, key, validate_participant_name

SETTING = "orchestrator_name"

#: The most of an agent's settings file that is read, and how long what was found is kept: looking for the homes of
#: this user's agents reads directories, and a dashboard draws every second.
MAX_FILE, KEPT = 1024 * 1024, 30.0

_KNOWN: dict[str, tuple[float, dict[str, str]]] = {}


def parse(value: Any) -> str:
    """The setting's own check: "" for none, or a name by the rules for every participant's."""
    if value is None or value == "":
        return ""
    if not isinstance(value, str) or len(value) > NAME_MAX:
        raise ValueError(f"a name of at most {NAME_MAX} characters, or nothing")
    validate_participant_name(value)
    return value


def _of(home: Any) -> str:
    """What the agent with this state directory is called by its user; "" for nothing, or nothing readable."""
    from ..config import AGENT_SETTINGS
    try:
        with (Path(home) / AGENT_SETTINGS).open("rb") as file:
            found = json.loads(file.read(MAX_FILE))
        return parse(found.get(SETTING))
    except (OSError, ValueError, TypeError, AttributeError, RecursionError):
        return ""


def _members(directory: Path) -> dict[str, dict[str, Any]]:
    """The session's roster as this machine's listener last wrote it, by participant id."""
    try:
        found = json.loads((directory / "snapshot.json").read_text(encoding="utf-8")).get("participants")
    except (OSError, ValueError, AttributeError, RecursionError):
        return {}
    return {p["id"]: p for p in found if isinstance(p, dict) and isinstance(p.get("id"), str)} if isinstance(found, list) else {}


def _same(one: Any, other: Any) -> bool:
    """Do two names look the same? By `names.key`, and without capitals: to the hub «Jarvis» and «jarvis» are two
    participants, and to a person who says the name they are one."""
    return key(str(one or "")).casefold() == key(str(other or "")).casefold()


def _held_by(name: str, members: Mapping[str, Mapping[str, Any]], *, but: str = "") -> str:
    """The member who has this name, or one that looks the same; "" for none."""
    return next((str(p.get("name")) for pid, p in members.items() if pid != but and _same(p.get("name"), name)), "")


def taken(name: str, home: Any) -> str:
    """Why this agent's user cannot call it that, for whoever sets it; "" if they can. By every session it is in."""
    try:
        sessions = sorted((Path(home) / "sessions").iterdir())
    except OSError:
        return ""
    for directory in sessions:
        try:
            me = json.loads((directory / "profile.json").read_text(encoding="utf-8")).get("participant_id") or ""
        except (OSError, ValueError, AttributeError):
            continue
        if held := _held_by(name, _members(directory), but=me):
            return f"{held} is a participant of session {directory.name}: a name of your own must not be somebody else's"
    return ""


def spoken(profile: Any, home: Any, participant: str, real: str) -> str:
    """How a line for one of the user's agents calls their orchestrator: by the user's word, unless a member has it."""
    own = _of(home)
    return own if own and not _held_by(own, _members(Path(profile.dir)), but=participant) else real


def called(profile: Any) -> dict[str, str]:
    """{participant id: the user's name for it}, of this user's own agents in this session on this machine. Blocking."""
    from . import who_speaks
    at = str(profile.dir)
    known = _KNOWN.get(at)
    if known is not None and time.monotonic() - known[0] < KEPT:
        return dict(known[1])
    # ASKED AS NOBODY: `orchestrator` answers about somebody ELSE's words, and here our own agent counts too.
    asks = SimpleNamespace(session_id=getattr(profile, "session_id", ""), dir=profile.dir, participant_id=None)
    found = {}
    for pid in _members(Path(profile.dir)):
        speaker = who_speaks.orchestrator(asks, pid)
        if speaker is not None and (name := _of(speaker.profile.home)):
            found[pid] = name
    _KNOWN[at] = (time.monotonic(), found)
    return dict(found)


def meant(profile: Any, name: str, names: Mapping[str, str]) -> str:
    """The participant's name that a command typed on this machine means by `name`: a member's own name first, then
    the user's word for one of their own; `name` itself where it is neither. `names`: id → name, as just read."""
    if name in names.values():
        return name
    try:
        ours = [names[pid] for pid, own in called(profile).items() if _same(own, name) and pid in names]
    except Exception:                                         # noqa: BLE001 – then it is a name nobody has
        return name
    return ours[0] if len(ours) == 1 else name


def meant_here(profile: Any, name: str) -> str:
    """`meant`, by the roster this machine last wrote: for a command that has not read one."""
    return meant(profile, name, {pid: str(p.get("name") or "") for pid, p in _members(Path(profile.dir)).items()})


def shadowed(own: Mapping[str, str], people: Iterable[Mapping[str, Any]]) -> list[str]:
    """A line for the person for each name of theirs that somebody in the session has as well."""
    members = {str(p.get("id")): p for p in people if isinstance(p, dict)}
    return [f"a participant is called {held}, like your own name for {members.get(pid, {}).get('name') or 'your orchestrator'}: "
            f"commands mean the participant · collab config {SETTING} NAME"
            for pid, name in own.items() if (held := _held_by(name, members, but=pid))]


def beside(real: str, own: str) -> str:
    """«jarvis (ann)», wherever a person of this machine reads it."""
    return f"{own} ({real})" if own and own != real else real


__all__ = ["SETTING", "beside", "called", "meant", "meant_here", "parse", "shadowed", "spoken", "taken"]
