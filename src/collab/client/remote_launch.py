"""A launch another machine asked for, carried out here if this machine's owner lets it (S2.6).

The hub routes such a request to ONE participant here: the one whose daemon publishes
`station.remote_launch` (`server/remote_launch.py`). That is routing. Whether anything starts is
decided on this machine, at the moment of starting:

* THE SETTING (`remote-launch.json`, in the station's own directory): off, ask or allow, off until
  the owner says otherwise (`remote_launch_cli`). It names the participant it was given to, so that
  of the several on a machine exactly one publishes it. One for the machine.
* A FILE IS NOT A PERSON'S WORD: any program running as the owner can write one. What the owner
  approved with the enrolled key is on record at the hub (`server/remote_launch_grants`), and the
  setting is believed ONLY AS FAR AS THAT RECORD GOES (`proof`): this participant, this machine, this
  mode, this request. No record, another one, or no answer from the hub: off. And a record with no
  setting here is off too, so that no hub opens a machine whose owner did not.
* AND IT WAS SAID TO ONE HOST. The setting keeps the host's term it was made under, and is off once this machine
  has seen a later one proved: the new host's own hub drops the records, but a host holds them and could write
  one. So a yes given to the host before is never one to the next, whatever that one's hub says (review R14-8).
* `ask`: each request waits until the owner approves THAT ONE (`approve`: its id and its digest).
* THE STATION has the last word (`admits`), and asks both again then: what was published, or was
  true when the request was queued, permits nothing.

WHAT IS TAKEN FROM THE REQUEST is a slot or an agent's kind. Never a command, and never its brief:
those are the asker's words, and its own daemon sends them once the agent has joined.

THE QUEUE (`remote-launches.json`, in the participant's directory) is filled from the inbox past a
cursor of its own, so a request that waits for a person holds up nothing behind it, and one that
came while this daemon was dying is found. A request handed to the station twice starts nothing
twice: the station's journal claims an op id once.
"""
from __future__ import annotations

import contextlib
import json
import time
from pathlib import Path
from typing import Any, Iterator
from ..private_dirs import private_open, private_text

SETTING, QUEUE = "remote-launch.json", "remote-launches.json"
MODES = ("off", "ask", "allow")

#: Requests kept, the ended ones too: they are what says «already». The hub takes 24 operations a
#: minute from a participant, and a request lives an hour at most.
KEPT = 200
PAGE = 200

OVER = "whoever asked for it took it back, or it has ended"

#: Seconds a request that may start waits for a station here. One that is just starting answers well
#: within it; where none runs, whoever asked heard nothing until the request ended, five minutes by default.
NO_STATION = 30.0


@contextlib.contextmanager
def _file(path: Path) -> Iterator[dict[str, Any]]:
    """The document, written back whole if it changed, under a lock: the command and the daemon
    both write it. A file that cannot be read is an empty one, which permits nothing."""
    from ..atomic import discard, scratch
    with private_open(path.with_name(path.name + ".lock"), "a") as lock:
        with contextlib.suppress(ImportError, OSError):
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX)
        data = _read(path)
        before = json.dumps(data)
        yield data
        if json.dumps(data) == before:
            return
        tmp = scratch(path)
        try:
            private_text(tmp, json.dumps(data), encoding="utf-8")
            tmp.replace(path)
        finally:
            discard(tmp)


def _read(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return {}
    return data if isinstance(data, dict) else {}


# -- the owner's setting ---------------------------------------------------------------------

def _setting_path(session_id: str, *, create: bool = False) -> Path:
    from .station_ipc import station_dir
    return station_dir(session_id, create=create) / SETTING


def setting(session_id: str) -> dict[str, Any]:
    """`{"mode", "participant", "home", "approved": {op_id: digest}}`, as the FILE has it; off for no file or a
    damaged one. What may start is `admits`' to say, which asks for the proof as well."""
    try:
        data = _read(_setting_path(session_id))
    except (OSError, ValueError, RuntimeError):
        data = {}
    mode, who, approved = data.get("mode"), data.get("participant"), data.get("approved")
    home = data.get("home")
    known = (mode in ("ask", "allow") and isinstance(who, str) and bool(who)
             and not _another_host(session_id, home, data.get("term")))
    return {"mode": mode if known else "off", "participant": who if known else "",
            "home": home if known and isinstance(home, str) else "",
            "approved": {k: v for k, v in approved.items() if isinstance(v, str)} if isinstance(approved, dict) else {}}


def _term(session_id: str, home: Any) -> int:
    """The highest host term proved to the participant whose profile is under `home`; 0 for none."""
    from .host_term import known
    return int(known(Path(home) / "sessions" / session_id)) if isinstance(home, str) and home else 0


def _another_host(session_id: str, home: Any, term: Any) -> bool:
    """Has the session moved since? A setting made under a hub that proved no term (0) is not held to one."""
    return type(term) is int and 0 < term < _term(session_id, home)


def set_mode(session_id: str, mode: str, participant: str, home: str = "") -> None:
    """For `remote_launch_cli`, once the hub has the person's yes on record. `home`: where that participant's
    profile is, by which the station asks for the record. What was approved ends with the setting it was
    approved under."""
    if mode not in MODES:
        raise ValueError(f"not a mode: {mode!r}")
    with _file(_setting_path(session_id, create=True)) as data:
        data.clear()
        data.update({"mode": mode, "participant": participant if mode != "off" else "",
                     "home": home if mode != "off" else "", "approved": {}, "term": _term(session_id, home)})
    _PROOFS.pop(session_id, None)


def approve(session_id: str, op_id: str, digest: str) -> bool:
    """Let THIS request start. False when the machine no longer asks."""
    with _file(_setting_path(session_id, create=True)) as data:
        if data.get("mode") != "ask" or _another_host(session_id, data.get("home"), data.get("term")):
            return False
        kept = data["approved"] if isinstance(data.get("approved"), dict) else {}
        data["approved"] = dict([*list(kept.items())[-KEPT + 1:], (op_id, digest)])
    _PROOFS.pop(session_id, None)
    return True


#: The whole of asking the hub for the record: under the station's five seconds for an exchange.
PROOF_SECONDS = 3.0
#: How long one answer serves the daemon, which looks at every beat. The station never uses an old one.
PROOF_KEPT = 20.0
#: And how long it stands in for a hub that did not answer: one lost read must not close the machine and open it again.
PROOF_STANDS = 120.0
_PROOFS: dict[str, tuple[float, str, dict[str, Any]]] = {}


def proof(session_id: str, *, kept: float = 0.0) -> dict[str, Any] | None:
    """What the hub has on record of the owner's yes, for the participant the setting names: `{"mode",
    "approved"}`, mode off where it has none for this machine; None for no answer. Blocking. `kept`: an answer
    this old will do, unless it is of another mode than the setting's."""
    from .. import peers
    from ..config import SessionProfile
    from ..protocol import EXT_PREFIX
    from .light_http import get_json
    found = setting(session_id)
    if found["mode"] == "off" or not found["home"]:
        return None
    at, who, last = _PROOFS.get(session_id, (0.0, "", {}))
    usable = bool(kept) and who == found["participant"] and last.get("mode") == found["mode"]
    if usable and time.monotonic() - at < kept:
        return last
    try:
        profile = SessionProfile.load_from(Path(found["home"]) / "sessions" / session_id)
        if profile is None or profile.participant_id != found["participant"]:
            return None
        answer = get_json(profile, f"{EXT_PREFIX}/remote-launch", maximum=64 * 1024, timeout=2.0, deadline=PROOF_SECONDS)
        if (not isinstance(answer, dict) or answer.get("participant") != found["participant"]
                or not isinstance(answer.get("approved"), dict)):
            return None
        if answer.get("machine") != peers.machine_id():
            answer = {**answer, "mode": "off", "approved": {}}
    except Exception:                                         # noqa: BLE001 – whatever kept it from us, there is no proof
        return last if usable and time.monotonic() - at < PROOF_STANDS else None
    _PROOFS[session_id] = (time.monotonic(), found["participant"], answer)
    return answer


def _believed(found: dict[str, Any], shown: dict[str, Any] | None) -> str:
    """The mode that both the file and the record say; "off" for anything less."""
    return found["mode"] if shown is not None and shown.get("mode") == found["mode"] else "off"


def no_window(session_id: str) -> bool:
    """Has this machine's station found that the terminal it was given is gone? Its own note, in the file it keeps the
    terminal in, so it ends as its owner types `collab remote-launch ask` or `allow` inside tmux again; a terminal that
    another command handed over since is `held`, and ends nothing. Asks nobody."""
    from .station_ipc import station_dir
    try:
        found = _read(station_dir(session_id, create=False) / "terminal.json")
    except (OSError, ValueError, RuntimeError):
        return False
    return found.get("gone") is True or found.get("held") is True


def off_offer(session_id: str) -> str:
    """The mode its owner set, where this machine is off offer all the same for want of a window; else "". For whatever
    shows it to them: the machine was off offer, and `collab status` and the dashboard had no word of it. Asks nobody."""
    mode = setting(session_id)["mode"]
    return mode if mode != "off" and no_window(session_id) else ""


def for_status(profile: Any, *, waits: bool) -> dict[str, Any]:
    """For `status.json`, from which the dashboard draws: the requests that wait for a yes, and that this machine is off offer."""
    out: dict[str, Any] = {}
    if waits and (asked := asking(profile)):
        out["remote_launches"] = asked[:8]
    if mode := off_offer(str(profile.session_id)):
        out["launch_off_offer"] = mode
    return out


#: What is said of that. The command to type goes with it.
OFF_OFFER = "other machines can start nothing here: the tmux session for it has ended"


def published(profile: Any) -> str:
    """What this participant's capability document says of it: "" for all but the one it was given to, and for a machine
    that has no window left to start in. ON OFFER ALL THE SAME, it was the one the hub chose, for one request after
    another that could only fail there. Blocking."""
    return "" if no_window(str(profile.session_id)) else believed(profile)


def believed(profile: Any) -> str:
    """What the setting and the owner's yes come to for this participant: "" for all but the one it was given to. Blocking."""
    session_id = str(profile.session_id)
    found = setting(session_id)
    if found["mode"] == "off" or found["participant"] != profile.participant_id:
        return ""
    mode = _believed(found, proof(session_id, kept=PROOF_KEPT))
    return mode if mode != "off" else ""


def admits(session_id: str, op: dict[str, Any], shown: dict[str, Any] | None) -> str:
    """The station's own question, asked as it starts: "" if it may, else why not. `shown`: `proof`, asked just now."""
    from .. import orchestration_schema as schema
    found = setting(session_id)
    if found["mode"] == "off":
        return "this machine's owner has not let other machines start agents here"
    if shown is None:
        return "the hub could not be asked whether this machine's owner approved it, so nothing starts"
    if _believed(found, shown) == "off":
        return ("this machine's setting says so, but no approval by its owner's enrolled key stands for it: "
                "`collab remote-launch ask` or `allow` asks for one")
    if op["op_id"] in (shown.get("over") or ()):
        # A YES MAY COME AN HOUR AFTER IT WAS ASKED FOR, and whoever asked may have changed their mind. Read with the
        # owner's record, as it starts: what the queue here has heard of may be behind.
        return OVER
    if found["mode"] == "allow":
        return ""
    digest = schema.digest(op)
    return "" if found["approved"].get(op["op_id"]) == digest == shown["approved"].get(op["op_id"]) else (
        "this machine's owner has not approved this request")


# -- the queue -------------------------------------------------------------------------------

def begin(profile: Any, inbox: Any) -> None:
    """At the daemon's start, before the feed. What was asked before this file existed is over."""
    if not (path := Path(profile.dir) / QUEUE).exists():
        with _file(path) as data:
            data.setdefault("seq", inbox.last_seq())


def for_us(profile: Any, env: Any) -> bool:
    """Is this event a launch the hub gave to this participant to carry out? Asked of every event."""
    body = env.body if isinstance(env.body, dict) else {}
    op, outcome = body.get("op"), body.get("outcome")
    return (isinstance(op, dict) and op.get("kind") == "launch.request" and isinstance(outcome, dict)
            and bool(profile.participant_id) and outcome.get("executor") == profile.participant_id
            and body.get("issuer") != profile.participant_id)


def note(profile: Any, inbox: Any) -> None:
    """Queue what the inbox has past the last operation looked at. Blocking."""
    from ..protocol import KIND_OP
    from . import station_forward
    with _file(Path(profile.dir) / QUEUE) as data:
        at = data.get("seq") if type(data.get("seq")) is int else inbox.last_seq()
        rows = _rows(data)
        while page := inbox.after(at, PAGE, only=KIND_OP):
            for env in page:
                at = int(env.seq)
                if for_us(profile, env) and (op := _asked(profile, env)) and op["op_id"] not in rows:
                    rows[op["op_id"]] = {"op": op, "issuer": str(env.body.get("issuer") or ""), "seq": at,
                                         "until": station_forward.expires_at(env, op), "state": "waiting"}
                elif (of := _taken_back(profile, env)) in rows:
                    rows[of]["state"] = "done"              # nobody is asked for a yes to it any more
        over = sorted(rows, key=lambda k: (rows[k]["state"] == "waiting", rows[k]["seq"]))
        for op_id in over[:max(0, len(over) - KEPT)]:
            del rows[op_id]
        data.update(seq=at, rows=rows)


def _taken_back(profile: Any, env: Any) -> str:
    """The launch this event ends by the word of whoever ASKED for it, or by the hub's; "" for any other event. The hub
    takes a status from nobody but the two parties, so one that is not ours is the asker's."""
    body = env.body if isinstance(env.body, dict) else {}
    op = body.get("op") if isinstance(body.get("op"), dict) else {}
    said = op.get("body") if isinstance(op.get("body"), dict) else {}
    ends = op.get("kind") == "launch.status" and body.get("issuer") != profile.participant_id and said.get("state") in (
        "failed", "unavailable", "needs_local_action")
    return said["of"] if ends and isinstance(said.get("of"), str) else ""


def _asked(profile: Any, env: Any) -> dict[str, Any] | None:
    """The operation without its brief, or None for one that is not for this machine."""
    from .. import orchestration_schema as schema
    from .station_forward import for_this_machine
    op = env.body["op"]
    body = op.get("body") if isinstance(op.get("body"), dict) else {}
    try:
        op = schema.validate({**op, "body": {k: v for k, v in body.items() if k != "brief"}}, enabled_only=True)
    except schema.Invalid:
        return None
    named = (op.get("target") or {}).get("machine")
    return op if named and op["session"] == profile.session_id and for_this_machine(op) else None


def _rows(data: dict[str, Any]) -> dict[str, dict[str, Any]]:
    found = data.get("rows")
    return {k: r for k, r in found.items() if isinstance(r, dict) and isinstance(r.get("op"), dict)
            and type(r.get("seq")) is int and type(r.get("until")) in (int, float)} if isinstance(found, dict) else {}


def waiting(profile: Any) -> list[dict[str, Any]]:
    """The requests not yet handed over, the first to expire first. Creates nothing."""
    rows = [r for r in _rows(_read(Path(profile.dir) / QUEUE)).values() if r.get("state") == "waiting"]
    return sorted(rows, key=lambda r: r["until"])


def asking(profile: Any, *, now: float | None = None) -> list[dict[str, Any]]:
    """Those that wait for the owner: ids, kinds and times, for NEEDS YOU and the command. From the files alone:
    it is asked where nothing may block, and permits nothing."""
    from .. import orchestration_schema as schema
    now = time.time() if now is None else now
    found = setting(str(profile.session_id))
    if found["mode"] != "ask" or found["participant"] != profile.participant_id:
        return []
    return [{"op_id": r["op"]["op_id"], "issuer": r["issuer"], "slot": r["op"]["body"].get("slot", ""),
             "agent_kind": r["op"]["body"].get("agent_kind", ""), "expires_at": r["until"],
             "asked_at": r["until"] - r["op"]["ttl_seconds"], "seq": r["seq"]}
            for r in waiting(profile) if r["until"] > now
            and found["approved"].get(r["op"]["op_id"]) != schema.digest(r["op"])]


def no_station(session_id: str) -> bool:
    """Does none answer here? One that is there and stuck does not either, and serves nobody."""
    from .station_ipc import StationClient, StationError, StationNotRunning
    try:
        StationClient.connect(session_id)
    except StationNotRunning:
        return True
    except (StationError, OSError):
        return False                                        # one is there, and said no: `hand_over` tells
    return False


def _alone(profile: Any, op_id: str) -> bool:
    """Note that the request found no station; True once it has found none for `NO_STATION`.

    NEVER FOR ONE THAT WAS HANDED TO A STATION. One that took it and whose answer was lost may be opening a window:
    called `unavailable` once that station had ended, whoever asked would ask again and have two agents. Such a
    request stays for a later pass, or ends with its own time."""
    now = time.time()
    with _file(Path(profile.dir) / QUEUE) as data:
        rows = _rows(data)
        if op_id not in rows or rows[op_id].get("tried"):
            return False
        since = rows[op_id].setdefault("alone_since", now)
        if type(since) not in (int, float) or since > now:  # damaged, or the clock was put back
            since = rows[op_id]["alone_since"] = now
        data["rows"] = rows
    return now - since >= NO_STATION


def _handing(profile: Any, op_id: str) -> bool:
    """Note, BEFORE it is handed to a station, that it was: afterwards is too late to know. True the first time."""
    with _file(Path(profile.dir) / QUEUE) as data:
        rows = _rows(data)
        first = op_id in rows and not rows[op_id].get("tried")
        if op_id in rows:
            rows[op_id].pop("alone_since", None)
            rows[op_id]["tried"] = True
        data["rows"] = rows
    return first


def _not_handed(profile: Any, op_id: str) -> None:
    """Take the note back. ONLY OF A FIRST ATTEMPT that is known to have been taken by nobody: the station was ending,
    or just gone. Kept, such a request was never called `unavailable`, and whoever asked waited out its whole time."""
    with _file(Path(profile.dir) / QUEUE) as data:
        rows = _rows(data)
        if op_id in rows:
            rows[op_id].pop("tried", None)
        data["rows"] = rows


def pass_once(profile: Any, *, offset: float = 0.0) -> None:
    """Hand over what may start, and say of the rest how it ended. Blocking. `offset`: the hub's
    clock less ours, since a request's lifetime is counted by the hub's.

    A row leaves the queue only once the station has the request, or the hub has its ending."""
    from . import station_forward as forward
    session_id = str(profile.session_id)
    found = setting(session_id)
    if (ours := found["mode"] != "off" and found["participant"] == profile.participant_id):
        if (shown := proof(session_id)) is None and not all(r["until"] <= time.time() + offset for r in waiting(profile)):
            return                                          # the hub does not say now: nothing starts, and nothing ends
    none = None                                             # asked once a pass, and only where something may start
    for row in waiting(profile):
        op, over = row["op"], row["until"] <= time.time() + offset
        why = admits(session_id, op, shown) if ours else "off"
        if why and not over and ours and _believed(setting(session_id), shown) == "ask":
            continue                                        # the owner may yet say yes
        if why or over:
            # NOBODY SAID YES, or not in time; or there was no station to start it.
            ended = {"state": "needs_local_action", "class": "denied"} if why else {"state": "unavailable", "class": "other"}
            if not forward.report_ending(profile, op, ended):
                continue                                    # the hub did not hear it: next pass
        elif none := no_station(session_id) if none is None else none:
            if not (_alone(profile, op["op_id"])
                    and forward.report_ending(profile, op, {"state": "unavailable", "class": "other"})):
                continue                                    # none yet, or the hub did not hear it: next pass
        else:
            first = _handing(profile, op["op_id"])
            if forward.hand_over(profile, op, row["issuer"], hub_seq=row["seq"], remote=True,
                                 not_taken=(lambda op_id=op["op_id"]: _not_handed(profile, op_id)) if first else None) is None:
                continue                                    # not known to be taken: next pass
        with _file(Path(profile.dir) / QUEUE) as data:
            rows = _rows(data)
            if op["op_id"] in rows:
                rows[op["op_id"]]["state"] = "done"
            data["rows"] = rows


__all__ = ["MODES", "admits", "approve", "asking", "begin", "believed", "for_status", "for_us", "no_station", "no_window", "note", "off_offer", "pass_once", "proof", "published", "set_mode",
           "setting", "waiting"]
