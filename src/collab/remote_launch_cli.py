"""`collab remote-launch`: may other machines of this session start agents on this one? (S2.6)

    collab remote-launch               what is set, and what waits for you
    collab remote-launch ask           let them ask; each request waits for your yes
    collab remote-launch allow         let them, with no question each time
    collab remote-launch off           the default; from anywhere, at once
    collab remote-launch approve OP    one request that waits

THE OWNER'S TO SAY, at a terminal. What opens this machine is a one-time code typed at the controlling
terminal (`consent.request`): not a flag, not a pipe, not from an agent's own process nor from a
terminal multiplexer. THAT KEEPS AN AGENT FROM DOING IT BY ACCIDENT OR AT A PEER'S SUGGESTION. IT DOES
NOT STOP A PROGRAM RUNNING AS YOU that sets out to: one that detached itself from its agent and opened
a terminal of its own read the code and was believed, and the setting is a file of yours
(docs/security.md). `off` closes it and needs none.

A request names a slot or an agent's kind. What runs is this machine's own setting for it (`team`,
`launch_profiles`); a slot that is not configured here, or is yours to start, starts nothing.
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

MEANS = {
    "ask": "members of this session on other machines may ask to start one of your configured agents here; "
           "nothing starts until you approve that request",
    "allow": "members of this session on other machines can start your configured agents here, with no question "
             "each time, on your accounts and in your folders",
    "off": "no other machine can start anything here",
}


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


def _confirmed(profile: Any, subject: str, request_id: str, digest: str, review: dict[str, Any]) -> str:
    """"" if the person said yes at their own terminal; else why not."""
    from . import consent
    fields = {"subject": subject, "request_id": request_id, "digest": digest, "binding": str(profile.session_id)}
    review = {**review, "what the code does": "keeps an agent from doing this by accident or at a peer's suggestion; it "
                                              "does not stop a program running as you"}
    try:
        consent.consume(Path(profile.dir), consent.request(Path(profile.dir), review=review, **fields), **fields)
    except (consent.ConsentRefused, OSError) as exc:
        return " ".join(str(exc).split())[:200] or type(exc).__name__
    return ""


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
            print(json.dumps({**{k: now[k] for k in ("mode", "participant")}, "yours": bool(remote.published(profile)),
                              "waiting": found}))
            return 0
        print(f"remote launches: {now['mode']}  ·  {MEANS[now['mode']]}")
        names = _names(profile)
        if now["mode"] != "off" and now["participant"] != profile.participant_id:
            print(c.dim(scrub(f"  carried out by {names.get(now['participant']) or now['participant']}, not by this participant")))
        for row in found:
            print(scrub(f"  {names.get(row['issuer']) or row['issuer']} asks for {_asked_for(row)}, "
                        f"{max(0, int((row['expires_at'] - time.time()) // 60))} min left  ·  "
                        f"collab remote-launch approve {row['op_id']}"))
        return 0
    if action == "off":
        remote.set_mode(session, "off", "")
        return answer("off", f"remote launches: off; {MEANS['off']}")
    if not profile.participant_id:
        return answer("no_participant", "this participant has no id in the session yet; start its listener first", 1)
    if action == "approve":
        from . import orchestration_schema as schema
        row = next((r for r in remote.waiting(profile) if r["op"]["op_id"] == args.op), None)
        if row is None or not any(r["op_id"] == args.op for r in found):
            return answer("not_waiting", "no request with that id waits for you; `collab remote-launch` lists those that do", 1)
        op, digest = row["op"], schema.digest(row["op"])
        refused = _confirmed(profile, "remote-launch-approve", op["op_id"], digest, {
            "operation": f"start {_asked_for(op['body'])} on this machine, once",
            "asked by": _names(profile).get(row["issuer"]) or row["issuer"], "request": op["op_id"],
            "what runs": "this machine's own setting for it, on your account"})
        if refused:
            return answer("refused", f"not approved: {refused}", 1)
        if not remote.approve(session, op["op_id"], digest):
            return answer("changed", "not approved: this machine no longer asks; look again with `collab remote-launch`", 1)
        return answer("approved", "approved; the listener starts it within seconds")
    if now["mode"] == action and now["participant"] == profile.participant_id:
        return answer(action, f"remote launches: {action} already; {MEANS[action]}")
    review = {"operation": f"remote launches: {action} (it is {now['mode']})", "what that means": MEANS[action],
              "until": "you run `collab remote-launch off`"}
    if now["mode"] != "off" and now["participant"] != profile.participant_id:
        review["and"] = "the participant that carried them out until now no longer does"
    refused = _confirmed(profile, "remote-launch-mode", f"{action}-{int(time.time())}", action, review)
    if refused:
        return answer("refused", f"remote launches are still {now['mode']}: {refused}", 1)
    remote.set_mode(session, action, profile.participant_id)
    return answer(action, f"remote launches: {action}; {MEANS[action]}")


__all__ = ["add_parser", "run"]
