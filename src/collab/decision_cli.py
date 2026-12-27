"""`collab dispute` and `collab decide`: put a disagreement to somebody, and settle it (R3.5).

    collab dispute [list]                          the open ones you may see, yours to decide first
    collab dispute open --thread LABEL --question TEXT --option TEXT --option TEXT
    collab decide DISPUTE --choose TEXT --reason TEXT
    collab dispute reopen DISPUTE --reason TEXT --evidence KIND:ID

WHO DECIDES IS THE HUB'S TO SAY, never this command's: one participant outside
the disagreement, by a rule every machine computes alike, as it is at that
moment. `list` shows who. A decision sent by anybody else is refused
(`not_selected`), and so is one by a party that wrote in the thread.

A DECISION CHANGES NOTHING BY ITSELF. It is a record: what was chosen, why, on
what evidence and who disagreed. Whoever carries it out changes the goal.

EVIDENCE IS POINTERS, as in a goal's report: `test:run_93`, `pr:239`,
`commit:3fa9c1d`, `event:412`, `review:…`. The kind is asked for because the same
number is a pull request to one reader and an event to another.

Sent through this machine's outbox, as every operation is (`goal_cli._submit`):
on disk first, sent again under the same id if the hub gives no answer, exit 0
only for what the hub recorded.
"""

from __future__ import annotations

import argparse
from typing import Any

from .goal_cli import LEGACY, _cleaned, _commit, _names, _op, _pr, _refuse, _Said, _snapshot, _submit

#: What an evidence pointer may be, as the contract's `EVIDENCE` lists it; a test
#: holds the two together.
EVIDENCE_KINDS = ("commit", "test", "pr", "event", "review")

#: What to do next, by the hub's refusal code. Not `disputes_full`: a 429 is not
#: an answer, so the outbox keeps the operation and sends it again.
NEXT = {
    "not_selected": "`collab dispute list` says who decides it",
    "not_orchestrator": "in this session the orchestrator decides – `collab mode` says who that is",
    "no_tie_breaker": "it waits until somebody outside the disagreement is here; nothing was recorded",
    "decided": "`collab dispute reopen {dispute} --reason TEXT --evidence KIND:ID` opens it again on new evidence",
    "not_decided": "there is nothing to reopen yet – whoever decides it does so with `collab decide {dispute}`",
    "stale_revision": "it was reopened or decided since – read it again, then name that revision with "
                      "`--revision N`",
    "unknown_dispute": "it was never opened, was withdrawn, or ended when its goal moved on – "
                       "`collab dispute list` has the open ones",
    "no_new_evidence": "give at least one `--evidence KIND:ID` that no decision or reopening of it has cited",
    "dispute_revisions": "settle it between people; the session will not go round again",
    "decisions_full": "the session keeps no more decisions; waiting does not help",
    "two_options": "give at least two `--option`",
    "unknown_message": "`--seq` is the number of a chat message in that thread that you can read; "
                       "leave it out for the newest one this machine has",
    "no_neutral": "carry the question to a room, where somebody else can read it",
    "room_private": "carry the question to an open room, or settle it among the room's members",
    "thread_decided": "`collab dispute reopen ID --reason TEXT --evidence KIND:ID` opens it again on new evidence",
    "not_a_debate": "there is no disagreement to settle until somebody else has answered in that thread",
}


def add_parser(sub: Any, add_session_flag: Any, func: Any) -> None:
    """`collab dispute` and `collab decide`; cli.py calls this with its own helpers."""
    d = sub.add_parser("dispute", help="put a disagreement to somebody outside it, see the open ones, reopen a"
                                       " decision")
    d_sub = d.add_subparsers(dest="dispute_action")
    listed = d_sub.add_parser("list", help="the open disputes you may see, and which are yours to decide")
    opened = d_sub.add_parser("open", help="put a chat thread that goes round in circles to somebody outside it")
    opened.add_argument("--thread", required=True, metavar="LABEL", help="the thread's label, as its messages carry it")
    opened.add_argument("--question", required=True, metavar="TEXT", help="what is to be decided; everybody reads it")
    opened.add_argument("--option", action="append", required=True, metavar="TEXT",
                        help="one possible answer; give two to four. Whoever decides may choose something else")
    opened.add_argument("--seq", type=int, default=None, metavar="N",
                        help="the newest message you judged from (default: the newest this machine has of the thread)")
    again = d_sub.add_parser("reopen", help="open a decided dispute again, on evidence it has not weighed")
    again.add_argument("dispute", metavar="DISPUTE")
    again.add_argument("--reason", required=True, metavar="TEXT", help="what the evidence changes")
    decide = sub.add_parser("decide", help="settle a dispute that is yours to decide (`collab dispute list`)")
    decide.add_argument("dispute", metavar="DISPUTE")
    decide.add_argument("--choose", required=True, metavar="TEXT", help="what is decided, in one sentence")
    decide.add_argument("--reason", required=True, metavar="TEXT", help="why; the whole session reads it")
    decide.add_argument("--dissent", nargs="+", action="extend", default=[], metavar="NAME",
                        help="who still disagrees, by name")
    decide.add_argument("--next-owner", metavar="NAME", help="who carries it out")
    decide.add_argument("--next-action", metavar="TEXT", help="what they do")
    decide.add_argument("--verify", metavar="TEXT", help="how anybody will know that it was right")
    for p in (opened, again, decide):
        p.add_argument("--evidence", nargs="+", action="extend", default=[], metavar="KIND:ID",
                       help="what it rests on: " + ", ".join(EVIDENCE_KINDS) + " – `test:run_93`, `pr:239`")
    for p in (again, decide):
        # WHAT YOU READ, not what is there now: without it, one reopened between
        # reading and deciding is decided on evidence nobody here has seen.
        p.add_argument("--revision", type=int, default=None, metavar="N",
                       help="the revision you read, refused if it has moved on (default: the one there now)")
    decide.set_defaults(dispute_action="decide")
    for p in (d, listed, opened, again, decide):
        # Suppressed, so that the inner parser's default does not undo `dispute --json list`.
        p.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="print the answer as JSON")
        add_session_flag(p)
        p.set_defaults(func=func)


def _evidence(raw: list[str]) -> list[dict[str, Any]]:
    from .orchestration_schema import Invalid, ident
    out: list[dict[str, Any]] = []
    for given in raw:
        kind, colon, value = given.strip().partition(":")
        if not colon or kind not in EVIDENCE_KINDS or not value:
            raise _Said(f"--evidence {given!r} is not KIND:ID, with KIND one of {', '.join(EVIDENCE_KINDS)} – "
                        "`test:run_93`, `pr:239`")
        if kind == "pr":
            item = _pr(value, [])
        elif kind == "commit":
            item = _commit(value)
        else:
            try:
                item = {"id": ident(value, "--evidence"), "kind": kind}
            except Invalid as bad:
                raise _Said(f"--evidence {given!r}: {bad}") from None
        if kind == "event":
            if not value.isdecimal():
                raise _Said(f"--evidence {given!r}: an event is its number in the session's log")
            item["seq"] = int(value)
        if item not in out:
            out.append(item)
    return out


def _person(name: str, names: dict[str, str]) -> str:
    ids = [pid for pid, known in names.items() if known == name or pid == name]
    if len(ids) != 1:
        raise _Said(f"no participant called {name!r} in this session")
    return ids[0]


def _newest_in(profile: Any, thread: str) -> int:
    """The newest chat message of a thread in this machine's own record of the
    session. Not a direct one: it may carry the same label, and nobody neutral
    can read it."""
    from pathlib import Path
    from .client.inbox import Inbox
    from .protocol import KIND_CHAT
    newest = 0
    if (Path(profile.dir) / "inbox.db").exists():
        box, after = Inbox(Path(profile.dir)), 0
        try:
            while page := box.after(after, 500, only=KIND_CHAT):
                after = page[-1].seq
                newest = max([newest, *(env.seq for env in page if env.thread == thread and not env.to_id)])
        finally:
            box.close()
    if not newest:
        raise _Said(f"this machine has no message in a thread {thread!r} that others can read; check the label, or give `--seq N`")
    return newest


def _revision(hub: Any, args: Any) -> int:
    """The dispute's revision now: from the hub's list while it is open to this
    reader; once decided it is not listed, and the session's record has it."""
    from .memory_cli import read_rows
    dispute = args.dispute
    if args.revision is not None:
        return args.revision
    for row in hub.disputes():
        if row["id"] == dispute:
            return int(row.get("revision") or 1)
    # The dispute's own revision is in the row's DETAIL: the row's is a goal's,
    # and a decision about a goal is filed under that goal (`server/memory.py`).
    # To REOPEN is to answer the last decision, so only decisions count: one
    # reopened and left to expire stands again at the revision before.
    kinds = ("decision.record",) if args.dispute_action == "reopen" else ("decision.record", "decision.reopen")
    details = [row["detail"] for row in read_rows(hub)["rows"]
               if row["kind"] in kinds and isinstance(row.get("detail"), dict)]
    known = [detail.get("dispute_revision") for detail in details if detail.get("dispute") == dispute]
    # NEVER HEARD OF: sent as the first revision all the same. The hub then says
    # which it is, unknown or somebody else's, and this could only guess.
    return max([1, *(rev for rev in known if type(rev) is int)])


def run(args: Any, profile: Any) -> int:
    from .cli import _client, dim, fail, ok
    from .client.hub_client import HubError, OpRefused
    ok, fail, dim = _cleaned(ok), _cleaned(fail), _cleaned(dim)
    action, as_json = getattr(args, "dispute_action", None) or "list", bool(getattr(args, "json", False))
    dispute = getattr(args, "dispute", "") or ""

    def explained(code: str, detail: str) -> str:
        said = f"{code}: {detail}" if detail else code
        hint = NEXT.get(code, "")
        return f"{said} – {hint.format(dispute=dispute)}" if hint else said
    try:
        if action == "open" and not 2 <= len(args.option) <= 4:
            raise _Said("a question needs two to four `--option`, or there is nothing to choose between")
        evidence = {"evidence": found} if (found := _evidence(getattr(args, "evidence", []))) else {}
        with _client(profile) as hub:
            if (hub.policy().get("mode") or "legacy") == "legacy":
                raise _Said(LEGACY.replace("goals", "disputes"))
            names = _names(_snapshot(hub))
            if action == "list":
                return _list(hub.disputes(), names, as_json, dim)
            if action == "open":
                op = _op("dispute.open", {"thread": args.thread, "question": args.question, "options": args.option,
                                          "seq": args.seq if args.seq is not None else _newest_in(profile, args.thread),
                                          **evidence})
            elif action == "reopen":
                op = _op("decision.reopen", {"dispute": dispute, "revision": _revision(hub, args),
                                             "reason": args.reason, **evidence})
            else:
                op = _op("decision.record", {
                    "dispute": dispute, "revision": _revision(hub, args), "chosen": args.choose,
                    "rationale": args.reason, **evidence,
                    **({"dissent": list(dict.fromkeys(_person(n, names) for n in args.dissent))} if args.dissent else {}),
                    **({"next_owner": _person(args.next_owner, names)} if args.next_owner else {}),
                    **({"next_action": args.next_action} if args.next_action else {}),
                    **({"verify": args.verify} if args.verify else {})})
    except _Said as said:
        return _refuse(str(said), as_json, fail, code="refused_here")
    except OpRefused as exc:
        return _refuse(explained(exc.code, exc.detail), as_json, fail, code=exc.code)
    except HubError as exc:
        from .client.intake import unsent
        said = f"no answer from the hub: {exc}"
        return _refuse(said if action == "list" else unsent(said), as_json, fail, code="no_answer")
    return _submit(profile, op, ok, fail, as_json=as_json, explained=explained,
                   said=lambda _op_, done: _recorded(done, names))


def _recorded(done: dict[str, Any], names: dict[str, str]) -> str:
    dispute, result, revision = done.get("dispute", "?"), done.get("result", "recorded"), done.get("revision", "?")
    if result == "opened":
        between = " and ".join(names.get(p, p) for p in done.get("parties") or [])
        return (f"{dispute}: put to somebody outside it" + (f" (between {between})" if between else "")
                + " – `collab dispute list` says who decides")
    if result == "already_open":
        # RECORDED, BUT NOT THESE WORDS: the question that stands is the first one's.
        return (f"{dispute}: that thread already waits for a decision (revision {revision}); your question was not "
                "added – `collab dispute list` has the one that stands")
    if result == "decided":
        goal = done.get("goal_id")
        return (f"{dispute}: decided (revision {revision}) and told to the whole session"
                + (f"; {goal} is unchanged until somebody carries it out" if goal else ""))
    if result == "reopened":
        return f"{dispute}: open again as revision {revision} – `collab dispute list` says who decides"
    return f"{dispute}: {result} (revision {revision})"


def _list(rows: list[dict[str, Any]], names: dict[str, str], as_json: bool, dim: Any) -> int:
    import json
    from .protocol import scrub
    if as_json:
        print(json.dumps({"disputes": rows}))
        return 0

    def text(value: Any, limit: int = 300) -> str:
        # EVERYTHING HERE is a peer's words, relayed: one line of clean text each.
        return " ".join(scrub(str(value or "")).split())[:limit]

    def name(pid: Any) -> str:
        return text(names.get(pid, pid), 64) or "nobody"
    if not rows:
        print("no open dispute that you are part of or have to decide")
        return 0
    for row in rows:
        proposed = row.get("proposed") if isinstance(row.get("proposed"), dict) else {}
        goal = row.get("goal") if isinstance(row.get("goal"), dict) else {}
        subject = f"goal {text(goal.get('id'), 64)}" if goal else f"thread «{text(proposed.get('thread'), 80)}»"
        who = ("YOURS TO DECIDE" if row.get("yours") is True else
               f"{name(row['tie_breaker'])} decides" if row.get("tie_breaker") else
               "nobody who may decide it is here")
        print(f"{text(row['id'], 64)}  {subject}  ·  {who}")
        parties = row.get("parties") if isinstance(row.get("parties"), list) else []
        print(dim(f"  between {', '.join(map(name, parties))}  ·  opened by {name(row.get('opened_by'))}"
                  f"  ·  revision {row.get('revision')}"))
        if goal:
            print(f"  the goal is: {text(goal.get('objective'))}")
            if proposed.get("objective"):
                print(f"  put forward instead: {text(proposed['objective'])}")
            if proposed.get("reason"):
                print(f"  because: {text(proposed['reason'])}")
        else:
            print(f"  {text(proposed.get('question'))}")
            for option in proposed.get("options") or []:
                print(f"  - {text(option)}")
        if row.get("yours") is True:
            print(dim(f"  collab decide {text(row['id'], 64)} --revision {row.get('revision')} --choose TEXT "
                      "--reason TEXT"))
    return 0
