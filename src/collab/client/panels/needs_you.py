"""NEEDS YOU: decisions waiting for THIS participant. Pinned; never hidden by a layout.

Today the snapshot carries one such figure: the pending decisions of this
participant's own conversation worker. Approval requests addressed to you
are not in the snapshot yet; the panel says so rather than showing «none».
"""
from __future__ import annotations

from . import Context, Line


def items(ctx: Context) -> list[str]:
    from ...telemetry import number
    found = []
    worker = (ctx.own_stats or {}).get("worker")
    if not isinstance(worker, dict):
        me = next((p for p in ctx.snapshot.get("participants") or []
                   if isinstance(p, dict) and p.get("id") == ctx.me_id), {})
        worker = (me.get("stats") or {}).get("worker") if isinstance(me, dict) else None
    pending = number(worker.get("pending")) if isinstance(worker, dict) else None
    if pending and pending > 0 and pending == int(pending):
        count = int(pending)
        found.append(f"{count} worker decision{'s' if count != 1 else ''} pending · collab worker decisions")
    return found


def strip(ctx: Context) -> Line:
    """The one-line form pinned under the header at every size."""
    found = items(ctx)
    if found:
        return (f"NEEDS YOU ({len(found)}): " + " · ".join(found), "warn")
    return ("NEEDS YOU: nothing waiting · approval requests not shown here yet", "dim")


def render(ctx: Context, width: int, height: int) -> list[Line]:
    found = items(ctx)
    if not found:
        return [("nothing waiting for you", "dim"), ("approval requests: not shown here yet", "dim")]
    return [(item, "warn") for item in found]
