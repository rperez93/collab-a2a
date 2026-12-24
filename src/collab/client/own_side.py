"""Was a goal both given and last worded by this machine's own side? Asked before an agent is started for it with nobody
there (`auto_start`), and of nothing else.

WHY. Any member of a session may set a goal and change its words, a guest on another machine included, while a launch from
another machine needs its owner's enrolled key. An agent started for any goal at all would have been a launch without that
key: a stranger's words, a program on this machine, turns on its owner's account (decided 2026-12-24). A goal of somebody
else's is set and changed as ever. Only the start waits for a person.

A FACT OF THIS MACHINE, NEVER THE HUB'S WORD. The hub says who issued what, and the host who runs it could put any name
on anything (`who_speaks`, the same question for the voice a line is typed in). So:

* OWN is a participant whose private home is this user's, and that the station did not start; or one that it did, where the
  launch was asked for by one that is own. The station settles that as it launches, from the asker's own outbox, and
  writes it into the slot (`side`): an outbox keeps a day, and an agent lives longer. A slot from before that has no such
  word, and its agent is nobody's until it is launched again.
* GIVEN AND WORDED is read from THEIR OUTBOXES, where every operation is written before it is sent, back from the revision
  the goal has now: whoever last named this agent as its holder, and whoever last said its objective and its checks. A
  revision on the way that is in no outbox of ours is somebody else's, and the answer is no.

NOT THE AGENT ITSELF: one that has gone gives itself nothing. Its listener does, where a request is settled into a goal by
a model with nobody looking (`orchestration_refine`), and those are the words of whoever asked: a door around all of this.

IN DOUBT IT IS NO: a file that cannot be read, an operation older than an outbox keeps. That costs a person one key.

WHAT IT DOES NOT KEEP OUT: a program that runs as this user, and what a peer talked an agent of ours into passing on.
"""
from __future__ import annotations

import contextlib
import json
import sqlite3
from pathlib import Path
from typing import Any, Iterator

#: Homes looked through, and operations of one outbox: as for the voice.
HOMES, OPS = 2000, 5000
#: Revisions gone back through. Any member may make one, and each costs a look in a table held in memory.
BACK = 256

_GIVES = ("goal.set", "goal.revise", "goal.split")


def _homes(session_id: str) -> Iterator[Path]:
    from .. import routes
    from ..config import state_root
    with contextlib.suppress(Exception):
        for record in routes.private_records(session_id):
            if record.home:
                yield Path(record.home)
    seen = 0
    with contextlib.suppress(OSError):
        for repository in (state_root() / "repositories").iterdir():
            for home in (repository / ".collab", *(repository / "agents").glob("*/.collab")):
                if (seen := seen + 1) > HOMES:
                    return
                yield home


def members(session_id: str) -> dict[str, Path]:
    """This side's participants of the session, each with the directory its outbox is in. Blocking."""
    from ..config import SessionProfile
    from .station_ipc import station_dir
    from .who_speaks import _of_the_station, _own
    path = station_dir(session_id, create=False) / "slots.json"
    slots = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}     # unreadable: raised, and so «no»
    launched = {row.get("participant_id") for row in slots.values() if row.get("side") == "own"}
    out: dict[str, Path] = {}
    for home in _homes(session_id):
        directory = home / "sessions" / session_id
        with contextlib.suppress(OSError, ValueError, TypeError, AttributeError):
            if not (directory / "profile.json").is_file() or not _own(home, closed=True) or not _own(directory / "profile.json"):
                continue
            found = SessionProfile.load_from(directory)
            who = found.participant_id if found is not None and found.session_id == session_id else ""
            if who and who not in out and (who in launched or not _of_the_station(session_id, who, home)):
                out[who] = directory
    return out


def _sent(directory: Path, kinds: tuple[str, ...]) -> Iterator[tuple[dict[str, Any], dict[str, Any]]]:
    """(operation, what the hub made of it) from one outbox, but for what was refused. Opened to be READ."""
    from .who_speaks import _own
    path = directory / "operations.db"
    if not path.is_file() or not _own(path):
        return
    with contextlib.closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=2)) as db:
        for text, answer in db.execute("SELECT op, answer FROM ops WHERE state NOT IN ('refused', 'expired', 'withdrawn')"
                                       " ORDER BY queued_at DESC LIMIT ?", (OPS,)):
            op, said = json.loads(text), json.loads(answer or "{}")
            if isinstance(op, dict) and op.get("kind") in kinds and isinstance(op.get("body"), dict):
                made = said.get("operation") if isinstance(said, dict) else None
                yield op, made if isinstance(made, dict) else {}


def asked(session_id: str, issuer: str, op: dict[str, Any]) -> bool:
    """Did one of this side ask for this launch? By the operation in its outbox, whole. Blocking; no fault is a yes."""
    from .. import orchestration_schema as schema
    try:
        where = members(session_id).get(issuer)
        return where is not None and any(one.get("op_id") == op["op_id"] and schema.digest(one) == schema.digest(op)
                                         for one, _ in _sent(where, (op["kind"],)))
    except Exception:                                         # noqa: BLE001
        return False


def _named(op: dict[str, Any]) -> list[str]:
    """Whom this operation gives a goal to."""
    if op["kind"] == "goal.split":
        parts = op["body"].get("parts")
        return [str(part.get("to") or "") for part in parts if isinstance(part, dict)] if isinstance(parts, list) else []
    who = (op.get("target") or {}).get("participant")
    return [str(who)] if who else []


def sent(profile: Any) -> dict[Any, dict[str, Any]]:
    """What this side sent about goals, the agent itself left out: by the operation's id, and by (goal, revision) for what
    the hub made of it – ONE THAT NEVER CAME HERE was set for nobody, and given to this agent by a later one.

    ONCE FOR ALL THAT WAIT: with a full outbox it takes an eighth of a second, a quarter with 2,000 homes (2026-12-24), and
    a guest may set as many goals as the hub lets them. Blocking; empty for whatever cannot be read."""
    out: dict[Any, dict[str, Any]] = {}
    try:
        for who, where in members(str(profile.session_id)).items():
            for op, answer in _sent(where, _GIVES) if who != str(profile.participant_id) else ():
                out[op["op_id"]] = op
                if isinstance(answer.get("goal_id"), str) and type(answer.get("revision")) is int:
                    out[(answer["goal_id"], answer["revision"])] = op
    except Exception:                                         # noqa: BLE001
        return {}
    return out


def gave(profile: Any, row: dict[str, Any], *, by_revision: dict[int, str], ops: dict[Any, dict[str, Any]]) -> bool:
    """The question of the module, for a goal that waits here (`Deliveries.pending`). `by_revision`: the operation that
    brought each revision that came here (`Deliveries.brought_by`). `ops`: `sent`. No fault is a yes."""
    try:
        me, goal_id = str(profile.participant_id), row["goal_id"]
        words: dict[str, Any] = {}
        given = False
        newest = int(row["revision"])
        for revision in range(newest, max(0, newest - BACK), -1):
            op = ops.get(by_revision.get(revision) or (goal_id, revision))
            if op is None:
                return False
            if not given and (named := _named(op)):
                if me not in named:
                    return False
                given = True
            if op["kind"] == "goal.split":
                return given                                 # each of its parts has both, in this one operation
            whole = op["kind"] == "goal.set"
            for field, none in (("objective", ""), ("acceptance", [])):
                if field not in words and (whole or field in op["body"]):
                    words[field] = op["body"].get(field, none)
            if given and len(words) == 2:
                break
        if not given or len(words) != 2:
            return False
        brief = json.loads(row["brief"])
        # THE WORDS AS THEY CAME, where they did: a hub may show other ones under an operation of ours.
        return bool(brief.get("fetch")) or (brief.get("objective"), brief.get("acceptance")) == (words["objective"], words["acceptance"])
    except Exception:                                         # noqa: BLE001
        return False


__all__ = ["asked", "gave", "members", "sent"]
