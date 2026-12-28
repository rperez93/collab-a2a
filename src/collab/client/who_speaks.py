"""Does a line typed to this agent come from the person whose machine this is? (The owner's decision, 2026-12-22.)

A person works through one agent, their ORCHESTRATOR, and it gives work to the others. To those it speaks as the
person: «from your user through their orchestrator ann». Everybody else – a peer, somebody else's orchestrator, the
session's host – speaks by name, as before.

WHOSE WORD THAT IS. Never the message's, never the sender's, and NEVER THE HUB'S: the hub says who issued what, and
the host who runs it could put the orchestrator's name on anything. All of it is read on this machine:

1. the issuer's profile for this session is in this user's own private state, under that participant id;
2. the issuer's OWN OUTBOX there holds this very operation, with these very words (`operations`: everything is
   written there before it is sent), it was FOR THIS AGENT, and it has not spoken for anything else. Finished ones are
   kept a day; what is older has no proof left, and speaks by name;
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
from ..atomic import to_read
from ..private_dirs import private_open, private_text

#: State homes looked through for one participant, and operations of its outbox.
HOMES, OPS = 2000, 5000


class Speaker(NamedTuple):
    """This user's own orchestrator, as this machine knows it. `name`: what the user calls it, or its own."""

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
    """(mode, orchestrator id) from the roster the listener last wrote. THE HUB'S WORD: a session with no mode, or one
    not known, has no voice. A host that calls a `single` session `shared` gives it back to every agent of this user's
    own on this machine, and to nobody else (review R23-9): the rest is asked of this machine's files."""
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
    from . import orchestrator_name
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
            return None if _of_the_station(session_id, issuer, home) else Speaker(
                orchestrator_name.spoken(profile, home, issuer, str(found.name or "")), found)
    except Exception:                                         # noqa: BLE001 – whatever it is, it is no proof
        return None
    return None


def _sent(speaker: Speaker, kinds: tuple[str, ...], op_id: str = "") -> Iterator[dict[str, Any]]:
    """What that participant's own outbox holds and was not refused, the newest first. Opened to be READ: it is
    another participant's file."""
    path = Path(speaker.profile.dir) / "operations.db"
    if not path.is_file() or not _own(path):
        return
    with contextlib.closing(sqlite3.connect(to_read(path), uri=True, timeout=2)) as db:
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
#
# FOR THIS AGENT, AND ONCE. The words alone are not enough: a hub that keeps what the orchestrator wrote for one
# agent could show it to another, or the same again tomorrow, and they would be the user's words each time. So each
# holds the operation to something on this machine that says whom it was for (`me`), and `_first` lets it speak for
# the one thing it was first shown with.

#: Operations remembered as having spoken. More than an agent is asked in the day that an outbox keeps them.
SPOKEN, SPOKEN_KEPT = "spoken.json", 500


def _first(me: Any, op_id: str, shown: str) -> bool:
    """Is this the first thing that operation speaks for, or that same thing again (a line made anew)?"""
    from ..atomic import discard, scratch
    path = Path(me.dir) / SPOKEN
    with private_open(path.with_name(SPOKEN + ".lock"), "a") as lock:
        with contextlib.suppress(ImportError, OSError):
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX)
        data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        if op_id in data:
            return data[op_id] == shown
        data = dict([*list(data.items())[-SPOKEN_KEPT + 1:], (op_id, shown)])
        tmp = scratch(path)
        try:
            private_text(tmp, json.dumps(data), encoding="utf-8")
            tmp.replace(path)
        finally:
            discard(tmp)
    return True


def _shows(speaker: Speaker | None, me: Any, kinds: tuple[str, ...], same: Callable[[dict[str, Any]], bool], shown: str,
           op_id: str = "") -> bool:
    if speaker is None:
        return False
    try:
        return any(same(op) and _first(me, str(op["op_id"]), shown) for op in _sent(speaker, kinds, op_id))
    except Exception:                                         # noqa: BLE001
        return False


def _whom(op: dict[str, Any]) -> Any:
    return (op.get("target") or {}).get("participant")


def _started_by(me: Any) -> str:
    """The operation that started or woke this agent, by the station's own slot record; "" for one it did not."""
    from .station_ipc import station_dir
    path = station_dir(str(me.session_id), create=False) / "slots.json"
    slots = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    return next((str(row.get("op_id") or "") for row in slots.values() if row.get("participant_id") == me.participant_id), "")


def goal(speaker: Speaker | None, row: dict[str, Any], me: Any) -> bool:
    """The goal about to be typed, THE WORDS INCLUDED. A goal revised in part has its objective from the hub's
    record and not from the operation: matching the operation would vouch for words it does not hold.

    AND WHAT THE LINE SAYS IN COLLAB'S OWN WORDS because the hub's record has it: that the agent may use sub-agents of
    its own, and that the goal is a part of another. The first was in the user's voice though the user's operation did
    not say it (review R23-4); the second is of a goal cut into parts, which no operation of this kind makes.

    A revision that names nobody is for whoever holds the goal, and who that is the hub says: it speaks here only if
    an operation about the same request named this agent."""
    try:
        brief = json.loads(row["brief"])
        words = (str(brief.get("objective") or ""), [str(c) for c in brief.get("acceptance") or []])
        request_id = json.loads(row["intake"]).get("id")
        delegates, part = brief.get("subagents") is True, brief.get("part")
    except (AttributeError, KeyError, TypeError, ValueError):
        return False
    kinds, op_id = ("goal.set", "goal.revise"), str(row.get("op_id") or "")

    def about(op: dict[str, Any]) -> bool:
        return bool(request_id) and (op.get("intake") or {}).get("id") == request_id

    def same(op: dict[str, Any]) -> bool:
        body = op["body"]
        return (bool(words[0]) and (body.get("objective"), body.get("acceptance")) == words and about(op)
                and (body.get("subagents") is True) == delegates and not part
                and body.get("goal_id") in (None, row.get("goal_id"))
                and (_whom(op) == me.participant_id or (_whom(op) is None and op["kind"] == "goal.revise" and _found(
                    speaker, kinds, lambda other: about(other) and _whom(other) == me.participant_id))))
    return bool(op_id) and _shows(speaker, me, kinds, same, f"goal:{row.get('goal_id')}:{row.get('revision')}", op_id)


def request(speaker: Speaker | None, intake_id: str, me: Any, text: str | None = None) -> bool:
    """That this request is one they made OF THIS AGENT; with `text`, that these are its words.

    A CHANGE NAMES NOBODY and is of whoever was asked. It is taken only beside the request itself, naming this agent,
    in the same outbox: the id is made there and is in both, so a change of what somebody else was asked is no
    request of this one. Once the request is too old to be there, its changes come by name as well."""
    def about(op: dict[str, Any]) -> bool:
        return op["body"].get("id") == intake_id
    return (_found(speaker, ("intake.create",), lambda op: (
                about(op) and not op["body"].get("supersedes") and _whom(op) == me.participant_id))
            and (text is None or _found(speaker, ("intake.create",), lambda op: about(op) and op["body"].get("text") == text)))


def answer(speaker: Speaker | None, intake_id: str, question: str, text: str, me: Any) -> bool:
    """An answer about a request they made of this agent (`request`)."""
    return request(speaker, intake_id, me) and _found(speaker, ("intake.respond",), lambda op: (
        (op["body"].get("intake") or {}).get("id") == intake_id and op["body"].get("question_id") == question
        and op["body"].get("answer") == text))


def brief(speaker: Speaker | None, text: str, me: Any, seq: int) -> bool:
    """A message that is, word for word, the brief of the launch that started this agent, or of a wake of it. The
    message has no operation of its own. The wake names this agent; the launch could not yet, and the station's own
    record says which one it was."""
    def same(op: dict[str, Any]) -> bool:
        return op["body"].get("brief") == text and (
            _whom(op) == me.participant_id if op["kind"] == "wake.request" else op["op_id"] == _started_by(me))
    return bool(text) and _shows(speaker, me, ("launch.request", "wake.request"), same, f"message:{seq}")


def passed_on(speaker: Speaker, text: str, me: Any, names: dict[str, str]) -> str:
    """One sentence on whose words such a brief may hold (review R23-5): as with a goal, who asked is never dropped.
    A brief is tied to a request only by the goal it names. Where that leads to nobody, it is said that nobody here
    knows: what the orchestrator wrote itself and what it copied look the same."""
    try:
        for op in _sent(speaker, ("launch.request", "wake.request")):
            goal_id = op["body"].get("goal_id") if op["body"].get("brief") == text else None
            if not goal_id:
                continue
            from .goal_delivery import Deliveries
            box = Deliveries(me.dir)
            row = box.latest(str(goal_id)) if box.path.exists() else None
            by = asked_by(speaker, str(json.loads(row["intake"]).get("id") or "")) if row else None
            if by and names.get(by):
                from .intake_notices import _name
                return f"It is for a goal settled from a request by {_name(names, by)}, whose words it may hold. "
    except Exception:                                         # noqa: BLE001 – then nobody here knows
        pass
    return "Whether it passes on somebody else's words, this machine has no record of. "


def rejection(speaker: Speaker | None, op_id: str, goal_id: str, revision: int, note: str, me: Any) -> bool:
    """Of a report that this agent made: its own outbox has it."""
    return (bool(op_id) and _found(Speaker("", me), ("goal.complete",), lambda op: (
                op["body"].get("goal_id") == goal_id and op["body"].get("revision") == revision))
            and _shows(speaker, me, ("goal.verify",), lambda op: (
                op["body"].get("result") == "rejected" and op["body"].get("goal_id") == goal_id
                and op["body"].get("revision") == revision and str(op["body"].get("note") or "") == note),
                f"rejected:{goal_id}:{revision}", op_id))


def asked_by(speaker: Speaker, intake_id: str) -> str | None:
    """Who wrote the request that a goal of theirs was settled from: "" for themselves, a participant's id, or None
    where their own record does not say."""
    from . import intake
    row = intake.known(speaker.profile).get(intake_id)
    if not isinstance(row, dict):
        return None
    who = row.get("requester_id")
    who = who if isinstance(who, str) else ""
    # THE NAME BEFORE THE ROLE: `intake.answer` writes «requester» for whoever answers, and a hub can show this machine's
    # agent somebody else's request as its own, with a question. Answered, that request was the user's (review R26-8).
    if who and who != str(getattr(speaker.profile, "participant_id", "") or ""):
        return who
    return "" if "requester" in (row.get("roles") or []) else who or None


def voice(name: str) -> str:
    """«your user through their orchestrator "ann"»: the one way it is said, and the one place its name comes from.
    THE WORDS «your user» ARE COLLAB'S OWN: a name stands in quotation marks here as in every line, so that nobody
    can be called into this voice (`names.quoted`)."""
    from ..names import quoted
    return "your user through their orchestrator" + (f" {quoted(name)}" if (name or "").strip() else "")


__all__ = ["Speaker", "answer", "asked_by", "brief", "goal", "orchestrator", "passed_on", "rejection", "request", "voice"]
