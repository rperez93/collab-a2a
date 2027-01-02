"""`collab handoff NAME`: move the session to its standby, both machines being there (H6.3).

    collab handoff NAME      the host's human hands the session to NAME's machine

Three things happen before anything moves, in this order: the hub checks that
the standby could take the session now; the approval window shows what it means,
with the members who will need a fresh link and what a lost disk would do; and
the enrolled key signs exactly that. No prompt here and no flag stands in for
it, as with `collab standby approve`.

Then it waits until the new host PROVES that it holds the session, and exit 0
means that. A handoff that is given up leaves this host as it was, and says so.
"""

from __future__ import annotations

import json
import time
from typing import Any

#: Seconds to wait for the grant, and then for the new host to serve.
GRANTED_IN, SERVED_IN = 660.0, 120.0

#: What to do next, by the hub's refusal code; the standby's own are in
#: `standby_cli.NEXT`.
NEXT = {
    "human_required": "the host's human runs this, on the host's machine",
    "not_the_standby": "`collab standby status` says who is; approve one with `collab standby approve NAME`",
    "not_active": "`collab status` says who holds the session",
    "no_copy": "run `collab standby sync` on the standby's machine first",
    "copy_incomplete": "run `collab standby sync` on the standby's machine again: it brings a file that is still to come, and names one that is "
                       "damaged or cannot be read here, with what to do",
    "no_route": "run `collab standby serve` on the standby's machine first",
    "route_not_reached": "run `collab standby serve` on the standby's machine again",
    "other_version": "with both on one version, run `collab standby serve` on the standby's machine again",
    "members_changed": "run it again and read the new list",
    "files_changed": "run it again and read how many",
    # Read by the host's own person, who is here.
    "files_unreachable": "make the folder `files` in this session's directory accessible to the user that the hub runs as, or bring its disk back, and then run "
                         "it again. Remove no file for it: they may all be whole",
    "members_unread": "run it again",
}


def add_parser(sub: Any, add_session_flag: Any, func: Any) -> None:
    p = sub.add_parser("handoff", help="the host's human: move the session to its standby's machine")
    p.add_argument("name", metavar="NAME", help="the standby (`collab standby status`)")
    p.add_argument("--json", action="store_true", help="print the answer as JSON")
    add_session_flag(p)
    p.set_defaults(func=func)


def run(args: Any, profile: Any) -> int:
    from .cli import _client, dim, ok
    from .goal_cli import _cleaned
    from .standby_cli import answered
    ok, dim = _cleaned(ok), _cleaned(dim)
    as_json = bool(getattr(args, "json", False))
    say = (lambda text: None) if as_json else (lambda text: print(dim(f"  {text}")))

    def work() -> int:
        with _client(profile) as hub:
            done = _hand_over(hub, args.name, profile, say)
        if as_json:
            print(json.dumps(done))
            return 0
        ok(f"{args.name}'s machine hosts the session now, at {done['address']}; this machine is a member of it")
        if stayed := done["files_left_behind"]:
            say(f"{stayed} shared file{'' if stayed == 1 else 's'} did not come along. The list there still has {'it' if stayed == 1 else 'them'}, and whoever fetches {'it' if stayed == 1 else 'one'} is told that it is gone")
        if done["members_who_need_a_fresh_link"]:
            say("these need a fresh link, from `collab url` on that machine: "
                + ", ".join(done["members_who_need_a_fresh_link"]))
        return 0
    return answered(work, profile, as_json, NEXT)


def _hand_over(hub: Any, name: str, profile: Any, say: Any) -> dict[str, Any]:
    from . import routes, succession
    from .client.hub_client import HubError
    from .standby_cli import _Said, gesture, member
    who = member(hub, name)
    prepared = hub.handoff("prepare", {"participant": who})
    links: list[str] = []

    def sound(payload: dict[str, Any]) -> bool:
        listed = payload["members_who_will_need_a_fresh_link"]
        links[:] = listed
        return (payload["participant"] == who and payload["address"] == prepared["address"]
                and payload["standby_signing_key"] == prepared["standby_signing_key"]
                and type(payload["files_that_will_not_be_there"]) is str
                and type(payload["if_something_fails"]) is str and type(payload["voided"]) is str
                and type(listed) is list and all(type(n) is str for n in listed))

    def show(payload: dict[str, Any]) -> None:
        say(f"{name}'s machine would host this session from now on, at {payload['address']}")
        say("everybody follows by themselves, except: " + ", ".join(links) if links
            else "everybody follows by themselves")
        if links:
            say("those run an older collab or are away; they need a fresh link afterwards")
        if payload["files_that_will_not_be_there"] != "none":
            say(payload["files_that_will_not_be_there"])
        say(f"ended with it: {payload['voided']}")
        say(payload["if_something_fails"])
    request_id, receipt = gesture(hub, prepared, "session.handoff", sound, show, profile,
                                  "nothing was handed over")
    # THE TERM THIS HOST HAS, and its key: read here, on its own disk, to know
    # the new host by.
    known = succession.Term(int(hub.handoff().get("term") or 1), succession.host_key(profile.dir)[1])
    started = hub.handoff("start", {"participant": who, "approval_request_id": request_id, "receipt": receipt,
                                    "members_who_will_need_a_fresh_link": links,
                                    "files_left_behind": prepared["files_left_behind"], "all_of": prepared["all_of"]})
    say("the session is frozen; the standby is copying the last of it")
    until = time.monotonic() + GRANTED_IN
    state, damaged, gone, left = "frozen", {}, 0, int(prepared["files_left_behind"])
    while state == "frozen" and time.monotonic() < until:
        time.sleep(0.5)
        try:
            said = hub.handoff()
            state, damaged, gone = str(said.get("state") or ""), said.get("damaged") or {}, int(said.get("gone_since") or 0)
            left = int(said.get("files_left_behind") or 0)      # once it is given away: what truly stayed
        except HubError:
            # This hub ends once the new host serves: its silence is an answer
            # only if the new host proves the rest.
            break
    if state == "active" and damaged:
        from .server.replica import damage
        raise _Said("file_damaged", "nothing was handed over, this host still holds the session and everybody was told – "
                                    + damage(damaged, "`collab standby sync` on the standby's machine, and the handoff again", "here"))
    if state == "active" and gone:
        from .server.replica import gone_since
        raise _Said("files_gone", "nothing was handed over, this host still holds the session and everybody was told – " + gone_since(gone))
    if state == "active":
        raise _Said("handoff_abandoned", "the standby did not finish in time; this host still holds the session "
                                         "and everybody was told – try again")
    until = time.monotonic() + SERVED_IN
    while time.monotonic() < until:
        proved = routes.proved_at(started["address"], profile.session_id, known, timeout=5.0)
        if proved is not None and proved > known:
            return {"state": "handed_over", "address": started["address"], "term": int(proved), "files_left_behind": left,
                    "members_who_need_a_fresh_link": links}
        time.sleep(0.5)
    raise _Said("not_served_yet", "the session was given to the standby, which does not serve it yet: leave this "
                                  "host running, and look at the standby's machine (`collab standby status`)")


__all__ = ["add_parser", "run"]
