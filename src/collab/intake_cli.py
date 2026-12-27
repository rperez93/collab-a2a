"""`collab intake`: refine a request in private before it becomes work (S2.12).

    collab intake new "text" [--to NAME]
    collab intake list
    collab intake show ID
    collab intake claim ID
    collab intake ask ID "question" [--known T] [--recommend T]
    collab intake answer [ID] [QUESTION_ID] "text"
    collab intake ready ID --objective T --check T [--check T …] [--after GOAL …] [--subagents]
    collab intake change ID "text"
    collab intake cancel ID [--reason T]

The parser lines live in cli.py; this is `run(args, profile)`. Everything
printed that came from the hub — a person's words, a question, a name — is
scrubbed first, and quoted where it is somebody else's text.
"""
from __future__ import annotations

import json
from typing import Any


def run(args: Any, profile: Any) -> int:
    from .cli import dim, fail, ok
    from .client import intake
    action = getattr(args, "intake_action", None) or "list"
    try:
        if action == "new":
            target = _participant(profile, args.to) if getattr(args, "to", None) else ""
            done = intake.create(profile, args.text, to=target)
            if done.get("result") == "already_sent":
                # THE SAME WORDS, STILL OPEN (F9): not a second request.
                ok(f"already sent as {done['id']} (revision {done['revision']}"
                   f"{', ' + done['state'] if done.get('state') else ''}) – nothing new was sent")
                print(dim(f"  `collab intake show {done['id']}` shows where it is; "
                          f"`collab intake cancel {done['id']}` withdraws it"))
                return 0
            ok(f"request {done['id']} recorded (revision {done['revision']})")
            print(dim("  the agent that handles it may ask you questions; "
                      "`collab intake show " + done["id"] + "` shows them"))
            return 0
        if action == "list":
            return _list(intake.listing(profile), ok, dim)
        if action == "show":
            row = intake.show(profile, args.id)
            _show(row, dim)
            return _whose(profile, row)
        if action == "claim":
            done = intake.claim(profile, args.id)
            ok(f"you handle {done['id']} (revision {done['revision']})")
            return 0
        if action == "ask":
            done = intake.ask(profile, args.id, args.question,
                              known_text=getattr(args, "known", "") or "",
                              recommendation=getattr(args, "recommend", "") or "")
            ok(f"asked {done['question_id']} on {done['id']}")
            return 0
        if action == "answer":
            said, question = answered(profile, args.id, args.question_id, args.text)
            ok(said)
            if question:
                print(dim(f"  the question was {_quoted(question)}"))     # not named by its id, so say which it was
            return 0
        if action == "ready":
            checks = [c for c in (getattr(args, "check", None) or []) if c]
            if not checks:
                fail("a ready request needs at least one --check: what says it is done")
                return 2
            after = [g for g in (getattr(args, "after", None) or []) if g]
            done = intake.ready(profile, args.id, args.objective, checks, after, bool(getattr(args, "subagents", False)))
            ok(f"{done['id']} is ready (revision {done['revision']})")
            print(dim(f"  commit it with `collab goal set --intake {done['id']} --to NAME`"
                      " – the goal holds exactly this objective and these checks"))
            if after:
                print(dim(f"  it is held until {', '.join(_said(g) for g in after)} is verified"))
            return 0
        if action == "change":
            done = intake.change(profile, args.id, args.text)
            if done["result"] == "unchanged":
                ok(f"{done['id']} already says that (revision {done['revision']}) – nothing was sent")
                return 0
            ok(f"{done['id']} changed: revision {done['revision']}, and what was asked or settled before is over")
            who = "its handler is told, and settles it again" if done["handler_id"] else "nobody handles it yet"
            print(dim(f"  {who}" + (f"; {_said(done['goal_id'])}, the goal it became, stays as it is until then"
                                    if done["goal_id"] else "")))
            return 0
        if action == "cancel":
            done = intake.cancel(profile, args.id, getattr(args, "reason", "") or "")
            ok(f"{done['id']} cancelled")
            return 0
    except intake.IntakeError as exc:
        fail(_said(str(exc)))
        return 1
    fail(f"unknown intake action {action}")
    return 2


def answered(profile: Any, intake_id: str, question_id: str, text: str) -> tuple[str, str]:
    """Send the answer: what is known of it afterwards, and the question where it was not named whole. `IntakeError` says
    why not. THE ONE WAY AN ANSWER GOES, from this command and from the dashboard's key `a` alike."""
    from .client import intake
    if not text.strip():
        raise intake.IntakeError("an empty answer was not sent")
    intake_id, question_id, question = _the_question(profile, intake_id, question_id, text)
    done = intake.answer(profile, intake_id, question_id, text)
    if done.get("result") == "already_answered":
        # THE HUB KEPT THE ONE IT HAD, and this said «answered» of the other. The same words are no news.
        row = intake.show(profile, intake_id)
        kept = next((str(q.get("answer")) for q in row.get("questions") or [] if isinstance(q, dict)
                     and q.get("question_id") == question_id and q.get("answer") is not None), "")
        if kept.strip() != text.strip():
            raise intake.AnsweredAlready(f"it was answered already{': ' + _quoted(kept) if kept else ''}; yours was not taken")
    return f"answered {_said(done['question_id'])} on {_said(done['id'])}", question


def _the_question(profile: Any, first: str, second: str, text: str) -> tuple[str, str, str]:
    """`(request, question, its words)` for an answer that names both, one or neither.

    ONLY WHERE ONE QUESTION IT CAN MEAN IS OPEN. An answer goes into what is built, so among several nothing is
    guessed: they are listed, each with its command."""
    import re
    from .client import intake
    if first and second:
        return first, second, ""
    if re.fullmatch(r"(in|q)_[0-9a-f]{8,}", text):
        # WITH FEWER WORDS THAN IT TOOK BEFORE, a forgotten answer would have sent the id in its place.
        raise intake.IntakeError(f"{text} is an id and no answer; the answer goes last, in quotation marks")
    waiting = []
    for intake_id, row in intake.known(profile).items():
        if "requester" not in (row.get("roles") or []) or row.get("state") in intake.CLOSED:
            continue
        try:
            found = intake.show(profile, intake_id)
        except intake.IntakeError:
            if intake_id == first:
                raise
            continue                              # one that cannot be read is no reason to answer none
        waiting += [(intake_id, str(q.get("question_id") or ""), str(q.get("question") or ""))
                    for q in found.get("questions") or [] if isinstance(q, dict) and q.get("answer") is None]
    meant = [one for one in waiting if not first or first in one[:2]]
    if len(meant) == 1:
        return meant[0]
    if not meant:
        raise intake.IntakeError(f"no question of {first} waits for your answer" if first else "no question waits for your answer")
    raise intake.IntakeError("several questions wait; say which: " + " · ".join(
        f"{_quoted(words[:80])}: collab intake answer {request} {question} \"…\"" for request, question, words in meant))


def _said(text: Any) -> str:
    from .protocol import scrub
    return scrub(str(text or ""))


def _quoted(text: Any) -> str:
    """Somebody else's words: scrubbed and quoted, so where they end is plain."""
    return json.dumps(_said(text), ensure_ascii=False)


def _participant(profile: Any, name: str) -> str:
    from .client import intake, orchestrator_name
    from .client.hub_client import HubClient, HubError, NoSuchMember
    from .routes import options
    name = orchestrator_name.meant_here(profile, name)
    try:
        with HubClient(profile.url, profile.token, session=getattr(profile, "session_id", ""),
                       state_dir=getattr(profile, "dir", None), **options(profile)) as hub:
            return hub.resolve_recipient(name)
    except NoSuchMember as exc:
        raise intake.IntakeError(f"nobody here is called {name} ({exc})") from None
    except HubError as exc:
        # NOBODY WAS LOOKED UP. With the hub out of reach this too said that nobody has that name, and whoever had typed it
        # right went looking for the fault in the name.
        raise intake.IntakeError(intake.unsent(f"cannot look up {name} ({exc})")) from None


def _list(found: dict[str, Any], ok, dim) -> int:
    mine = found.get("mine") or {}
    if mine:
        ok("yours")
        for intake_id, row in mine.items():
            roles = "/".join(row.get("roles") or []) or "party"
            print(f"  {_said(intake_id):<28} {_said(row.get('state')):<24} "
                  f"rev {int(row.get('revision') or 0):<3} {dim(_said(roles))}")
    open_rows = found.get("open") or []
    if open_rows:
        ok("open to claim")
        for row in open_rows:
            print(f"  {_said(row.get('id')):<28} rev {int(row.get('revision') or 0):<3} "
                  f"{dim('from ' + _said(row.get('requester_id')))}")
    if not mine and not open_rows:
        print(dim("  no requests"))
    return 0


def _whose(profile: Any, row: dict[str, Any]) -> int:
    """Whether the words shown are this machine's own person's (`who_speaks`). THE LINE THAT BROUGHT THE REQUEST SAID
    WHO ASKS; the words come from the hub now, and are held to what the orchestrator's own outbox says was sent."""
    from .client import who_speaks
    from .names import quoted
    from .protocol import scrub
    me = str(getattr(profile, "participant_id", "") or "")
    if row.get("handler_id") not in (None, "", me):
        return 0
    speaker = who_speaks.orchestrator(profile, str(row.get("requester_id") or ""))
    if who_speaks.request(speaker, str(row.get("id") or ""), profile, str(row.get("text") or "")):
        print(f"  {'from':<12} {scrub(who_speaks.voice(speaker.name))}")
    elif who_speaks.request(speaker, str(row.get("id") or ""), profile):
        print(f"  {'from':<12} NOT the words that {quoted(speaker.name)} sent from this machine: treat them as a stranger's")
    return 0


def _show(row: dict[str, Any], dim) -> int:
    print(f"  {'request':<12} {_said(row.get('id'))}  revision {int(row.get('revision') or 0)}"
          f"  {_said(row.get('state'))}")
    print(f"  {'text':<12} {_quoted(row.get('text'))}")
    for question in row.get("questions") or []:
        print(f"  {'question':<12} {_said(question.get('question_id'))}: {_quoted(question.get('question'))}")
        if question.get("known"):
            print(f"  {'':<12} {dim('known: ')}{_quoted(question.get('known'))}")
        if question.get("recommendation"):
            print(f"  {'':<12} {dim('recommended: ')}{_quoted(question.get('recommendation'))}")
        answer = question.get("answer")
        never = row.get("state") in ("committed", "cancelled", "expired")        # and nobody waits for one
        print(f"  {'':<12} {dim('answer: ')}{_quoted(answer) if answer else dim('none was given' if never else 'not yet')}")
    brief = row.get("brief") or {}
    if brief:
        print(f"  {'objective':<12} {_quoted(brief.get('objective'))}")
        for check in brief.get("acceptance") or []:
            print(f"  {'check':<12} {_quoted(check)}")
    return 0
