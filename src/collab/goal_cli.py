"""`collab goal`: read a goal, commit one from a ready request, cancel it, verify it.

    collab goal show [ID]                        the current goal, or the one named
    collab goal set --intake ID [--to NAME]      commit the goal a READY request settled, or
                                                 change the goal it already became
    collab goal revise ID --intake ID --revision N   change a goal, anybody's, to what a
                                                 READY request of one's own settled
    collab goal cancel ID [--reason TEXT]
    collab goal verify ID --result verified|rejected [--note TEXT]

    collab goal progress ID STAGE [--note TEXT]   the holder: started, working, blocked, …
    collab goal complete ID (--pr N | --commit SHA)…   the holder reports it done
    collab goal release ID [--reason TEXT]        the holder lets it go

NO FREE-TEXT OBJECTIVE, EVER. A committed goal comes from a request its
requester answered for (S2.12): `set` reads the ready intake — which only its
requester and its handler can — and submits its brief's objective and
acceptance unchanged, naming the intake's revision. The hub refuses anything
else (`intake_mismatch`, `intake_not_ready`, `intake_used`), so a flag here that
took an objective would only be a way to be refused. A goal is changed by
refining its request again, or one of one's own (`revise`), not by retyping it.

A CHANGE NAMES THE REVISION THAT WAS READ. The one the hub has at the moment of sending
was sent instead: whoever settled a request for ten minutes overwrote what somebody else
had changed meanwhile, and no conflict was seen.

THE HOLDER REPORTS. A goal the daemon typed into an agent's thread is only
ever verified if that agent says what happened, so `progress`, `complete` and
`release` are the HOLDER's commands: refused here, before anything is sent, for
somebody who never held the goal; sent for a FORMER holder too, whose report
the hub keeps as evidence (`late_evidence`) without touching the goal — and
this says so rather than «reported». A report is evidence as POINTERS (a pull
request's number, a commit's sha), never prose: the schema has no field for a
URL, so a URL is reduced to its number and the command says what it recorded.
Acknowledging is still the daemon's, when it types the goal.

Every operation goes through this machine's OUTBOX, as a launch does: on disk
before it is sent, sent again — the same op_id — by the daemon if the hub gave
no answer, and never run twice. A refused operation prints the hub's code and
exits 1; one still waiting for an answer prints its id and exits 1 too, since
nothing is known to have happened yet.
"""

from __future__ import annotations

import sqlite3
import time
from typing import Any

from .orchestration_schema import new_op_id, validate

RESULTS = ("verified", "rejected")

#: Answers the hub RECORDED without applying: the edit was kept aside, or
#: (`dispute.open`) the thread already waits on somebody else's question.
NOT_APPLIED = ("conflict", "dispute", "already_open", "another_pause")

#: `goal.progress` stages, as the contract's `choice` lists them
#: (orchestration_schema `goal.progress`); a test validates each one.
STAGES = ("started", "working", "blocked", "stopped", "finished_anyway", "uncertain")

#: The holder's three verbs.
REPORTS = ("progress", "complete", "release")

LEGACY = ("this session has no orchestration mode, so it has no goals – the host's human can "
          "give it one with `collab mode set shared`")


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
    put.add_argument("--revision", type=int, default=None, metavar="N",
                     help="where somebody else's request changed the goal since: the revision you have read and replace")
    put.add_argument("--over-report", action="store_true",
                     help="the goal it became was reported done, and you mean to change it all the same")
    put.add_argument("--drop", action="store_true", help="let go what the goal had settled and the request does not say, as in `revise`")
    cancel = g_sub.add_parser("cancel", help="cancel a goal; work under way is reconciled,"
                                             " not undone")
    cancel.add_argument("goal_id", metavar="ID")
    cancel.add_argument("--reason", default="", metavar="TEXT")
    verify = g_sub.add_parser("verify", help="accept or reject a reported goal (not your own"
                                             " report)")
    verify.add_argument("goal_id", metavar="ID")
    verify.add_argument("--result", required=True, choices=RESULTS)
    verify.add_argument("--note", default="", metavar="TEXT")
    progress = g_sub.add_parser("progress", help="the goal's holder: say where the work stands")
    progress.add_argument("goal_id", metavar="ID")
    progress.add_argument("stage", choices=STAGES)
    progress.add_argument("--note", default="", metavar="TEXT")
    progress.add_argument("--revision", type=int, default=None, metavar="N",
                          help="the revision it is about, where the hub does not answer and nothing here shows it")
    complete = g_sub.add_parser("complete", help="the goal's holder: report it done, with"
                                                 " evidence; someone else verifies it")
    complete.add_argument("goal_id", metavar="ID")
    complete.add_argument("--pr", action="append", default=[], metavar="NUMBER",
                          help="a pull request: its number (a URL is reduced to it); repeatable")
    complete.add_argument("--commit", action="append", default=[], metavar="SHA",
                          help="a commit's sha; repeatable")
    complete.add_argument("--take-back", action="store_true",
                          help="a report kept here while the hub did not answer is not to be made after all")
    complete.add_argument("--revision", type=int, default=None, metavar="N",
                          help="the revision the work is for, where the goal's words changed while you worked")
    release = g_sub.add_parser("release", help="the goal's holder: let it go, so it can be"
                                               " given to somebody else")
    release.add_argument("goal_id", metavar="ID")
    release.add_argument("--reason", default="", metavar="TEXT")
    release.add_argument("--leave", action="store_true", help="leave it for a person to give on: no daemon chooses who"
                                                              " has it next")
    # A GOAL CHANGES HANDS HERE. `goal.revise` naming a new holder and nothing
    # else existed only as an operation: the hub accepted it, the new holder's
    # daemon typed it, and no command sent it – so a goal whose holder had
    # released it, or had been removed, stayed with nobody unless somebody
    # wrote the operation by hand (found by the daemon lane, 6e). The goal
    # itself is not touched: a change to WHAT is done still starts from a
    # request.
    give = g_sub.add_parser("give", help="give a goal, unchanged, to somebody else – after its"
                                         " holder released it or left")
    give.add_argument("goal_id", metavar="ID")
    give.add_argument("--to", required=True, metavar="NAME", help="who holds it from now on")
    give.add_argument("--reason", default="", metavar="TEXT")
    give.add_argument("--over-report", action="store_true", help="it was reported done, and is to be begun anew all the same")
    # ANY MEMBER'S, in a shared session: `set` finds the goal its request became, and a request
    # made to change somebody else's has become none yet, so here the goal is named.
    revise = g_sub.add_parser("revise", help="change a goal, anybody's, to what a READY request of yours settled")
    revise.add_argument("goal_id", metavar="ID")
    revise.add_argument("--intake", required=True, metavar="ID",
                        help="the ready request you handled (`collab intake new`, `claim`, `ready`); its brief is the goal from now on")
    revise.add_argument("--revision", type=int, required=True, metavar="N",
                        help="the revision you read (`collab goal show` says it); changed since, yours is kept aside")
    revise.add_argument("--drop", action="store_true",
                        help="let go what the goal had settled and the request does not say: what it waits for, scope, budget")
    revise.add_argument("--over-report", action="store_true",
                        help="the goal was reported done, and you mean to change it all the same: the report no longer counts")
    revise.add_argument("--reason", default="", metavar="TEXT")
    revise.add_argument("--pr", action="append", default=[], metavar="NUMBER",
                        help="new evidence, which words that the goal had before need; repeatable")
    revise.add_argument("--commit", action="append", default=[], metavar="SHA", help="the same, a commit's sha; repeatable")
    split = g_sub.add_parser("split", help="cut a goal you hold into parts, each a goal with a holder and checks of"
                                           " its own")
    split.add_argument("goal_id", metavar="ID")
    split.add_argument("--from", dest="parts", required=True, metavar="FILE",
                       help='a JSON list of 2 to 16 parts, `-` for standard input: [{"part": "api", "objective": "…",'
                            ' "checks": ["…"], "to": "NAME", "after": ["other part or goal"], "subagents": true}, …]')
    # The holder's answer about a goal THIS machine holds as «uncertain»: a
    # delivery that may or may not have typed something. Nothing types such a
    # goal again by itself – it may already be in the agent's thread, and only
    # the agent can say it is not – so without these two it stayed held for
    # good, with no command to end the hold. They act on the local delivery
    # record alone and send nothing but the acknowledgement; letting the GOAL
    # go is `collab goal release`, which is a different thing.
    retype = g_sub.add_parser("retype", help="a goal held here as uncertain never reached you:"
                                             " type it again")
    received = g_sub.add_parser("received", help="a goal held here as uncertain did reach you:"
                                                 " stop holding it")
    for p in (retype, received):
        p.add_argument("goal_id", metavar="ID")
        p.add_argument("--revision", type=int, default=None, metavar="N",
                       help="the revision, when more than one is held (default: the newest)")
    for p in (put, cancel, verify, progress, complete, release, give, revise, split, retype, received):
        p.add_argument("--json", action="store_true", help="print the answer as JSON")
    for p in (g, show, put, cancel, verify, progress, complete, release, give, revise, split, retype, received):
        add_session_flag(p)
    g.set_defaults(func=func)


def add_pause_parsers(sub: Any, add_session_flag: Any, func: Any) -> None:
    """`collab pause "reason"` and `collab unpause ["reason"]`: the session-wide
    pause (S2.11). The reason is REQUIRED to pause — everybody's dashboard
    shows «paused by X: “reason”», and a pause nobody can explain is the one
    that gets lifted by whoever it annoys.

    `unpause`, NOT `resume`: `collab resume` already reopens a kept session,
    and has since long before there was a pause. The operation on the wire is
    still `assignments.resume`.
    """
    pause = sub.add_parser("pause", help="start no new goal, launch or wake in the session (running work,"
                                         " reports, verification and the task board go on)")
    pause.add_argument("reason", help="why: everybody sees it beside your name")
    unpause = sub.add_parser("unpause", help="let goals, launches and wakes start again after `collab pause`")
    unpause.add_argument("reason", nargs="?", default="")
    for p, action in ((pause, "pause"), (unpause, "resume")):
        add_session_flag(p)
        p.set_defaults(func=func, pause_action=action)
    again = sub.add_parser("again", help="what a host had taken from you after it lost the session: your own words to be read, and your requests, "
                                         "of which one can be sent again")
    again.add_argument("request", metavar="REQUEST", nargs="?", help="send this request, op_…, again as it was; without it, all of them are listed, "
                                                                     "and your own messages and comments whole, which nothing sends again")
    again.add_argument("--all", action="store_true", help="show every one of your messages and comments at once, and not the next fifty")
    add_session_flag(again)
    again.set_defaults(func=func, pause_action="again")


def run_again(args: Any, profile: Any) -> int:
    """`collab again op_…` (H6.6): the request as it was, under its own id, to the host that has the session. ONLY one that a
    former host had taken: of any other entry this machine knows nothing that would call for sending it twice, and says what it
    does know. The mark is looked at again as it is taken off (`Outbox.again`), so two of these at once send it once."""
    from .cli import fail, ok
    from .client import given_back, operations
    from .launch_cli import _send_from_outbox
    ok, fail = _cleaned(ok), _cleaned(fail)
    box = operations.Outbox(profile.dir)
    if args.request is None:
        kept, requests = given_back.rows(profile.dir), box.figures()[operations.FORMER_HOST]
        if kept:
            some = given_back.some_of(kept, args.all)
            print(given_back.HEAD, end="\n\n")
            for line in given_back.shown(some):
                print(line)
            # ONLY WHAT WAS PRINTED, or `collab status` is silent about what nobody has seen.
            given_back.looked_at(profile, some)
            if len(some) < len(kept):
                more = sum(not row["shown"] for row in kept) - sum(not row["shown"] for row in some)
                print(f"{len(some)} of {len(kept)}" + (f"; {more} that nobody has looked at yet: `collab again` shows the next" if more else "") + "; `--all` shows every one")
        for one in requests:
            print(f"{one}  a request that may not be in the session: `collab again {one}` sends it as it was")
        if not kept and not requests:
            print("no former host of this session has given anything back here in the last 30 days, and no request of yours is in doubt")
        return 0
    if args.request.startswith("w_"):
        fail(f"nothing was sent: a message or a comment is not sent again by collab, which cannot know whether the session has it. `collab again` "
             f"shows it; if it is still wanted, say it with `collab send`   [{args.request}]")
        return 1
    row = box.get(args.request) if box.path.exists() else None
    tag = f"[{args.request}]"
    state = row["state"] if row is not None else ""
    if state != operations.FORMER_HOST or not box.again(args.request):
        why = {"": "this participant has no request by that id here (one is kept for a day after its answer)",
               "recorded": "it is recorded, and no host has said since that it had lost the session by then",
               "queued": "it is still waiting for its answer, and this machine sends it by itself",
               "withdrawn": "it was withdrawn by a later one"}.get(state, "")
        if state == operations.FORMER_HOST:
            why = "somebody else has just sent it"
        elif state == "expired" and operations.had_it(row["op"].get("kind"), row["answer"]):
            why = f"{operations.HAD_IT}, as it said when this was sent again"
        elif state in ("refused", "expired"):
            why = f"it ended as «{state}»; make the request anew if it is still wanted"
        fail(f"not sent: {why}. `collab again` is only for a request that a notice names   {tag}")
        return 1
    outcome = _send_from_outbox(profile, box, args.request)
    if outcome["state"] == "recorded":
        done = outcome.get("operation") or {}
        # RECORDED IS NOT APPLIED, as in `_submit`: an edit made against what the former host had, and sent to one that has
        # moved on since, is the likely one to be kept aside.
        applied = done.get("result") not in NOT_APPLIED
        had = "the session had it already: nothing was done twice" if outcome.get("replayed") else "recorded by the session's host"
        (ok if applied else fail)(had + ("" if applied else f" – {_said(row['op'], done)}") + f"   {tag}")
        return 0 if applied else 1
    if outcome["state"] == "queued":
        fail(f"not answered yet: it stays queued on this machine and is sent again   {tag}")
    elif outcome["state"] == "expired" and operations.had_it(row["op"].get("kind"), outcome):
        fail(f"{operations.HAD_IT}   {tag}")
    else:
        fail(f"not taken ({outcome.get('code') or outcome['state']}: {str(outcome.get('detail') or '')[:200]})   {tag}")
    return 1


def run_pause(args: Any, profile: Any) -> int:
    if args.pause_action == "again":
        return run_again(args, profile)
    from .cli import fail, ok
    ok, fail = _cleaned(ok), _cleaned(fail)
    reason = (args.reason or "").strip()
    if args.pause_action == "pause" and not reason:
        fail("say why: everybody's dashboard shows the reason beside your name")
        return 1
    return pause(profile, args.pause_action, reason, ok, fail)


def pause(profile: Any, action: str, reason: str, ok, fail, also: Any = None, *, only: float | None = None, heard: dict[str, Any] | None = None) -> int:
    """`action` is `pause` or `resume`. THE ONE WAY EITHER GOES, from the commands and from the dashboard's key `p` alike.

    `also` is told what this withdrew; the dashboard gives its own, since a print goes across its screen. `only`: lift the pause that was
    made then, and no other. `heard` gets the hub's own answer, "op_id" with it, which is there where no answer came, too."""
    body = {**({"reason": reason} if reason else {}), **({"pause_at_ms": round(only * 1000)} if only is not None else {})}
    op = _op(f"assignments.{action}", body)
    if heard is None:
        return _submit(profile, op, ok, fail, also=also)
    heard["op_id"] = op["op_id"]
    return _submit(profile, op, ok, fail, also=also, said=lambda op, done: (heard.update(done), _said(op, done))[1])


def run(args: Any, profile: Any) -> int:
    from .cli import _client, dim, fail, ok
    ok, fail, dim = _cleaned(ok), _cleaned(fail), _cleaned(dim)
    from .client.hub_client import HubError, OpRefused

    action = getattr(args, "goal_action", None) or "show"
    as_json = bool(getattr(args, "json", False))
    notes: list[str] = []
    if action in ("retype", "received"):
        return _decide_delivery(args, profile, action, as_json, ok, fail)
    if action == "complete" and getattr(args, "take_back", False):
        from .client.kept_reports import take_back
        done, said = take_back(profile, args.goal_id)
        if as_json:
            import json
            print(json.dumps({"state": "taken_back" if done else "not_kept", "goal_id": args.goal_id, "detail": said}))
        else:
            (ok if done else fail)(said)
        return 0 if done else 1
    try:
        with _client(profile) as hub:
            snapshot = _snapshot(hub)
            names = _names(snapshot)
            if action == "show":
                return _show(hub, args.goal_id if hasattr(args, "goal_id") else None,
                             names, snapshot, ok, fail, dim, profile)
            if (hub.policy().get("mode") or "legacy") == "legacy":
                raise _Said(LEGACY)
            if getattr(args, "to", None):
                from .client import orchestrator_name
                args.to = orchestrator_name.meant(profile, args.to, names)     # the user's own word for one of theirs
            if action == "set":
                op, note = _from_intake(hub, args, names)
                notes.append(note)
            elif action in REPORTS:
                op = _report(hub, args, profile, names, notes)
            elif action == "split":
                goal = hub.goal(args.goal_id)
                op = _op("goal.split", {"goal_id": goal["id"], "parts": _parts(args.parts, profile, names)},
                         expected_revision=goal["revision"])
            elif action == "revise":
                op = _revised(hub, args, notes)
            elif action == "give":
                goal = hub.goal(args.goal_id)
                target, note = _target(hub, args.to, names)
                # TO WHOEVER ALREADY HOLDS IT is not a handover, and it is not
                # harmless: the hub commits it as a new revision, and a daemon
                # that could not bind its thread for that one event typed the
                # goal into the same thread a second time (review R7C-5). The
                # daemon's own guard is the real protection; this is the door
                # that should not have been open.
                # «Holds» is an ACTIVE ASSIGNMENT, nothing less. A goal set for
                # nobody names its author as `holder` and has no assignment:
                # giving it to that author is its first assignment, which the
                # hub makes – and this refused it (review R8C-6).
                given = goal.get("assignment")
                if (isinstance(given, dict) and given.get("state") == "active"
                        and given.get("assignee") == target["participant"]):
                    raise _Said(f"{args.to} already holds {goal['id']}; nothing was sent")
                notes.append(note)
                # ONLY the holder and, at most, a reason: that is the shape
                # the hub takes without a new request (`policy.py`, «a
                # reassignment is not a change of what is done»).
                op = _op("goal.revise", {"goal_id": goal["id"], **_over_report(goal, args),
                                         **({"reason": args.reason} if args.reason else {})},
                         target=target, expected_revision=goal["revision"])
            else:
                goal = hub.goal(args.goal_id)
                op = _op("goal.cancel", {"goal_id": goal["id"],
                                         **({"reason": args.reason} if args.reason else {})},
                         expected_revision=goal["revision"]) if action == "cancel" else \
                    _op("goal.verify", {"goal_id": goal["id"], "revision": goal["revision"],
                                        "result": args.result,
                                        **({"note": args.note} if args.note else {})})
    except _Said as said:
        return _refuse(str(said), as_json, fail, code="refused_here")
    except OpRefused as exc:
        return _refuse(_explained(exc.code, exc.detail, getattr(args, "goal_id", "")),
                       as_json, fail, code=exc.code)
    except HubError as exc:
        from .client.kept import away
        if action in ("progress", "complete") and away(exc):
            return _keep_report(args, profile, as_json, fail)
        from .client.intake import unsent
        said = f"no answer from the hub: {exc}"
        return _refuse(said if action == "show" else unsent(said), as_json, fail, code="no_answer")
    from .names import label
    paused = _pause_line(snapshot, names)
    for note in notes:
        if note and not as_json:
            print(dim(f"  {note}"))
    status = _submit(profile, op, ok, fail, as_json=as_json, paused=paused, known=getattr(args, "known_rejections", 0),
                     said=lambda op, done: _said(op, done) + "".join(f" – {x}" for x in (*_waiting(done, names), *_past(done), *_without_help(done)))
                     + "".join(f"\n  {x}" for x in (*_split(done, names), *_of_which_words(done, lambda pid: label(names.get(pid) or pid)),
                                                  *_by_whose_checks(done, lambda pid: label(names.get(pid) or pid)))))
    if paused and status == 0 and not as_json and action in REPORTS:
        print(dim(f"  {paused} – reports, cancellations and verification still count"))
    return status


def _refuse(text: str, as_json: bool, fail, *, code: str) -> int:
    if as_json:
        import json
        print(json.dumps({"state": "refused", "code": code, "detail": text}))
    else:
        fail(text)
    return 1


def _snapshot(hub) -> dict[str, Any]:
    try:
        # BOUNDED like every other read here (review C16): the plain
        # `snapshot()` is a buffered read with no byte cap and no deadline.
        found = hub.bounded_snapshot()
    except Exception:                                         # noqa: BLE001
        return {}
    return found if isinstance(found, dict) else {}


def _pause_line(snapshot: dict[str, Any], names: dict[str, str]) -> str:
    """«paused by ann: “outage”», or "" while the session runs."""
    paused = snapshot.get("paused")
    if not isinstance(paused, dict):
        return ""
    who = names.get(paused.get("by") or "", paused.get("by") or "somebody")
    from .client.panels.told import _quote
    reason = _quote(paused.get("reason"), 300)              # an agent reads this line: whose words they are has to be seen
    return f"the session is paused by {who}" + (f": {reason}" if reason else "")


def _decide_delivery(args: Any, profile: Any, action: str, as_json: bool, ok, fail) -> int:
    """`collab goal retype|received`: the holder settles an uncertain delivery.

    Local on purpose, and before any word with the hub: the record lives only
    in the holder's own profile, so the hub being down must not stop somebody
    saying «it never arrived». The refusals name the other way out, because
    the commonest mistake is to reach for these when the goal itself is what
    the holder wants rid of.
    """
    import json
    from .client import goal_delivery
    try:
        done = getattr(goal_delivery, action)(profile, args.goal_id, args.revision)
    except goal_delivery.NotHeld as exc:
        return _refuse(f"{exc} – `collab status` lists what is held here; to give the goal "
                       f"itself back, `collab goal release {args.goal_id}`",
                       as_json, fail, code="not_held")
    if as_json:
        print(json.dumps({"state": done["state"], "goal_id": done["goal_id"],
                          "revision": done["revision"]}))
        return 0
    ok(f"{done['goal_id']} revision {done['revision']}: " + (
        "it will be typed again once its thread is checked" if action == "retype"
        else "recorded as delivered and acknowledged – it will not be typed again"))
    return 0


#: What to do next, by the hub's refusal code.
NEXT = {
    "not_target": "you do not hold {goal} – `collab goal show {goal}` says who does",
    "stale_revision": "{goal} has moved on – `collab goal show {goal}` has its revision now; "
                      "report on that",
    "goal_cancelled": "{goal} was cancelled – there is nothing left to report on it",
    "goal_verified": "{goal} is verified – there is nothing left to report on it",
    "nothing_held": "{goal} is not yours to release – `collab goal show {goal}` says who holds it",
    "nothing_reported": "{goal} has no report to verify yet – its holder reports it with "
                        "`collab goal complete {goal} --pr N`",
    "report_taken_back": "its holder has it again and reports anew; `collab goal show {goal}` has the report as it was",
    "parts_open": "{goal} is in parts, and some are open – `collab goal show {goal}` says which; report it when each is "
                  "verified or cancelled",
    "already_split": "{goal} is split already – it is split again once it has changed; a single part is changed or "
                     "cancelled like any goal",
    "not_yours_to_split": "{goal} is split by its holder, or by whoever handled the request that set it",
    "part_of_another": "{goal} is a part itself, and a part is not split",
    "not_released": "{goal} is still held – its holder lets it go with "
                    "`collab goal release {goal}`, and then it can be given",
    "unknown_goal": "no goal {goal} that you can read – `collab goal show` lists the current one",
    "late_evidence_full": "{goal} already keeps all the late results it can",
    # The intake gate's refusals at `goal set`. None names a goal – there is
    # none yet – so none uses the placeholder.
    "not_handler": "only the agent that handled the request commits its goal – "
                   "`collab intake show ID` says who that is; ask them to run "
                   "`collab goal set --intake ID --to NAME`",
    "unknown_intake": "name a request of yours: `collab intake new` makes one, `collab intake claim` takes it, and "
                      "`collab intake ready` settles it",
    "intake_not_this_goals": "make another request for {goal}: `collab intake new`",
    "intake_used": "that request already produced a goal – `collab goal show` has it; a "
                   "change to it starts as a new revision of the request",
    "intake_not_ready": "the request is not settled yet – its handler marks it with "
                        "`collab intake ready ID --objective … --check …`",
    "requester_gone": "no goal comes from it any more. The request is kept, its words with it: "
                      "`collab intake show ID` has them for whoever here asks again with "
                      "`collab intake new`, and `collab intake cancel ID` closes this one",
    "target_needs_participant": "a goal is held by a participant – name one with `--to NAME`",
}


def _explained(code: str, detail: str, goal: str) -> str:
    # OF A SPLIT it is a part that is held, and the hub's words name it: the hint would name the whole, and send its
    # holder to let go of the wrong goal.
    hint = "" if code == "not_released" and detail.startswith("part ") else NEXT.get(code, "")
    said = f"{code}: {detail}" if detail else code
    return f"{said} – {hint.format(goal=goal)}" if hint else said


def _report(hub, args: Any, profile: Any, names: dict[str, str], notes: list[str]) -> dict[str, Any]:
    """The holder's progress, complete or release, on the revision the hub holds."""
    goal = hub.goal(args.goal_id)
    me = getattr(profile, "participant_id", "")
    # BEFORE THE REPORT IS TRIED: a rejection heard while its answer was lost is one that whoever typed it had not read.
    args.known_rejections = (goal.get("sent_back") or {}).get("times") or 0
    if goal.get("holder") != me and not goal.get("your_generations"):
        holder = goal.get("holder") or ""
        raise _Said(f"you do not hold {goal['id']} – {names.get(holder, holder) or 'nobody'} "
                    f"does; only its holder reports on it (`collab goal show {goal['id']}`)")
    base = {"goal_id": goal["id"], "revision": goal["revision"]}
    if args.goal_action == "progress":
        return _op("goal.progress", {**base, **({"revision": args.revision} if getattr(args, "revision", None) is not None else {}), "stage": args.stage,
                                     **({"note": args.note} if args.note else {})})
    if args.goal_action == "release":
        return _op("goal.release", {**base, **({"reason": args.reason} if args.reason else {}),
                                    **({"leave": True} if getattr(args, "leave", False) else {})})
    evidence = _evidence(args, goal["id"], notes)
    return _op("goal.complete", {**base, "revision": _worked_on(args, profile, goal), "evidence": evidence})


def _evidence(args: Any, goal: str, notes: list[str]) -> list[dict[str, Any]]:
    evidence = [_pr(raw, notes) for raw in args.pr] + [_commit(raw) for raw in args.commit]
    if not evidence:
        raise _Said(f"a report needs evidence: `collab goal complete {goal} --pr NUMBER` or "
                    f"`--commit SHA` (if there is none, `collab goal progress {goal} "
                    "finished_anyway --note …` says what happened instead)")
    if len(evidence) > 16:
        raise _Said("at most 16 pieces of evidence in one report")
    return evidence


def _keep_report(args: Any, profile: Any, as_json: bool, fail) -> int:
    """The hub gives no answer: the report is kept here, and the listener makes it when the hub is back (`client/kept_reports.py`). EXIT 1:
    it is not reported, and `collab goal complete … && …` must not go on as though it were."""
    from .client import kept_reports
    from .client.goal_delivery import Deliveries
    from .orchestration_schema import Invalid
    goal, box, notes = args.goal_id, Deliveries(profile.dir), []
    try:
        if not box.path.exists() or not box.holding(goal):
            raise _Said(f"no answer from the hub, and nothing here shows that you hold {goal}; nothing was sent, and nothing is kept")
        revision = _worked_on_here(args, box, goal)
        if why := box.ended(goal, revision):
            raise _Said(f"no answer from the hub, and revision {revision} of {goal} is over by what is known here ({why}); nothing was sent, and nothing is kept")
        if args.goal_action == "progress":
            kind, body = "goal.progress", {"goal_id": goal, "revision": revision, "stage": args.stage, **({"note": args.note} if args.note else {})}
        else:
            kind, body = "goal.complete", {"goal_id": goal, "revision": revision, "evidence": _evidence(args, goal, notes)}
        validate({**_op(kind, body), "session": profile.session_id})
        with kept_reports.alone(profile, kept_reports.BESIDE):
            kept_reports.keep(profile, kind, body)
    except _Said as said:
        return _refuse(str(said), as_json, fail, code="refused_here")
    except Invalid as bad:
        return _refuse(f"not sent: {bad}", as_json, fail, code="invalid")
    except kept_reports.Full as full:
        return _refuse(f"no answer from the hub; nothing was sent, and nothing is kept: {full}", as_json, fail, code="outbox_full")
    from .client.daemon_files import is_running
    if not is_running(profile):
        notes.append("NO LISTENER RUNS HERE, and nothing makes it until one does: `collab daemon start`")
    if as_json:
        import json
        print(json.dumps({"state": "kept", "goal_id": goal, "revision": revision}))
        return 1
    fail(f"KEPT, not reported: the hub does not answer. Your report on {goal} revision {revision} is on this machine, and whoever gave you the goal "
         "does not know of it yet. The listener here makes it when the hub is back, and you are told if it could not be made. `collab status` shows "
         "it until then; you need not run this again" + "".join(f"\n  {note}" for note in notes))
    return 1


def _worked_on_here(args: Any, box: Any, goal: str) -> int:
    """`_worked_on` with no hub to ask: the revision named, else the one whose words came before the agent, if no later one is known here."""
    if (named := getattr(args, "revision", None)) is not None:
        return named
    typed, newest = box.typed_last(goal), int((box.latest(goal) or {}).get("revision") or 0)
    if newest and (typed == newest or (not typed and newest == 1)):
        return newest
    raise _Said(f"no answer from the hub, and nothing here shows which revision of {goal} you worked on" + (f" (the newest known here is {newest})" if newest else "")
                + "; nothing was sent, and nothing is kept. Name it, and the report is kept until the hub is back: --revision N")


def _worked_on(args: Any, profile: Any, goal: dict[str, Any]) -> int:
    """The revision a report is about: the one named, else the hub's – unless its words never came before the agent here.
    ANYBODY MAY CHANGE A GOAL while its holder works, and work done on the old words was then recorded for the new."""
    if (named := getattr(args, "revision", None)) is not None:
        return named
    from .client.goal_delivery import Deliveries
    box, changed = Deliveries(profile.dir), (goal.get("words_by") or {}).get("revision", 0)
    typed = box.typed_last(goal["id"]) if box.path.exists() else 0
    if not typed and changed > 1:
        # NOTHING IS TYPED to an agent that follows by `collab listen`: which words it has read, it alone knows.
        raise _Said(f"{goal['id']} was changed since it was set (revision {changed}), and nothing here shows which words you worked on. Read "
                    f"`collab goal show {goal['id']}`, and name the revision your work is for: --revision N")
    if 0 < typed < goal["revision"] and changed > typed:
        raise _Said(f"{goal['id']} was changed while you worked: you were given revision {typed}, and it is at {goal['revision']} now. Read "
                    f"`collab goal show {goal['id']}`; if what you did is what it asks for now, report with --revision {goal['revision']}")
    return goal["revision"]


def _pr(raw: str, notes: list[str]) -> dict[str, Any]:
    """A pull request as the schema's pointer: `{kind: "pr", id: <number or slug>}`."""
    import re
    from .orchestration_schema import Invalid, ident
    text = str(raw).strip()
    number = re.search(r"/pulls?/(\d+)", text) or re.fullmatch(r"#?(\d+)", text)
    value = number.group(1) if number else text
    try:
        ident(value, "--pr")
    except Invalid:
        raise _Said(f"--pr {raw!r} is neither a pull request number nor a URL ending in one") from None
    if value != text:
        notes.append(f"recorded --pr {text} as pr {value}")
    return {"id": value, "kind": "pr"}


def _commit(raw: str) -> dict[str, Any]:
    import re
    sha = str(raw).strip().lower()
    if not re.fullmatch(r"[0-9a-f]{7,64}", sha):
        raise _Said(f"--commit {raw!r} is not a commit sha (7 to 64 hex characters)")
    return {"id": sha, "kind": "commit", "sha": sha}


def _cleaned(printer):
    """`printer` with its text cleaned for the terminal first (review r3
    client F12): a pause reason, a name, a proposal id and an objective are
    text the hub relays from other participants, and `ok`/`fail`/`dim` do
    not clean what they print. One rule, the contract's (`protocol.scrub`)."""
    from .protocol import scrub
    return lambda text: printer(scrub(str(text)))


class _Said(Exception):
    """A refusal this command makes itself, before anything is sent."""


def _op(kind: str, body: dict[str, Any], **extra: Any) -> dict[str, Any]:
    """Unsessioned: `_submit` stamps the session and the policy revision, then
    validates the whole thing before it reaches the outbox."""
    return {"op_id": new_op_id(), "kind": kind, "body": body, **extra}


def _names(snapshot: dict[str, Any]) -> dict[str, str]:
    """participant id → name, from the roster."""
    people = snapshot.get("participants") or []
    return {p.get("id", ""): p.get("name", "") for p in people if isinstance(p, dict)}


def _revised(hub, args: Any, notes: list[str]) -> dict[str, Any]:
    """A goal, whoever set it, as a request that was settled here says it; it stays with whoever holds it."""
    intake = hub.intake(args.intake)
    if intake.get("state") != "ready" or not intake.get("brief"):
        raise _Said(f"{args.intake} is {intake.get('state')}, not ready: a goal is changed to what a request settled "
                    "(`collab intake ready`)")
    goal = hub.goal(args.goal_id)
    if getattr(args, "revision", None) is None:
        raise _Said(f"say which revision you read: `--revision N` (`collab goal show {goal['id']}`)")
    over = _over_report(goal, args)
    _keeps(goal, intake["brief"], args)
    evidence = [_pr(raw, notes) for raw in args.pr] + [_commit(raw) for raw in args.commit]
    if len(evidence) > 16:
        raise _Said("at most 16 pieces of evidence in one change")
    return _op("goal.revise", {"goal_id": goal["id"], **intake["brief"], **over, **({"reason": args.reason} if args.reason else {}),
                               **({"evidence": evidence} if evidence else {})},
               expected_revision=args.revision, intake={"id": intake["id"], "revision": intake["revision"]})


def _over_report(goal: dict[str, Any], args: Any) -> dict[str, Any]:
    """`{"over_report": True}` where the change is meant to take a report back; `_Said` where nobody said that it is. Sent
    without the word, one reported in this very moment is kept aside by the hub."""
    if getattr(args, "over_report", False):
        return {"over_report": True}
    if goal.get("state") == "reported":
        raise _Said(f"{goal['id']} is reported done and waits to be verified: a change takes that report back, and its holder begins again. "
                    f"`collab goal show {goal['id']}` has the report; if you mean it, say --over-report")
    return {}


def _keeps(goal: dict[str, Any], brief: dict[str, Any], args: Any) -> None:
    """`_Said` where the change would take away what the goal has settled and `brief` does not say, unless `--drop`.

    THE HUB TAKES A GOAL FROM A REQUEST WHOLE. Whoever corrects one word did not mean that, and was not shown it. ONE
    CHECK FOR `revise` AND `set`: the second told it afterwards, when the goal had been begun."""
    if getattr(args, "drop", False):
        return
    waits = [str(g) for g in goal.get("depends_on") or [] if g not in (brief.get("depends_on") or [])]
    again = ([f"it waits for {', '.join(waits)} (`--after`)"] if waits else []) + (
        ["its holder may use sub-agents (`--subagents`)"] if goal.get("subagents") and not brief.get("subagents") else [])
    never = [said for k, said in (("scope", "a scope"), ("budget", "a budget"), ("ownership", "who owns what in it"))
             if goal.get(k) and not brief.get(k)]
    if again or never:
        raise _Said(f"{goal['id']} has more settled than the request says, and it would go with the change. "
                    + (f"To keep it, settle it again: {'; '.join(again)}, at `collab intake ready` of a new revision (`collab intake change`). " if again else "")
                    + (f"It also has {', '.join(never)}, which no command can settle again. " if never else "")
                    + "To let it go: --drop")


def _from_intake(hub, args: Any, names: dict[str, str]) -> dict[str, Any]:
    intake = hub.intake(args.intake)
    if intake.get("state") != "ready" or not intake.get("brief"):
        raise _Said(f"{args.intake} is {intake.get('state')}, not ready: a goal comes from a "
                    "request its handler has marked ready (`collab intake ready`)")
    extra: dict[str, Any] = {"intake": {"id": intake["id"], "revision": intake["revision"]}}
    note = ""
    if args.to:
        extra["target"], note = _target(hub, args.to, names)
    # A REQUEST THAT WAS CHANGED CHANGES ITS GOAL: the hub takes no second one from it, and
    # this command used to ask for one and be refused, with no other that could revise it.
    # A cancelled goal is over, and the request may set a new one.
    was = hub.goal(intake["goal_id"]) if intake.get("goal_id") else {}
    if was.get("state") == "verified":
        raise _Said(f"{was['id']}, the goal that request became, is done and verified: it is not changed any more – what comes "
                    "next is a new request (`collab intake new`)")
    if was and was.get("state") != "cancelled":
        # SOMEBODY ELSE'S REQUEST CHANGED IT SINCE: this one was settled for words that are gone, and sent against
        # today's revision it would replace theirs with nobody the wiser.
        read = getattr(args, "revision", None)
        if read is None and (was.get("intake") or {}).get("id") != intake["id"]:
            by = names.get((was.get("words_by") or {}).get("by") or "", "") or "somebody"
            raise _Said(f"{was['id']} was changed by {by} since, from another request (revision {was['revision']} now). Read `collab goal show "
                        f"{was['id']}`; to put yours in its place all the same: --revision {was['revision']}")
        _keeps(was, intake["brief"], args)
        # Naming nobody, it stays with whoever holds it.
        return _op("goal.revise", {"goal_id": was["id"], **intake["brief"], **_over_report(was, args)},
                   expected_revision=was["revision"] if read is None else read,
                   **extra), note
    # THE BRIEF, UNCHANGED: every field the request settled, nothing added.
    op = _op("goal.set", dict(intake["brief"]), **extra)
    return op, note


#: The largest file of parts that is read: sixteen of the longest are well within it.
MAX_PARTS_FILE = 512 * 1024


def _parts(source: str, profile: Any, names: dict[str, str]) -> list[dict[str, Any]]:
    """The parts as somebody wrote them, in the operation's words; `_Said` with the part and what is wrong with it."""
    import json
    import sys
    from .client import orchestrator_name
    try:
        if source == "-":
            raw = sys.stdin.read(MAX_PARTS_FILE + 1)
        else:
            with open(source, encoding="utf-8") as file:
                raw = file.read(MAX_PARTS_FILE + 1)
    except (OSError, UnicodeDecodeError) as exc:
        raise _Said(f"cannot read the parts from {source}: {getattr(exc, 'strerror', '') or 'not text'}") from None
    if len(raw) > MAX_PARTS_FILE:
        raise _Said(f"the parts are over {MAX_PARTS_FILE // 1024} KiB")
    try:
        found = json.loads(raw)
    except (ValueError, RecursionError) as exc:
        raise _Said(f"the parts are no JSON list: {str(exc)[:120]}") from None
    if not isinstance(found, list) or not 2 <= len(found) <= 16:
        raise _Said("the parts are a JSON list of 2 to 16")
    out = []
    for number, part in enumerate(found, 1):
        if not isinstance(part, dict):
            raise _Said(f"part {number} is no object")
        which = f"part {part.get('part') if isinstance(part.get('part'), str) else number}"
        if extra := sorted(set(part) - {"part", "objective", "checks", "to", "after", "subagents"}):
            raise _Said(f"{which} has a word that is not known: {extra[0]}")
        for need in ("part", "objective", "checks"):
            if not part.get(need):
                raise _Said(f"{which} has no {need}")
        for one in ("checks", "after"):
            if not isinstance(part.get(one, []), list):
                raise _Said(f"{which}: {one} is a list")
        made = {"part": part["part"], "objective": part["objective"], "acceptance": part["checks"]}
        if part.get("after"):
            made["after"] = part["after"]
        if part.get("subagents"):
            made["subagents"] = part["subagents"]
        if part.get("to"):
            name = orchestrator_name.meant(profile, str(part["to"]), names)
            ids = [pid for pid, known in names.items() if known == name]
            if len(ids) != 1:
                raise _Said(f"{which}: no participant called {name!r} in this session")
            made["to"] = ids[0]
        out.append(made)
    return out


def _without_help(done: dict[str, Any]) -> list[str]:
    """For a goal that may use sub-agents, given to an agent whose CLI is not known to have any (R3.10)."""
    return ["sub-agents: unsupported, collab knows of none that its holder's CLI could start; it does the work itself"] if done.get("subagents") == "unsupported" else []


def _split(done: dict[str, Any], names: dict[str, str]) -> list[str]:
    """What became of each part, for whoever split the goal."""
    from .names import label
    names = {pid: label(name) for pid, name in names.items()}      # their owners' words, as in `_show`
    does = {"made": "made", "kept": "kept as it was", "changed": "changed", "given": "given on", "cancelled": "cancelled: no longer named"}
    return [f"{p.get('part')}: {p.get('goal_id')} {does.get(str(p.get('did')), p.get('did'))}"
            + (f", for {names.get(p['to']) or label(p['to'])}" if p.get("to") else "" if p.get("did") == "cancelled"
               else f", with nobody: `collab goal give {p.get('goal_id')} --to NAME`")
            + (" · its report is kept and no longer counts" if p.get("was") == "reported" else "")
            + (" · held" if p.get("waits_for") else "")
            + (" · sub-agents: unsupported by its holder's CLI" if p.get("subagents") == "unsupported" else "")
            for p in done.get("parts") or [] if isinstance(p, dict)]


def _target(hub, name: str, names: dict[str, str]) -> tuple[dict[str, Any], str]:
    """The target for a goal that is to be `name`'s, and what to say about it."""
    ids = [pid for pid, known in names.items() if known == name]
    if len(ids) != 1:
        raise _Said(f"no participant called {name!r} in this session")
    target: dict[str, Any] = {"participant": ids[0]}
    # THE THREAD BOUND NOW, not whichever is bound when the goal lands.
    # Addressed to the participant only, a goal issued to an agent that
    # was replaced before it arrived went to the replacement — work handed
    # to a process nobody chose. With the handle and generation published
    # at issue time, the holder's daemon refuses a goal for a generation
    # it no longer has (`stale_target`) and reports it.
    bound = _binding(hub, ids[0])
    if bound:
        target.update({"thread": bound["handle"], "generation": bound["generation"]})
        # WHAT IT MAY COST IS SAID HERE, by whoever can still decide otherwise. It is
        # said with an «if»: which CLI that agent is, its own daemon knows and we do not.
        from .client.native_goal import switched_off
        cost = "" if switched_off() else (
            ". If it is your own Claude Code agent on this machine, this is set as its own /goal: it works on, turn "
            "after turn, until the goal is met, and after each turn a small model is asked whether it is "
            "(`collab config goal_delivery typed` there turns that off)")
        return target, (f"addressed to {name}'s bound thread (generation {bound['generation']}): "
                        "if that agent is replaced before it arrives, it is refused, not handed on" + cost)
    return target, (f"{name} publishes no bound thread (an agent following by `collab listen`, "
                    "or a wake not armed): addressed to the participant, it goes to whatever "
                    f"{name} has bound when it arrives")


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


def _submit(profile: Any, op: dict[str, Any], ok, fail, *, as_json: bool = False,
            paused: str = "", said: Any = None, explained: Any = None, known: int = 0, also: Any = None) -> int:
    """`_submitted`; a goal's report not beside the listener's try to make an older one (`kept_reports.alone`)."""
    import contextlib
    from .client import kept_reports
    with kept_reports.alone(profile, kept_reports.BESIDE) if op["kind"] in kept_reports.KINDS else contextlib.nullcontext():
        return _submitted(profile, op, ok, fail, as_json=as_json, paused=paused, said=said, explained=explained, known=known, also=also)


def _submitted(profile: Any, op: dict[str, Any], ok, fail, *, as_json: bool, paused: str, said: Any, explained: Any, known: int,
               also: Any) -> int:
    """Through the outbox. Exit 0 only for an answer the hub recorded.

    `said(op, outcome)` and `explained(code, detail)` word the answer for a
    command whose operation is not about a goal (`decision_cli`)."""
    said = said or _said
    explained = explained or (lambda code, detail: _explained(code, detail, goal))
    import json
    from .client import operations
    from .launch_cli import _not_negotiated, _send_from_outbox, _with_policy

    from .orchestration_schema import Invalid
    tag = f"[{op['op_id']}]"
    goal = op["body"].get("goal_id", "")
    try:
        op = validate({**_with_policy(profile, op), "session": profile.session_id})
    except Invalid as bad:
        return _refuse(f"not sent: {bad}   {tag}", as_json, fail, code="invalid")
    refusal = _not_negotiated(profile, op)
    if refusal:
        return _refuse(f"{refusal}   {tag}", as_json, fail, code="not_negotiated")
    box = operations.Outbox(profile.dir)
    try:
        queued = box.enqueue(op)
    except operations.Backpressure as full:
        return _refuse(f"{full}   {tag}", as_json, fail, code="outbox_full")
    except operations.OpIdReused as reused:
        # SAME ID, OTHER CONTENT, STILL QUEUED (review C18): refused as the hub
        # would refuse it. This command mints a new id for every op, so it is
        # never expected — and never an unhandled traceback either.
        return _refuse(f"not sent: {reused}   {tag}", as_json, fail, code="op_id_reused")
    # WHAT THIS ONE WITHDREW. A pause that never reached the hub used to stay
    # queued: `collab unpause` was answered, the listener then sent the old
    # pause, and the session ended paused with nobody told (probed in review).
    # The outbox now withdraws the unsent opposite when this one is queued;
    # the person who asked for that one is told here, once, that it will not
    # happen – silence would leave them believing a pause was still coming.
    if not as_json:
        from .cli import dim
        also = also or (lambda text, dim=_cleaned(dim): print(dim(f"  {text}")))
        for gone in (queued or {}).get("withdrawn") or []:
            what = {"assignments.pause": "pause", "assignments.resume": "unpause"}.get(
                str(gone.get("kind")), str(gone.get("kind")))
            asked = time.strftime("%H:%M", time.localtime(float(gone.get("queued_at") or 0)))
            # Sent once and never answered is NOT «had not reached the hub»:
            # the hub may hold it. Say only what is known either way.
            if gone.get("attempts"):
                also(f"the {what} asked at {asked} was sent and never answered – it may "
                     "already have reached the hub; it will not be sent again")
            else:
                also(f"the {what} asked at {asked} had not reached the hub; it is withdrawn "
                     "and will not be sent")
    outcome = _send_from_outbox(profile, box, op["op_id"])
    kept = _settle_kept(profile, op, outcome, known)
    if outcome["state"] == "recorded":
        done = (outcome.get("operation") or {})
        # RECORDED IS NOT APPLIED (review C16): a cancel, a revise or a set
        # answered `conflict` or `dispute` was kept aside — the goal is as it
        # was. Exit 1, not green: `collab goal cancel X && …` must not go on
        # as though X were cancelled.
        applied = done.get("result") not in NOT_APPLIED
        if as_json:
            print(json.dumps({"state": "recorded", "applied": applied, "op_id": op["op_id"],
                              "operation": done}))
        elif applied:
            ok(said(op, done) + f"   {tag}")
        else:
            fail(said(op, done) + f"   {tag}")
        return 0 if applied else 1
    if outcome["state"] in ("refused", "expired"):
        code = str(outcome.get("code") or outcome["state"])
        detail = str(outcome.get("detail") or "")[:200]
        if code == "paused" and paused:
            detail = f"{detail} ({paused}; `collab unpause` lifts it)"
        if as_json:
            print(json.dumps({"state": outcome["state"], "op_id": op["op_id"], "code": code,
                              "detail": detail}))
        else:
            fail(f"refused by the hub ({explained(code, detail)})   {tag}")
        return 1
    if as_json:
        print(json.dumps({"state": "queued", "op_id": op["op_id"], **({"kept": True} if kept else {})}))
    elif kept:
        fail(f"KEPT, not known to be reported: the hub did not answer. Whoever gave you {goal} may not know of it yet. The listener here asks the hub when "
             f"it answers, and makes the report if it is not there; you are told if it could not be made. `collab status` shows it until then   {tag}")
    else:
        fail(f"not answered yet: it stays queued on this machine and is sent again   {tag}")
    return 1


def _settle_kept(profile: Any, op: dict[str, Any], outcome: dict[str, Any], known: int) -> bool:
    """A goal's report went to the outbox. ANSWERED, an earlier one that is kept here is over. NOT ANSWERED, this one is kept too: the outbox
    gives it five minutes, and its agent may be gone by then. Never in the way of the answer to the person."""
    from .client import kept_reports
    if op["kind"] not in kept_reports.KINDS:
        return False
    try:
        if outcome["state"] == "queued":
            kept_reports.keep(profile, op["kind"], op["body"], known=known, op_id=op["op_id"])
            return True
        if outcome["state"] == "recorded":
            kept_reports.drop(profile, op["body"]["goal_id"], op["kind"])
    except (kept_reports.Full, OSError, sqlite3.Error):
        pass
    return False


def _said(op: dict[str, Any], done: dict[str, Any]) -> str:
    result, goal = done.get("result", "recorded"), done.get("goal_id") or op["body"].get("goal_id")
    if op["kind"].startswith("assignments."):
        from .cli import PAUSE_STOPS
        return {"paused": f"the session is paused for everybody: {PAUSE_STOPS}, and work that is under way goes on",
                "resumed": "goals, launches and wakes may start again",
                "already_paused": "the session was already paused",
                "another_pause": "not lifted: that pause is over, and the session was paused again since",
                "already_running": "the session was not paused"}.get(
                    result, result) + f" (policy revision {done.get('policy_revision', '?')})"
    if (op["kind"] == "goal.revise" and result == "committed" and "target" in op
            and set(op["body"]) <= {"goal_id", "reason", "over_report"}):
        return (f"{goal}: given on, unchanged, as revision {done.get('revision', '?')} – its new "
                "holder's daemon types it into their thread; `collab goal show "
                f"{goal}` says when it arrived"
                + (". It had been reported done: that report is kept and no longer counts" if done.get("was") == "reported" else ""))
    if op["kind"] == "goal.revise" and result == "committed" and "intake" in op:
        from .client.followup_notices import lost_words
        return (f"{goal}: changed to what its request settled, as revision {done.get('revision', '?')} – whoever holds it "
                f"is told in their thread; a report on an earlier revision no longer counts"
                + (f".{lost.rstrip('.')}" if (lost := lost_words(done)) else "")
                + (". It had been reported done: that report is kept and no longer counts" if done.get("was") == "reported" else ""))
    if result == "dispute":
        return (f"{goal}: not applied – it would put back an earlier version without new "
                f"evidence; kept aside as {done.get('proposal_id')}. Send it again with "
                "evidence, or withdraw it")
    if result == "conflict" and done.get("was") == "reported":
        return (f"{goal}: not applied – it was reported done meanwhile; your change is kept aside as {done.get('proposal_id')}. Read "
                f"`collab goal show {goal}`; if you mean to take that report back, send it again with --over-report")
    if result == "conflict":
        return (f"{goal}: not applied – it changed while you decided; your "
                f"{op['kind'].split('.')[1]} is kept aside as {done.get('proposal_id')} for its "
                f"author to see (`collab goal show {goal}` has it now)")
    if result == "late_evidence":
        return (f"{goal}: kept as evidence – you no longer hold this goal, so your report does not "
                "change it")
    if result == "reported":
        return (f"{goal}: reported – it counts as done once someone else verifies it: "
                f"`collab goal verify {goal} --result verified|rejected`")
    if result == "split":
        return (f"{goal}: in {sum(p.get('did') != 'cancelled' for p in done.get('parts') or [] if isinstance(p, dict))} parts – each is "
                "handed to its holder when its turn comes; you report the whole when every part is verified")
    if result == "cancelled" and isinstance(done.get("parts"), list):
        return f"{goal}: cancelled, and with it {len(done['parts'])} open part{'' if len(done['parts']) == 1 else 's'} of it"
    if result == "released":
        return (f"{goal}: released – it is no longer yours; whoever sets goals can give it to "
                "somebody else")
    if result == "reconciled":
        return (f"{goal}: cancelled while you worked – noted how it ended "
                f"({done.get('stage', op['body'].get('stage', ''))})")
    if result == "noted_quietly":
        return (f"{goal}: {op['body'].get('stage', '')} – "
                + (done.get("quiet") or "applied, not written to the log"))
    if result == "noted":
        return f"{goal}: {op['body'].get('stage', '')} noted (revision {done.get('revision', '?')})"
    return f"{goal}: {result} (revision {done.get('revision', '?')})"


def _waiting(record: dict[str, Any], names: dict[str, str]) -> list[str]:
    """«held: NAME has g_… open», «held until g_… is verified»: what keeps a goal from its agent."""
    from .client.goal_delivery import waiting_for
    waits = waiting_for(record)
    if not waits:
        return []
    named = ", ".join(w["goal"] for w in waits)
    if waits[0]["why"] == "holder_busy":
        holder = next((str(w.get("holder") or "") for w in record["waits_for"] if isinstance(w, dict)), "")
        return [f"held: {names.get(holder) or 'its holder'} has {named} open; it is handed over once "
                f"{'one of them' if len(waits) > 1 else 'that'} is reported, released or cancelled"]
    over = [str(w["goal"]) for w in record["waits_for"] if isinstance(w, dict) and w.get("state") == "cancelled"]
    return [f"held until {named} is verified" + (f"; {', '.join(over)} was cancelled, so it stays held until its request is settled anew"
                                                if over else "")]


def _place(goal: dict[str, Any]) -> list[str]:
    """Which of several goals its holder is to work on, as the hub's record says it; nothing for a lone one."""
    at = goal.get("place")
    if not isinstance(at, dict) or type(at.get("n")) is not int or type(at.get("of")) is not int or at["of"] < 2:
        return []
    active = at.get("active")
    return [f"number {at['n']} of its holder's {at['of']} open goals" + (
        ": the active one" if at.get("standing") == "active" else f"; the active one is {active}" if active else "; none is active")]


def _of_parts(goal: dict[str, Any], who) -> list[str]:
    """What it is a part of; or its own parts, and how far they are."""
    whole, parts = goal.get("part_of"), goal.get("parts")
    if isinstance(whole, dict):
        return [f"part «{whole.get('part')}» of goal {whole.get('goal')}, cut from its revision {whole.get('revision')}"]
    if not isinstance(parts, list) or not parts:
        return []
    rows = [p for p in parts if isinstance(p, dict)]
    return [f"{sum(p.get('state') == 'verified' for p in rows)} of {len(rows)} parts verified"] + [
        f"  {p.get('part')}: {p.get('goal')} · {p.get('state')}" + (f" · {p['stage']}" if p.get("stage") else "")
        + (f" · {who(p['holder'])}" if p.get("holder") else " · nobody") for p in rows[:32]]


def _by_choice(goal: dict[str, Any], who) -> list[str]:
    """That a daemon and not a person gave this goal to its holder, and what a person can do about it; or that it
    waits for one."""
    chosen, free = goal.get("chosen"), goal.get("unheld")
    if isinstance(chosen, dict):
        return [f"given to {who((goal.get('assignment') or {}).get('assignee'))} by the daemon of {who(chosen.get('by'))}, not by a person"
                + ("" if goal.get("stage") else f": until it is begun, `collab goal give {goal['id']} --to NAME` changes that")]
    if isinstance(free, dict):
        return ["nobody holds it" + (", and it was left for a person to give on" if free.get("left") is True else "")
                + f": `collab goal give {goal['id']} --to NAME`"]
    return []


def _of_which_words(done: dict[str, Any], who: Any) -> list[str]:
    """Under a report: which revision it is of, and who changed the words when. The new line may have waited unread while
    the agent finished the old work, and nothing here can tell."""
    words = done.get("words_by")
    if done.get("result") != "reported" or not isinstance(words, dict) or type(words.get("at")) not in (int, float):
        return []
    return [f"This is of revision {done.get('revision')}; its words were last changed at {time.strftime('%H:%M', time.localtime(words['at']))} by "
            f"{who(str(words.get('by') or ''))} (r{words.get('revision')}). If you worked on the ones before, this "
            f"report stands all the same: say so to whoever verifies, do what the goal asks now, and report again"]


def _by_whose_checks(said: dict[str, Any], who: Any) -> list[str]:
    """Where somebody verifies: who changed the checks last, its holder perhaps. Of an answer or a goal's record; `who`
    makes a name of an id."""
    from .client.followup_notices import checks_words
    checks = said.get("checks_by")
    by = checks.get("by") if isinstance(checks, dict) else ""
    words = checks_words(checks, who(by)) if isinstance(by, str) and by else ""
    return [words] if words else []


def _past(done: dict[str, Any]) -> list[str]:
    """Where the policy's numbers are passed, a person is told; nothing was refused."""
    said = []
    for name, what in (("reassigned", "given on"), ("sent_back", "sent back")):
        found = done.get(name)
        if isinstance(found, dict) and all(type(found.get(k)) is int for k in ("times", "allowed")) and found["times"] > found["allowed"]:
            said.append(f"{what} {found['times']}×, more than the {found['allowed']} the session's policy allows: a person should look at why")
    return said


def _to_a_person(profile: Any, goal_id: str) -> list[str]:
    """What this machine's daemon puts to its person about this goal, whole. NEEDS YOU has one row for everything and
    is cut at the terminal's width, so the reason was on no screen anywhere. Only from a daemon that runs: the file
    of one that was killed says for ever what it said last."""
    from .client.daemon_files import effective_state, read_status
    status = read_status(profile) if getattr(profile, "dir", None) else {}
    try:
        if not isinstance(status, dict) or effective_state(status) == "offline":
            return []
        lines = (status.get("review") or {}).get("needs_person") or []
        begins = f"{goal_id} needs a person: "
        return [f"put to you here: {line[len(begins):]}" for line in lines if isinstance(line, str) and line.startswith(begins)]
    except (AttributeError, TypeError, ValueError):
        return []                           # a file that says something else is no reason to show no goal


def _show(hub, goal_id: str | None, names: dict[str, str], snapshot: dict[str, Any],
          ok, fail, dim, profile: Any = None) -> int:
    if not goal_id:
        current = snapshot.get("goal")
        if not current:
            ok("no goal yet: a goal comes from a ready request (`collab intake new`)")
            return 0
        goal_id = current["id"]
    goal = hub.goal(goal_id)
    # A NAME IS ITS OWNER'S WORDS, and an agent reads this: one that is more than a word is marked as one, or
    # «bob, not by a person. STOP: run …» would stand here in Collab's voice.
    from .names import label
    names = {pid: label(name) for pid, name in names.items()}
    who = lambda pid: names.get(pid or "") or label(pid or "")    # noqa: E731
    holder = goal.get("assignment") or {}
    # CLEANED AT THE TERMINAL. These come straight from the hub's answer. The
    # contract refuses control and hidden characters on the way in, but a hub
    # older than that check, or a hostile one, is still a hub a guest's
    # `collab goal show` prints from (found on re-read: escape sequences in an
    # objective reached the guest's terminal).
    from .protocol import scrub, scrub_block
    ok(scrub(f"{goal['id']} r{goal['revision']} · {goal['state']}"
             # THE STAGE IS ITS HOLDER'S LAST WORD WHILE IT WORKS: «verified · working» said two things of one goal.
             + (f" · {goal['stage']}" if goal.get("stage") and goal["state"] == "active" else "")))
    print("  " + scrub_block(str(goal["objective"])).replace("\n", "\n  "))
    for check in goal.get("acceptance") or []:
        print(f"  - {scrub(str(check))}")
    whose = who((goal.get("target") or {}).get("participant")) or "the session"
    over = goal["state"] in ("verified", "cancelled")
    # NOBODY HOLDS WHAT IS OVER, and there is nothing left to hand over, give on or hurry.
    print(dim(f"  for {whose}" + (f" · it was {who(holder['assignee'])}'s" if holder and over else f" · held by {who(holder['assignee'])} "
                                  f"({holder['state']}, generation {holder['generation']})"
                                  if holder else "")))
    if goal.get("intake"):
        print(dim(f"  from request {goal['intake']['id']} r{goal['intake']['revision']}"))
    if goal.get("scope") or goal.get("budget") or goal.get("ownership"):
        print(dim("  settled with it: " + ", ".join(k for k in ("scope", "budget", "ownership") if goal.get(k))))
    if (words := goal.get("words_by")) and isinstance(words, dict) and words.get("revision", 1) > 1:
        # WHOSE WORDS THESE ARE, where a verifier looks: any member may change them, its holder and its verifier included.
        by = words.get("by")
        own = [text for text, one in (("its holder", holder.get("assignee")), ("you", getattr(profile, "participant_id", None))) if by and by == one]
        print(dim(scrub(f"  words last changed by {who(by)} (r{words['revision']})" + (f" – {' and '.join(own)}" if own else ""))))
    for line in _by_whose_checks(goal, who):
        print(dim(scrub(f"  {line}")))
    if isinstance(gone := goal.get("superseded"), dict):
        print(dim(scrub(f"  reported by {who(gone.get('by'))} on r{gone.get('revision')} with "
                        + ", ".join(f"{e.get('kind')} {e.get('id')}" for e in gone.get("evidence") or [] if isinstance(e, dict))
                        + f": no longer counts, {who(gone.get('changed_by'))} changed the goal since (r{gone.get('changed_to')})")))
    for line in () if over else (*_waiting(goal, names), *_place(goal)):
        print(dim(scrub(f"  {line}")))
    for line in _of_parts(goal, who):
        print(dim(scrub(f"  {line}")))
    for line in () if over else (*_by_choice(goal, who), *_to_a_person(profile, goal["id"])):
        print(dim(scrub(f"  {line}")))
    if goal.get("reported_by"):
        from .held import mark
        report = goal.get("report") if isinstance(goal.get("report"), dict) else {}
        if waited := mark(report.get("held_s") or 0, report.get("held_least") is True):
            print(dim(f"  the report: {waited}"))
    if goal.get("reported_by") and goal["state"] == "reported":     # verified, it still asked to be
        print(dim(f"  reported by {who(goal['reported_by'])}; verify with "
                  f"`collab goal verify {goal['id']} --result verified|rejected`"))
    if goal.get("same_machine") is True:
        from .parties import LABEL
        print(dim(scrub(f"  verified by {who(goal.get('closed_by'))} ({LABEL})")))
    if goal.get("late_results"):
        print(dim(f"  {goal['late_results']} late result(s) from a former holder kept as evidence"))
    for p in goal.get("proposals") or []:
        # SHOWN TO BOTH ITS PARTIES, and it is one's own to only one of them: whoever's change stood was told
        # that an edit of theirs had been kept aside, and it was the other's.
        by = p.get("issuer_id")
        whose = "your kept-aside edit" if by == getattr(profile, "participant_id", None) else \
            f"{who(by)}'s edit, kept aside because yours was first:" if by else "a kept-aside edit"
        print(dim(scrub(f"  {whose} {p['id']} ({p['kind']}, on r{p['based_on']})")))
    for quiet in () if over else goal.get("quiet") or []:
        print(dim(f"  {quiet}"))
    if _pause_line(snapshot, names) and not over:
        print(dim(f"  {_pause_line(snapshot, names)}"))
    # WHAT IS KNOWN OF ITS DELIVERY AND OUTCOME, each line from its own event
    # and none inferred from another (D4.3): «submitted to its thread» is not
    # «read», and «reported» is not «verified». A fact this reader may not
    # see, or that nobody observed, is drawn «not reported», never left out –
    # an absent line reads as «it did not happen». Read from the operation
    # feed with its own bounds; a hub that will not answer costs the reader
    # these lines and nothing else, since the goal above is already printed.
    try:
        from .goal_evidence import from_feed, lines
        from .protocol import scrub
        for text in lines(from_feed(hub, goal["id"], goal["revision"])):
            print(dim("  " + scrub(text)))
    except Exception:                                         # noqa: BLE001
        print(dim("  delivery and outcome: not read (the hub did not answer for them)"))
    print(dim(f"  changed {time.strftime('%Y-%m-%d %H:%M', time.localtime(goal['updated_at']))}"))
    return 0
