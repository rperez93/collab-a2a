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
  revision on the way that is in no outbox of ours is somebody else's, and the answer is no. EACH OPERATION IS HELD TO THIS
  GOAL, and the words that would be typed to those it holds: a hub can show one of ours again under a goal of its own.

NOT THE AGENT ITSELF: one that has gone gives itself nothing. Its listener does, where a request is settled into a goal by
a model with nobody looking (`orchestration_refine`), and those are the words of whoever asked: a door around all of this.
Nor what the listener of another agent of ours settled so.

IN DOUBT IT IS NO: a file that cannot be read, an operation older than an outbox keeps. That costs a person one key.

WHAT IT DOES NOT KEEP OUT: a program that runs as this user, and what a peer talked an agent of ours into passing on.
"""
from __future__ import annotations

import contextlib
import json
import sqlite3
import time
from pathlib import Path
from typing import Any, Iterator
from ..atomic import to_read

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


#: How old the roster that a listener wrote may be for a yes. It is written about every three seconds while the hub answers.
FRESH = 20.0
#: How long after it joined a member that says it is on THIS machine is waited for to be found here: its command writes its
#: profile, and the station its slot, a moment after the hub has it. It claims that id itself, so it is given time and no more.
SETTLES = 30.0
#: How long one answer serves, by session and roster. It is asked at every beat, and looks through this user's homes.
SERVES = 10.0
_company: dict[tuple[str, frozenset[str]], tuple[float, tuple[str, str]]] = {}


def company(directory: Path | str, session_id: str, *, now: float | None = None) -> tuple[str, str]:
    """THE GATE OF ALL THAT STARTS BY ITSELF (`auto_start`): is EVERY member of this session of this machine's own side?

    ("ours", ""), ("stranger", its name) or ("unknown", why). ONLY «ours» LETS ANYTHING BEGIN: four reads of this feature each
    found another way in which a guest met an agent that nobody was watching, and here they do not meet.

    A MEMBER COUNTS WHETHER IT IS THERE OR NOT, and so does the host, who must be ours by a hub that is kept in its own home
    here: the roster is that hub's word, and a hub of somebody else's could leave anybody out of it. `directory`: a
    participant's, whose listener writes the roster. Blocking, raises nothing."""
    from ..peers import machine_id
    now = time.time() if now is None else now
    try:
        found = json.loads((Path(directory) / "snapshot.json").read_text(encoding="utf-8"))
        people = {row["id"]: row for row in found["participants"]}
        if not people or not 0 <= now - float(found["fetched_at"]) < FRESH:
            return "unknown", "the list of members is not up to date"
        key = (session_id, frozenset(people))
        at, said = _company.get(key, (0.0, ("", "")))
        if at and time.monotonic() - at < SERVES:
            return said
        ours = members(session_id)
        strangers = [row for one, row in people.items() if one not in ours]
        hosts = [one for one, row in people.items() if row.get("is_host") is True]
        if not strangers and not (len(hosts) == 1 and _hosts(ours[hosts[0]])):
            return "unknown", "whose hub it is cannot be read here"
        new = [row for row in strangers if row.get("machine_id") == machine_id() and 0 <= now - float(row.get("joined_at") or 0) < SETTLES]
        if strangers and len(new) == len(strangers):          # not where one is known already: a new name every 25 s hid that one
            return "unknown", f"{str(new[0].get('name') or 'somebody')[:40]} has just joined"
        said = ("stranger", str(strangers[0].get("name") or strangers[0]["id"])[:64]) if strangers else ("ours", "")
        if len(_company) >= 64:
            _company.clear()
        _company[key] = (time.monotonic(), said)
        return said
    except Exception as exc:                                  # noqa: BLE001 – closed, whatever it is
        return "unknown", f"it cannot be read ({type(exc).__name__})"


def _hosts(directory: Path) -> bool:
    """Does this participant host the session NOW, from its own home here? THE HUB SAYS WHO THE HOST IS, and one that has been
    handed over is somebody else's: `hub.json` stays behind, and the one it went to could call us the host and leave itself out."""
    from ..server.host_role import file_state
    if not (directory / "hub.json").is_file() or json.loads((directory / "profile.json").read_text(encoding="utf-8")).get("is_host") is not True:
        return False
    return file_state(directory / "hub.db").get("state", "active") == "active"


def _sent(directory: Path, kinds: tuple[str, ...]) -> Iterator[tuple[dict[str, Any], str, dict[str, Any]]]:
    """(operation, its state, what the hub made of it) from one outbox, but for what was refused. Opened to be READ."""
    from .who_speaks import _own
    path = directory / "operations.db"
    if not path.is_file() or not _own(path):
        return
    with contextlib.closing(sqlite3.connect(to_read(path), uri=True, timeout=2)) as db:
        for text, state, answer in db.execute("SELECT op, state, answer FROM ops WHERE state NOT IN ('refused', 'expired', 'withdrawn')"
                                       " ORDER BY queued_at DESC LIMIT ?", (OPS,)):
            op, said = json.loads(text), json.loads(answer or "{}")
            if isinstance(op, dict) and op.get("kind") in kinds and isinstance(op.get("body"), dict):
                made = said.get("operation") if isinstance(said, dict) else None
                yield op, state, made if isinstance(made, dict) else {}


def asked(session_id: str, issuer: str, op: dict[str, Any]) -> bool:
    """Did one of this side ask for this launch? By the operation in its outbox, whole. Blocking; no fault is a yes."""
    from .. import orchestration_schema as schema
    try:
        where = members(session_id).get(issuer)
        return where is not None and any(one.get("op_id") == op["op_id"] and schema.digest(one) == schema.digest(op)
                                         for one, _state, _made in _sent(where, (op["kind"],)))
    except Exception:                                         # noqa: BLE001
        return False


class Sent:
    """What this side sent about goals, the agent itself left out. ONCE FOR ALL THAT WAIT: with a full outbox it takes an
    eighth of a second, a quarter with 2,000 homes (2026-12-24), and a guest may set as many goals as the hub lets them.
    Blocking, raises nothing.

    `whole`: could every outbox be read? One that is locked for a moment had the user's own goal called a stranger's, to
    whoever had set it. What the others hold still counts."""

    def __init__(self, profile: Any) -> None:
        self.ops: dict[str, tuple[dict[str, Any], str, dict[str, Any]]] = {}      # by id: the operation, its state, what the hub made of it
        self.made: dict[tuple[str, int], str] = {}
        self.whole = True
        try:
            everybody = members(str(profile.session_id))
        except Exception:                                     # noqa: BLE001
            everybody, self.whole = {}, False
        for who, where in everybody.items():
            if who == str(profile.participant_id):
                continue
            try:
                passed = _first_passes(where)
                for op, state, answer in _sent(where, _GIVES):
                    if _words_of_a_pass(op, passed):
                        continue
                    self.ops[op["op_id"]] = (op, state, answer)
                    if isinstance(answer.get("goal_id"), str) and type(answer.get("revision")) is int:
                        # ONE THAT NEVER CAME HERE: set for nobody, and given to this agent by a later one.
                        self.made[(answer["goal_id"], answer["revision"])] = op["op_id"]
            except Exception:                                 # noqa: BLE001
                self.whole = False


def _first_passes(directory: Path) -> dict[str, str]:
    """By request: the goal that this participant's listener made of it, by a model and with nobody looking (`refine`)."""
    path = directory / "intakes.json"
    if not path.is_file():
        return {}
    return {k: v["first_pass"] for k, v in json.loads(path.read_text(encoding="utf-8")).items()
            if isinstance(v, dict) and isinstance(v.get("first_pass"), str)}


def _words_of_a_pass(op: dict[str, Any], passed: dict[str, str]) -> bool:
    """NOBODY OF OURS READ THOSE WORDS: a guest's request, settled by one agent of ours for itself, let go of and then chosen
    for another, was a goal of ours by both the giver and the words."""
    from .refine import made_as
    about = op.get("intake") if isinstance(op.get("intake"), dict) else {}
    kept = passed.get(str(about.get("id") or ""))
    return kept is not None and op["kind"] == "goal.set" and kept == made_as(about.get("revision"), op["body"])


def _about(op: dict[str, Any], state: str, answer: dict[str, Any], goal_id: str) -> bool | None:
    """Is this operation about THIS goal? None: the hub's answer to it is not here yet.

    A HUB THAT SHOWED ONE OF OURS AGAIN UNDER ANOTHER GOAL had an agent started for words of its own: the operation named
    this agent and had words, and nobody asked which goal it had been about."""
    if op["kind"] == "goal.revise":
        return op["body"].get("goal_id") == goal_id
    if op["kind"] == "goal.split":
        parts = answer.get("parts")
        if state != "queued" and not isinstance(parts, list):
            return True                                      # a long answer is not kept whole; the words are compared all the same
        found = isinstance(parts, list) and any(isinstance(p, dict) and p.get("goal_id") == goal_id for p in parts)
    else:
        found = answer.get("goal_id") == goal_id
    return True if found else None if state == "queued" else False


def words(brief: dict[str, Any]) -> tuple[Any, ...]:
    """What is typed of a goal and was somebody's to say. The leave to use sub-agents is one: it is said in Collab's words."""
    return str(brief.get("objective") or ""), tuple(str(c) for c in brief.get("acceptance") or []), brief.get("subagents") is True


def gave(profile: Any, row: dict[str, Any], *, by_revision: dict[int, str], sent: Sent) -> bool | None:
    """The question of the module, for a goal of `Deliveries` WHOSE WORDS ARE HERE. None: it cannot be said yet.
    `by_revision`: the operation that brought each revision that came here (`Deliveries.brought_by`)."""
    unsure = None if not sent.whole else False
    try:
        me, goal_id, brief = str(profile.participant_id), row["goal_id"], json.loads(row["brief"])
        if brief.get("fetch"):
            return None
        said: dict[str, Any] = {}
        given, newest = False, int(row["revision"])
        for revision in range(newest, max(0, newest - BACK), -1):
            op, state, answer = sent.ops.get(by_revision.get(revision) or sent.made.get((goal_id, revision), ""), (None, "", {}))
            if op is None:
                return unsure
            if (about := _about(op, state, answer, goal_id)) is not True:
                return about
            if op["kind"] == "goal.split":
                # EACH OF ITS PARTS HAS BOTH, in this one operation; which is which only the hub says, so any of those for us.
                mine = [part for part in op["body"]["parts"] if part.get("to") == me]
                return bool(given or mine) and any(words({**part, **said}) == words(brief) for part in (op["body"]["parts"] if given else mine))
            named = str((op.get("target") or {}).get("participant") or "")
            if not given and named:
                if named != me:
                    return False
                given = True
            for field in ("objective", "acceptance", "subagents"):
                # WITH A REQUEST BEHIND IT a revision is the whole brief: what it leaves out is gone at the hub too, and not «as before».
                if field not in said and (op["kind"] == "goal.set" or "intake" in op or field in op["body"]):
                    said[field] = op["body"].get(field)
            if given and {"objective", "acceptance"} <= set(said):
                return words(said) == words(brief)
        return False
    except Exception:                                         # noqa: BLE001
        return False


__all__ = ["Sent", "asked", "company", "gave", "members", "words"]
