"""An agent of this machine's own started by itself for a goal addressed to it, and ended when that is done.

A goal for a slot whose agent has gone waited five minutes, was reported as undeliverable, and stayed there until a
person looked. The owner's rule for starting one instead (2026-12-24): «Only slots I marked, one at a time» – only a
slot set to `auto`, only for a goal addressed to it, at most one started so in a session at once, and ended when its
goal is done or after an idle hour.

THREE WORDS, ALL SAID ON THIS MACHINE, before anything starts: the slot's `launch` is `auto`, its profile has
`unattended_start`, and `orchestration_assign` is `start`. As shipped none starts anything. No policy of a session and
no peer can say one of them.

AND ONLY AMONG OURSELVES (`closed`, `own_side.company`): in a session whose every member, there or not, is of this machine's own
side. With anybody else in it nothing here acts: no agent is started, no goal is kept waiting, no key is offered. When a
stranger joins, an agent that was started so is ended at once, and what it was at waits for a person to go on with it. What
follows about goals of others is a second layer behind that.

AND ONLY FOR A GOAL OF THIS MACHINE'S OWN SIDE, given and last worded by it (`own_side`). Another's waits: whoever set it is
told why and what would start it, and the person here has it in NEEDS YOU, with a key (`for_a_person`).

THIS IS THE LISTENER'S HALF, of the slot's own participant: its listener outlives its agent. It notices, asks and says.
THE STATION STARTS AND ENDS, and checks all of it again (`station._automatic`, `station.end_started`): nothing here
starts or ends a process. What asks is the `wake.request` there was, to itself: an agent that has gone cannot be the
one asking, so by issuer and target being one the station knows an automatic start.

NO THREAD IS NAMED WHILE NOBODY IS THERE (`away`). A new agent is another process, a goal that names the former one is
refused, and rightly so. So the document published for the hub has no binding meanwhile, a goal goes to the participant,
and it is given to the thread that is bound next. One that already named the former thread stays refused.

IDLE IS READ FROM ITS PANE, ITS OWN SUB-AGENTS AND WHAT IT STARTED, not from silence at the hub: a test that takes an hour
says nothing there. An agent at work redraws its screen above its prompt; one that stands still does not. WHAT IS DRAWN
BELOW THE PROMPT IS LEFT OUT: a status line stands there, and collab's own says since when an activity was declared,
another word each minute. Whatever cannot be read is «at work».

WHAT IT DID AND WHY IT DID NOT is one sentence (`said`), in `collab wake show` and beside the slot.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import time
from pathlib import Path
from typing import Any

from .. import own_python
from ..team_settings import why_not_by_itself as why_not
from ..private_dirs import private_text

FILE = "auto-start.json"

#: An agent whose goal is done is ended once its pane has stood still for so long: it may have a last word to say, and
#: a person may be reading.
SETTLED = 5 * 60.0
#: And one that is idle, whatever it still has.
IDLE = 3600.0

#: Starts asked for one goal's revision. A CLI that ends at once would else be started for as long as the goal waits.
TRIES = 3
#: And the time each has: the station gives a launch ninety seconds, and the new agent's wake is armed in it.
EACH = 150.0


def _path(profile: Any) -> Path:
    return Path(profile.dir) / FILE


def _read(profile: Any) -> dict[str, Any]:
    return _read_file(_path(profile))


def _read_file(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return {}
    return data if isinstance(data, dict) else {}


def _write(profile: Any, data: dict[str, Any]) -> bool:
    return _write_file(_path(profile), data)


def _write_file(path: Path, data: dict[str, Any]) -> bool:
    from ..atomic import discard, scratch
    tmp = scratch(path)
    try:
        private_text(tmp, json.dumps(data), encoding="utf-8")
        tmp.replace(path)
        return True
    except OSError:
        return False
    finally:
        discard(tmp)


def slots(session_id: str) -> dict[str, dict[str, Any]]:
    """The station's own record of its slots, {} where there is none. Creates nothing."""
    # READ HERE, as `SlotBook.all` reads it and without its module: a listener asks this every few seconds, and `station` is 0.2 MiB that it
    # kept for the answer. Loaded only where the book is there, it would have come from the next version's files under a listener that is still this one.
    from .station_ipc import station_dir
    try:
        found = json.loads((station_dir(str(session_id), create=False) / "slots.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {name: row for name, row in found.items() if isinstance(row, dict)} if isinstance(found, dict) else {}


def mine(profile: Any) -> dict[str, Any] | None:
    """This participant's slot, if the station started its agent."""
    return next((row for row in slots(profile.session_id).values() if row.get("started_by") == "station"
                 and row.get("participant_id") == profile.participant_id), None)


def somebody_there(profile: Any) -> bool:
    """Does an agent run as this participant, whoever started it? The station's record of the slot does not say: a person
    starts one again by hand, and a second beside it would be two agents that are one member."""
    from . import thread_binding
    from .daemon_files import watchers
    if watchers(profile):
        return True                                          # it follows by `collab listen`
    command = thread_binding._wake_command(profile)
    if not command:
        return False
    try:
        armed = thread_binding._pins(thread_binding.decode(command))
    except thread_binding.Unsupported:
        return True                                          # a way of its own to be woken: somebody arranged it
    if armed["adapter"] != "tmux-pane":
        return True
    bound = (thread_binding.load(profile) or {}).get("target") or {}
    if bound.get("pid") == armed["pid"] and isinstance(bound.get("stamp"), str):
        from .exclusive import decode
        stamp = decode(bound["stamp"])
        return bool(stamp) and stamp.alive()                 # and not whoever has its number since
    return thread_binding._alive(armed)


def closed(profile: Any, slot: str) -> tuple[str, str]:
    """(a word for it, why) nothing may be started by itself for `slot` here now, nor kept waiting, nor offered; ("", "") where
    it may: all three words are said, and nobody but our own side is in the session."""
    if why := why_not(slot):
        return "word", why
    return others(profile)


def others(profile: Any) -> tuple[str, str]:
    """(«stranger» or «unknown», why), or ("", "") where nobody but our own side is in the session. WITHOUT THE WORDS, for an agent
    that runs: the word that stops new starts was asked first, and whoever joined after it met an agent that nobody ended."""
    from .own_side import company
    who, name = company(profile.dir, str(profile.session_id))
    if who == "stranger":
        return "stranger", f"{name} is in the session and not of this machine's own side, and an agent is started by itself only among those"
    return ("", "") if who == "ours" else ("unknown", f"whether only this machine's own side is in the session is not known: {name}")


def shut(profile: Any) -> bool:
    """Does an agent run here that was started by itself, WHILE SOMEBODY ELSE MAY BE IN THE SESSION? Then nothing at all is typed
    to it: it is ended at the next look, and what is not known yet waits. Asked at every beat, before anything is chosen."""
    slot = mine(profile)
    return slot is not None and started(slot) and bool(others(profile)[0])


def the_goal(profile: Any, goal_id: str) -> dict[str, Any] | None:
    """This goal in the participant's own store, if it waits there to be typed, with no thread bound for it."""
    from .goal_delivery import Deliveries
    box = Deliveries(profile.dir)
    return next((row for row in box.pending() if row["goal_id"] == goal_id and json.loads(row["brief"]).get("unbound")), None) \
        if box.path.exists() else None


#: Goals found to be our own, by revision, with a digest of their words. An outbox keeps a day, and a goal may wait longer or
#: be worked on for longer: over a weekend our own became a stranger's, and its setter was told so.
KNOWN, KNOWN_KEPT = "own-goals.json", 200


def _key(row: dict[str, Any]) -> tuple[str, str]:
    from .own_side import words
    return f"{row['goal_id']}:{row['revision']}", hashlib.sha256(json.dumps(words(json.loads(row["brief"]))).encode()).hexdigest()


def _known(profile: Any, row: dict[str, Any]) -> bool:
    key, said = _key(row)
    return not json.loads(row["brief"]).get("fetch") and _read_file(Path(profile.dir) / KNOWN).get(key) == said


def is_ours(profile: Any, row: dict[str, Any], sent: Any = None) -> bool | None:
    """Was this goal, with the words it has here, given and last worded by this machine's own side (`own_side`)? None: it
    cannot be said yet. `sent`: what that side sent, for whoever asks about several. Blocking."""
    from . import own_side
    from .goal_delivery import Deliveries
    if _known(profile, row):
        return True
    said = own_side.gave(profile, row, by_revision=Deliveries(profile.dir).brought_by(row["goal_id"]), sent=sent or own_side.Sent(profile))
    if said:
        key, digest = _key(row)
        path = Path(profile.dir) / KNOWN
        _write_file(path, dict([*list(_read_file(path).items())[-KNOWN_KEPT + 1:], (key, digest)]))
    return said


def not_for_it(profile: Any, row: dict[str, Any]) -> bool:
    """Is the agent there one that was STARTED BY ITSELF, and this goal not one of our own side's? Then it is not typed to it.

    ITS TURNS ARE SPENT WITH NOBODY LOOKING, and only our own side's goals may do that. A guest's that waited were typed as
    soon as ours had started an agent, and before ours where they had come first; and the one place was theirs meanwhile.

    BY WHAT IS KNOWN ALREADY, since it is asked at every beat: whose a new one is, the next look finds out (`_sort`), a quarter
    of a minute later at most."""
    slot = mine(profile)
    if taken_from_one_that_went(profile, row):
        return True
    if slot is None or _known(profile, row) or _let_in(slot, row):
        return False
    return started(slot) or _held_here(profile, slot, row["goal_id"])


def taken_from_one_that_went(profile: Any, row: dict[str, Any]) -> bool:
    """Was its agent ended because somebody joined, and is nobody there yet? It is for whoever is brought, and not for the one
    that was ended, whose wake is still what is armed: bound to that, it was refused by the next, and the work was lost."""
    slot = mine(profile)
    return slot is not None and not started(slot) and row["goal_id"] in _to_go_on(profile) and not somebody_there(profile)


def _held_here(profile: Any, slot: dict[str, Any], goal_id: str) -> bool:
    """Did this goal wait for the person already when the agent there was BROUGHT? Then it waits on.

    A `collab bring` is a person's or another agent's, and nobody can tell which: typed by an agent, it let go of all that
    waited for the key. ONLY WHAT WAITED THEN, in whatever words since; a goal that comes afterwards is typed as to any agent
    that somebody brought. And only while the three words stand: without them nothing here starts by itself, and none waits."""
    from .station import SlotBook
    return (SlotBook.alive(slot) and any(one == goal_id for one, _ in _theirs(_read(profile))) and not closed(profile, str(slot["slot"]))[0])


def _let_in(slot: dict[str, Any], row: dict[str, Any]) -> bool:
    """Did a person give this goal, in this revision, to this agent by the key (`station._by_key`)?"""
    return f"{row['goal_id']}:{row['revision']}" in (slot.get("let_in") or [])


def started(row: dict[str, Any]) -> bool:
    """Is this a slot whose agent was started by itself, and runs?"""
    from .station import SlotBook
    return isinstance(row.get("auto"), dict) and SlotBook.alive(row)


def away(profile: Any) -> bool:
    """Is this the listener of a slot that may be started by itself, with no agent there that could be typed to now?

    ALSO WHILE ONE IS BEING STARTED, until its wake is armed: bound in that moment, a goal was bound to the process that
    had gone. Never raises; any fault is no, and everything goes as it does without this."""
    try:
        row = mine(profile)
        # NOT KNOWN YET IS STILL AWAY: for that moment a goal was bound to the agent that had gone, and refused.
        return row is not None and closed(profile, str(row["slot"]))[0] in ("", "unknown") and not somebody_there(profile)
    except Exception:                                         # noqa: BLE001
        return False


def given_up(profile: Any, goal_id: str, revision: int) -> bool:
    """Were as many agents started for it as may be, and did none stay?"""
    tried = _tries(_read(profile)).get(f"{goal_id}:{revision}")
    return tried is not None and tried["n"] >= TRIES and not tried["open"]


#: Why a goal goes on waiting past the five minutes that one with no agent has: one is being started, another's turn comes
#: first, the hub holds it back, the session is paused. For every other reason it is reported as it was before.
KEPT = frozenset({"", "starting", "turn", "held", "paused", "whose"})


def keeps(profile: Any, row: dict[str, Any]) -> bool:
    """Is this goal's agent to be started for it, so that it is not given up on yet?"""
    if row["goal_id"] in _to_go_on(profile):
        # OUR OWN WORK, taken from its agent when somebody joined. Held while they are there, and NEEDS YOU says so. After that
        # like any other: it was held for good, though every start had failed or the owner had switched this off.
        if others(profile)[0]:
            return True
        code = str((_read(profile).get("verdict") or {}).get("code") or "")
        return away(profile) and not given_up(profile, row["goal_id"], row["revision"]) and code in KEPT | {"stranger", "unknown"}
    if not away(profile):
        return False
    data = _read(profile)
    if [row["goal_id"], row["revision"]] in _theirs(data) and not closed(profile, str(mine(profile)["slot"]))[0]:
        return True                                          # for a person, whatever became of ours beside it
    return not given_up(profile, row["goal_id"], row["revision"]) and str((data.get("verdict") or {}).get("code") or "") in KEPT


#: What whoever set the goal reads of a start that did not come, by the station's own closed words. NOT ITS SENTENCE: that
#: names slots and folders of this machine.
_FOR_THE_SETTER = {
    "stranger": "an agent is started by itself there only in a session with nobody but that machine's own side in it", "unknown": "it could not "
    "be told there who is in the session, so none was started", "missing_cli": "its program is not installed there", "no_profile": "its launch profile is gone there", "limit": "too many agents were started "
    "there within the hour", "no_station": "no station runs there that could start one", "tries": "one was started for it three times already",
    "refused": "the session let none be started for it", "policy": "a policy there lets none be started", "needs_local_action": "none can be started "
    "there without somebody at the machine", "unavailable": "none can be started there now", "turn": "another agent that was started by itself has to end "
    "first", "paused": "the session is paused"}


#: What whoever set a goal of another side reads, once.
NOT_OURS = ("it waits for the person of its agent's machine. An agent is started by itself there, and works by itself, only for goals that "
            "this machine's own side gave and last worded, and it has no record that this is one. That person can start the agent for it, or have "
            "an agent of their own give the goal in its own words")


def _theirs(data: dict[str, Any]) -> list[list[Any]]:
    """[goal, revision] of those that wait for the person here."""
    found = data.get("theirs") if isinstance(data.get("theirs"), list) else []
    return [k for k in found if isinstance(k, list) and len(k) == 2 and isinstance(k[0], str) and type(k[1]) is int]


def for_a_person(profile: Any) -> list[dict[str, Any]]:
    """For NEEDS YOU: the goals of another side that wait for an agent of ANY slot of this machine to be started,
    `{"goal_id", "revision", "by", "participant", "name", "runs"}`, `runs` where one is there; and of one that was started by itself how many messages of others wait,
    `{"messages", "participant", "name", "runs"}`. The dashboard a person has open is seldom that of the agent
    that has gone. Blocking, and raises nothing: a figure, by which nothing is let in."""
    from ..runtime_settings import get
    from .goal_delivery import Deliveries
    from .own_side import company
    from .station import SlotBook
    from .wake_on import _directory
    out: list[dict[str, Any]] = []
    try:
        session_id, on = str(profile.session_id), get("orchestration_assign") == "start"
        for slot, row in slots(session_id).items():
            who, name = row.get("participant_id"), str(row.get("name") or slot)
            if who and isinstance(row.get("auto"), dict) and SlotBook.alive(row):
                # IT SHOULD HAVE BEEN ENDED, and could not be: its window does not close, or no station answers.
                there = _directory(session_id, who)
                if there is not None and company(there, session_id)[0] == "stranger" and _read_file(there / FILE).get("left") == row.get("stamp"):
                    out.append({"not_ended": company(there, session_id)[1], "slot": slot, "name": name})
                # Taking back permission for future starts leaves this one running.
                # Its held messages still need to be visible to the person.
                if there is not None and (unread := _held_messages(there, session_id)):
                    out.append({"messages": unread, "participant": who, "name": name, "runs": True})
            if who and isinstance(row.get("joined"), str) and not SlotBook.alive(row):
                # THE WAY ON, whatever the settings say by now: its agent was ended because somebody joined, and its goal waits.
                there = _directory(session_id, who)
                waits = [g for g in _go_on(_read_file(there / FILE)) if any(r["goal_id"] == g for r in Deliveries(there).unbound())] if there else []
                if waits:
                    out.append({"ended_for": row["joined"], "goal": waits[0], "slot": slot, "name": name})
            # As shipped nothing of this is on, and no other file than the station's own is opened.
            if not on or not who or why_not(slot):
                continue
            if closed(profile, slot)[0]:
                continue                                     # nothing waits for a key, and none is offered
            where = _directory(session_id, who)
            theirs = _theirs(_read_file(where / FILE)) if where else []
            # STILL WAITING, by the store: a listener that has ended takes nothing back.
            out += [{"goal_id": goal["goal_id"], "revision": goal["revision"], "by": goal["issuer"], "participant": who,
                     "name": str(row.get("name") or slot), "runs": SlotBook.alive(row)} for goal in (Deliveries(where).unbound() if theirs else [])
                    if [goal["goal_id"], goal["revision"]] in theirs and not _let_in(row, goal)]
    except Exception:                                         # noqa: BLE001
        pass
    return out


def _held_messages(where: Path, session_id: str) -> int:
    """How many messages wait because this agent was started by itself and they are not of our side (`wake_on.side`)."""
    from ..wake import Waker
    from .wake_on import FROM_OTHERS
    waker = Waker(where, session_id)
    return waker.waiting() if FROM_OTHERS in waker.held_back() else 0


def for_the_setter(profile: Any) -> str:
    """Why no agent was started, for the report to whoever set the goal; "" where nothing here starts one."""
    data = _read(profile)
    return _FOR_THE_SETTER.get(str((data.get("verdict") or {}).get("code") or ""), "") if mine(profile) is not None else ""


def _tries(data: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """By goal and revision: `n` agents that were started, `asks` requests, the last one's time and id, and is it `open`."""
    found = data.get("tries") if isinstance(data.get("tries"), dict) else {}
    return {k: v for k, v in found.items() if isinstance(v, dict) and type(v.get("n")) is int and type(v.get("asks")) is int
            and isinstance(v.get("at"), (int, float)) and isinstance(v.get("op"), str) and type(v.get("open")) is bool}


def _op_id(profile: Any, goal_id: str, revision: int, n: int) -> str:
    """One request for each try, whichever process of ours makes it: a listener that died asking asks the same again."""
    said = "\0".join((str(profile.session_id), str(profile.participant_id), goal_id, str(revision), str(n)))
    return "op_" + hashlib.sha256(said.encode()).hexdigest()[:32]


def look(profile: Any, *, holds: Any, now: float | None = None) -> str:
    """One look, every quarter of a minute: start, end, or say why not. The sentence for the person, "" for nothing to say.

    `holds(row)`: why the hub holds this goal back, "" for not at all. Blocking: a thread."""
    now = time.time() if now is None else now
    row = mine(profile)
    if row is None:
        return ""
    from .station import SlotBook
    if SlotBook.alive(row):
        from .goal_delivery import Deliveries
        if isinstance(row.get("auto"), dict):
            code, why = others(profile)
            if code == "stranger":
                return _somebody_joined(profile, row, why)
            if code == "unknown":
                # Only input needs a fresh roster. Skipping local cleanup here
                # restarted the idle clock after every outage of five minutes.
                return _end_if_over(profile, row, now, held=f"slot {row['slot']}: nothing is given to the agent that was started by itself, since {why}")
        else:
            _gone_on_with(profile, runs=True)
        by_itself, held_ids = isinstance(row.get("auto"), dict), {one for one, _ in _theirs(_read(profile))}
        if not by_itself and (not held_ids or why_not(str(row["slot"]))):
            return ""
        box = Deliveries(profile.dir)
        waiting = [g for g in box.pending() if json.loads(g["brief"]).get("unbound") and not _let_in(row, g)
                   and (by_itself or g["goal_id"] in held_ids)] if box.path.exists() else []
        if not by_itself:
            _sort(profile, waiting, holds)                   # one of them may be ours by now, or changed again
            return ""
        if waiting or held_ids:
            _sort(profile, waiting, holds)                   # ours are bound at the next beat, and another's is said
        return _end_if_over(profile, row, now)
    if somebody_there(profile):
        _gone_on_with(profile, runs=True)
        return ""                                            # a person's own, whom the station has no record of
    _gone_on_with(profile, runs=False)
    if isinstance(row.get("auto"), dict) and row.get("stamp") and row.get("state") not in ("reserved", "started"):
        _left_behind(profile, row)
    return _start_if_wanted(profile, row, holds, now)


# -- the start --------------------------------------------------------------------------------------

def _start_if_wanted(profile: Any, row: dict[str, Any], holds: Any, now: float) -> str:
    from .goal_delivery import BIND_WAIT_SECONDS, Deliveries
    slot = str(row["slot"])
    box = Deliveries(profile.dir)
    waiting = [g for g in box.pending() if json.loads(g["brief"]).get("unbound")] if box.path.exists() else []
    if not waiting:
        return str(row.get("detail") or "") if row.get("ended") else ""
    code, why = closed(profile, slot)
    if code in ("stranger", "unknown"):
        # NOTHING IS KEPT WAITING, and nobody is told that it waits: each goes the way of any goal without an agent.
        data = _read(profile)
        _write(profile, {**data, "theirs": [], "verdict": {"code": code, "at": now}})
        return f"goal {waiting[0]['goal_id']} waits, and no agent was started for it: {why}"
    if not code:
        ours, held = _sort(profile, waiting, holds)
        if not ours:
            data = _read(profile)
            theirs = _theirs(data)
            _write(profile, {**data, "verdict": {"code": "whose" if theirs else "held", "at": now}})
            return held if not theirs else (
                f"goal {theirs[0][0]} waits for you, and no agent was started for it: this machine has no record that your own side gave and last "
                f"worded it; `s` in the dashboard starts it for that one")
        waiting = ours
    data = _read(profile)
    tries = {k: v for k, v in _tries(data).items() if abs(now - v["at"]) < 86400.0}
    told = [k for k in data.get("told") or [] if isinstance(k, str)][-KEPT_TOLD:]
    goal, code, why = _next(profile, row, waiting, holds, tries, now)
    key = f"{goal['goal_id']}:{goal['revision']}"
    if code in ("turn", "paused") and key not in told and abs(now - goal["updated_at"]) >= BIND_WAIT_SECONDS:
        # WHOEVER SET IT reads «stored» and would for as long as this lasts. Once, and it goes on waiting.
        told.append(key)
        tell = True
    else:
        tell = False
    asks = code == "ask"
    if asks:
        last = tries.get(key) or {"n": 0, "asks": 0}
        code = "starting"
        tries[key] = {"n": last["n"], "asks": last["asks"] + 1, "at": now, "open": True,
                      "op": _op_id(profile, goal["goal_id"], int(goal["revision"]), last["asks"] + 1)}
    # ON DISK FIRST: asked for and not remembered, it would be asked for without end.
    kept = _write(profile, {**data, "tries": tries, "told": told, "verdict": {"code": code, "at": now}, **({"still": {}} if asks else {})})
    about = f"goal {goal['goal_id']} waits, and no agent was started for it: "
    if tell and kept:
        _blocked(profile, goal, _FOR_THE_SETTER[code])
    if asks:
        if not kept:
            return about + "that it was asked for could not be written down here"
        if no := _ask(profile, tries[key]["op"], goal["goal_id"]):
            tries[key]["open"] = False                       # REFUSED BY THE HUB: nothing was started, and no try is spent
            _write(profile, {**data, "tries": tries, "told": told, "verdict": {"code": "refused", "at": now}})
            return about + no
    return f"slot {slot} is being started for goal {goal['goal_id']}" if code == "starting" else why if code == "held" else about + why


#: Goals whose setter was told that they wait, remembered.
KEPT_TOLD = 400


#: Records read from the hub in one look, for goals that came without their words.
READS = 4


def _sort(profile: Any, waiting: list[dict[str, Any]], holds: Any) -> tuple[list[dict[str, Any]], str]:
    """(the goals of our own side, why another one waits for something else than a person). Those of another side are
    written down for NEEDS YOU, and whoever set each is told, once.

    THE WORDS FIRST: a revision comes without them, and by the hub's word alone. Read here, before anything is started, they
    are compared with what our side wrote."""
    from . import own_side
    from .goal_delivery import BIND_WAIT_SECONDS, Deliveries, Unreadable, resolve_brief, say_stopped
    data = _read(profile)
    told = [k for k in data.get("told") or [] if isinstance(k, str)][-KEPT_TOLD:]
    ours, theirs, new, held, sent, reads = [], [], [], "", None, 0
    for goal in waiting:
        key = f"{goal['goal_id']}:{goal['revision']}"
        if json.loads(goal["brief"]).get("fetch"):
            if (reads := reads + 1) > READS:
                held = held or f"goal {goal['goal_id']} waits: its words are still to be read"
                continue
            try:
                goal = resolve_brief(profile, goal)
            except Unreadable as never:
                if Deliveries(profile.dir).move(goal["goal_id"], goal["revision"], frm="pending", to="refused", reason=f"unreadable: {never.why}"):
                    say_stopped(profile, goal["goal_id"], int(goal["revision"]), f"refused: {never.why}")
                continue
            except Exception:                                 # noqa: BLE001 – no answer: later
                held = held or f"goal {goal['goal_id']} waits: its words could not be read yet"
                continue
            if goal is None:
                continue                                      # over, or somebody else's by now
        if _known(profile, goal):
            ours.append(goal)
            continue
        if f"o:{key}" in told:
            theirs.append(goal)                               # asked about once: neither the hub nor an outbox again
            continue
        sent = sent or own_side.Sent(profile)
        said = is_ours(profile, goal, sent)
        if said:
            ours.append(goal)
        elif why := holds(goal):
            held = held or why                                # by the hub: nobody need start anything yet
        elif said is None and abs(time.time() - goal["updated_at"]) < BIND_WAIT_SECONDS:
            held = held or f"goal {goal['goal_id']} waits: it is not known yet whose it is"
        else:
            theirs.append(goal)
            new.append(goal)
    listed = [[g["goal_id"], g["revision"]] for g in theirs]
    if new or listed != _theirs(data):
        if _write(profile, {**data, "told": [*told, *(f"o:{g['goal_id']}:{g['revision']}" for g in new)][-KEPT_TOLD:], "theirs": listed}):
            for goal in new:
                # «STOPPED», AND NOT «BLOCKED»: that one is begun and takes a place of its holder's at the hub, so three
                # goals of a guest's would have kept the person's own from the agent. When it is typed, that counts again.
                say_stopped(profile, goal["goal_id"], int(goal["revision"]), NOT_OURS)
    return ours, held


def _next(profile: Any, row: dict[str, Any], waiting: list[dict[str, Any]], holds: Any, tries: dict[str, dict[str, Any]],
          now: float) -> tuple[dict[str, Any], str, str]:
    """(the goal, a word, the sentence): `ask` for one whose agent is to be asked for now. Settles the tries that are over."""
    from .station_ipc import StationClient, StationError, StationNotRunning
    from .station_forward import session_policy
    if why := why_not(str(row["slot"])):
        return waiting[0], "word", why
    first = None
    for goal in waiting:
        last = tries.get(f"{goal['goal_id']}:{goal['revision']}")
        if last is not None and last["open"]:
            if not _over(row, last, now):
                return goal, "starting", ""
            last["open"] = False
            last["n"] += _was_started(row, last)
        if held := holds(goal):
            first = first or (goal, "held", held)
            continue
        if last is not None and last["n"] >= TRIES:
            detail = f" ({row['detail']})" if row.get("detail") and row.get("op_id") == last["op"] else ""
            first = first or (goal, "tries", f"{TRIES} agents were started for it already{detail}")
            continue
        # NOT AT ONCE AGAIN: after a refusal each wait is twice the last, up to half an hour.
        if last is not None and abs(now - last["at"]) < (pause := min(EACH * 2 ** max(0, last["asks"] - last["n"] - 1), 1800.0)):
            first = first or (goal, "refused" if last["asks"] > last["n"] else "starting",
                              f"the last start came to nothing; asked for again in {int(pause - abs(now - last['at'])) // 60 + 1} min")
            continue
        try:
            said = StationClient.connect(profile.session_id)._call(
                "may_start", participant=profile.participant_id, goal=goal["goal_id"], session_policy=session_policy(profile))
        except StationNotRunning:
            return goal, "no_station", "no station runs on this machine; `collab start` begins one"
        except (StationError, OSError) as exc:
            return goal, "unavailable", f"the station did not say whether it would ({type(exc).__name__})"
        code, why = (str(said.get("code") or ""), str(said.get("why") or "")) if isinstance(said, dict) else ("unavailable", "")
        return (goal, code, why) if code else (goal, "ask", "")
    return first or (waiting[0], "unavailable", "it is not known why")


def _over(row: dict[str, Any], last: dict[str, Any], now: float) -> bool:
    """Has the request come to its end? THE SLOT SAYS IT, as long as it is this request's; and after its time it has."""
    ended = row.get("op_id") == last["op"] and row.get("state") not in ("reserved", "started", "joined")
    return ended or abs(now - last["at"]) >= EACH


def _was_started(row: dict[str, Any], last: dict[str, Any]) -> bool:
    """Did a program begin for it? NOT WHERE THE STATION SAID NO, or never heard of it: a pause of eight minutes was three
    starts that came to nothing, and so was losing the one place to another slot three times."""
    return (row.get("op_id") == last["op"] and row.get("state") not in ("needs_local_action", "unavailable")
            and row.get("class") not in ("denied", "capacity"))


def _blocked(profile: Any, goal: dict[str, Any], why: str) -> None:
    from .intake import IntakeError, build
    from .operations import Backpressure, submit
    with contextlib.suppress(IntakeError, Backpressure):
        submit(profile, build(profile, "goal.progress", {
            "goal_id": goal["goal_id"], "revision": int(goal["revision"]), "stage": "blocked",
            "note": f"its agent is not running and is to be started for it by itself; it waits: {why}"}))


def _ask(profile: Any, op_id: str, goal_id: str) -> str:
    """"" once it is on its way, else why the hub takes none."""
    from .. import orchestration_schema as schema
    from ..launch_cli import _with_policy
    from . import operations
    op = _with_policy(profile, {"op_id": op_id, "kind": "wake.request", "session": profile.session_id,
                                "target": {"participant": profile.participant_id}, "body": {"reason": "goal", "goal_id": goal_id}})
    try:
        answer = operations.submit(profile, schema.validate(op, enabled_only=True))
    except operations.Backpressure:
        return "what goes to the hub is full on this machine"
    if answer.get("state") != "refused":
        return ""
    code = str(answer.get("code") or "refused")
    return ("in single-orchestrator mode only the orchestrator has agents started" if code == "not_orchestrator"
            else f"the hub refused it ({code})")


# -- the end ----------------------------------------------------------------------------------------

#: Goals of our own that an agent was at when somebody joined and it was ended, kept for whoever goes on with them.
GO_ON = 64


def _to_go_on(profile: Any) -> list[str]:
    return _go_on(_read(profile))


def _gone_on_with(profile: Any, *, runs: bool) -> None:
    """Take out of `go_on` what an agent has again, or what has ended. Once there it was held for good, sent back or not."""
    from .goal_delivery import Deliveries
    if not (goals := _to_go_on(profile)):
        return
    box = Deliveries(profile.dir)
    if not runs:
        for goal_id in goals:
            if (goal := box.latest(goal_id)) is not None:
                box.wait_again(goal_id, int(goal["revision"]))      # its end was cut off before it was put back
    still = {row["goal_id"] for row in box.unbound()}
    if left := [g for g in goals if g not in still]:
        _write(profile, {**_read(profile), "go_on": [g for g in goals if g not in left]})


def _go_on(data: dict[str, Any]) -> list[str]:
    found = data.get("go_on")
    return [g for g in found if isinstance(g, str)] if isinstance(found, list) else []


def _somebody_joined(profile: Any, row: dict[str, Any], why: str) -> str:
    """END IT NOW, not when its goal is done, and not as the person's own: it is alone with somebody whose words nobody here
    reads. ITS WORK IS NOT LOST: the goal waits, for as long as it takes, for an agent that a person brings, or for the next
    that is started by itself once the stranger has left. Whoever gave it is told, once."""
    from .goal_delivery import Deliveries, say_stopped
    from .own_side import company
    from .station_ipc import StationClient, StationError
    slot, name = str(row["slot"]), company(profile.dir, str(profile.session_id))[1] or "somebody"
    box, data = Deliveries(profile.dir), _read(profile)
    goals = box.unfinished() if box.path.exists() else []
    if data.get("left") != row.get("stamp"):
        typed = [g for g in goals if box.was_typed(g)]
        if _write(profile, {**data, "left": row.get("stamp"), "theirs": [], "go_on": [*dict.fromkeys([*_to_go_on(profile), *goals])][-GO_ON:]}):
            for goal_id in typed:
                say_stopped(profile, goal_id, int((box.latest(goal_id) or {"revision": 1})["revision"]),
                            f"its agent ran with nobody there and is being ended: {name} joined, who is not of that machine's own side. The goal waits; the "
                            "person of that machine goes on with it by `collab bring --slot`")
    try:
        answer = StationClient.connect(profile.session_id)._call("end_started", participant=profile.participant_id, stamp=str(row.get("stamp") or ""),
                                                                 why=f"{name} joined", joined=name)
    except (StationError, OSError) as exc:
        return f"slot {slot} was started by itself and could not be ended ({type(exc).__name__}), though {why}; nothing is given to it"
    for goal_id in goals:
        box.unbind(goal_id)
        if (goal := box.latest(goal_id)) is not None:
            box.wait_again(goal_id, int(goal["revision"]))
    return str(answer.get("detail") or "") if isinstance(answer, dict) else ""

def _end_if_over(profile: Any, row: dict[str, Any], now: float, *, held: str = "") -> str:
    from .goal_delivery import Deliveries
    slot, goal = str(row["slot"]), str(row["auto"].get("goal") or "")
    said = f"slot {slot} was started {'at your key' if row['auto'].get('key') else 'by itself'} for goal {goal}"
    quiet = _still_for(profile, row, now)
    box = Deliveries(profile.dir)
    open_goals = box.unfinished() if box.path.exists() else []
    # A GOAL OF ANOTHER SIDE does not keep it: it is not typed to it (`not_for_it`), and one that was – changed by a guest
    # since – is no longer ours.
    ours = _ours_of(profile, row, box, open_goals) if quiet >= SETTLED else open_goals
    why = ("its goal is done" if not ours and quiet >= SETTLED and not row["auto"].get("asks") else
           "it was idle for an hour" if quiet >= IDLE else "")
    if not why:
        return held or said
    if quiet < IDLE and _asks_or_drafts(row):
        return f"{said}; that is done, and something is open or written in its prompt"
    if quiet < JOBS_AT_MOST and _jobs(row):
        return f"{said}; something that it started still runs"
    from .goal_delivery import say_stopped
    from .station_ipc import StationClient, StationError
    data = _read(profile)
    left = [g for g in open_goals if box.was_typed(g)] if data.get("left") != row.get("stamp") else []
    if left and _write(profile, {**data, "left": row.get("stamp")}):
        # BEFORE IT IS ENDED, and once: its holder stayed on the record, active, with nobody there.
        for goal_id in left:
            say_stopped(profile, goal_id, int((box.latest(goal_id) or {"revision": 1})["revision"]),
                        f"its agent, which was started by itself, stood idle and is being ended ({why}); its work is where it left it")
    try:
        answer = StationClient.connect(profile.session_id)._call("end_started", participant=profile.participant_id,
                                                                 stamp=str(row.get("stamp") or ""), why=why)
    except (StationError, OSError) as exc:
        return f"{said}; it is over ({why}) and could not be ended ({type(exc).__name__})"
    for goal_id in open_goals:
        # NOT TYPED YET: bound to the thread that has gone it was refused when the next one came.
        box.unbind(goal_id)
    for goal_id in box.unfinished():
        # SENT BACK WHILE IT WAS BEING ENDED: it was put back to an agent that then went.
        if goal_id not in open_goals and (goal := box.latest(goal_id)) is not None:
            box.wait_again(goal_id, int(goal["revision"]))
    return str(answer.get("detail") or said) if isinstance(answer, dict) else said


def _ours_of(profile: Any, slot: dict[str, Any], box: Any, goals: list[str]) -> list[str]:
    """Those of our own side, and those that a person gave to it. What cannot be said yet counts as ours: it keeps an agent a while longer, and no more."""
    from . import own_side
    rows = [row for goal_id in goals if (row := box.latest(goal_id)) is not None]
    rows, given = [r for r in rows if not _let_in(slot, r)], [r["goal_id"] for r in rows if _let_in(slot, r)]
    sent = own_side.Sent(profile) if any(not _known(profile, row) for row in rows) else None
    return given + [row["goal_id"] for row in rows if is_ours(profile, row, sent) is not False]


def _left_behind(profile: Any, row: dict[str, Any]) -> None:
    """THE AGENT DIED with its goal: it crashed, or somebody closed its window. Whoever set the goal is told, once. NOT
    STARTED AGAIN for it: a window that a person closes would come back."""
    from .goal_delivery import Deliveries, say_stopped
    data, box = _read(profile), Deliveries(profile.dir)
    if data.get("left") == row["stamp"] or not box.path.exists() or not _write(profile, {**data, "left": row["stamp"]}):
        return
    for goal_id in box.unfinished():
        box.unbind(goal_id)
        goal = box.latest(goal_id)
        if goal is not None and goal["state"] in ("typing", "delivered", "uncertain"):
            say_stopped(profile, goal_id, int(goal["revision"]), "its agent, which ran with nobody there, ended before it had reported; "
                        "its work is where it left it. Set again, the goal starts another")


def _on_its_server(row: dict[str, Any]) -> Any:
    """What runs tmux against the server that this slot's window was opened on."""
    import subprocess
    socket = str((row.get("window") or {}).get("socket") or "")
    return lambda argv, **kw: subprocess.run([argv[0], *(["-S", socket] if socket else []), *argv[1:]], **kw)


def _asks_or_drafts(row: dict[str, Any]) -> bool:
    """Is a question open there, or has somebody written in the prompt? Known of Claude Code's alone."""
    from .. import wake
    window = row.get("window") if isinstance(row.get("window"), dict) else {}
    return wake.shows(str(window.get("pane") or ""), _on_its_server(row)) in (wake.ASKING, wake.DRAFT)


#: A process of the agent's counts as work of its own from here on: what it runs with – servers it talks to – begins with it.
JOB_AFTER = 60.0
#: And that keeps it for so long at most, its pane standing still. A server that somebody left running is a job by all that
#: is seen here, and had the one place for good. The longest test run of this project takes a twentieth of it.
JOBS_AT_MOST = 4 * 3600.0


def _jobs(row: dict[str, Any]) -> bool:
    """Does anything run that the agent began while it worked? A test in the background ends the turn and draws nothing:
    seventy minutes of it were ended at the sixtieth. Not a listener of ours that it holds. Linux; elsewhere nothing is seen."""
    import os

    from .. import process_reads
    pid = (row.get("window") or {}).get("pid")
    parents: dict[int, tuple[int, float]] = {}
    with contextlib.suppress(OSError, ValueError):
        tick = os.sysconf("SC_CLK_TCK")
        for entry in os.scandir("/proc"):
            if entry.name.isdigit():
                with contextlib.suppress(OSError, ValueError, IndexError):
                    # the name may hold blanks and brackets: read after the last one
                    rest = Path(entry.path, "stat").read_text(errors="replace").rpartition(")")[2].split()
                    if rest[0] != "Z":
                        parents[int(entry.name)] = (int(rest[1]), int(rest[19]) / tick)
    if pid not in parents:
        return False
    born = parents[pid][1]
    has_children = {parent for parent, _ in parents.values()}
    for one, (parent, at) in parents.items():
        if one in has_children or at - born < JOB_AFTER:
            continue                                          # a shell that waits for what it started is not the work
        above, seen = parent, 0
        while above in parents and above != pid and seen < 64:
            above, seen = parents[above][0], seen + 1
        if above == pid:
            with contextlib.suppress(OSError):
                try:
                    argv = process_reads.words(one)
                except process_reads.Unread:
                    return True                               # it is there, and may be the work
                if not (any(Path(a).name == "collab" for a in argv[:2]) or own_python.module(argv).startswith("collab")):
                    return True
    return False


def _still_for(profile: Any, row: dict[str, Any], now: float) -> float:
    """Seconds for which its pane has not changed and nothing of its own ran. 0 for whatever cannot be read.

    KEPT ON DISK, so that a listener that is restarted every hour does not begin the hour again. By distance: a clock
    set back costs one hour more and ends nobody early."""
    data, stamp = _read(profile), str(row.get("stamp") or "")
    seen = _picture(profile, row)
    was = data.get("still") if isinstance(data.get("still"), dict) else {}
    if seen and was.get("seen") == seen and was.get("stamp") == stamp and 0 <= now - was.get("at", now) and 0 <= now - was.get("last", now) < 300:
        _write(profile, {**data, "still": {**was, "last": now}})
        return now - was["at"]
    _write(profile, {**data, "still": {"seen": seen, "stamp": stamp, "at": now, "last": now} if seen else {}})
    return 0.0


def _picture(profile: Any, row: dict[str, Any]) -> str:
    """What the pane shows, as a digest; "" where the agent is at work by any other sign, or the pane cannot be read."""
    from .. import wake
    from . import native_goal, own_agents
    window = row.get("window") if isinstance(row.get("window"), dict) else {}
    if window.get("backend") != "tmux" or own_agents.running(getattr(profile, "home", "") or "") > 0:
        return ""
    with contextlib.suppress(OSError):
        record, _why = native_goal.record(profile)
        # WHERE CLAUDE CODE SAYS IT, its word counts too: a turn under way or a prompt that is queued.
        if record is not None and not native_goal.found(profile, record)["idle"]:
            return ""
    code, shown = wake._tmux(["display-message", "-p", "-t", str(window.get("pane") or ""), "#{cursor_y}", ";",
                              "capture-pane", "-p", "-t", str(window.get("pane") or "")], _on_its_server(row))
    first, _, screen = shown.partition("\n")
    if code != 0 or not first.strip().isdecimal() or not screen.strip():
        return ""
    # DOWN TO THE CURSOR, which stands in the prompt: below it is a status line (see the module).
    # AND WHAT WAS ASKED OF IT SINCE begins the count again: somebody may be about to write to it.
    return hashlib.sha256("\n".join([str(row["auto"].get("asks") or 0), *screen.split("\n")[:int(first) + 1]]).encode("utf-8", "replace")).hexdigest()


__all__ = ["away", "for_a_person", "closed", "for_the_setter", "given_up", "is_ours", "keeps", "look", "mine", "not_for_it", "shut", "slots",
           "somebody_there", "started", "taken_from_one_that_went", "the_goal", "why_not"]
