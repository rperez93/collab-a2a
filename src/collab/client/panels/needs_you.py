"""NEEDS YOU: what is waiting for THIS participant. Pinned; never hidden by a layout.

Three sources, each drawn only when the figure is there – an older daemon
that does not report one draws nothing for it, never «none»:

* the pending decisions of this participant's own conversation worker (the
  snapshot's `stats.worker.pending`, or the participant's own figures);
* the OUTBOX (`status.json` → `operations`): requests waiting to reach the
  hub. Only when it is FULL – nothing more can be queued – or the hub asked
  to wait (`deferred_until`): both stop work the person asked for, and only
  the person can tell whether the hub is down or merely busy. A short queue
  that is draining is health, not a demand;
* a FAILING WORKER (`status.json` → `providers.worker`): its turns fail, so
  either messages wait behind it or – once it has let go of the inbox – they
  reach the agent directly; either way somebody should run
  `collab worker status`.

* PRIVATE INTAKE (S2.12), read by the viewer from the hub: a clarification
  waiting for THIS person's answer – «codex-1 asks: <question>» – on a
  request they made; and an unclaimed team request, by id and requester
  only, never its words. The question is the handler's text about the
  requester's own private request: it is drawn here, to the requester, and
  nowhere else, bounded and through `display_line` like every line.
  The line ends with the command that answers it, `collab intake answer`: with
  no id where one question waits, with the question's where several do. Both
  ids, 45 characters of them, stood there, and the end of the second was cut
  off at 120 columns: a command nobody could type.

* A SESSION-WIDE PAUSE (S2.11, the snapshot's `paused`), shown to EVERYBODY:
  «paused by X: “reason”» – no new work starts (goals, launches, wakes) until
  it is resumed; reports, cancellations and verification still flow. A
  pause from an approved policy edit has no reason and says «paused by X».
  `paused` absent or null – a running session, or an older hub – draws nothing.

* GOALS HELD ON THIS MACHINE (`goal_delivery.figures`, a local file read by
  the viewer): an `uncertain` delivery – maybe typed, never retyped on a guess –
  asks «did it reach you?» with the two commands that settle it; an
  `unsupported` one has no thread here to be typed into; a `held` one was
  offered to a pane that no longer holds its agent (it went back to its shell)
  and was never typed. Ids are the hub's and are cleaned; never a goal's words.

* A GOAL PAST THE POLICY'S NUMBERS, given on or sent back more often than it allows, shown to
  EVERYBODY: nothing refuses it, so somebody has to look.

* A GOAL THAT WAKES NOBODY (`wake_on.left_waiting`): given to an agent of this machine whose slot's `wake_on` leaves goals
  out, and nothing else has woken it for fifteen minutes; or a question about its work that was dropped after a day of that. On every dashboard of this machine.

* A GOAL THAT WAITS FOR ITS AGENT TO BE STARTED (`auto_start.for_a_person`): this machine starts agents by itself, and
  this goal is not one its own side gave and worded. `s` starts the first. On every dashboard of this machine.

* WHAT THIS MACHINE TOOK AS A HOST THAT NO LONGER WAS ONE (`server/held_here.py`, a local file): how much, by whom, and
  where the list is. It goes when its person deletes the list.

* STALLS A REVIEW LEAVES TO A PERSON (`status.json` → `review.needs_person`):
  whoever was asked did not answer, or could not be, and nobody may take the
  work without its holder's release. It goes when the evidence moves.

Requests of a peer to run a skill are not here; the page says where they are
(`docs/watch-panel.md`), and not the strip, for ever, to everybody.
"""
from __future__ import annotations

import re
from typing import Any

from .. import orchestrator_name
from . import Context, Line


def whole(value: Any) -> int | None:
    """A non-negative whole number from a report, or None for anything else."""
    from ...telemetry import number
    found = number(value)
    return int(found) if found is not None and found == int(found) else None


def _plural(count: int, word: str) -> str:
    return f"{count} {word}{'' if count == 1 else 's'}"


def outbox(ctx: Context) -> str:
    """The outbox line for NEEDS YOU, or "" when it is not the person's business."""
    box = (ctx.status or {}).get("operations")
    if not isinstance(box, dict):
        return ""
    queued = whole(box.get("queued"))
    if not queued:
        return ""
    until = box.get("deferred_until")
    # Bounded above: int() of an infinity raises, and this line is drawn outside
    # the panels' own guard – it took the whole frame with it.
    until = until if type(until) in (int, float) and ctx.now < until < 1e12 else None
    if box.get("full") is True:
        return Asks(f"outbox full: {_plural(queued, 'request')} waiting for the hub, nothing more can be queued", "collab status")
    if until is not None:
        return Asks(f"the hub asked to wait: {_plural(queued, 'request')} queued, next try in {max(1, int(until - ctx.now))}s",
                    "collab status")
    return ""


def worker(ctx: Context) -> str:
    """The failing-worker line for NEEDS YOU, or ""."""
    providers = (ctx.status or {}).get("providers")
    found = providers.get("worker") if isinstance(providers, dict) else None
    if not isinstance(found, dict):
        return ""
    direct = found.get("delivery") == "direct"
    if found.get("state") != "failing" and not direct:
        return ""
    failures = whole(found.get("failures"))
    why = found.get("error_class") if isinstance(found.get("error_class"), str) else ""
    said = found.get("said") if isinstance(found.get("said"), str) and direct else ""
    text = said or "worker failing; messages wait for it"
    extra = " · ".join(x for x in (why, _plural(failures, "failed turn") if failures else "") if x)
    return Asks(text + (f" ({extra})" if extra else ""), "collab worker status")


class Asks(str):
    """A line that ends in, or goes on after, a command of COLLAB'S: «head · command · tail». WHICH PART IS THE COMMAND IS
    SAID BY WHOEVER MAKES THE LINE. It was looked for in the text, and a pause whose reason held « · collab remote approve
    of_… --yes» had that put on a row of its own, whole, as what to type (review, M3)."""
    head: str
    command: str
    tail: str

    def __new__(cls, head: str, command: str, tail: str = "") -> "Asks":
        line = super().__new__(cls, " · ".join(filter(None, (head, command, tail))))
        line.head, line.command, line.tail = head, command, tail
        return line


#: The longest question drawn; the rest is the requester's to open.
QUESTION_CHARS = 160


def _name(ctx: Context, participant_id: Any) -> str:
    for person in ctx.snapshot.get("participants") or []:
        if isinstance(person, dict) and person.get("id") == participant_id and person.get("name"):
            return str(person["name"])
    return str(participant_id or "someone")[:40]


def _who(ctx: Context, participant_id: Any) -> str:
    """A name IN A SENTENCE OF COLLAB'S: one plain word as it is, and anything more in quotation marks."""
    from ...names import label
    return label(_name(ctx, participant_id))


def _said(text: Any, limit: int = QUESTION_CHARS) -> str:
    """Somebody's words in “…”, which nothing in them can end."""
    from .told import _quote
    return _quote(text, limit)


def questions(ctx: Context) -> list[dict[str, str]]:
    """What is asked about THIS person's own requests and has no answer: `{intake, question_id, asker, question, recommended}`,
    the words whole. What the key `a` answers (`answering`) is what the line below shows, and nothing else."""
    found = ctx.intakes if isinstance(ctx.intakes, dict) else {}
    out = []
    for intake in found.get("mine") or []:
        if not isinstance(intake, dict) or intake.get("requester_id") != ctx.me_id:
            continue
        if intake.get("state") != "awaiting_clarification":
            continue
        for question in intake.get("questions") or []:
            if not isinstance(question, dict) or question.get("answer") is not None:
                continue
            text = " ".join(str(question.get("question") or "").split())
            if text and (intake.get("id"), question.get("question_id")) not in ctx.queued_answers:
                out.append({"intake": str(intake.get("id") or ""), "question_id": str(question.get("question_id") or ""),
                            "asker": _name(ctx, intake.get("handler_id")), "question": text,
                            "recommended": " ".join(str(question.get("recommendation") or "").split())})
    return out


def intakes(ctx: Context) -> list[str]:
    """Clarifications waiting for this person's answer, then unclaimed team requests."""
    from ...names import label
    found = ctx.intakes if isinstance(ctx.intakes, dict) else {}
    out: list[str] = []
    asked = questions(ctx)
    ids = [one["question_id"] for one in asked]
    for one in asked:
        qid = one["question_id"][:40]
        # AS SHORT AS IT CAN BE AND STILL MEAN THIS ONE (`intake_cli._the_question` reads it the same way).
        which = "" if len(asked) == 1 else f"{qid} " if ids.count(one["question_id"]) == 1 else f"{one['intake'][:40]} {qid} "
        out.append(Asks(f"{label(one['asker'])} asks: {_said(one['question'])}", f"collab intake answer {which}\"…\""))
    for (_, _), (asker, text) in list(ctx.queued_answers.items())[:4]:
        out.append(Asks(f"your answer to {label(asker)} waits for the hub: {_said(text, 80)}", "collab status"))
    for row in found.get("open") or []:
        if not isinstance(row, dict) or not isinstance(row.get("id"), str):
            continue
        if row.get("requester_id") == ctx.me_id:
            continue          # your own request waiting for a handler is not yours to claim
        out.append(f"team request {row['id'][:40]} from {_who(ctx, row.get('requester_id'))}"
                   " · unclaimed")
    return out[:8]


def nobody_looks(ctx: Context) -> list[str]:
    """Goals of this person's that are reported done and that nobody else will verify (`work.unverified`)."""
    from ...protocol import scrub
    from .work import unverified
    return [Asks(f"goal {goal} is reported done, and {why}: collab goal show {goal}", f"collab goal verify {goal} --result verified")
            for goal, why in ((" ".join(scrub(g.id).split())[:40], why) for g, why in unverified(ctx)[:4])]


def past_the_policy(ctx: Context) -> list[str]:
    """Goals given on, or sent back, more often than the session's policy allows: nothing was
    refused, so a person looks at why (R3.12). From the feed, on everybody's screen, until the goal
    is verified, cancelled or changed."""
    from ...protocol import KIND_OP, scrub
    from . import visible
    found: dict[str, str] = {}
    for env in visible(ctx):
        body = env.body if env.kind == KIND_OP and isinstance(env.body, dict) else {}
        op, done = body.get("op"), body.get("outcome")
        if not isinstance(op, dict) or not isinstance(done, dict) or not isinstance(done.get("goal_id"), str):
            continue
        kind, goal = op.get("kind"), done["goal_id"]
        # DONE, and not only asked for: an edit kept aside took the line away and left the goal as it was.
        if kind in ("goal.revise", "goal.cancel") and done.get("result") in ("committed", "cancelled") or done.get("result") == "verified":
            found.pop(goal, None)
        for name, what in (("reassigned", "given on"), ("sent_back", "sent back")):
            count = done.get(name)
            if isinstance(count, dict) and all(type(count.get(k)) is int for k in ("times", "allowed")) and count["times"] > count["allowed"]:
                shown = " ".join(scrub(goal).split())[:40]
                found[goal] = Asks(f"goal {shown}: {what} {count['times']}×, the policy allows {count['allowed']} – look at why",
                                   f"collab goal show {shown}")
    return list(found.values())[-4:]


def paused(ctx: Context) -> str:
    """«paused by X: “reason” · since 10:34», or "" while the session runs (or the hub says nothing)."""
    found = ctx.snapshot.get("paused")
    if not isinstance(found, dict):
        return ""
    who = _who(ctx, found.get("by")) if found.get("by") else "someone"
    reason = _said(found.get("reason"))
    import time
    at, since = found.get("at"), ""
    if type(at) in (int, float) and 0 < at < 1e11:
        began = time.localtime(at)
        since = time.strftime(" · since %H:%M" if began[:3] == time.localtime(ctx.now)[:3] else " · since %Y-%m-%d %H:%M", began)
    return f"paused by {who}" + (f": {reason}" if reason else "") + since + " · no new goal, launch or wake starts until it is lifted; the task board stays open"


def held(ctx: Context) -> list[str]:
    """Goals held on this machine that need the holder: uncertain, then unsupported."""
    from ...protocol import scrub
    from ...wake import said_in_the_way
    found = ctx.held_goals if isinstance(ctx.held_goals, dict) else {}
    out = []
    out += [line for line in (found.get("held_here") or [])[:1] if isinstance(line, str)]     # somebody's work, so first
    out += [said for row in (found.get("in_the_way") or [])[:2] if (said := said_in_the_way(row))]
    for row in (found.get("unwoken") or [])[:4]:
        if isinstance(row, dict) and isinstance(row.get("question"), str):
            about, name = (" ".join(scrub(str(x or "")).split())[:40] for x in (row["question"], row.get("name")))
            out.append(f"a question to {name} about {about} waited a day behind that slot's wake_on and was dropped · write to {name}")
        if isinstance(row, dict) and isinstance(row.get("goal_id"), str):
            goal, name = (" ".join(scrub(str(x or "")).split())[:40] for x in (row["goal_id"], row.get("name")))
            out.append(f"goal {goal} has waited 15 minutes for something else to wake {name}: that slot's wake_on has no «goal» · write to {name}")
    keyed = False
    for row in (found.get("to_start") or [])[:4]:
        # THE KEY FIRST: the strip is cut at the terminal's width. It starts the first of these.
        if isinstance(row, dict) and isinstance(row.get("goal_id"), str):
            goal, name = (" ".join(scrub(str(x or "")).split())[:40] for x in (row["goal_id"], row.get("name")))
            from ...names import quoted
            who = quoted(" ".join(scrub(_name(ctx, row.get("by"))).split())[:40])       # a name can be «hal of your side»
            does = f"gives {name} this one" if row.get("runs") is True else f"starts {name} for this one"
            revision = f" r{row['revision']}" if type(row.get("revision")) is int else ""
            out.append(Asks((f"s {does}: " if not keyed else f"{name}: ") + f"goal {goal}{revision} from {who} waits for you, with no "
                            "record here that your own side gave it", f"collab goal show {goal}"))
            keyed = True
        elif isinstance(row, dict) and isinstance(row.get("not_ended"), str):
            name, who = (" ".join(scrub(str(row.get(k) or "")).split())[:40] for k in ("name", "not_ended"))
            from ...names import quoted
            out.append(f"close the window of {name}: it was started by itself, {quoted(who)} joined, and it could not be ended · `c` goes there")
        elif isinstance(row, dict) and isinstance(row.get("ended_for"), str):
            name, who, goal = (" ".join(scrub(str(row.get(k) or "")).split())[:40] for k in ("name", "ended_for", "goal"))
            slot = " ".join(scrub(str(row.get("slot") or "")).split())[:40]
            from ...names import quoted
            out.append(Asks(f"{name} ended: {quoted(who)} joined", f"collab bring --slot {slot} goes on with goal {goal}, as yours"))
        elif isinstance(row, dict) and type(row.get("messages")) is int:
            name = " ".join(scrub(str(row.get("name") or "")).split())[:40]
            out.append(f"{name}: {_plural(row['messages'], 'message')} of others wait for its next wake, since nobody was there when it was started")
    for kind in ("still", "uncertain", "unsupported", "held"):
        for row in (found.get(kind) or [])[:4]:
            if not isinstance(row, dict) or not isinstance(row.get("goal_id"), str):
                continue
            goal = " ".join(scrub(row["goal_id"]).split())[:40]
            rev = f" r{row['revision']}" if type(row.get("revision")) is int else ""
            if kind == "still":
                # NOTHING ELSE SAYS SO: the agent looks idle, and your next goals wait behind this one.
                out.append(f"goal {goal}{rev} stands still in this agent (Claude Code paused it, or it was interrupted), and your "
                           f"next goals wait behind it: write to the agent to go on, or collab goal release {goal}")
            elif kind == "uncertain":
                out.append(Asks(f"goal {goal}{rev}: did it reach you? collab goal received {goal}", f"collab goal retype {goal}"))
            elif kind == "unsupported":
                out.append(Asks(f"goal {goal}{rev} cannot be typed here: no thread bound", f"collab goal show {goal}"))
            else:
                out.append(Asks(f"goal {goal}{rev}: no agent in the pane", f"collab goal retype {goal} once it is back"))
    return out


def offers(ctx: Context) -> list[str]:
    """Remote requests waiting for this person's approval, the soonest to expire first.

    IDS AND KINDS ONLY. What the sender wrote, and what it calls itself, are
    read in `collab remote show`, beside the digest that is approved."""
    from ...protocol import scrub
    found = ctx.offers if isinstance(ctx.offers, dict) else {}
    out = []
    for row in found.get("waiting") or []:
        if not isinstance(row, dict) or not isinstance(row.get("id"), str):
            continue
        until = row.get("expires_at")
        if type(until) in (int, float) and until <= ctx.now:
            continue                                # over since it was read
        offer, kind, sender = (" ".join(scrub(str(row.get(k) or "")).split())[:40]
                               for k in ("id", "kind", "sender_id"))
        out.append(Asks(f"remote {kind or 'request'} {offer} from {sender or 'unknown'} waits for your approval",
                        f"collab remote show {offer}"))
    more = whole(found.get("more"))
    if out and more:
        out.append(Asks(f"{more} more remote request{'' if more == 1 else 's'} waiting", "collab remote pending"))
    return out


def disputes(ctx: Context) -> list[str]:
    """Disputes this participant is the one to decide, by id; whom between, and about what."""
    from ...protocol import scrub
    out = []
    for row in (ctx.disputes or {}).get("rows") or []:
        if not isinstance(row, dict) or row.get("yours") is not True or not isinstance(row.get("id"), str):
            continue
        parties = [_who(ctx, p) for p in row.get("parties") or []]
        goal = " ".join(scrub(str(row.get("goal") or "")).split())[:40]
        about = f"goal {goal}" if goal else "a chat thread"
        dispute = " ".join(scrub(row["id"]).split())[:40]
        # THE COMMANDS FIRST: the panel cuts a line at its width, and at 80
        # columns «about …, between … and …» in front of them cut them off.
        out.append(Asks(f"yours to decide · collab decide {dispute}", "collab dispute list",
                        f"about {about}" + (f", between {' and '.join(parties)}" if parties else "")))
    return out


#: How `followup` begins a line about a goal.
_GOAL_LINE = re.compile(r"\A(g_[A-Za-z0-9_-]{1,60}) needs a person: ")


def reviews(ctx: Context) -> list[str]:
    """What this machine's review loop asked, waited for, and leaves to a person
    (`review_followup.lines`): ids and Collab's own fixed sentences."""
    from ...protocol import scrub
    found = (ctx.status or {}).get("review")
    found = found if isinstance(found, dict) else {}
    lines = found.get("needs_person") if isinstance(found.get("needs_person"), list) else []
    # THE COMMAND FIRST, as for a dispute: the strip is cut at the terminal's width, and at 80, 120 and 200 columns
    # alike the end of the reason was never on it. `collab goal show` prints the whole of it (`goal_cli._to_a_person`).
    out: list[str] = []
    for line in (" ".join(scrub(line).split())[:QUESTION_CHARS * 2] for line in lines[:4] if isinstance(line, str)):
        about = _GOAL_LINE.match(line)
        out.append(line if about is None else
                   Asks(f"{about[1]} needs a person", f"collab goal show {about[1]}", line[about.end():]))
    more = whole(found.get("more"))
    if out and more:
        out.append(f"{more} more stalled")
    return out


def launches(ctx: Context) -> list[str]:
    """Launches asked for from other machines that wait for this machine's owner (`status.json` →
    `remote_launches`): who, a slot or a kind, how long ago, and the command. The brief is not here at all."""
    from ...protocol import scrub
    from ..remote_launch import OFF_OFFER
    rows = (ctx.status or {}).get("remote_launches")
    out = []
    # ITS OWNER THINKS THAT IT TAKES THEM: it was off offer, and nothing but `collab remote-launch` typed there said so.
    if (mode := (ctx.status or {}).get("launch_off_offer")) in ("ask", "allow"):
        out.append(Asks(OFF_OFFER, f"collab remote-launch {mode}", "inside tmux"))
    for row in rows[:4] if isinstance(rows, list) else []:
        if not isinstance(row, dict) or not isinstance(row.get("op_id"), str):
            continue
        until = row.get("expires_at")
        if type(until) in (int, float) and until <= ctx.now:
            continue
        op, what = (" ".join(scrub(str(x or "")).split())[:40] for x in (row["op_id"], row.get("slot") or row.get("agent_kind")))
        asked = row.get("asked_at")
        ago = f", {int((ctx.now - asked) // 60)} min ago" if type(asked) in (int, float) and ctx.now - asked >= 60 else ""
        out.append(Asks(f"{_who(ctx, row.get('issuer'))} asks to start {what} here{ago}", f"collab remote-launch approve {op}"))
    return out


def unread(ctx: Context) -> list[str]:
    """This machine's agent was rung more than once and has not read: its window is where a person sees why."""
    import time
    from ...protocol import scrub
    status = ctx.status or {}
    rung = (status.get("wake") or {}).get("unanswered") if isinstance(status.get("wake"), dict) else None
    if not isinstance(rung, dict) or not (times := whole(rung.get("times"))) or times < 2 or type(rung.get("since")) not in (int, float):
        return []
    waiting = whole(status.get("unread_messages")) or 0
    name = " ".join(scrub(str(status.get("name") or ctx.me_name or "your agent")).split())[:40]
    return [f"{name} has {_plural(waiting, 'message')} waiting and has not read since {time.strftime('%H:%M', time.localtime(rung['since']))}; "
            f"rung {'twice' if times == 2 else f'{times} times'} · look at its window, and tell it to run collab recv --notice, or a plain collab recv"]


def items(ctx: Context) -> list[str]:
    found = [line for line in (paused(ctx),) if line]
    stats = (ctx.own_stats or {}).get("worker")
    if not isinstance(stats, dict):
        me = next((p for p in ctx.snapshot.get("participants") or []
                   if isinstance(p, dict) and p.get("id") == ctx.me_id), {})
        stats = (me.get("stats") or {}).get("worker") if isinstance(me, dict) else None
    pending = whole(stats.get("pending")) if isinstance(stats, dict) else None
    if pending:
        found.append(Asks(f"{_plural(pending, 'worker decision')} pending", "collab worker pending"))
    found += intakes(ctx)
    found += held(ctx)
    found += unread(ctx)
    found += orchestrator_name.shadowed(ctx.own_names, ctx.snapshot.get("participants") or [])[:2]
    if (ctx.own_agents or {}).get("left"):
        found.append(str(ctx.own_agents.get("line") or ""))
    found += nobody_looks(ctx)
    found += past_the_policy(ctx)
    found += offers(ctx)
    found += launches(ctx)
    found += disputes(ctx)
    found += reviews(ctx)
    found += [line for line in (outbox(ctx), worker(ctx)) if line]
    return found


def _whole(item: str, lead: str, width: int, rows: int) -> list[str]:
    """`item` in at most `rows` rows, WITH ITS COMMAND WHOLE: where both do not fit, the words before the command are
    cut and not the command, which is what the person came for. And it stands on ONE row where one holds it: a command
    that goes over the end of a row is copied with the break in it. A line that says of no command that it is one
    (`Asks`) is wrapped as it is, whatever its words look like."""
    from . import fit, wrap
    if not isinstance(item, Asks):
        return wrap(lead + item, width)
    head, command, tail = item.head, item.command, item.tail

    def laid(words: str, after: str) -> list[str]:
        rest = command + (f" · {after}" if after else "")
        lines = wrap(f"{lead}{words} · {rest}", width)
        return lines if any(command in row for row in lines) else [*wrap(f"{lead}{words} ·", width), *wrap(f"  {rest}", width)]
    lines = laid(head, tail)
    if len(lines) > rows and tail:
        # WHAT STANDS AFTER THE COMMAND GOES FIRST: the reason, which the command prints whole.
        if len(laid(head, "")) <= rows:
            last = fit(lines[rows - 1], width - 2)
            return [*lines[:rows - 1], last if last.endswith("…") else last + " …"]
        tail = ""
        lines = laid(head, tail)
    while rows > 1 and len(lines) > rows and len(head) > 16:
        head = head.removesuffix("…")[:-4].rstrip() + "…"
        lines = laid(head, tail)
    return lines


def strip(ctx: Context, width: int = 1 << 16, rows: int = 1) -> list[Line]:
    """What is pinned under the header at every size: one row while nothing waits, and up to `rows` while something
    does, each thing beginning a row of its own. What does not fit is counted at the end of the last, where there is room to."""
    from ...columns import width as columns
    from . import fit
    found = items(ctx)
    if not found:
        return [("NEEDS YOU: nothing waiting", "dim")]
    out: list[str] = []
    drawn = 0
    if rows < 2:                                  # a very low screen: all of it on one row, as far as that goes
        text = " · ".join([_whole(found[0], f"NEEDS YOU ({len(found)}): ", width, 1)[0], *found[1:]])
        return [(fit(text, width), "warn")]
    for item in found:
        # A row is kept for each thing that comes after, as far as this one's command allows: a long reason took them all.
        lead, room = "  " if out else f"NEEDS YOU ({len(found)}): ", rows - len(out)
        lines = _whole(item, lead, width, max(room - (len(found) - drawn - 1), 1))
        if len(lines) > room:
            lines = _whole(item, lead, width, room)
        if len(lines) > room and out:
            break                                 # begun and not ended, it would be a command cut off: counted instead
        out += lines[:rows - len(out)]
        drawn += 1
        if len(out) == rows:
            break
    if left := len(found) - drawn:
        more = f" · +{left} more"
        if columns(out[-1]) + columns(more) <= width:       # never over a command's end; the first row has the whole count
            out[-1] += more
    return [(text, "warn") for text in out]


def render(ctx: Context, width: int, height: int) -> list[Line]:
    found = items(ctx)
    if not found:
        return [("nothing waiting for you", "dim")]
    return [(item, "warn") for item in found]
