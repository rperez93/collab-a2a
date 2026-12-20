"""`collab goal`: read a goal, commit one from a ready request, cancel it, verify it.

    collab goal show [ID]                        the current goal, or the one named
    collab goal set --intake ID [--to NAME]      commit the goal a READY request settled
    collab goal cancel ID [--reason TEXT]
    collab goal verify ID --result verified|rejected [--note TEXT]

NO FREE-TEXT OBJECTIVE, EVER. A committed goal comes from a request its
requester answered for (S2.12): `set` reads the ready intake — which only its
requester and its handler can — and submits its brief's objective and
acceptance unchanged, naming the intake's revision. The hub refuses anything
else (`intake_mismatch`, `intake_not_ready`, `intake_used`), so a flag here that
took an objective would only be a way to be refused. A goal is changed by
refining its request again, not by retyping it.

Acknowledging, reporting progress and completing are the target agent's, done
by its daemon; there is no human verb for them.

Every operation goes through this machine's OUTBOX, as a launch does: on disk
before it is sent, sent again — the same op_id — by the daemon if the hub gave
no answer, and never run twice. A refused operation prints the hub's code and
exits 1; one still waiting for an answer prints its id and exits 1 too, since
nothing is known to have happened yet.
"""

from __future__ import annotations

import time
from typing import Any

from .orchestration_schema import new_op_id, validate

RESULTS = ("verified", "rejected")


def add_parser(sub: Any, add_session_flag: Any, func: Any) -> None:
    """The `collab goal` parser; cli.py calls this with its own helpers."""
    g = sub.add_parser("goal", help="see the session's goal, commit one from a ready request,"
                                    " cancel or verify it")
    g_sub = g.add_subparsers(dest="goal_action")
    show = g_sub.add_parser("show", help="the current goal, or the one named")
    show.add_argument("goal_id", nargs="?", metavar="ID")
    put = g_sub.add_parser("set", help="commit the goal a READY request settled, unchanged")
    put.add_argument("--intake", required=True, metavar="ID",
                     help="the ready request (`collab intake list`); its brief is the goal")
    put.add_argument("--to", metavar="NAME",
                     help="whose goal it is; without it, the session's goal")
    cancel = g_sub.add_parser("cancel", help="cancel a goal; work under way is reconciled,"
                                             " not undone")
    cancel.add_argument("goal_id", metavar="ID")
    cancel.add_argument("--reason", default="", metavar="TEXT")
    verify = g_sub.add_parser("verify", help="accept or reject a reported goal (not your own"
                                             " report)")
    verify.add_argument("goal_id", metavar="ID")
    verify.add_argument("--result", required=True, choices=RESULTS)
    verify.add_argument("--note", default="", metavar="TEXT")
    for p in (g, show, put, cancel, verify):
        add_session_flag(p)
    g.set_defaults(func=func)


def add_pause_parsers(sub: Any, add_session_flag: Any, func: Any) -> None:
    """`collab pause "reason"` and `collab unpause ["reason"]`: the session-wide
    pause (S2.11). The reason is REQUIRED to pause — everybody's dashboard
    shows «paused by X: reason», and a pause nobody can explain is the one
    that gets lifted by whoever it annoys.

    `unpause`, NOT `resume`: `collab resume` already reopens a kept session,
    and has since long before there was a pause. The operation on the wire is
    still `assignments.resume`.
    """
    pause = sub.add_parser("pause", help="stop new work across the session (running work,"
                                         " reports and verification go on)")
    pause.add_argument("reason", help="why: everybody sees it beside your name")
    unpause = sub.add_parser("unpause", help="let new work start again after `collab pause`")
    unpause.add_argument("reason", nargs="?", default="")
    for p, action in ((pause, "pause"), (unpause, "resume")):
        add_session_flag(p)
        p.set_defaults(func=func, pause_action=action)


def run_pause(args: Any, profile: Any) -> int:
    from .cli import fail, ok
    reason = (args.reason or "").strip()
    if args.pause_action == "pause" and not reason:
        fail("say why: everybody's dashboard shows the reason beside your name")
        return 1
    return _submit(profile, _op(f"assignments.{args.pause_action}",
                                {"reason": reason} if reason else {}), ok, fail)


def run(args: Any, profile: Any) -> int:
    from .cli import _client, dim, fail, ok
    from .client.hub_client import HubError, OpRefused

    action = getattr(args, "goal_action", None) or "show"
    try:
        with _client(profile) as hub:
            names = _names(hub)
            if action == "show":
                return _show(hub, args.goal_id if hasattr(args, "goal_id") else None,
                             names, ok, fail, dim)
            note = ""
            if action == "set":
                op, note = _from_intake(hub, args, names)
            else:
                goal = hub._coded("GET", f"/ext/collab/v1/goals/{args.goal_id}")["goal"]
                op = _op("goal.cancel", {"goal_id": goal["id"],
                                         **({"reason": args.reason} if args.reason else {})},
                         expected_revision=goal["revision"]) if action == "cancel" else \
                    _op("goal.verify", {"goal_id": goal["id"], "revision": goal["revision"],
                                        "result": args.result,
                                        **({"note": args.note} if args.note else {})})
    except _Said as said:
        fail(str(said))
        return 1
    except OpRefused as exc:
        fail(f"{exc.code}: {exc.detail}" if exc.detail else exc.code)
        return 1
    except HubError as exc:
        fail(f"no answer from the hub: {exc}; nothing was sent")
        return 1
    status = _submit(profile, op, ok, fail)
    if note and status == 0:
        print(dim(f"  {note}"))
    return status


class _Said(Exception):
    """A refusal this command makes itself, before anything is sent."""


def _op(kind: str, body: dict[str, Any], **extra: Any) -> dict[str, Any]:
    """Unsessioned: `_submit` stamps the session and the policy revision, then
    validates the whole thing before it reaches the outbox."""
    return {"op_id": new_op_id(), "kind": kind, "body": body, **extra}


def _names(hub) -> dict[str, str]:
    """participant id → name, from the roster."""
    try:
        people = hub.snapshot().get("participants") or []
    except Exception:                                         # noqa: BLE001
        return {}
    return {p.get("id", ""): p.get("name", "") for p in people if isinstance(p, dict)}


def _from_intake(hub, args: Any, names: dict[str, str]) -> dict[str, Any]:
    intake = hub._coded("GET", f"/ext/collab/v1/intakes/{args.intake}")["intake"]
    if intake.get("state") != "ready" or not intake.get("brief"):
        raise _Said(f"{args.intake} is {intake.get('state')}, not ready: a goal comes from a "
                    "request its handler has marked ready (`collab intake ready`)")
    extra: dict[str, Any] = {"intake": {"id": intake["id"], "revision": intake["revision"]}}
    note = ""
    if args.to:
        ids = [pid for pid, name in names.items() if name == args.to]
        if len(ids) != 1:
            raise _Said(f"no participant called {args.to!r} in this session")
        extra["target"] = {"participant": ids[0]}
        # THE THREAD BOUND NOW, not whichever is bound when the goal lands.
        # Addressed to the participant only, a goal issued to an agent that
        # was replaced before it arrived went to the replacement — work handed
        # to a process nobody chose. With the handle and generation published
        # at issue time, the holder's daemon refuses a goal for a generation
        # it no longer has (`stale_target`) and reports it.
        bound = _binding(hub, ids[0])
        if bound:
            extra["target"].update({"thread": bound["handle"], "generation": bound["generation"]})
            note = (f"addressed to {args.to}'s bound thread (generation {bound['generation']}): "
                    "if that agent is replaced before it arrives, it is refused, not handed on")
        else:
            note = (f"{args.to} publishes no bound thread (an agent following by `collab listen`, "
                    "or a wake not armed): addressed to the participant, it goes to whatever "
                    f"{args.to} has bound when it arrives")
    # THE BRIEF, UNCHANGED: every field the request settled, nothing added.
    op = _op("goal.set", dict(intake["brief"]), **extra)
    return op, note


def _binding(hub, participant_id: str) -> dict[str, Any] | None:
    """`participant_id`'s published thread binding ({handle, generation}), or
    None. Read from the capabilities roster, which shows a binding only to a
    reader allowed to send that participant a goal (`binding_visible`)."""
    since, pages = 0, 0
    while pages < 50:
        page = hub.capabilities(since=since, limit=200)
        for person in page.get("participants") or []:
            if isinstance(person, dict) and person.get("id") == participant_id:
                bound = (person.get("capabilities") or {}).get("binding")
                if (isinstance(bound, dict) and isinstance(bound.get("handle"), str)
                        and type(bound.get("generation")) is int):
                    return {"handle": bound["handle"], "generation": bound["generation"]}
                return None
        if not page.get("next"):
            return None
        since, pages = page["next"], pages + 1
    return None


def _submit(profile: Any, op: dict[str, Any], ok, fail) -> int:
    from .client import operations
    from .launch_cli import _not_negotiated, _send_from_outbox, _with_policy

    from .orchestration_schema import Invalid
    tag = f"[{op['op_id']}]"
    try:
        op = validate({**_with_policy(profile, op), "session": profile.session_id})
    except Invalid as bad:
        fail(f"not sent: {bad}   {tag}")
        return 1
    refusal = _not_negotiated(profile, op)
    if refusal:
        fail(f"{refusal}   {tag}")
        return 1
    box = operations.Outbox(profile.dir)
    try:
        box.enqueue(op)
    except operations.Backpressure as full:
        fail(f"{full}   {tag}")
        return 1
    outcome = _send_from_outbox(profile, box, op["op_id"])
    if outcome["state"] == "recorded":
        done = (outcome.get("operation") or {})
        ok(_said(op, done) + f"   {tag}")
        return 0
    if outcome["state"] in ("refused", "expired"):
        fail(f"refused by the hub ({outcome.get('code') or outcome['state']}: "
             f"{str(outcome.get('detail') or '')[:200]})   {tag}")
        return 1
    fail(f"not answered yet: it stays queued on this machine and is sent again   {tag}")
    return 1


def _said(op: dict[str, Any], done: dict[str, Any]) -> str:
    result, goal = done.get("result", "recorded"), done.get("goal_id") or op["body"].get("goal_id")
    if op["kind"].startswith("assignments."):
        return {"paused": "new work is paused for everybody", "resumed": "new work may start again",
                "already_paused": "the session was already paused",
                "already_running": "the session was not paused"}.get(
                    result, result) + f" (policy revision {done.get('policy_revision', '?')})"
    if result == "conflict":
        return (f"{goal} changed while you decided: your edit is kept aside as "
                f"{done.get('proposal_id')} for its author to see")
    return f"{goal}: {result} (revision {done.get('revision', '?')})"


def _show(hub, goal_id: str | None, names: dict[str, str], ok, fail, dim) -> int:
    if not goal_id:
        current = hub.snapshot().get("goal")
        if not current:
            ok("no goal yet: a goal comes from a ready request (`collab intake new`)")
            return 0
        goal_id = current["id"]
    goal = hub._coded("GET", f"/ext/collab/v1/goals/{goal_id}")["goal"]
    who = lambda pid: names.get(pid or "", pid or "")             # noqa: E731
    holder = goal.get("assignment") or {}
    ok(f"{goal['id']} r{goal['revision']} · {goal['state']}"
       + (f" · {goal['stage']}" if goal.get("stage") else ""))
    print(f"  {goal['objective']}")
    for check in goal.get("acceptance") or []:
        print(f"  - {check}")
    whose = who((goal.get("target") or {}).get("participant")) or "the session"
    print(dim(f"  for {whose}" + (f" · held by {who(holder['assignee'])} "
                                  f"({holder['state']}, generation {holder['generation']})"
                                  if holder else "")))
    if goal.get("intake"):
        print(dim(f"  from request {goal['intake']['id']} r{goal['intake']['revision']}"))
    if goal.get("reported_by"):
        print(dim(f"  reported by {who(goal['reported_by'])}; verify with "
                  f"`collab goal verify {goal['id']} --result verified|rejected`"))
    if goal.get("late_results"):
        print(dim(f"  {goal['late_results']} late result(s) from a former holder kept as evidence"))
    for p in goal.get("proposals") or []:
        print(dim(f"  your kept-aside edit {p['id']} ({p['kind']}, on r{p['based_on']})"))
    print(dim(f"  changed {time.strftime('%Y-%m-%d %H:%M', time.localtime(goal['updated_at']))}"))
    return 0
