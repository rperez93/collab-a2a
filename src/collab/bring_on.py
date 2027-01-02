"""`collab bring --on NAME`: an agent on ANOTHER member's machine, asked for by a person (S2.6).

The launch itself is older than this command: the hub routes a request that names a machine to the one member there
whose key opened it, and that member's station starts the agent (`server/remote_launch.py`, `client/remote_launch.py`).
Only a program could send such a request. This is the way in, and nothing more: it brings no authority of its own, asks
the other machine no new question, and starts nothing.

NAME IS A MEMBER, never an address and never a machine's id: that is what a person knows, and what the hub vouches for.

NO SUBSTITUTE. Refused or unavailable there, nothing starts here; and nothing of collab's own – auto-start, a retry, a
review pass – comes this way by itself. A launch on somebody else's machine spends THEIR accounts, so a person has asked
for it or it is not made.

WHAT IS SAID IS WHAT WAS HEARD. The states are the hub's record of the request, each with the hub's own time. An end is
shown with the class that came with it, and with the words where they are one of Collab's own sentences. Where one class stands for several causes, the line says what that
machine's owner can type to see which; it does not pick one.

THE WAIT is for something this machine does not control – a hub, and through it another person – so it has four bounds:
2 MiB and 15 seconds on one answer (`HubClient._bounded_request`), a page a second and so many pages to catch up
(`EVERY`, `CATCH_UP`), and the request's own lifetime on the whole, by a clock of ours – or `WATCH`, where a person has to say yes first: then the
command ends with the request still open, and this participant's listener tells how it came out (`Outbox.tell_of`).
"""
from __future__ import annotations

import time
from typing import Any, Callable

from . import unheard
from .client.station_forward import TAKEN_BACK, sentence

#: Seconds between two looks at the feed. A launch takes some ten seconds and a person's yes minutes; a look is one read
#: by an index at the hub.
EVERY = 1.0
#: A page that has more behind it is followed at once, this often in all, and no longer: a request asked about an hour
#: later stands behind that hour's operations. Without the limit a hub that always says «more» had this command parse
#: 2 MiB as fast as it could for the request's whole life.
CATCH_UP, AT_ONCE = 50, 0.05
#: Past the request's own end, for the word of how it ended: the hub says that of a request nobody spoke of 10 to 20
#: seconds after it (`remote_launch.GRACE` and `SWEEP_SECONDS`). Stopped at the end itself, the command said «not known»
#: of every request that a moment later was «unavailable».
LAST_WORD = 25.0
#: For this participant's listener to hand the brief over, once the agent has joined. It hears of it on its feed.
BRIEF_WITHIN = 15.0
#: And how old a `joined` is when it is asked about again later. A figure of its own: the hub's stamps are whole seconds, and
#: held against a shorter wait a brief handed over just now was one of «later», without its time.
LATER = 15.0

#: WHERE A PERSON IS ASKED FOR A YES the request lives the contract's whole hour (`TTL_MAX`): five minutes are time for a
#: program, not for somebody who has to come to a keyboard (Q13). With `allow` nobody has to, and it stays the five minutes.
#: NO TERMINAL IS HELD FOR AN HOUR. A minute is watched: somebody who sits there answers in it, somebody who does not will
#: not in two either, and it is half of the two minutes after which an agent's own tool cuts a command off.
WATCH = 60.0
#: How the command leaves: `joined` alone is 0; every other end is 1, and a wrong use 2.
STILL_WAITING = 3
#: `take_back` has no operation in the contract and needs none: whoever asked may report how it ended, and the first ending stands.

ENDS = ("joined", "failed", "unavailable", "needs_local_action")
SAID = {"reserved": "taken by their station", "started": "started there", "failed": "failed there",
        "unavailable": "unavailable there", "needs_local_action": "needs somebody at that machine"}

#: The contract's classes (`ERROR_CLASSES`) in words. «other» is what a station says that gives no reason.
WHY = {"rate_limit": "a limit of its provider", "auth": "it is not logged in there", "model": "its model",
       "network": "a connection was missing", "missing_cli": "the agent's program is not installed there",
       "no_profile": "nothing is set up there for that slot or kind", "denied": "it is not allowed there",
       "capacity": "no room there", "stale_target": "what it was for has changed", "timeout": "no word in time",
       "other": "their machine gave no reason"}

#: What would change an end, in words the asker can pass on, by its class. Never a guess at which cause it was.
LOOK = "`collab remote-launch`, typed there by its owner, shows what is set, what waits for a yes and whether a station runs"
CHANGE = {"denied": LOOK + ". A session can also be closed to agents from other machines (`collab mode`)",
          "no_profile": "its owner sets the slot up there: `collab config team`",
          "missing_cli": "its owner installs that agent there, or names its program in `collab config launch_profiles`",
          "auth": "its owner logs that agent in there", "capacity": "its owner closes an agent there, or allows more"}
OPENS = ("that machine's owner can let others ask: `collab remote-launch ask` (each request waits for their yes) or "
         "`collab remote-launch allow`, typed there")


#: Said before the request is sent, of a machine the hub tells the asker is open.
OPEN = {"ask": "that machine takes launches, and its owner is asked each time",
        "allow": "that machine takes launches, and its owner is not asked each time"}


class NotSent(ValueError):
    """Why nothing was sent, said to the person as it is."""


def _clock(at: Any) -> str:
    """The hub's stamp, or seconds of its clock, as this machine's time of day."""
    from .protocol import local_clock
    if isinstance(at, (int, float)):
        at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(at))
    return local_clock(at if isinstance(at, str) else "", "%H:%M:%S") or "--:--:--"


def _seconds(at: Any) -> float:
    """The hub's stamp in seconds of its clock; 0.0 for one that says nothing."""
    from calendar import timegm
    try:
        return float(timegm(time.strptime(str(at), "%Y-%m-%dT%H:%M:%SZ")))
    except (ValueError, OverflowError):
        return 0.0


def _roster(hub: Any) -> dict[str, Any]:
    from .client.hub_client import ROSTER_MOST, HubError
    from .protocol import EXT_PREFIX
    said = hub._bounded_request("GET", f"{EXT_PREFIX}/participants", maximum=ROSTER_MOST, label="roster")
    rows = said.get("participants") if isinstance(said, dict) else None
    if not isinstance(rows, list):
        raise HubError("the hub's roster is malformed")
    return {"rows": [row for row in rows if isinstance(row, dict) and isinstance(row.get("id"), str)
                     and isinstance(row.get("name"), str)],
            "orchestrator": said.get("orchestrator_id"), "mode": said.get("mode"), "hub_time": unheard.hub_now(said)}


def _entry(hub: Any, row: dict[str, Any]) -> dict[str, Any]:
    """One member's own row of the capabilities, with the hub's clock less ours in `offset`; {} for one that cannot be read.
    By the number of that one row, so that one row is read."""
    from .client.hub_client import HubError
    rev = row.get("cap_rev")
    if type(rev) is not int or rev < 1:
        return {}
    try:
        page = hub.capabilities(since=rev - 1, limit=1)
        found = next((r for r in page["participants"] if r.get("id") == row["id"]), None)
        served = page.get("served_at")
        # A CLOCK, and not a number no calendar has: `NaN` and 1e300 are both JSON to Python, and ended the command
        # in a traceback at the first line with a time in it. Five years is far past any clock that is only wrong.
        clock = type(served) in (int, float) and abs(served - time.time()) < 5 * 365 * 86400
        return {**(found or {}), **({"offset": float(served) - time.time()} if clock else {})}
    except (HubError, OSError, KeyError, TypeError, AttributeError):
        return {}


def _mode(entry: dict[str, Any]) -> str:
    """`ask` or `allow` as that member's machine is open; "" where the hub does not say."""
    doc = entry.get("capabilities")
    station = doc.get("station") if isinstance(doc, dict) else None
    mode = station.get("remote_launch") if isinstance(station, dict) else None
    return mode if mode in ("ask", "allow") else ""


def _name_of(rows: list[dict[str, Any]], pid: Any) -> str:
    return next((row["name"] for row in rows if row["id"] == pid), "")


def _kept(profile: Any, op_id: str) -> tuple[dict[str, Any] | None, str]:
    """The request of that id as this participant sent it, and what became of the sending, for a day after its answer;
    (None, "") for one not known here."""
    from .client.operations import Outbox
    box = Outbox(profile.dir)
    row = box.get(op_id) if op_id and box.path.exists() else None
    return (None, "") if row is None or row["op"].get("unreadable") else (row["op"], row["state"])


def _operation(profile: Any, name: str, machine: str, body: dict[str, str], request_id: str, asks: bool) -> dict[str, Any]:
    from . import orchestration_schema as schema
    from .launch_cli import _with_policy
    if "slot" not in body and "agent_kind" not in body:
        # THEIR slots are not known here, and the one free slot of our own team says nothing of them.
        raise NotSent(f"say which: --agent KIND, or --slot SLOT as {name}'s machine calls it")
    op = _with_policy(profile, {"op_id": request_id or schema.new_op_id(), "kind": "launch.request",
                                "session": profile.session_id, "target": {"machine": machine}, "body": body,
                                **({"ttl_seconds": schema.TTL_MAX} if asks else {})})
    try:
        schema.validate(op)
    except schema.Invalid as invalid:
        raise NotSent(f"not a request collab can send ({invalid})") from None
    return op


def _is_here(profile: Any, pid: str) -> bool:
    """Is this member one of THIS machine's own? Asked of this machine: me, or a listener that runs here (`private_records`).

    NEVER OF THE ROSTER. What it says of a machine is each member's own word, and everybody can read everybody's: a member
    that gave the asker's id as its own had two agents started on the asker's machine and accounts, by an asker who had
    asked for its machine (review M1)."""
    from .routes import private_records
    return pid == profile.participant_id or any(one.participant_id == pid for one in private_records(profile.session_id))


def _aim(hub: Any, row: dict[str, Any], rows: list[dict[str, Any]]) -> tuple[str, str]:
    """The machine a request to this member goes to, and how it is open to us ("" where the hub does not say); or `NotSent`.

    BY THE HUB'S RECORD OF WHOSE KEY OPENED IT, which has to be this member's, or that of the member it was brought in by.
    By the member's word alone it was another's machine that was asked and another who paid (review S1)."""
    from . import peers
    name, entry = row["name"], _entry(hub, row)
    said = entry.get("machine") if isinstance(entry.get("machine"), dict) else {}
    machine, by = said.get("id"), said.get("by")
    if not isinstance(machine, str) or not machine or not isinstance(by, str) or not by:
        raise NotSent(f"which machine is {name}'s could not be established: nobody's key has opened one that {name} is on; {OPENS}")
    launched = row.get("launched") if isinstance(row.get("launched"), dict) else {}
    if by not in (row["id"], launched.get("party"), launched.get("counted_with")):
        raise NotSent(f"which machine is {name}'s could not be established: the one it says it is on was opened by "
                      f"{_name_of(rows, by) or 'somebody else'}'s key, and that member would pay")
    if machine == peers.machine_id():
        raise NotSent(f"which machine is {name}'s could not be established: it says that it is on this one, and no listener here is "
                      f"{name}'s. To start an agent here, leave `--on` out")
    owner = row if by == row["id"] else next((one for one in rows if one["id"] == by), row)
    return machine, _mode(entry if owner is row else _entry(hub, owner))


def run(profile: Any, name: str, *, brief: str = "", slot: str = "", agent: str = "", request_id: str = "",
        out: Callable[[str], None] | None = None) -> int | None:
    """Ask for it and say what becomes of it; the command's status. None where NAME is on THIS machine: said, and the
    caller starts it here as it always has."""
    from . import launch_cli
    from .client.hub_client import HubError
    from .client.operations import Outbox
    from .protocol import scrub

    def say(text: str) -> None:
        # AT ONCE, also into a pipe: an agent that runs this reads each state as it comes and not all of them at the end.
        (out or (lambda line: print(line, flush=True)))(scrub(text))

    body = {**({"brief": brief} if brief else {}), **({"slot": slot} if slot else {"agent_kind": agent} if agent else {})}
    # THE REQUEST AS IT WAS SENT, not as it would be built now: a session's policy that moved in between made the same words
    # «other content» to the hub, and whoever asked how it had ended was refused. NOT ONE THAT WAS REFUSED, or withdrawn:
    # it was never recorded, and sent as it was it met the same refusal for ever (review S3).
    kept, was = _kept(profile, request_id)
    if kept is not None and was in ("refused", "withdrawn"):
        old = kept.get("body") if isinstance(kept.get("body"), dict) else {}
        body = body if "slot" in body or "agent_kind" in body else {**{k: v for k, v in old.items() if k in ("slot", "agent_kind", "brief")}, **body}
        Outbox(profile.dir).anew(request_id)
        kept, was = _kept(profile, request_id)
    op: dict[str, Any] | None = None
    try:
        with launch_cli._hub(profile) as hub:
            found: dict[str, Any] = {"rows": [], "orchestrator": None, "hub_time": 0.0}
            there = kept is not None and kept.get("kind") == "launch.request" and bool((kept.get("target") or {}).get("machine"))
            try:
                found = _roster(hub)
            except (HubError, OSError) as error:
                if not there:
                    # WHOLE, as far as our own reasons go, as `bring --to` gives it: at 200 characters it ended in «This request was n».
                    raise NotSent(f"who is in the session could not be read ({str(error)[:600]})") from None
            mode = ""
            if there:
                # HOW IT ENDED CAN BE ASKED WHOEVER HAS LEFT SINCE, and whatever machine NAME says it is on now: the id is enough.
                if any(kept["body"].get(key) != value for key, value in body.items()):
                    raise NotSent(f"{request_id} is another request: `--request` asks about the same one again. For a new one leave it out")
                op = kept
                say(f"asking how {request_id} stands: {_what(op)}, asked for on {name}'s machine")
            else:
                rows = [row for row in found["rows"] if row["name"] == name]
                if len(rows) != 1:
                    raise NotSent(f"nobody in this session is called {name}; `collab who` lists who is")
                if _is_here(profile, rows[0]["id"]):
                    say(f"{name} is on this machine: the agent is started HERE, from your own settings and on your accounts")
                    return None
                if kept is not None:
                    raise NotSent(f"{request_id} is another request, for this machine. For a new one leave `--request` out")
                if rows[0].get("present") is not True:
                    raise NotSent(f"{name} is not here now, and only their machine could start it")
                if quiet := unheard.said(rows[0], found["hub_time"]):
                    raise NotSent(f"{name}'s machine was {quiet}, though its connection is open: it may be asleep or cut off, and what is "
                                  f"asked of it now would lie there. Wait a minute and type this again; if it stays so, ask {name} to look at "
                                  "that machine")
                machine, mode = _aim(hub, rows[0], found["rows"])
                op = _operation(profile, name, machine, body, request_id, asks=mode == "ask")
                say(f"asking {name}'s machine for {_what(op)}{', with your brief' if op['body'].get('brief') else ''}: their station "
                    "starts it, from their settings and on their accounts. Nothing starts on this machine")
                if mode in OPEN:
                    say(f"  {OPEN[mode]}")
            answer: dict[str, Any] = {}
            state, said = launch_cli.request(profile, op, heard=answer)
            if state != "refused":
                Outbox(profile.dir).tell_of(op["op_id"], name)
            if state != "requested":
                say(f"  {said}")
                if state == "refused" and answer.get("code") != "op_id_reused":     # that id's own request may have started one
                    say(f"  nothing was started, there or here{_who_may(answer, found)}")
                return 1
            return _Watch(profile, hub, op, answer.get("operation") or {}, name, found["rows"], say).run()
    except KeyboardInterrupt:
        say(_stopped(profile, name, op))
        return 130
    except NotSent as why:
        # «NOTHING WAS STARTED» only of a request that is not known here: one that is may have started an agent.
        say(f"collab: {why}. Nothing was sent now, and " + (f"{request_id} stands as it was" if kept is not None else "nothing was started"))
        return 1


def _what(op: dict[str, Any]) -> str:
    return f"slot {op['body']['slot']}" if op["body"].get("slot") else f"an agent of the kind {op['body'].get('agent_kind')}"


def _stopped(profile: Any, name: str, op: dict[str, Any] | None) -> str:
    """What Ctrl-C leaves behind. A request stopped while it was being sent stayed in the outbox with not a word said: this
    participant's listener sent it, and an agent started on somebody's accounts after the person had stopped (review S4)."""
    from .client.operations import Outbox
    box = Outbox(profile.dir)
    row = box.get(op["op_id"]) if op is not None and box.path.exists() else None
    if op is None or row is None:
        return "  stopped. Nothing was sent, and nothing was started"
    if row["state"] == "queued" and (left := box.withdraw(op["op_id"])):
        if left == "unsent":
            return f"  stopped before it was sent: {op['op_id']} is taken back, and nothing was started"
        with_box = "it was sent, nobody answered, and your listener sends it again until the hub does"
    elif row["state"] in ("refused", "withdrawn", "expired"):
        return f"  stopped. {op['op_id']} was not taken by the hub, and nothing was started"
    else:
        with_box = "" if row["state"] == "recorded" else "it was being sent, and your listener sends it again until the hub answers"
    box.tell_of(op["op_id"], name)
    return (f"  no longer watched; the request {'may go' if with_box else 'goes'} on{': ' + with_box if with_box else ''}. "
            f"{_ask(name, op)}; `collab bring --take-back {op['op_id']}` takes it back")


def _ask(name: str, op: dict[str, Any]) -> str:
    return f"`collab bring --on {name} --request {op['op_id']}` asks how it stands and starts nothing twice"


def take_back(profile: Any, op_id: str, *, out: Callable[[str], None] | None = None) -> int:
    """End a request of one's own that waits on another machine. Nothing is started by it, and a yes that comes later
    starts nothing (`client/remote_launch.admits`)."""
    from . import launch_cli, orchestration_schema as schema
    from .client.hub_client import HubError, OpRefused
    from .client.operations import Outbox
    from .protocol import scrub
    say = lambda text: (out or print)(scrub(text))            # noqa: E731
    op, was = _kept(profile, op_id)
    if op is None or op.get("kind") != "launch.request" or not (op.get("target") or {}).get("machine"):
        say(f"collab: {op_id} is no request of yours to another machine that is known here; nothing was changed")
        return 1
    box = Outbox(profile.dir)
    if was == "queued":
        # KEPT FROM GOING OUT FIRST, so that the listener does not send it behind this.
        if (left := box.withdraw(op_id)) == "unsent":
            box.told_away(op_id)
            say(f"taken back: {op_id} had not been sent, and nothing was started")
            return 0
        if not left:
            say(f"collab: {op_id} is being sent at this moment; type it again in some twenty seconds")
            return 1
    elif was in ("refused", "withdrawn"):
        say(f"{op_id} was never taken by the hub, and nothing was started")
        return 0
    seq = (((box.get(op_id) or {}).get("answer") or {}).get("operation") or {}).get("seq")
    seq = seq if type(seq) is int else 1                    # sent with no answer: looked for from the beginning
    try:
        with launch_cli._hub(profile) as hub:
            watch = _Watch(profile, hub, op, {"seq": seq}, "", [], lambda text: None)
            for _ in range(CATCH_UP):
                more, ended = watch._look()
                if ended is not None or not more:
                    break
            if watch.silent:
                raise HubError("the hub does not answer")
            if ended is None and watch.state:
                say(f"collab: too late to take back: it is «{SAID.get(watch.state, 'not known')}». An agent may be there; "
                    "that machine's owner closes it")
                return 1
            if ended is None:
                try:
                    hub.submit_op({"op_id": schema.new_op_id(), "kind": "launch.status", "session": profile.session_id,
                                   "body": {"of": op_id, "state": "unavailable", "detail": TAKEN_BACK}})
                except OpRefused as no:
                    if no.code == "unknown_operation":
                        box.withdraw(op_id, never_arrived=True)
                        box.told_away(op_id)
                        say(f"taken back: {op_id} never reached the hub, and nothing was started")
                        return 0
                    if no.code != "expired":
                        raise
                # WHAT STANDS, and not what was sent: their station may have taken it in the same moment, and the first ending is the one.
                for _ in range(CATCH_UP):
                    more, ended = watch._look()
                    if ended is not None or not more:
                        break
    except (HubError, OSError) as error:
        say(f"collab: not known to be taken back ({str(error)[:600]}); type it again")
        return 1
    if ended is None:
        say(f"collab: {op_id} was over already; nothing was changed")
        return 1
    if ended[1].get("detail") == TAKEN_BACK:
        box.told_away(op_id)
        say(f"taken back: {op_id}. A yes that comes now starts nothing")
        return 0
    say(f"collab: too late to take back: {'it has joined' if ended[1]['state'] == 'joined' else SAID[ended[1]['state']]}")
    return 1


def _who_may(answer: dict[str, Any], found: dict[str, Any]) -> str:
    if answer.get("code") == "no_executor":
        return f"; {OPENS}"
    if answer.get("code") == "stale_policy":
        return "; the session's policy had just changed: type the same again in some ten seconds, once your listener has read it"
    if answer.get("code") == "not_orchestrator" and (who := _name_of(found["rows"], found["orchestrator"])):
        return f"; in this session {who} may ask for it, and nobody else"
    return ""


class _Watch:
    """One request, from the hub's record of it to its end."""

    def __init__(self, profile: Any, hub: Any, op: dict[str, Any], recorded: dict[str, Any], name: str,
                 rows: list[dict[str, Any]], say: Callable[[str], None]) -> None:
        from . import orchestration_schema as schema
        self.profile, self.hub, self.op, self.name, self.rows, self.say = profile, hub, op, name, rows, say
        seq = recorded.get("seq")
        self.cursor = max(0, seq - 1) if type(seq) is int else 0
        self.executor = recorded.get("executor")
        self.ttl = int(op.get("ttl_seconds") or schema.TTL_DEFAULT)
        self.over = time.monotonic() + self.ttl      # the end of its life: brought forward once the hub's stamps are known
        self.offset = 0.0                   # the hub's clock less ours
        self.state, self.asks, self.asked_at, self.silent = "", False, "", False
        self.clocks = False                 # is that known?
        self.leave = time.monotonic() + WATCH       # only where a person is asked, and only until they have answered

    def line(self, at: Any, text: str) -> None:
        self.say(f"  {_clock(at)}  {text}")

    def run(self) -> int:
        self._their_mode()
        ended, more, quick, waits_said = None, True, CATCH_UP, False
        while ended is None:
            more, ended = self._look()
            if ended is not None:
                break
            if not more and self.asks and not self.state and not waits_said and time.monotonic() < self.over:
                waits_said = True
                until = _clock(_seconds(self.asked_at) + self.ttl)[:5] if self.asked_at else ""
                self.line(time.time() + self.offset, f"waiting for their person's yes{', until ' + until if until else ''}: `collab remote-launch approve "
                                                     f"{self.op['op_id']}`, typed there by that machine's owner")
            if time.monotonic() >= self.over + LAST_WORD or (self.state == "uncertain" and time.monotonic() >= self.over):
                return self._not_known()
            if self.asks and not self.state and not more and time.monotonic() >= self.leave and time.monotonic() < self.over:
                return self._still_waiting()
            quick -= more
            time.sleep(AT_ONCE if more and quick > 0 else EVERY)
        from .client.operations import Outbox
        Outbox(self.profile.dir).told_away(self.op["op_id"])            # said here, and so by nobody else
        return self._joined(*ended) if ended[1]["state"] == "joined" else self._ended(*ended)

    def _their_mode(self) -> None:
        """Does the machine that has it ask its owner each time? Read anew: it may be another member's that carries it out,
        and what was read before the request may have changed."""
        entry = _entry(self.hub, next((r for r in self.rows if r["id"] == self.executor), {}))
        self.asks, self.offset, self.clocks = _mode(entry) == "ask", entry.get("offset", 0.0), "offset" in entry

    def _look(self) -> tuple[bool, tuple[Any, dict[str, Any]] | None]:
        """One page: is there more behind it, and has the request ended?"""
        from .client.hub_client import HubError
        try:
            page = self.hub.ops_feed(self.cursor)
        except (HubError, OSError) as error:
            if getattr(error, "status", 0) in (401, 403):
                self.say("  the hub no longer answers this participant")
                self.over = time.monotonic() - LAST_WORD        # it will never be told: not waited for
            elif not self.silent:
                self.say("  the hub does not answer just now; it is asked again until the request has ended")
            self.silent = True
            return False, None
        self.silent = False
        for item in page["operations"]:
            if (ended := self._read(item)) is not None:
                return False, ended
        top = page.get("committed_seq")
        moved, self.cursor = page["cursor"] > self.cursor, max(self.cursor, page["cursor"])
        return moved and type(top) is int and top > self.cursor, None

    def _read(self, item: Any) -> tuple[Any, dict[str, Any]] | None:
        event = item.get("event") if isinstance(item, dict) else None
        inner = event.get("body") if isinstance(event, dict) else None
        op = inner.get("op") if isinstance(inner, dict) else None
        if not isinstance(op, dict) or not isinstance(op.get("body"), dict):
            return None
        at, said = event.get("ts"), op["body"]
        if op.get("op_id") == self.op["op_id"] and not self.asked_at:
            self.asked_at = at if isinstance(at, str) else ""
            self._ends_at()
            by = _name_of(self.rows, self.executor)
            self.line(at, f"requested{f', of {by}, whose machine that is' if by and by != self.name else ''}   [{self.op['op_id']}]")
        elif op.get("kind") == "launch.status" and said.get("of") == self.op["op_id"] and isinstance(said.get("state"), str):
            state = said["state"]
            if state in ENDS:
                return at, said
            if state != self.state and state in ("reserved", "started", "uncertain"):
                if not self.state and self.asks:
                    # THE YES IS GIVEN: what is left takes as long as any launch, and not the rest of the hour.
                    from . import orchestration_schema as schema
                    self.over = min(self.over, time.monotonic() + schema.TTL_DEFAULT)
                self.state = state
                self.line(at, SAID.get(state) or f"not known: {self._reason(said)}. An agent may have been started there")
        return None

    def _ends_at(self) -> None:
        # ONLY WHERE THE HUB'S CLOCK IS KNOWN: held against ours, one ten minutes behind ended the wait at once.
        if self.clocks and (made := _seconds(self.asked_at)):
            left = made + self.ttl - (time.time() + self.offset)
            self.over = min(self.over, time.monotonic() + max(0.0, left))

    @staticmethod
    def _reason(said: dict[str, Any]) -> str:
        """The class in words and by its own name, and the sentence that came with it if it is one of Collab's. A machine's
        words of its own are not shown, and it is said that there were some."""
        kind = said.get("class") if isinstance(said.get("class"), str) else ""
        detail = sentence(said) or ("it sent words of its own, which are not shown" if said.get("detail") else "")
        # «GAVE NO REASON» is what `other` means with nothing beside it; with words beside it, they are the reason.
        named = f"{WHY[kind]} ({kind})" if kind in WHY and not (kind == "other" and detail) else kind[:40]
        return ": ".join(filter(None, [named, detail])) or "no reason was given"

    def _joined(self, at: Any, said: dict[str, Any]) -> int:
        from .client.hub_client import HubError
        from .client.station_forward import ALREADY_RUNNING, _load
        who = ""
        try:
            who = _name_of(_roster(self.hub)["rows"], said.get("participant"))
        except (HubError, OSError):
            pass                                            # its name is a convenience: it has joined
        if said.get("detail") == ALREADY_RUNNING:
            brief = bool(self.op["body"].get("brief"))
            self.line(at, f"already running there{f' as {who}' if who else ''}: nobody was started"
                      + (f"; the brief was not delivered – `collab bring --to {who or 'NAME'} \"…\"` gives it to them" if brief else ""))
            return 1 if brief else 0                        # 0 reads as «done», and nobody has what was to be done
        self.line(at, f"joined{f' as {who}' if who else ''}")
        if not self.op["body"].get("brief"):
            return 0
        # BY OUR OWN LISTENER, once, and from its own record of it: that machine drops the brief and never carries it.
        until, now = time.monotonic() + BRIEF_WITHIN, time.time() + self.offset
        while not (given := self.op["op_id"] in _load(self.profile)["briefed"]) and time.monotonic() < until:
            time.sleep(0.25)
        if given and now - _seconds(at) > LATER:
            # ASKED AGAIN LATER: that record has no time in it, and «now» is not when it was.
            self.say("            the brief was handed over")
            return 0
        self.line(time.time() + self.offset, "the brief handed over" if given else
                  "the brief is NOT handed over yet: this participant's listener does that, once, as soon as it can (`collab status`)")
        return 0

    def _ended(self, at: Any, said: dict[str, Any]) -> int:
        kind = said.get("class")
        if said.get("detail") == TAKEN_BACK:
            self.line(at, f"{TAKEN_BACK}; nothing was started")
            return 1
        self.line(at, f"{SAID[said['state']]}: {self._reason(said)}")
        self.say(f"  nothing was started here. {CHANGE.get(kind if isinstance(kind, str) else '', LOOK)}")
        return 1

    def _still_waiting(self) -> int:
        self.say(f"  still waiting for that yes, until {_clock(_seconds(self.asked_at) + self.ttl)[:5]}; this command waits no longer, and the "
                 f"request does. You are told how it ends on `collab listen`, or by your wake. {_ask(self.name, self.op)}; "
                 f"`collab bring --take-back {self.op['op_id']}` takes it back")
        return STILL_WAITING

    def _not_known(self) -> int:
        last = {"": "requested", "uncertain": "not known"}.get(self.state) or SAID[self.state]
        may = "" if not self.state else ". An agent may be there: let somebody look before you ask for another"
        self.say(f"  not known how it ended: the last word is «{last}»{may}. Nothing was started here. {_ask(self.name, self.op)}")
        return 1


__all__ = ["NotSent", "STILL_WAITING", "run", "take_back"]
