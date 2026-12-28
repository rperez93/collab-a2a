"""TASKS: the board – owner, state and the last evidence – with a blocked filter.

«Blocked» is what the hub says: a task that FAILED or was REJECTED, one
waiting on input, or one whose dependencies are not all verified yet – the
hub computes `blocked` and `blocked_by` on every read from the states of what
the task depends on, so the board draws «waits for T_a, T_b» and never keeps
an opinion of its own (the same words `collab task list` prints).
"""
from __future__ import annotations

from . import Context, Line

BLOCKED_STATES = ("failed", "rejected", "input_required", "auth_required")
ORDER = ("input_required", "auth_required", "failed", "rejected", "working", "submitted")


def state_of(task: dict) -> str:
    from ...protocol import short_state
    return short_state(task.get("state", "")) or "?"


def board(ctx: Context) -> list[dict]:
    tasks = [t for t in (ctx.snapshot.get("tasks") or []) if isinstance(t, dict)]
    return sorted(tasks, key=lambda t: (ORDER.index(state_of(t)) if state_of(t) in ORDER else len(ORDER),
                                        -(t.get("updated_at") or 0)))


def not_listed(ctx: Context) -> int:
    """How many open tasks the hub has beside those that it lists (`server/hub.TASKS_LISTED`)."""
    more = ctx.snapshot.get("tasks_more")
    return more if type(more) is int and more > 0 else 0


def _behind(ctx: Context, hidden: int, width: int) -> list[Line]:
    """The last line, or none: `hidden` have no room here, goals as well as tasks, and those that the hub did not list are counted with them.
    BUT NOT AS BLOCKED ONES: of these nobody knows here whether they are, and beside «nothing blocked» stood nothing at all. The command is there
    whole or not at all: on a screen of 80 columns it was «· collab ta», which nobody can type."""
    from ...columns import width as columns
    unlisted = not_listed(ctx)
    if not hidden and not unlisted:
        return []
    said = f"+{hidden + unlisted} more" if not ctx.blocked_only else " · ".join(
        filter(None, (f"+{hidden} more" if hidden else "", f"{unlisted} open tasks not looked through" if unlisted else "")))
    command = " · collab task list --open" if unlisted else ""
    return [(f"  {said}" + (command if columns(f"  {said}{command}") <= width else ""), "dim")]


def waits_for(task: dict) -> str:
    """«waits for T_a, T_b» for a task the hub says is blocked on its dependencies; "" otherwise."""
    if task.get("blocked") is not True:
        return ""
    ids = [str(one) for one in (task.get("blocked_by") or ()) if isinstance(one, str)][:4]
    return "waits for " + (", ".join(ids) if ids else "a task that is not finished")


def blocked(ctx: Context) -> list[dict]:
    return [t for t in board(ctx) if state_of(t) in BLOCKED_STATES or waits_for(t)]


def blocked_goals(ctx: Context) -> list[Line]:
    """The goals whose holder cannot go on. Without them the filter said «nothing blocked» in the place where, a key earlier,
    the goal had stood as BLOCKED."""
    from ...names import label, words
    from .work import goals
    names = {p.get("id"): str(p["name"]) for p in ctx.snapshot.get("participants") or [] if isinstance(p, dict) and p.get("name")}
    return [("  ".join(filter(None, (f"goal {display(goal.id)} {goal.word}", label(names[goal.holder]) if goal.holder in names else "",
                                     words(goal.objective, 80)))), "warn")
            for goal in goals(ctx).values() if goal.word in ("BLOCKED", "STOPPED")]


def display(text: str) -> str:
    from ...terminal_text import display_line
    return display_line(text)[:40]


def _evidence(task: dict, ctx: Context) -> str:
    from ...stats import reported_age
    prs = task.get("prs") or []
    bits = []
    if prs:
        bits.append(f"{len(prs) if not task.get('prs_total') else task['prs_total']} PR")
    if last := str(task.get("last_line") or ""):
        bits.append(last[:60])
    if task.get("updated_at"):
        bits.append("updated " + reported_age({"reported_at": task["updated_at"]}, now=ctx.now))
    return " · ".join(bits) or "no evidence yet"


def title(ctx: Context) -> str:
    """With «+» where the hub has tasks that it did not list, as HEALTH writes «open issues: 1+»."""
    return f"TASKS · blocked ({len(blocked(ctx)) + len(blocked_goals(ctx))}{'+' if not_listed(ctx) else ''})" if ctx.blocked_only else "TASKS"


def _in_place_of_tasks(ctx: Context, width: int, height: int) -> list[Line]:
    """That there are none, and the goal with its checks where there is one: two agents at work on a goal that nobody cut
    into tasks was an empty half of the screen."""
    from . import flow
    from .work import current
    found = current(ctx)
    if found is None:
        return [("no open tasks", "dim")]
    goal, known = found
    word, tone = (known.word, known.tone) if known is not None else ("", "accent")
    holder = next((str(p.get("name")) for p in ctx.snapshot.get("participants") or []
                   if known and known.holder and isinstance(p, dict) and p.get("id") == known.holder and p.get("name")), "")
    out: list[Line] = [("no tasks – the goal, as one piece:", "dim"),
                       (" · ".join(filter(None, (f"goal {goal.get('id') or '?'}", holder, word))), "text" if tone == "accent" else tone)]
    out += [(f"  [{'x' if check.get('passed') else ' '}] {check.get('text', '')}", "text")
            for check in goal.get("checks") or [] if isinstance(check, dict)]
    return flow(out, width, height)


def render(ctx: Context, width: int, height: int) -> list[Line]:
    rows = blocked(ctx) if ctx.blocked_only else board(ctx)
    stuck = blocked_goals(ctx) if ctx.blocked_only else []
    if not rows and not stuck:
        if not ctx.blocked_only and not not_listed(ctx):
            return _in_place_of_tasks(ctx, width, height)
        # NONE LISTED IS NOT NONE: one task alone that is larger than the board's share is passed over by the hub. IN ONE ROW the last line stays:
        # «nothing blocked» by itself is what cannot be said where 900 were not looked through.
        return [*([("nothing blocked", "dim")] if ctx.blocked_only else []), *_behind(ctx, 0, width)][-max(height, 1):]
    from ...columns import clip, width as columns
    from ...terminal_text import display_line
    from . import flow
    # TWO ROWS FOR EACH, or one for all: with one row to spare three long titles went on in it, and two owners were «cla…».
    full = 2 * len(rows) + len(stuck) + bool(not_listed(ctx)) > height
    out: list[Line] = []
    # WHAT FAILED FIRST, then the goals, then what only waits: five goals on six rows left «+N more» of the failed tasks.
    behind = next((at for at, task in enumerate(rows) if state_of(task) not in BLOCKED_STATES), len(rows))
    for at, task in enumerate(rows):
        if at == behind:
            out += stuck
        state = state_of(task)
        owner = str(task.get("owner") or "–")
        waiting = waits_for(task)
        tone = ("bad" if state in BLOCKED_STATES else "warn" if waiting
                else "good" if state == "working" else "text")
        first, last = f"{task.get('id', '?')} {state:<9} ", f"  {owner}" + (f"  {waiting}" if waiting else "")
        # WHOSE IT IS STAYS where there is no row to go on in: at 80 columns a title of 25 letters left «c…» of its owner.
        room = max(width - columns(first) - columns(f"  {owner}"), 8) if full else 40
        head = first + clip(display_line(str(task.get("title") or "")), min(room, 40)) + last
        if width >= 70:
            out.append((f"{head}  {_evidence(task, ctx)}", tone))
        else:
            out.append((head, tone))
    if behind == len(rows):
        out += stuck
    if len(out) + bool(not_listed(ctx)) > height:
        kept = max(height - 1, 0)
        out = out[:kept] + _behind(ctx, len(out) - kept, width)
    else:
        out += _behind(ctx, 0, width)
    return flow(out, width, height)
