"""`collab remote-launch`: may other machines of this session start agents on this one? (S2.6)

    collab remote-launch               what is set, and what waits for you
    collab remote-launch ask           let them ask; each request waits for your yes
    collab remote-launch allow         let them, with no question each time
    collab remote-launch off           the default; from anywhere, at once
    collab remote-launch approve OP    one request that waits

THE OWNER'S TO SAY, with the enrolled key, in the approval window (`collab consent enrol` once a session).
The hub keeps that it was said, and the station believes its own setting only as far as that record goes: a
file that a program wrote, whatever it says, opens nothing (`client/remote_launch.py`). There is no other way
in: with no key enrolled it is refused, and a code typed at a terminal is not asked for instead. With the hub
away nothing starts for another machine. `off` closes the machine from anywhere, at once, and needs no key. It closes
the door and calls nobody back (review R14-7): a launch the station has already begun goes on (`BEGUN`).

WHAT IT DOES NOT STOP (`LIMIT`, said before each approval): a program running as you can start agents here itself.

A STATION STARTS THEM, one for each session on a machine, and only a command typed in a terminal can begin
it: that is how it knows where to open a window. It used to begin with the first agent its owner started
here, so an owner who had said «allow» was told that others could start agents, and none ever started. `ask`
and `allow` begin it, and say so plainly where that was not possible.

A request names a slot or an agent's kind. What runs is this machine's own setting for it (`team`,
`launch_profiles`); a slot that is not configured here, or is yours to start, starts nothing.
"""
from __future__ import annotations

import json
import time
from typing import Any

MEANS = {
    "ask": "members of this session on other machines may ask to start one of your configured agents here; "
           "nothing starts until you approve that request",
    "allow": "members of this session on other machines can start your configured agents here, with no question "
             "each time, on your accounts and in your folders",
    "off": "no other machine can start anything here",
}


ALLOWED = {"ask": "allowed once you approve each request", "allow": "allowed"}

#: Said where nothing here can open a window.
NOTHING_YET = ("BUT NOTHING CAN START HERE YET: {why}. Until that is put right, whoever asks is answered `unavailable`. "
               "Type `collab remote-launch {mode}` again inside tmux")


#: The station has a terminal, and it has ended since.
GONE = "the tmux session its station opened windows in has ended, or is not known any more"


def _window_gone(session: str) -> bool:
    """Asked of the station, which looks now and keeps what it finds. One from an older build does not know the question."""
    from .client.station_ipc import StationClient, StationError
    try:
        return StationClient.connect(session)._call("window").get("gone") is True
    except (StationError, OSError, AttributeError):
        return False


def _station(session: str) -> str:
    """Begin this session's station, with the terminal this command is typed in; "" when it can open a window, else why not."""
    from .client.station_ipc import StationClient, StationError
    from .launch_cli import TerminalUnclear, _as_data, terminal_line
    from .runtime_settings import get
    try:
        _, can, context = terminal_line(str(get("terminal_backend")))
        unclear = ""
    except TerminalUnclear as error:
        can, context, unclear = False, None, str(error)
    try:
        # WITHOUT A TERMINAL NONE IS BEGUN: it could open nothing, and would stand there as though it could.
        # One that runs already may have a terminal from before.
        client = StationClient.ensure(session, terminal=_as_data(context), offers=True) if can else StationClient.connect(session)
        terminal = client.status().get("terminal")
    except (StationError, OSError) as error:                # the setting stands already: said, and no traceback
        if can:
            return f"its station did not start ({error})"
        return "no station runs, and " + (f"this terminal could not be told for certain ({unclear})" if unclear else
                                          "this command is not typed in a terminal that can open a window for one")
    if isinstance(terminal, dict) and terminal.get("automation"):
        return GONE if _window_gone(session) else ""
    return "the station that runs has no terminal in which it could open a window"


LIMIT = ("this keeps a program from opening the machine to OTHERS without your key. One that runs as you, and holds "
         "your participant's token, can still start agents here itself, without collab")


#: Said before the approval too: the hub serves `station` to whoever may ask for a launch (`server/capabilities.py`).
SEEN = ("whoever may ask for a launch in this session can read that this machine takes them, and whether you approve each "
        "one: every member, or the orchestrator alone where there is one")


def add_parser(sub: Any, add_session_flag: Any, func: Any) -> None:
    """The `collab remote-launch` parser; cli.py calls this with its own helpers."""
    p = sub.add_parser("remote-launch", help="let other machines of this session start agents here, or not (default: off)")
    p.add_argument("action", nargs="?", default="show", choices=("show", "ask", "allow", "off", "approve"))
    p.add_argument("op", nargs="?", metavar="OP", help="with approve: the request's id")
    p.add_argument("--json", action="store_true", help="print the answer as JSON")
    add_session_flag(p)
    p.set_defaults(func=func)


def _names(profile: Any) -> dict[str, str]:
    from .cli import _roster_names
    return _roster_names(profile)


def _asked_for(row: dict[str, Any]) -> str:
    slot, kind = row.get("slot"), row.get("agent_kind")
    return f"slot {slot}" if slot else f"an agent of the kind {kind}"


#: What `off` does not do, said to whoever turns it off.
BEGUN = ". One that is being started already is not stopped: close its window for that"

#: Characters of the brief that are shown: what is wanted, in a line or three. The whole is in the conversation.
BRIEF_SHOWN = 300

NEXT = {
    "no_approval_surface": "",
    "another_machine": "run it on that machine, once its listener has joined",
    "not_waiting": "`collab remote-launch` lists the requests that wait",
}


def _age(asked_at: Any) -> str:
    """How long ago, by this machine's clock; a request lives an hour at most."""
    minutes = int((time.time() - asked_at) // 60) if type(asked_at) in (int, float) else -1
    return "" if minutes < 0 else "asked just now" if minutes < 1 else f"asked {minutes} min ago"


def _words(profile: Any, row: dict[str, Any]) -> str:
    """The brief, read from the inbox to be shown and kept nowhere: the queue and the station never have it."""
    from .client.inbox import Inbox
    try:
        inbox = Inbox(profile.dir)
        found = inbox.after(int(row["seq"]) - 1, 1)
        said = found[0].body["op"]["body"].get("brief") if found and found[0].body["op"]["op_id"] == row["op_id"] else ""
    except Exception:                                         # noqa: BLE001 – it is shown where it can be read
        return ""
    return " ".join(said.split())[:BRIEF_SHOWN] if isinstance(said, str) else ""


def _slot_of(payload: dict[str, Any]) -> str:
    """The slot or kind that the reviewed words name, as `_asked_for` says it; "" for a setting."""
    return str(payload.get("starts") or "").split(",", 1)[0].split(" (", 1)[0]


def _granted(hub: Any, profile: Any, wanted: dict[str, Any], say: Any, starts: str = "") -> dict[str, Any]:
    """The hub's record once the person approved exactly `wanted` in the window; else it raises."""
    from .standby_cli import gesture
    from .client.hub_client import OpRefused
    from .standby_cli import _Said
    try:
        prepared = hub.remote_launch("prepare", wanted)
    except OpRefused as exc:
        if exc.status == 404 and exc.code == "refused":           # no such route at all: an older hub
            raise _Said("not_supported", "this session's host runs a collab that keeps no approval of remote launches, so "
                                         "this machine stays closed to them; its owner updates it with `collab update`") from None
        raise
    names = [k for k in ("machine", "mode", "op_id", "digest") if k in wanted]

    def show(payload: dict[str, Any]) -> None:
        for key, label in (("means", "what that means"), ("until", "until"), ("asked_by", "asked by"), ("starts", "starts")):
            if payload.get(key):
                say(f"{label}: {payload[key]}")
        if "mode" in wanted:
            say(f"who can see it: {SEEN}")
        say(f"what your key does not stop: {LIMIT}")
        say("the approval window is open: read it there, and approve or decline it yourself")
    request_id, receipt = gesture(hub, prepared, "remote-launch", lambda p: all(p[k] == wanted[k] for k in names) and _slot_of(p) == starts,
                                  show, profile, "nothing was changed")
    return hub.remote_launch("grant", {**wanted, "approval_request_id": request_id, "receipt": receipt})


def run(args: Any, profile: Any) -> int:
    from . import cli as c
    from .client import remote_launch as remote
    from .protocol import scrub
    action, as_json, session = args.action, bool(getattr(args, "json", False)), str(profile.session_id)

    def answer(state: str, detail: str, code: int = 0, **more: Any) -> int:
        if as_json:
            print(json.dumps({"state": state, "detail": detail, **more}))
        else:
            (c.ok if code == 0 else c.fail)(scrub(detail))
        return code

    if action != "approve" and args.op:
        return answer("usage", f"`{action}` takes no request id", 2)
    now, found = remote.setting(session), remote.asking(profile)
    if action == "show":
        if as_json:
            print(json.dumps({**{k: now[k] for k in ("mode", "participant")}, "yours": bool(remote.believed(profile)),
                              **({"window": False} if now["mode"] != "off" and _window_gone(session) else {}),
                              "waiting": found}))
            return 0
        print(f"remote launches: {now['mode']}  ·  {MEANS[now['mode']]}")
        shown = remote.proof(session) if now["mode"] != "off" else None
        if now["mode"] != "off" and shown is not None and shown["mode"] != now["mode"]:
            print(c.dim("  but no approval by your enrolled key stands for it, so NOTHING STARTS: "
                        f"`collab remote-launch {now['mode']}` asks for one"))
        elif now["mode"] != "off" and shown is None:
            print(c.dim("  the hub could not be asked for your approval just now; while it cannot, nothing starts for another machine"))
        if now["mode"] != "off" and remote.no_station(session):
            print(c.dim(f"  no station runs here, so NOTHING STARTS: type `collab remote-launch {now['mode']}` inside tmux to begin one"))
        elif now["mode"] != "off" and _window_gone(session):
            print(c.dim(f"  {ALLOWED[now['mode']]}, but there is no window to start in: {GONE}. "
                        f"Type `collab remote-launch {now['mode']}` inside tmux to give it one"))
        names = _names(profile)
        if now["mode"] != "off" and now["participant"] != profile.participant_id:
            print(c.dim(scrub(f"  carried out by {names.get(now['participant']) or now['participant']}, not by this participant")))
        for row in found:
            print(scrub(f"  {names.get(row['issuer']) or row['issuer']} asks for {_asked_for(row)}, {_age(row['asked_at'])}, "
                        f"{max(0, int((row['expires_at'] - time.time()) // 60))} min left  ·  "
                        f"collab remote-launch approve {row['op_id']}"))
            if words := _words(profile, row):
                print(c.dim(scrub(f"    their words for it, which nobody has checked: «{words}»")))
        return 0
    if action == "off":
        # THE FILE FIRST: from here on nothing starts, whatever becomes of the rest.
        remote.set_mode(session, "off", "")
        # The station that `allow` or `ask` began, unless it has an agent; the next launch typed here begins one again.
        from .client import station_end
        ended = station_end.end(session, listeners=False)
        after = f". {ended.line}" + (f" ({ended.how})" if ended.how else "") if ended else ""
        more = {"station": ended.state} if ended else {}
        try:
            with c._client(profile) as hub:
                hub.remote_launch("off")
        except Exception as exc:                              # noqa: BLE001 – the machine is closed either way
            if now["mode"] == "off":
                return answer("off", f"remote launches: off; {MEANS['off']}{after}", **more)
            return answer("off", f"remote launches: off; {MEANS['off']}. The hub could not be told ({type(exc).__name__}): "
                                 "its record of your approval stands until you run this again" + BEGUN + after, hub_told=False, **more)
        return answer("off", f"remote launches: off; {MEANS['off']}{BEGUN if now['mode'] != 'off' else ''}{after}", **more)
    if not profile.participant_id:
        return answer("no_participant", "this participant has no id in the session yet; start its listener first", 1)
    from . import orchestration_schema as schema, peers
    row = next((r for r in remote.waiting(profile) if r["op"]["op_id"] == args.op), None) if action == "approve" else None
    if action == "approve" and (row is None or not any(r["op_id"] == args.op for r in found)):
        return answer("not_waiting", "no request with that id waits for you; `collab remote-launch` lists those that do", 1)
    def opened(detail: str) -> int:
        """`ask` or `allow` stands: with a station to carry it out, or with the reason why none can."""
        why = _station(session)
        return answer(action, f"{detail}. {NOTHING_YET.format(why=why, mode=action)}" if why else detail,
                      station=not why, **({"station_why": why} if why else {}))
    say = (lambda text: None) if as_json else (lambda text: print(c.dim(scrub(f"  {text}"))))

    def work() -> int:
        with c._client(profile) as hub:
            if action == "approve":
                op, digest = row["op"], schema.digest(row["op"])
                about = next(r for r in found if r["op_id"] == args.op)
                say(_age(about["asked_at"]))
                if words := _words(profile, about):
                    say(f"their words for it, which nobody has checked: «{words}»")
                # WHAT IT STARTS IS THE HUB'S TO SAY, from the request it recorded, and it is held here to the
                # one queued on this machine: neither side can put other words before the person.
                _granted(hub, profile, {"machine": peers.machine_id(), "op_id": op["op_id"], "digest": digest}, say,
                         starts=_asked_for(op["body"]))
                if not remote.approve(session, op["op_id"], digest):
                    return answer("changed", "not approved: this machine no longer asks; look again with `collab remote-launch`", 1)
                if _window_gone(session):
                    return answer("approved", f"approved, but there is no window to start it in: {GONE}. "
                                              f"Type `collab remote-launch {now['mode']}` inside tmux, and have it asked for again", 1)
                return answer("approved", "approved; the listener starts it within seconds")
            standing = hub.remote_launch() if now["mode"] == action else {}
            if (now["mode"] == action and now["participant"] == profile.participant_id
                    and (standing.get("mode"), standing.get("machine")) == (action, peers.machine_id())):
                return opened(f"remote launches: {action} already; {MEANS[action]}")
            if now["mode"] != "off" and now["participant"] != profile.participant_id:
                say("the participant that carried them out until now no longer will")
            _granted(hub, profile, {"machine": peers.machine_id(), "mode": action}, say)
        remote.set_mode(session, action, profile.participant_id, str(profile.home))
        return opened(f"remote launches: {action}; {MEANS[action]}")
    from .standby_cli import answered
    return answered(work, profile, as_json, NEXT)


__all__ = ["add_parser", "run"]
