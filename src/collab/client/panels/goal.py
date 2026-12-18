"""GOAL: the goal and its progress. Reserved until versioned goals exist (hub task S2.3).

Until then it shows the open batch – its name and how much of it is done –
or «no goal yet». ``goal_record`` is the seam: when the snapshot carries a
goal (id, revision, objective, checks), it is drawn instead.
"""
from __future__ import annotations

from . import Context, Line


def goal_record(ctx: Context) -> dict | None:
    goal = ctx.snapshot.get("goal")
    return goal if isinstance(goal, dict) and goal.get("objective") else None


def line(ctx: Context) -> Line:
    goal = goal_record(ctx)
    if goal is not None:
        rev = f" r{goal['revision']}" if goal.get("revision") else ""
        return (f"GOAL {goal.get('id', '')}{rev}  {goal['objective']}", "accent")
    batch = ctx.snapshot.get("batch")
    if isinstance(batch, dict) and batch.get("name"):
        done, total = batch.get("done"), batch.get("total")
        progress = f"{done} of {total} done" if isinstance(done, int) and isinstance(total, int) else "progress unknown"
        return (f"BATCH {batch['name']} · {progress}", "accent")
    return ("no goal yet", "dim")


def render(ctx: Context, width: int, height: int) -> list[Line]:
    out = [line(ctx)]
    goal = goal_record(ctx)
    for check in (goal or {}).get("checks") or []:
        if isinstance(check, dict):
            out.append((f"[{'x' if check.get('passed') else ' '}] {check.get('text', '')}", "text"))
    return out
