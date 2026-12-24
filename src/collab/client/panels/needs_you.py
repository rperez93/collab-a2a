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
  The line ends with the command that answers it, `collab intake answer`.

* A SESSION-WIDE PAUSE (S2.11, the snapshot's `paused`), shown to EVERYBODY:
  «paused by X: reason» – no new work starts (goals, launches, wakes) until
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

Approval requests addressed to you are not in the snapshot yet; the strip
says so rather than showing «none».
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
        return (f"outbox full: {_plural(queued, 'request')} waiting for the hub, nothing more can be"
                " queued · collab status")
    if until is not None:
        return (f"the hub asked to wait: {_plural(queued, 'request')} queued, next try in"
                f" {max(1, int(until - ctx.now))}s · collab status")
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
    return f"{text}" + (f" ({extra})" if extra else "") + " · collab worker status"


#: The longest question drawn; the rest is the requester's to open.
QUESTION_CHARS = 160


def _name(ctx: Context, participant_id: Any) -> str:
    for person in ctx.snapshot.get("participants") or []:
        if isinstance(person, dict) and person.get("id") == participant_id and person.get("name"):
            return str(person["name"])
    return str(participant_id or "someone")[:40]


def intakes(ctx: Context) -> list[str]:
    """Clarifications waiting for this person's answer, then unclaimed team requests."""
    found = ctx.intakes if isinstance(ctx.intakes, dict) else {}
    out: list[str] = []
    for intake in found.get("mine") or []:
        if not isinstance(intake, dict) or intake.get("requester_id") != ctx.me_id:
            continue
        if intake.get("state") != "awaiting_clarification":
            continue
        asker = _name(ctx, intake.get("handler_id"))
        for question in intake.get("questions") or []:
            if not isinstance(question, dict) or question.get("answer") is not None:
                continue
            text = " ".join(str(question.get("question") or "").split())
            if not text:
                continue
            if len(text) > QUESTION_CHARS:
                text = text[:QUESTION_CHARS - 1] + "…"
            qid = str(question.get("question_id") or "")[:40]
            out.append(f"{asker} asks: {text} · collab intake answer {str(intake.get('id') or '')[:40]}"
                       f" {qid} \"…\"")
    for row in found.get("open") or []:
        if not isinstance(row, dict) or not isinstance(row.get("id"), str):
            continue
        if row.get("requester_id") == ctx.me_id:
            continue          # your own request waiting for a handler is not yours to claim
        out.append(f"team request {row['id'][:40]} from {_name(ctx, row.get('requester_id'))}"
                   " · unclaimed")
    return out[:8]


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
                found[goal] = (f"goal {shown}: {what} {count['times']}×, the policy allows {count['allowed']} – look at why · "
                               f"collab goal show {shown}")
    return list(found.values())[-4:]


def paused(ctx: Context) -> str:
    """«paused by X: reason», or "" while the session runs (or the hub says nothing)."""
    found = ctx.snapshot.get("paused")
    if not isinstance(found, dict):
        return ""
    who = _name(ctx, found.get("by")) if found.get("by") else "someone"
    reason = " ".join(str(found.get("reason") or "").split())[:QUESTION_CHARS]
    return f"paused by {who}" + (f": {reason}" if reason else "") + " · no new work starts until resumed"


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
            out.append((f"s {does}: " if not keyed else f"{name}: ")
                       + f"goal {goal} from {who} waits for you, with no record here that your own side gave it · collab goal show {goal}")
            keyed = True
        elif isinstance(row, dict) and isinstance(row.get("not_ended"), str):
            name, who = (" ".join(scrub(str(row.get(k) or "")).split())[:40] for k in ("name", "not_ended"))
            from ...names import quoted
            out.append(f"close the window of {name}: it was started by itself, {quoted(who)} joined, and it could not be ended · `c` goes there")
        elif isinstance(row, dict) and isinstance(row.get("ended_for"), str):
            name, who, goal = (" ".join(scrub(str(row.get(k) or "")).split())[:40] for k in ("name", "ended_for", "goal"))
            slot = " ".join(scrub(str(row.get("slot") or "")).split())[:40]
            from ...names import quoted
            out.append(f"{name} ended: {quoted(who)} joined · collab bring --slot {slot} goes on with goal {goal}, as yours")
        elif isinstance(row, dict) and type(row.get("messages")) is int:
            name = " ".join(scrub(str(row.get("name") or "")).split())[:40]
            out.append(f"{name}: {_plural(row['messages'], 'message')} of others wait for its next wake, since nobody was there when it was started")
    for kind in ("still", "uncertain", "unsupported", "offered", "held"):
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
                out.append(f"goal {goal}{rev}: did it reach you? collab goal received {goal} · "
                           f"collab goal retype {goal}")
            elif kind == "unsupported":
                out.append(f"goal {goal}{rev} cannot be typed here: no thread bound · collab goal show {goal}")
            elif kind == "offered":
                # WHOEVER TOLD THIS AGENT OF IT BY HAND has to know: what it reports of the goal does not count until it has it.
                name = " ".join(scrub(str(ctx.me_name or "")).split())[:40] or "NAME"
                out.append(f"goal {goal}{rev} could not be typed here and waits for a claim · to do it here: collab goal give {goal} --to {name} "
                           "(with one orchestrator, they give it)")
            else:
                out.append(f"goal {goal}{rev}: no agent in the pane · collab goal retype {goal} once it is back")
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
        out.append(f"remote {kind or 'request'} {offer} from {sender or 'unknown'} waits for your approval"
                   f" · collab remote show {offer}")
    more = whole(found.get("more"))
    if out and more:
        out.append(f"{more} more remote request{'' if more == 1 else 's'} waiting · collab remote pending")
    return out


def disputes(ctx: Context) -> list[str]:
    """Disputes this participant is the one to decide, by id; whom between, and about what."""
    from ...protocol import scrub
    out = []
    for row in (ctx.disputes or {}).get("rows") or []:
        if not isinstance(row, dict) or row.get("yours") is not True or not isinstance(row.get("id"), str):
            continue
        parties = [_name(ctx, p) for p in row.get("parties") or []]
        goal = " ".join(scrub(str(row.get("goal") or "")).split())[:40]
        about = f"goal {goal}" if goal else "a chat thread"
        dispute = " ".join(scrub(row["id"]).split())[:40]
        # THE COMMANDS FIRST: the panel cuts a line at its width, and at 80
        # columns «about …, between … and …» in front of them cut them off.
        out.append(f"yours to decide · collab decide {dispute} · collab dispute list · about {about}"
                   + (f", between {' and '.join(parties)}" if parties else ""))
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
    out = [_GOAL_LINE.sub(r"\1 needs a person · collab goal show \1 · ", " ".join(scrub(line).split()))[:QUESTION_CHARS * 2]
           for line in lines[:4] if isinstance(line, str)]
    more = whole(found.get("more"))
    if out and more:
        out.append(f"{more} more stalled")
    return out


def launches(ctx: Context) -> list[str]:
    """Launches asked for from other machines that wait for this machine's owner (`status.json` →
    `remote_launches`): who, a slot or a kind, and the command. The brief is not here at all."""
    from ...protocol import scrub
    rows = (ctx.status or {}).get("remote_launches")
    out = []
    for row in rows[:4] if isinstance(rows, list) else []:
        if not isinstance(row, dict) or not isinstance(row.get("op_id"), str):
            continue
        until = row.get("expires_at")
        if type(until) in (int, float) and until <= ctx.now:
            continue
        op, what = (" ".join(scrub(str(x or "")).split())[:40] for x in (row["op_id"], row.get("slot") or row.get("agent_kind")))
        out.append(f"{_name(ctx, row.get('issuer'))} asks to start {what} here · collab remote-launch approve {op}")
    return out


def items(ctx: Context) -> list[str]:
    found = [line for line in (paused(ctx),) if line]
    stats = (ctx.own_stats or {}).get("worker")
    if not isinstance(stats, dict):
        me = next((p for p in ctx.snapshot.get("participants") or []
                   if isinstance(p, dict) and p.get("id") == ctx.me_id), {})
        stats = (me.get("stats") or {}).get("worker") if isinstance(me, dict) else None
    pending = whole(stats.get("pending")) if isinstance(stats, dict) else None
    if pending:
        found.append(f"{_plural(pending, 'worker decision')} pending · collab worker pending")
    found += intakes(ctx)
    found += held(ctx)
    found += orchestrator_name.shadowed(ctx.own_names, ctx.snapshot.get("participants") or [])[:2]
    if (ctx.own_agents or {}).get("left"):
        found.append(str(ctx.own_agents.get("line") or ""))
    found += past_the_policy(ctx)
    found += offers(ctx)
    found += launches(ctx)
    found += disputes(ctx)
    found += reviews(ctx)
    found += [line for line in (outbox(ctx), worker(ctx)) if line]
    return found


def strip(ctx: Context) -> Line:
    """The one-line form pinned under the header at every size."""
    found = items(ctx)
    if found:
        return (f"NEEDS YOU ({len(found)}): " + " · ".join(found), "warn")
    return ("NEEDS YOU: nothing waiting · skill approvals not shown here yet", "dim")


def render(ctx: Context, width: int, height: int) -> list[Line]:
    found = items(ctx)
    if not found:
        return [("nothing waiting for you", "dim"), ("skill approvals: not shown here yet", "dim")]
    return [(item, "warn") for item in found]
