"""GOAL: the goal, its checks, and what is KNOWN of its delivery and outcome.

The snapshot's goal (id, revision, objective, checks) when there is one, else
the open batch, else «no goal yet». Under a goal, the evidence line (D4.3,
`collab.goal_evidence`): committed by hub, stored by receiver, submitted to
its thread, started (or working, blocked, stopped – with its class), reported,
verified – each only from its own operation event in this participant's inbox,
«not reported» where none reached it. Never one inferred from another.
"""
from __future__ import annotations

from . import Context, Line
from .told import _quote
from .work import current


def goal_record(ctx: Context) -> dict | None:
    found = current(ctx)
    return found[0] if found is not None else None


def line(ctx: Context) -> Line:
    found = current(ctx)
    if found is not None:
        goal, stands = found
        rev = f" r{goal['revision']}" if goal.get("revision") else ""
        # HOW IT STANDS BEFORE WHAT IT SAYS, which may be long: a goal that was verified looked like any other.
        word, tone = (stands.word, stands.tone) if stands is not None else ("", "accent")
        return (f"GOAL {goal.get('id', '')}{rev}" + (f" · {word}" if word else "") + f"  {_quote(goal['objective'], 2000)}", tone)
    batch = ctx.snapshot.get("batch")
    if isinstance(batch, dict) and batch.get("name"):
        done, total = batch.get("done"), batch.get("total")
        progress = f"{done} of {total} done" if isinstance(done, int) and isinstance(total, int) else "progress unknown"
        return (f"BATCH {batch['name']} · {progress}", "accent")
    return ("no goal yet", "dim")


def render(ctx: Context, width: int, height: int) -> list[Line]:
    out = [line(ctx)]
    goal = goal_record(ctx)
    parts = (goal or {}).get("parts")
    if isinstance(parts, dict) and all(type(parts.get(k)) is int for k in ("verified", "of")):
        out.append((f"{parts['verified']} of {parts['of']} parts verified · collab goal show {goal.get('id', '')}", "text"))
    for check in (goal or {}).get("checks") or []:
        if isinstance(check, dict):
            out.append((f"[{'x' if check.get('passed') else ' '}] {check.get('text', '')}", "text"))
    if goal is not None and goal.get("id"):
        from ...goal_evidence import facts, lines
        revision = goal.get("revision") if type(goal.get("revision")) is int else None
        for text in lines(facts(ctx.events, str(goal["id"]), revision)):
            out.append((text, "dim" if text.endswith(("not reported", "not yet")) else "text"))
    return out
