"""`collab standby`: keep an up-to-date copy of the session on another machine (H6.2).

    collab standby status          who keeps a copy, how far behind; the host sees the offers
    collab standby offer           this machine would keep one (a member, not the host)
    collab standby approve NAME    the host's human lets NAME's machine keep it
    collab standby sync            the standby: bring the copy up to date now
    collab standby serve …         the standby: keep the address it would take the session over at
    collab standby remove          the host or the standby: end it

WHAT IT IS NOT. A copy takes over from nobody by itself: the session moves to it
only when its host hands it over (`collab handoff NAME`). If the host is lost,
it does not; `status` says it in as many words.

`approve` IS A GESTURE, as `collab mode set` is: the hub opens a strong
approval on exactly that member, machine and key, and the enrolled key's window
is where a person says yes. No prompt in the terminal and no flag stands in for
it – a script can supply either – because whoever holds the copy can read every
private room in it. The FINGERPRINT is printed by `offer` on one machine and by
`approve` on the other: the two people compare them, and that is what shows no
hub or tunnel in between put its own key in.

EVERY REFUSAL SAYS WHAT TO DO NEXT (`NEXT`), and the exit code is 0 only for
what was asked having happened: a declined approval is 1, so that
`collab standby approve bob && …` does not go on without a standby. `sync` is 75,
«try again», where the same line works later (`LATER`, and a file still to come).
"""

from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path
from typing import Any

NOT_YET = ("the session moves here only when its host hands it over (`collab handoff`); if the host is lost, "
           "collab does not carry on from the copy")

#: What to do next, by the hub's refusal code or the copy's (`ReplicaError`).
NEXT = {
    "host_is_no_standby": "run `collab standby offer` as a member on another machine",
    "not_another_machine": "offer from a different machine than the host's; if this is one, leave "
                           "and join again so that it names itself",
    "offers_full": "the host approves one of those waiting, or they end by themselves within a day",
    "human_required": "ask the host's human to run `collab standby approve NAME` on their machine",
    "standby_exists": "`collab standby status` says who; `collab standby remove` ends that one first",
    "no_offer": "its owner runs `collab standby offer` on that machine; an offer lasts a day",
    "bad_route": "give an https:// address that leads to this machine, or a reserved domain with `--domain`",
    "host_not_reached": "nobody has looked at this machine's address yet; `collab status` says when the host answers again",
    "route_not_reached": "check that the address leads to this machine's port, then run it again",
    "bad_signature": "run `collab standby remove`, then offer this machine again",
    "not_serving": "`collab standby serve --domain D`, or `--url URL`, starts it",
    "no_standby": "`collab standby status` says who it is; the host or that member can end it",
    "not_the_standby": "offer this machine with `collab standby offer`; the host's human approves it",
    "private_rooms_not_replicated": "the host's human would have to let private rooms be copied "
                                    "(`replicate_private_rooms` in the session's policy)",
    "host_key_changed": "do not sync until the host's owner has confirmed the new fingerprint",
    "behind": "the host may have been put back from an older backup; ask its owner before anything "
              "else – the copy here was left as it is",
    "hosted_here": "`collab status` shows it; there is nothing to copy",
    "granted_to_another": "a copy of this machine, or of its state directory, asked the host first and has the "
                          "session; `collab standby status` there shows it. Delete nothing here until it serves",
    "unproven": "do nothing here; ask the host's owner whether the host's address still leads to their machine",
    "not_finished": "look at `standby/serve.log` in the session's directory, then run it again",
    "round_running": "wait for it, then run `collab standby sync` again: it asks only for what is still missing",
    "too_slow": "run `collab standby sync` again; it asks only for what is still missing",
    "snapshot_moved": "run `collab standby sync` again",
    "bad_block": "run `collab standby sync` again; if it repeats, something between the two machines "
                 "changes what is sent",
    "bad_copy": "run `collab standby sync` again; if it repeats, check this machine's disk",
    "damaged": "run `collab standby sync` again; if it repeats, the host's own file may be damaged",
    "bad_manifest": "run `collab standby sync` again; if it repeats, the two machines may run different "
                    "versions of collab",
    "not_from_the_host": "do not go on until the host's owner has confirmed the host's fingerprint",
    "live_file": "look at that file first: collab writes to no file it did not make",
    "too_large": "this session cannot have a standby",
    "too_many_files": "the host collects some shared files (`collab file list`), then sync again",
    "file_gone": "run `collab standby sync` again",
    "file_unreadable": "run `collab standby sync` again; it names the file, and what to do",
    "file_not_allowed": "run `collab standby sync` again; it names the file, and what to do",
    "files_unreachable": "the host's owner makes the folder `files` in the session's directory there accessible to the user that the hub runs as, or brings its disk "
                         "back, and then it is run again. Remove no file for it: they may all be whole",
    "bad_request": "run `collab standby sync` again",
    "no_snapshot": "the host's owner looks at `hub.log` in the session's directory there",
    "busy": "run `collab standby sync` again in a few seconds",
    "rate_limited": "wait a minute and run it again",
    "disk_full": "free some space: a copy needs as much as the session's file, on both machines",
    "unreachable": "check the session with `collab status`, then run it again",
}


#: The refusals of `sync` after which THE SAME LINE WORKS LATER, and that end with 75. NOT 0: a script would go on to a handoff without the copy.
#: NOT 1 either: the listener begins a round by itself, and a run of a day took the refusal beside it for a failure and ended (2026-12-29).
#: `bad_block` and its like say «run it again» too, and may say so for good: they are 1.
LATER = ("round_running", "too_slow", "snapshot_moved", "busy", "rate_limited")


class _Said(Exception):
    """A refusal this command makes itself."""

    def __init__(self, code: str, text: str) -> None:
        super().__init__(text)
        self.code = code


def add_parser(sub: Any, add_session_flag: Any, func: Any) -> None:
    """The `collab standby` parser; cli.py calls this with its own helpers."""
    s = sub.add_parser("standby", help="keep an up-to-date copy of the session on another machine")
    s_sub = s.add_subparsers(dest="standby_action")
    status = s_sub.add_parser("status", help="who keeps a copy, and how far behind it is")
    offer = s_sub.add_parser("offer", help="offer this machine to keep the copy; the host's human decides")
    approve = s_sub.add_parser("approve", help="the host's human: let a member's machine keep the copy,"
                                               " in the approval window")
    approve.add_argument("name", metavar="NAME", help="the member whose machine it is")
    sync = s_sub.add_parser("sync", help="the standby: bring its copy up to date now")
    serve = s_sub.add_parser("serve", help="the standby: keep open the address the session would move to,"
                                           " and have members told of it")
    where = serve.add_mutually_exclusive_group(required=True)
    where.add_argument("--domain", metavar="D", help="a reserved ngrok domain of this machine's account")
    where.add_argument("--url", metavar="URL", help="an https:// address you already lead to this port")
    where.add_argument("--stop", action="store_true", help="stop serving it")
    serve.add_argument("--port", type=int, default=0, metavar="N", help="the local port (default: a free one)")
    serve.add_argument("--bind", default="127.0.0.1", metavar="HOST", help="the local address to listen on")
    remove = s_sub.add_parser("remove", help="the host or the standby: end it; what was copied stays"
                                             " where it is")
    for p in (status, offer, approve, sync, serve, remove):
        p.add_argument("--json", action="store_true", help="print the answer as JSON")
    for p in (s, status, offer, approve, sync, serve, remove):
        add_session_flag(p)
    s.set_defaults(func=func)


def run(args: Any, profile: Any) -> int:
    from .cli import _client, dim, fail, ok
    from .goal_cli import _cleaned
    from .half_updated import RUN_IT_AGAIN
    ok, dim, fail = _cleaned(ok), _cleaned(dim), _cleaned(fail)
    action = getattr(args, "standby_action", None) or "status"
    as_json = bool(getattr(args, "json", False))
    say = (lambda text: None) if as_json else (lambda text: print(dim(f"  {text}")))

    def work() -> int:
        with _client(profile) as hub:
            if action == "sync":
                done = _sync(profile)
            elif action == "status":
                done = _status(hub, profile)
            elif action == "serve":
                done = _serve(hub, args, profile)
            elif action == "approve":
                done = _approve(hub, args.name, profile, say)
            else:
                done = {"offer": _offer, "remove": _remove}[action](hub, profile)
        if as_json:
            print(json.dumps(done))
        else:
            _print(action, done, ok, dim)
        if action == "sync" and done["damaged_files"]:
            if not as_json:
                from .server.replica import damage
                fail(damage({one: (what["kind"], what["why"]) for one, what in done["damaged_why"].items()}))
            return 1
        return RUN_IT_AGAIN if action == "sync" and done["owed_files"] else 0
    return answered(work, profile, as_json, {}, again=LATER if action == "sync" else ())


def answered(work: Any, profile: Any, as_json: bool, following: dict[str, str], again: tuple[str, ...] = ()) -> int:
    """`work()`, or its refusal in a sentence that says what to do next. Shared
    with `collab handoff`, whose own next steps come first. `again`: the codes
    after which the same line works later, which end with 75 and not with 1."""
    from .cli import fail
    from .client import approval as strong
    from .client.hub_client import HubError, OpRefused
    from .goal_cli import _cleaned, _refuse
    from .half_updated import RUN_IT_AGAIN
    from .server.replica import ReplicaError
    fail = _cleaned(fail)

    def no(code: str, text: str, next_: str = "") -> int:
        next_ = next_ or following.get(code) or NEXT.get(code, "")
        refused = _refuse(f"{text} – {next_}" if next_ else text, as_json, fail, code=code)
        return RUN_IT_AGAIN if code in again else refused
    try:
        return work()
    except _Said as said:
        return no(said.code, str(said))
    except ReplicaError as exc:
        return no(exc.code, exc.detail)
    except OpRefused as exc:
        if exc.status == 404 and exc.code == "refused":
            # The routes are not there at all: an older hub's plain 404.
            return no("not_supported", "this session's host runs a collab without standbys",
                      "its owner updates it with `collab update`")
        return no(exc.code, exc.detail or exc.code)
    except strong.ApprovalRefused as exc:
        return no(exc.code, f"the approval was refused ({exc.code}); nothing was done with it", "run it again")
    except (strong.Mismatch, strong.Uncertain) as exc:
        return no("not_approved", str(exc), "`collab standby status` says where things stand")
    except HubError as exc:
        return no("unreachable", f"no answer from the hub: {exc}")
    except (OSError, ValueError) as exc:
        return no("local_file", f"this machine's own standby files cannot be used ({type(exc).__name__}: {exc})",
                  f"look at {_directory(profile)}")


def _directory(profile: Any) -> Path:
    return Path(profile.dir) / "standby"


def _names(hub: Any) -> dict[str, str]:
    """participant id → name. Its own failure is one here: `approve` must not
    guess who NAME is, and `status` prints an id where it has no name."""
    from .client.hub_client import HubError
    try:
        people = hub.bounded_snapshot().get("participants") or []
    except HubError:
        return {}
    return {p["id"]: str(p.get("name") or p["id"]) for p in people if isinstance(p, dict) and p.get("id")}


def _offer(hub: Any, profile: Any) -> dict[str, Any]:
    from .client.standby import Keys
    from .server.replica import fingerprint
    found = hub.standby().get("standby")
    if found and found.get("participant") == profile.participant_id and found.get("state") != "removed":
        raise _Said("already_the_standby", "this machine already keeps the copy; nothing was sent – "
                                           "`collab standby sync` brings it up to date")
    if found:
        raise _Said("standby_exists", "the session already has its standby; nothing was sent")
    keys = Keys(_directory(profile))
    public, signing = keys.mine()[1], keys.signing()[1]
    hub.standby("offer", {"public": public, "signing": signing})
    # OUR OWN KEYS' fingerprint, not the one the hub answers with: it is what
    # the two people compare, so it must not come from what they are checking.
    return {"state": "offered", "fingerprint": fingerprint(public, signing), "name": profile.name}


def _remove(hub: Any, profile: Any) -> dict[str, Any]:
    done = hub.standby("remove")
    if done.get("participant") == profile.participant_id:
        from . import standby_main
        standby_main.stop(_directory(profile))
    path = _directory(profile) / "replica.db"
    return {**done, "name": _names(hub).get(done.get("participant") or "", done.get("participant")),
            "copy": str(path) if done.get("participant") == profile.participant_id and path.exists() else None}


#: How long `serve` waits to hear that the host reached the address: a tunnel
#: takes a few seconds to come up and the host asks for at most five.
SERVE_WAIT = 45.0


def _serve(hub: Any, args: Any, profile: Any) -> dict[str, Any]:
    from . import routes, standby_main
    from .client.standby import hosts_here
    from .server.tunnel import free_port
    from .succession import write_private
    directory = _directory(profile)
    if args.stop:
        chosen = (directory / standby_main.CHOSEN).exists()
        standby_main.forget_choice(directory)       # or a listener would start it again
        if not standby_main.running(directory):
            if chosen:
                return {"state": "stopped"}
            raise _Said("not_serving", "this machine serves no standby address")
        if not standby_main.stop(directory):
            raise _Said("not_stopped", "the process did not stop in 10 s; run it again")
        return {"state": "stopped"}
    from .client import takeover
    if takeover.pending(directory):
        # HANDED THE SESSION ALREADY, and it only has to be finished here. The old
        # host is not asked: it may be gone for good, and is not needed.
        if not standby_main.running(directory):
            standby_main.spawn(profile)
        return _hosting(profile)
    found = hub.standby().get("standby")
    if not found or found.get("participant") != profile.participant_id:
        raise _Said("not_the_standby", "this machine is not the session's standby; nothing was started")
    if args.url and not routes.url(args.url):
        raise _Said("bad_route", f"{args.url!r} is not an address with nothing after its path")
    if not standby_main.stop(directory):
        raise _Said("not_stopped", "the process that served the address before did not stop in 10 s; run it again")
    write_private(directory / standby_main.CHOSEN, {
        "domain": args.domain or "", "url": routes.url(args.url) if args.url else "",
        "bind": args.bind, "port": args.port or free_port()})
    for name in (standby_main.RUNNING, "tries.json"):        # a person starts it: no waiting
        (directory / name).unlink(missing_ok=True)
    standby_main.spawn(profile)
    until, said = time.monotonic() + SERVE_WAIT, {}
    while time.monotonic() < until and said.get("state") not in ("published", "not published", "no tunnel", "failed"):
        time.sleep(0.1)
        said = standby_main.last_said(directory)
        if takeover.pending(directory) or hosts_here(Path(profile.dir)):
            return _hosting(profile)            # the host was handing it over at that moment
    if said.get("state") != "published":
        raise _Said("host_not_reached" if said.get("host_away") else "route_not_reached", f"the address is not published: {said.get('why') or 'no answer yet'}"
                    + ("; it goes on trying" if standby_main.running(directory) else ""))
    return {"state": "published", "url": said["url"], "until": said["until"]}


def _hosting(profile: Any) -> dict[str, Any]:
    """Wait until this machine serves the session it was handed."""
    from .client import takeover
    from .server.session import HubConfig
    until = time.monotonic() + SERVE_WAIT + takeover.READY
    while time.monotonic() < until:
        cfg = HubConfig.load(profile.session_id, profile.home)
        if cfg is not None and cfg.ready_pid and not takeover.pending(_directory(profile)):
            return {"state": "hosting", "url": cfg.public_url or cfg.local_url}
        time.sleep(0.2)
    raise _Said("not_finished", "this machine was handed the session and does not serve it yet; it goes on trying "
                                "while a listener runs here (`collab daemon start`)")


def _status(hub: Any, profile: Any) -> dict[str, Any]:
    from .client.standby import Replica
    from .privacy import machine_label
    seen, names = hub.standby(), _names(hub)
    found = seen.get("standby")
    if found:
        found["name"] = names.get(found["participant"], found["participant"])
    for offer in seen.get("offers") or []:
        offer["name"] = names.get(offer["participant"], offer["participant"])
        offer["machine"] = machine_label(str(offer.get("machine") or "")) or "a machine"
    held = Replica(_directory(profile), profile.session_id).state()
    if held.snapshot:
        # WHAT IS HERE, read here: a removed standby's copy is still on its
        # disk, and the hub no longer speaks of it.
        seen["here"] = {"copy": str(_directory(profile) / "replica.db"), "seq": held.seq, "term": held.term,
                        "received_at": held.received_at, "missing_files": len(held.missing)}
    return seen


def _sync(profile: Any) -> dict[str, Any]:
    from .client.standby import Keys, one_round
    done = one_round(profile)
    return {"state": "ready" if done.state.ready else "incomplete", "seq": done.state.seq,
            "term": done.state.term, "fetched_blocks": done.fetched, "reused_blocks": done.reused,
            # `missing` are all that are not here; `owed` those of them that the host still has. THE LOST BY NAME: one whose size has changed at the host
            # counts as lost there, and whoever shared it can only look at it if it is named.
            "missing_files": len(done.state.missing), "owed_files": len(done.state.owed), "damaged_files": sorted(done.damaged),
            "damaged_why": {one: {"kind": kind, "why": why} for one, (kind, why) in sorted(done.damaged.items())},
            "all_gone_at_the_host": 1 < done.on_record == len(done.state.lost),
            "lost_files": sorted(set(done.state.missing) - set(done.state.owed)),
            "seconds": round(done.seconds, 2),
            "copy": str(_directory(profile) / "replica.db"),
            # The key this copy was really opened with, kept on this machine.
            "host_fingerprint": Keys(_directory(profile)).host_fingerprint()}


def member(hub: Any, name: str) -> str:
    """The id of the one member called `name`."""
    names = _names(hub)
    if not names:
        raise _Said("unreachable", "the hub did not say who is in the session; nothing was approved")
    ids = [pid for pid, known in names.items() if name in (known, pid)]
    if len(ids) != 1:
        raise _Said("unknown_member", f"no single member called {name!r}; nothing was approved – "
                                      "`collab standby status` lists the machines offered")
    return ids[0]


def _approve(hub: Any, name: str, profile: Any, say: Any) -> dict[str, Any]:
    from .server.replica import fingerprint
    who = member(hub, name)
    # `no_approval_surface` comes from here with the hub's own sentence.
    prepared = hub.standby("prepare", {"participant": who})
    asked: dict[str, Any] = {}

    def sound(payload: dict[str, Any]) -> bool:
        asked.update(payload)
        return (payload["participant"] == who
                and payload["standby_fingerprint"] == fingerprint(
                    payload["standby_key"], payload["standby_signing_key"])
                and all(type(line) is str for line in payload["the_copy_contains"]))

    def show(payload: dict[str, Any]) -> None:
        say(f"{name}'s machine would keep a whole copy of this session, readable there:")
        for line in payload["the_copy_contains"]:
            say(f"- {line}")
        say(f"its keys' fingerprint: {payload['standby_fingerprint']}")
        say("compare it with the one `collab standby offer` printed there; if they differ, decline")
    request_id, receipt = gesture(hub, prepared, "standby.enrol", sound, show, profile, "no standby was enrolled")
    done = hub.standby("enrol", {"participant": who, "approval_request_id": request_id, "receipt": receipt})
    return {**done, "name": name, "fingerprint": asked["standby_fingerprint"],
            "host_fingerprint": asked["host_fingerprint"]}


def gesture(hub: Any, prepared: dict[str, Any], subject: str, sound: Any, show: Any, profile: Any,
            otherwise: str) -> tuple[str, str]:
    """(request id, receipt) of a human's approval, in the enrolled key's window.

    `sound(payload)` says whether the reviewed payload is what was asked for;
    `show(payload)` prints it. FROM THE VERIFIED REVIEW, never from prepare's
    answer: the terminal then shows what the window shows and the key signs."""
    from .client import approval as strong
    api = strong.ApprovalClient(hub)
    key, why = strong.usable_key(api.keys())
    if key is None:
        raise _Said("no_approval_surface", why)
    if key["method"] == "hello":
        state, observed = strong.local_key_state(strong._hello(), key)
        if state in ("missing", "changed"):
            api.report_key(key["credential_id"], observed)
            raise _Said("key_changed", "the local approval key is missing or changed; the hub has been "
                                       f"told, and {otherwise}")
    reviewed = _verified(api.review(prepared["request_id"]), prepared, subject, sound, profile, otherwise)
    show(reviewed.review["payload"])
    outcome = strong.open_window(
        strong.window_request(reviewed, requester_name=profile.name, credential_id=key["credential_id"]),
        lambda **kw: api.challenge(reviewed.request_id, key["credential_id"], origin=kw.get("origin")),
        method=key["method"])
    choice = outcome.get("choice")
    if choice == "decline":
        api.decline(reviewed.request_id)
        raise _Said("declined", f"declined: {otherwise}")
    if choice != "approve":
        raise _Said("not_approved", f"not approved ({outcome.get('reason') or choice or 'unknown'}); {otherwise}"
                                    " – run it again when the window can be answered")
    if outcome.get("credential_id") != key["credential_id"] or outcome.get("method") != key["method"]:
        raise strong.Mismatch(f"the approval window returned another credential or method; {otherwise}")
    receipt = api.approve(reviewed.request_id, challenge_id=outcome["challenge_id"],
                          credential_id=key["credential_id"], proof=outcome["proof"]).get("receipt")
    if type(receipt) is not str or not 0 < len(receipt) <= 1024:
        raise strong.Mismatch(f"the approval returned no receipt; {otherwise}")
    return reviewed.request_id, receipt


def _verified(answer: dict[str, Any], prepared: dict[str, Any], subject: str, right: Any, profile: Any,
              otherwise: str) -> Any:
    """The hub's review, checked before any window: its digest recomputed and
    equal to prepare's, this participant asking and answering, the session and
    the subject the ones meant, and the payload as `right` wants it."""
    from .client import approval as strong
    from .consent_hello import unb64url
    if (answer.get("request_id") != prepared.get("request_id") or answer.get("state") != "pending"
            or answer.get("required_strength") != "strong"):
        raise strong.Mismatch(f"the hub's review is not of this request; {otherwise}")
    try:
        canonical = unb64url(answer.get("canonical_review"), limit=strong.MAX_REVIEW)
        review = json.loads(canonical.decode("utf-8"))
        digest, payload, me = hashlib.sha256(canonical).hexdigest(), review["payload"], profile.participant_id
        sound = (digest == answer.get("digest") == prepared.get("approval_digest")
                 and review == answer.get("review") and review["subject"] == subject
                 and review["session_id"] == payload["session"] == profile.session_id
                 and review["requester_id"] == review["target_id"] == me and right(payload))
    except (KeyError, TypeError, ValueError, RecursionError):
        sound = False
    if not sound:
        raise strong.Mismatch(f"the hub's review is not what was asked for; {otherwise}")
    expires = prepared.get("expires_at")
    return strong.Reviewed(request_id=answer["request_id"], digest=digest, canonical=canonical, review=review,
                           expires_at=expires if type(expires) is int else None)


def _print(action: str, done: dict[str, Any], ok: Any, dim: Any) -> None:
    def also(text: str) -> None:
        print(dim(f"  {text}"))
    if action == "offer":
        ok(f"offered; this machine's key: {done['fingerprint']}")
        also(f"the host's human now runs `collab standby approve {done['name']}` and compares that "
             "fingerprint; the offer lasts a day")
    elif action == "approve":
        ok(f"{done['name']}'s machine is the session's standby; everybody has been told")
        also("it receives the copy when it runs `collab standby sync`, which shows this host's key there: "
             f"{done['host_fingerprint']}")
        also(NOT_YET)
    elif action == "serve":
        if done["state"] == "stopped":
            ok("stopped; members look for the session there no longer than until the route ends")
        elif done["state"] == "hosting":
            ok(f"this machine hosts the session now, at {done['url']}")
            also("`collab url` prints the link for new members")
        else:
            ok(f"the host reached this machine at {done['url']}; members have been told of it")
            also("it holds for a day and renews itself while this machine runs; it lets nobody in by itself")
    elif action == "remove":
        ok(f"{done['name']}'s machine is no longer the standby and is sent nothing more")
        also(f"the copy is still here: {done['copy']} – delete it yourself if it should go"
             if done["copy"] else "what it already copied is still on that machine")
    elif action == "sync":
        ok(f"the copy holds the session up to event {done['seq']} ({done['fetched_blocks']} blocks "
           f"fetched, {done['reused_blocks']} already here, {done['seconds']:g} s)")
        if lost := done["lost_files"]:
            from .server.replica import named
            also(f"{len(lost)} shared file{' is' if len(lost) == 1 else 's are'} not in it, because the host no longer has "
                 f"{'it, or not whole; no round brings it' if len(lost) == 1 else 'them, or not whole; no round brings them'}: {named(lost)}")
            if done["all_gone_at_the_host"]:
                also("all shared files of this session are gone from the host at once: is its disk where it should be?")
        if coming := done["owed_files"] - len(done["damaged_files"]):
            also(f"{coming} shared file{'' if coming == 1 else 's'} that the host has {'is' if coming == 1 else 'are'} not in it yet – run `collab standby sync` again")
        also(f"the host's key: {done['host_fingerprint']} – the same one its owner saw when approving")
        also(NOT_YET)
    else:
        _print_status(done, ok, also)


def _print_status(done: dict[str, Any], ok: Any, also: Any) -> None:
    def when(at: Any) -> str:
        return time.strftime("%Y-%m-%d %H:%M", time.localtime(float(at)))
    found = done.get("standby")
    if found:
        ok(f"{found['name']}'s machine keeps a copy: {found['state']}"
           + (f" – {found['why']}" if found.get("why") else ""))
        if route := found.get("route"):
            also(f"members would look for the session at {route['url']} (until {when(route['until'])})")
        if found.get("behind") and found.get("state") != "behind":
            # A FILE THAT THE HOST HAS LOST STAYS MISSING, and so «incomplete» was all that was ever said: how far the
            # copy had fallen behind meanwhile was on no screen.
            also(f"{found['behind']} event{'' if found['behind'] == 1 else 's'} since its copy")
        if found.get("copied_at"):
            also(f"last copied {when(found['copied_at'])}")
        also(NOT_YET)
    else:
        ok("no standby: only the host holds this session")
        if not done.get("offers"):
            also("a member on another machine offers one with `collab standby offer`")
    for offer in done.get("offers") or []:
        also(f"{offer['name']} offers {offer['machine']}, key {offer['fingerprint']} – "
             f"`collab standby approve {offer['name']}`")
    if here := done.get("here"):
        also(f"on this machine: a copy up to event {here['seq']}, received {when(here['received_at'])}"
             + (f", {here['missing_files']} shared file(s) missing" if here["missing_files"] else "")
             + f" ({here['copy']})")


__all__ = ["add_parser", "answered", "gesture", "member", "run"]
