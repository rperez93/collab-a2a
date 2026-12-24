"""An agent of this machine's own started by itself for a goal addressed to it, and ended when that is done.

A goal for a slot whose agent has gone waited five minutes, was reported as undeliverable, and stayed there until a
person looked. The owner's rule for starting one instead (2026-12-24): «Only slots I marked, one at a time» – only a
slot set to `auto`, only for a goal addressed to it, at most one started so in a session at once, and ended when its
goal is done or after an idle hour.

THREE WORDS, ALL SAID ON THIS MACHINE, before anything starts: the slot's `launch` is `auto`, its profile has
`unattended_start`, and `orchestration_assign` is `start`. As shipped none starts anything. No policy of a session and
no peer can say one of them.

THIS IS THE LISTENER'S HALF, of the slot's own participant: its listener outlives its agent. It notices, asks and says.
THE STATION STARTS AND ENDS, and checks all of it again (`station._automatic`, `station.end_started`): nothing here
starts or ends a process. What asks is the `wake.request` there was, to itself: an agent that has gone cannot be the
one asking, so by issuer and target being one the station knows an automatic start.

NO THREAD IS NAMED WHILE NOBODY IS THERE (`away`). A new agent is another process, a goal that names the former one is
refused, and rightly so. So the document published for the hub has no binding meanwhile, a goal goes to the participant,
and it is given to the thread that is bound next. One that already named the former thread stays refused.

IDLE IS READ FROM ITS PANE AND ITS OWN SUB-AGENTS, not from silence at the hub: a test that takes an hour says nothing
there. An agent at work redraws its screen; one that stands still does not. A status line with a running clock looks
like work, and such an agent is ended by a person. Whatever cannot be read is «at work».

WHAT IT DID AND WHY IT DID NOT is one sentence (`said`), in `collab wake show` and beside the slot.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import time
from pathlib import Path
from typing import Any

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
    try:
        data = json.loads(_path(profile).read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return {}
    return data if isinstance(data, dict) else {}


def _write(profile: Any, data: dict[str, Any]) -> bool:
    from ..atomic import discard, scratch
    path = _path(profile)
    tmp = scratch(path)
    try:
        tmp.write_text(json.dumps(data), encoding="utf-8")
        tmp.chmod(0o600)
        tmp.replace(path)
        return True
    except OSError:
        return False
    finally:
        discard(tmp)


def slots(session_id: str) -> dict[str, dict[str, Any]]:
    """The station's own record of its slots, {} where there is none. Creates nothing."""
    from .station import SlotBook
    from .station_ipc import station_dir
    try:
        return SlotBook(station_dir(str(session_id), create=False) / "slots.json").all()
    except (OSError, ValueError):
        return {}


def mine(profile: Any) -> dict[str, Any] | None:
    """This participant's slot, if the station started its agent."""
    return next((row for row in slots(profile.session_id).values() if row.get("started_by") == "station"
                 and row.get("participant_id") == profile.participant_id), None)


def why_not(slot: str) -> str:
    """Which of the three words this machine has not said for `slot`; "" where all are said."""
    from .. import team_settings
    from ..runtime_settings import get
    marked = next((s for s in get("team") if s["slot"] == slot), None)
    if marked is None or marked["launch"] != "auto":
        return f"slot {slot} is not set to auto in `team`"
    try:
        unattended = team_settings.profile_for(marked, get("launch_profiles")).get("unattended_start") is True
    except KeyError:
        return f"slot {slot} names a launch profile that is gone"
    if not unattended:
        return f"the launch profile of slot {slot} does not say `unattended_start`"
    if get("orchestration_assign") != "start":
        return "`orchestration_assign` is not `start` on this machine"
    return ""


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
        if row is None or why_not(str(row["slot"])):
            return False
        from .station import SlotBook
        if not SlotBook.alive(row):
            return True
        from . import thread_binding
        armed = thread_binding.decode(thread_binding._wake_command(profile))
        window = row.get("window") if isinstance(row.get("window"), dict) else {}
        return armed["adapter"] == "tmux-pane" and armed["pid"] != window.get("pid")
    except Exception:                                         # noqa: BLE001
        return False


def given_up(profile: Any, goal_id: str, revision: int) -> bool:
    """Was a start asked for as often as it may be, and did none come of it?"""
    tried = _read(profile).get("tries", {}).get(f"{goal_id}:{revision}")
    return isinstance(tried, dict) and tried.get("n", 0) >= TRIES and abs(time.time() - tried.get("at", 0.0)) >= EACH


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
        return _end_if_over(profile, row, now) if isinstance(row.get("auto"), dict) else ""
    return _start_if_wanted(profile, row, holds, now)


# -- the start --------------------------------------------------------------------------------------

def _start_if_wanted(profile: Any, row: dict[str, Any], holds: Any, now: float) -> str:
    from .goal_delivery import Deliveries
    slot, data, ended = str(row["slot"]), _read(profile), str(row.get("detail") or "") if row.get("ended") else ""
    box = Deliveries(profile.dir)
    waiting = [g for g in box.pending() if json.loads(g["brief"]).get("unbound")] if box.path.exists() else []
    if not waiting:
        return ended
    goal = waiting[0]
    about = f"goal {goal['goal_id']} waits, and no agent was started for it: "
    if why := why_not(slot):
        return about + why
    free = next((g for g in waiting if not holds(g) and not given_up(profile, g["goal_id"], g["revision"])), None)
    if free is None:
        held = holds(goal)
        return held or about + f"{TRIES} starts of slot {slot} came to nothing" + (f" ({row['detail']})" if row.get("detail") else "")
    about = f"goal {free['goal_id']} waits, and no agent was started for it: "
    if other := next((r for r in slots(profile.session_id).values() if r["slot"] != slot and started(r)), None):
        return about + f"slot {other['slot']} runs, which was started by itself, and only one is at once"
    from .remote_launch import no_station
    if no_station(profile.session_id):
        return about + "no station runs on this machine; `collab start` begins one"
    key = f"{free['goal_id']}:{free['revision']}"
    tries = {k: v for k, v in (data.get("tries") or {}).items() if isinstance(v, dict) and abs(now - v.get("at", 0.0)) < 86400.0}
    last = tries.get(key) or {"n": 0, "at": 0.0}
    if last["n"] and abs(now - last["at"]) < EACH:
        return f"slot {slot} is being started for goal {free['goal_id']}"
    # ON DISK FIRST: asked for and not remembered, it would be asked for without end.
    n = last["n"] + 1
    if not _write(profile, {**data, "tries": {**tries, key: {"n": n, "at": now}}, "still": {}}):
        return about + "that it was asked for could not be written down here"
    _ask(profile, _op_id(profile, free["goal_id"], int(free["revision"]), n), free["goal_id"])
    return f"slot {slot} is being started for goal {free['goal_id']}"


def _ask(profile: Any, op_id: str, goal_id: str) -> None:
    from .. import orchestration_schema as schema
    from ..launch_cli import _with_policy
    from . import operations
    op = _with_policy(profile, {"op_id": op_id, "kind": "wake.request", "session": profile.session_id,
                                "target": {"participant": profile.participant_id}, "body": {"reason": "goal", "goal_id": goal_id}})
    with contextlib.suppress(operations.Backpressure):        # tried again when its time is over
        operations.submit(profile, schema.validate(op, enabled_only=True))


# -- the end ----------------------------------------------------------------------------------------

def _end_if_over(profile: Any, row: dict[str, Any], now: float) -> str:
    from .goal_delivery import Deliveries
    slot, goal = str(row["slot"]), str(row["auto"].get("goal") or "")
    said = f"slot {slot} was started by itself for goal {goal}"
    quiet = _still_for(profile, row, now)
    box = Deliveries(profile.dir)
    open_goals = box.unfinished() if box.path.exists() else []
    why = ("its goal is done" if not open_goals and quiet >= SETTLED else
           "it was idle for an hour" if quiet >= IDLE else "")
    if not why:
        return said
    from .station_ipc import StationClient, StationError
    try:
        answer = StationClient.connect(profile.session_id)._call("end_started", participant=profile.participant_id,
                                                                 stamp=str(row.get("stamp") or ""), why=why)
    except (StationError, OSError) as exc:
        return f"{said}; it is over ({why}) and could not be ended ({type(exc).__name__})"
    return str(answer.get("detail") or said) if isinstance(answer, dict) else said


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
    code, shown = wake._tmux(["-S", window["socket"]] * bool(window.get("socket")) + ["capture-pane", "-p", "-t", str(window.get("pane") or "")])
    return hashlib.sha256(shown.encode("utf-8", "replace")).hexdigest() if code == 0 and shown.strip() else ""


__all__ = ["away", "given_up", "look", "mine", "slots", "started", "why_not"]
