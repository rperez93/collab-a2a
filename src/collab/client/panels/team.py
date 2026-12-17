"""TEAM: who is here, where they run, what they are doing, and what is known of their limits.

Local or REMOTE is decided by machine id, as the composer decides it. A
figure nobody reported is «?», never 0; a quota carries its age.
"""
from __future__ import annotations

from . import Context, Line


def _place(person: dict, ctx: Context) -> str:
    machine = str(person.get("machine_id") or "")
    if not machine or not ctx.local_machine:
        return "?"
    return "L" if machine == ctx.local_machine else "R"


def _state(person: dict, ctx: Context) -> tuple[str, str, str]:
    """(dot, word, tone)."""
    from ...activity import describe, is_working
    if not person.get("connected"):
        return "○", "offline", "dim"
    activity = person.get("activity")
    if is_working(activity):
        return "●", describe(activity) or "working", "good"
    said = describe(activity)
    return "◐", said or "activity unknown", "text"


def _figures(person: dict, ctx: Context) -> str:
    from ...stats import quota_summary, reported_age, is_stale, usable_pct
    stats = dict(person.get("stats") or {})
    if person.get("id") == ctx.me_id and ctx.own_stats:
        stats = {**stats, **ctx.own_stats}
    ctx_pct = usable_pct(stats.get("context_pct"))
    bits = [f"ctx {ctx_pct:.0f}%" if ctx_pct is not None else "ctx ?"]
    quota = quota_summary(stats)
    if quota:
        observed = {"reported_at": stats.get("quota_observed_at") or stats.get("reported_at")}
        bits.append(quota + (f" ({reported_age(observed)})" if is_stale(observed) else ""))
    else:
        bits.append("quota ?")
    return " · ".join(bits)


def people(ctx: Context) -> list[dict]:
    return [p for p in (ctx.snapshot.get("participants") or []) if isinstance(p, dict)]


def render(ctx: Context, width: int, height: int) -> list[Line]:
    out: list[Line] = []
    roster = people(ctx)
    if not roster:
        return [("no roster yet – the daemon has not written a snapshot", "dim")]
    compact = height < len(roster) * 2
    for person in roster:
        dot, word, tone = _state(person, ctx)
        name = str(person.get("name") or "?")
        mark = "▸" if person.get("id") and person.get("id") == ctx.selected else " "
        you = " (you)" if person.get("id") == ctx.me_id else ""
        place = _place(person, ctx)
        where = {"L": "local", "R": "REMOTE", "?": "place ?"}[place]
        if compact:
            out.append((f"{mark}{dot} {name}{you} {place} {word} · {_figures(person, ctx)}", tone))
        else:
            out.append((f"{mark}{dot} {name}{you}  {where}  {word}", tone))
            out.append((f"    {_figures(person, ctx)}", "dim"))
    if len(out) > height:
        hidden = len(roster) - (height - 1) // (1 if compact else 2)
        out = out[:height - 1] + [(f"  +{hidden} more", "dim")]
    return out
