"""Does a line typed to this agent come from the person whose machine this is? (The owner's decision, 2026-12-22.)

A person works through one agent, their ORCHESTRATOR, and it gives work to the others. To those it speaks as the
person: «from your user through their orchestrator ann». Everybody else – a peer, somebody else's orchestrator, the
session's host – speaks by name, as before.

WHOSE WORD THAT IS. Never the message's, never the sender's, and NEVER THE HUB'S: the hub says who issued what, and
the host who runs it could put the orchestrator's name on anything. All of it is read on this machine:

1. the issuer's profile for this session is in this user's own private state, under that participant id;
2. the issuer's OWN OUTBOX there holds this very operation, with these very words (`operations`: everything is
   written there before it is sent). Finished ones are kept a day; what is older has no proof left, and speaks by name;
3. the issuer was not started by the station. A peer may have launched an agent on this machine, and that one's
   profile is in this user's state too;
4. in single mode it is also the session's orchestrator. In shared mode there is none, and any participant that the
   person started themselves speaks for them.

WHAT IT DOES NOT KEEP OUT: a program running as this user, which can write all of those files. And what an
orchestrator was persuaded of by a peer it passes on with the user's authority: that is the decision, and
docs/security.md says so.

EVERY FAILURE IS «NO»: a file that cannot be read, a lock, a home that is not there. A «no» is never said, it only
leaves the name.
"""
from __future__ import annotations

import contextlib
import json
import os
import sqlite3
import stat
from pathlib import Path
from typing import Any, Callable, Iterator, NamedTuple

#: State homes looked through for one participant, and operations of its outbox.
HOMES, OPS = 2000, 5000


class Speaker(NamedTuple):
    """This user's own orchestrator, as this machine knows it."""

    name: str
    profile: Any


def _homes(session_id: str, participant: str) -> Iterator[Path]:
    """Where this user keeps participants: the registry's records of its own, then the state directory."""
    from .. import routes
    from ..config import state_root
    with contextlib.suppress(Exception):
        for record in routes.private_records(session_id):
            if record.participant_id == participant and record.home:
                yield Path(record.home)
    seen = 0
    with contextlib.suppress(OSError):
        for repository in (state_root() / "repositories").iterdir():
            for home in (repository / ".collab", *(repository / "agents").glob("*/.collab")):
                seen += 1
                if seen > HOMES:
                    return
                yield home


def _own(path: Path, *, closed: bool = False) -> bool:
    """This user's; `closed`: and no other user can even look into it (`config.ensure_home` makes a home so)."""
    info = os.stat(path)
    return ((not hasattr(os, "getuid") or info.st_uid == os.getuid())
            and not stat.S_IMODE(info.st_mode) & (0o077 if closed else 0o002))


def _session(profile: Any) -> tuple[str, str]:
    """(mode, orchestrator id) from the roster the listener last wrote. The hub's word, and so it can only take a
    voice away: a session with no mode, or one not known, has none."""
    found = json.loads((Path(profile.dir) / "snapshot.json").read_text(encoding="utf-8"))
    return str(found.get("mode") or ""), str(found.get("orchestrator_id") or "")


def _of_the_station(session_id: str, participant: str, home: Path) -> bool:
    from .station import _station_home
    from .station_ipc import station_dir
    if _station_home(str(home)):
        return True
    path = station_dir(session_id, create=False) / "slots.json"
    if not path.exists():
        return False
    slots = json.loads(path.read_text(encoding="utf-8"))            # unreadable: raised, and so «no»
    rows = slots.values() if isinstance(slots, dict) else None
    return any(row.get("participant_id") == participant and row.get("started_by") == "station" for row in rows)


def orchestrator(profile: Any, issuer: str) -> Speaker | None:
    """`issuer`, if it is a participant of this user's own on this machine that may speak for them (1, 3 and 4).
    Blocking."""
    from ..config import SessionProfile
    session_id = str(getattr(profile, "session_id", "") or "")
    if not issuer or not session_id or issuer == getattr(profile, "participant_id", None):
        return None
    try:
        mode, chosen = _session(profile)
        if mode != "shared" and (mode, chosen) != ("single", issuer):
            return None
        for home in _homes(session_id, issuer):
            directory = home / "sessions" / session_id
            record = directory / "profile.json"
            if not record.is_file() or not _own(home, closed=True) or not _own(record):
                continue
            found = SessionProfile.load_from(directory)
            if found is None or found.participant_id != issuer or found.session_id != session_id:
                continue
            found.home = str(home)          # its outbox is the one in THIS home, whatever the file says
            return None if _of_the_station(session_id, issuer, home) else Speaker(str(found.name or ""), found)
    except Exception:                                         # noqa: BLE001 – whatever it is, it is no proof
        return None
    return None


def _sent(speaker: Speaker, kinds: tuple[str, ...], op_id: str = "") -> Iterator[dict[str, Any]]:
    """What that participant's own outbox holds and was not refused, the newest first. Opened to be READ: it is
    another participant's file."""
    path = Path(speaker.profile.dir) / "operations.db"
    if not path.is_file() or not _own(path):
        return
    with contextlib.closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=2)) as db:
        rows = db.execute("SELECT op FROM ops WHERE state NOT IN ('refused', 'expired') AND (?='' OR op_id=?)"
                          " ORDER BY queued_at DESC LIMIT ?", (op_id, op_id, OPS))
        for (text,) in rows:
            op = json.loads(text)
            if isinstance(op, dict) and op.get("kind") in kinds and isinstance(op.get("body"), dict):
                yield op


def _found(speaker: Speaker | None, kinds: tuple[str, ...], same: Callable[[dict[str, Any]], bool], op_id: str = "") -> bool:
    if speaker is None:
        return False
    try:
        return any(same(op) for op in _sent(speaker, kinds, op_id))
    except Exception:                                         # noqa: BLE001
        return False


# -- what each line has to show ----------------------------------------------------------------

def goal(speaker: Speaker | None, row: dict[str, Any], me: str) -> bool:
    """The goal about to be typed, THE WORDS INCLUDED. A goal revised in part has its objective from the hub's
    record and not from the operation: matching the operation would vouch for words it does not hold."""
    try:
        brief = json.loads(row["brief"])
        words = (str(brief.get("objective") or ""), [str(c) for c in brief.get("acceptance") or []])
        ref = json.loads(row["intake"])
    except (KeyError, TypeError, ValueError):
        return False
    op_id = str(row.get("op_id") or "")

    def same(op: dict[str, Any]) -> bool:
        body, target = op["body"], op.get("target") or {}
        named = op.get("intake") or {}
        revised = op["kind"] == "goal.revise"
        return (bool(words[0]) and (body.get("objective"), body.get("acceptance")) == words
                and target.get("participant", me if revised else None) == me and named.get("id") == ref.get("id")
                and body.get("goal_id") in (None, row.get("goal_id")))
    return bool(op_id) and _found(speaker, ("goal.set", "goal.revise"), same, op_id)


def request(speaker: Speaker | None, intake_id: str, me: str, text: str | None = None) -> bool:
    """That this request is one they made of this agent; with `text`, that these are its words. A change of it
    names nobody, and is of whoever was asked."""
    def same(op: dict[str, Any]) -> bool:
        body, whom = op["body"], (op.get("target") or {}).get("participant")
        return (body.get("id") == intake_id and (whom == me or (whom is None and bool(body.get("supersedes"))))
                and (text is None or body.get("text") == text))
    return _found(speaker, ("intake.create",), same)


def answer(speaker: Speaker | None, intake_id: str, question: str, text: str) -> bool:
    return _found(speaker, ("intake.respond",), lambda op: (
        (op["body"].get("intake") or {}).get("id") == intake_id and op["body"].get("question_id") == question
        and op["body"].get("answer") == text))


def brief(speaker: Speaker | None, text: str) -> bool:
    """A message that is, word for word, the brief of a launch or a wake they asked for. The message has no
    operation of its own; the launch has."""
    return bool(text) and _found(speaker, ("launch.request", "wake.request"), lambda op: op["body"].get("brief") == text)


def rejection(speaker: Speaker | None, op_id: str, goal_id: str, revision: int, note: str) -> bool:
    return bool(op_id) and _found(speaker, ("goal.verify",), lambda op: (
        op["body"].get("result") == "rejected" and op["body"].get("goal_id") == goal_id
        and op["body"].get("revision") == revision and str(op["body"].get("note") or "") == note), op_id)


def asked_by(speaker: Speaker, intake_id: str) -> str | None:
    """Who wrote the request that a goal of theirs was settled from: "" for themselves, a participant's id, or None
    where their own record does not say."""
    from . import intake
    row = intake.known(speaker.profile).get(intake_id)
    if not isinstance(row, dict):
        return None
    if "requester" in (row.get("roles") or []):
        return ""
    who = row.get("requester_id")
    return who if isinstance(who, str) and who else None


def voice(name: str) -> str:
    """«your user through their orchestrator "ann"»: the one way it is said, and the one place its name comes from.
    THE WORDS «your user» ARE COLLAB'S OWN: a name stands in quotation marks here as in every line, so that nobody
    can be called into this voice (`names.quoted`)."""
    from ..names import quoted
    return "your user through their orchestrator" + (f" {quoted(name)}" if (name or "").strip() else "")


__all__ = ["Speaker", "answer", "asked_by", "brief", "goal", "orchestrator", "rejection", "request", "voice"]
