"""TASKS: the board – owner, state and the last evidence – with a blocked filter.

«Blocked» is what the hub can say today: a task that FAILED or was
REJECTED, or one waiting on input. The hub has no dependency-blocked state
yet; when it does, it joins BLOCKED_STATES and nothing else changes.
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


def blocked(ctx: Context) -> list[dict]:
    return [t for t in board(ctx) if state_of(t) in BLOCKED_STATES]


def _evidence(task: dict, ctx: Context) -> str:
    from ...stats import reported_age
    prs = task.get("prs") or []
    bits = []
    if prs:
        bits.append(f"{len(prs) if not task.get('prs_total') else task['prs_total']} PR")
    detail = str(task.get("detail") or "").strip().splitlines()
    if detail:
        bits.append(detail[-1][:60])
    if task.get("updated_at"):
        bits.append("updated " + reported_age({"reported_at": task["updated_at"]}, now=ctx.now))
    return " · ".join(bits) or "no evidence yet"


def title(ctx: Context) -> str:
    return f"TASKS · blocked ({len(blocked(ctx))})" if ctx.blocked_only else "TASKS"


def render(ctx: Context, width: int, height: int) -> list[Line]:
    rows = blocked(ctx) if ctx.blocked_only else board(ctx)
    if not rows:
        return [("nothing blocked" if ctx.blocked_only else "no open tasks", "dim")]
    out: list[Line] = []
    for task in rows:
        state = state_of(task)
        owner = str(task.get("owner") or "–")
        tone = "bad" if state in BLOCKED_STATES else "good" if state == "working" else "text"
        head = f"{task.get('id', '?')} {state:<9} {str(task.get('title') or '')[:40]}  {owner}"
        if width >= 70:
            out.append((f"{head}  {_evidence(task, ctx)}", tone))
        else:
            out.append((head, tone))
    if len(out) > height:
        out = out[:height - 1] + [(f"  +{len(rows) - height + 1} more", "dim")]
    return out
