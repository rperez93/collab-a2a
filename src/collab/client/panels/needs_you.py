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

Approval requests addressed to you are not in the snapshot yet; the strip
says so rather than showing «none».
"""
from __future__ import annotations

from typing import Any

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
    until = until if type(until) in (int, float) and until > ctx.now else None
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


def items(ctx: Context) -> list[str]:
    found = []
    stats = (ctx.own_stats or {}).get("worker")
    if not isinstance(stats, dict):
        me = next((p for p in ctx.snapshot.get("participants") or []
                   if isinstance(p, dict) and p.get("id") == ctx.me_id), {})
        stats = (me.get("stats") or {}).get("worker") if isinstance(me, dict) else None
    pending = whole(stats.get("pending")) if isinstance(stats, dict) else None
    if pending:
        found.append(f"{_plural(pending, 'worker decision')} pending · collab worker decisions")
    found += [line for line in (outbox(ctx), worker(ctx)) if line]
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
