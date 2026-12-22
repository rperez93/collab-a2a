"""TEAM: who is here, where they run, what they are doing, and what is known of their limits.

Local or REMOTE is decided by machine id, as the composer decides it. A
figure nobody reported is «?», never 0; a quota carries its age.
"""
from __future__ import annotations

from ... import parties
from .. import orchestrator_name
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


#: How the hub came to a reviewer, in a person's words. A self-review is never
#: shown as a review: nobody else is looking.
COVERAGE = {"self-review": "watches itself, nobody else does", "cross-machine": "from another machine"}


def reviewed(person: dict, ctx: Context) -> str:
    """Who reviews this participant, as the hub has confirmed it, or "".

    A reviewer that has left the session reviews nobody. One that is offline, or
    has its review loop off, is said to be: the assignment stands until the hub
    confirms the next, and until then nobody is looking."""
    assigned = (ctx.reviews or {}).get("assigned")
    row = assigned.get(person.get("id")) if isinstance(assigned, dict) else None
    if not isinstance(row, dict):
        return ""
    reviewer = next((p for p in people(ctx) if p.get("id") == row.get("reviewer")), None)
    if reviewer is None:
        return ""
    if row.get("coverage") == "self-review":
        return COVERAGE["self-review"]
    from ...parties import LABEL, within
    marks = {p["id"]: p["launched"] for p in people(ctx) if isinstance(p.get("launched"), dict) and isinstance(p.get("id"), str)}
    bits = [b for b in (LABEL if within(marks, str(reviewer.get("id")), str(person.get("id"))) else "",
                        COVERAGE.get(str(row.get("coverage")), ""),
                        "" if row.get("counts") else "OFFLINE" if not reviewer.get("connected") else "not reviewing now") if b]
    return f"reviewed by {reviewer.get('name') or '?'}" + (f" ({', '.join(bits)})" if bits else "")


def uncovered(ctx: Context) -> list[str]:
    """Names of the connected participants nobody is looking at: with no reviewer
    assigned, or one that does not count now.

    Empty while NOBODY is assigned – a session that does not review is not one
    with eight gaps in it, and HEALTH says it – and where the hub's list was cut,
    because who is missing from it cannot then be told."""
    found = ctx.reviews or {}
    assigned = found.get("assigned")
    if not assigned or found.get("more_assigned"):
        return []
    return [str(p.get("name") or "?") for p in people(ctx) if p.get("connected")
            and not (reviewed(p, ctx) and assigned[p["id"]].get("counts"))]


def render(ctx: Context, width: int, height: int) -> list[Line]:
    roster = people(ctx)
    gaps = uncovered(ctx)
    if gaps and height > 2:
        more = f" +{len(gaps) - 6}" if len(gaps) > 6 else ""
        # SHORT, because this panel is 24 columns wide at 80×24 and 38 at 120×40.
        return [("nobody reviews: " + ", ".join(gaps[:6]) + more, "warn"),
                *_rows(ctx, roster, height - 1)]
    return _rows(ctx, roster, height)


def _rows(ctx: Context, roster: list[dict], height: int) -> list[Line]:
    out: list[Line] = []
    if not roster:
        return [("no roster yet – the daemon has not written a snapshot", "dim")]
    compact = height < len(roster) * 2
    names = {p["id"]: str(p.get("name") or "?") for p in roster if isinstance(p.get("id"), str)}
    #: Beside who reviews it, whose machine an agent came in from (S2.6): it is that member's.
    reviews = {id(p): " · ".join(filter(None, (parties.tag(p.get("launched"), names), reviewed(p, ctx)))) for p in roster}
    #: A row of its own for the reviewer where there is height for one each;
    #: at the end of the figures it is cut off at the panel's usual widths.
    apart = any(reviews.values()) and height >= len(roster) * 2 + sum(map(bool, reviews.values()))
    for person in roster:
        dot, word, tone = _state(person, ctx)
        name = orchestrator_name.beside(str(person.get("name") or "?"), ctx.own_names.get(str(person.get("id")), ""))
        mark = "▸" if person.get("id") and person.get("id") == ctx.selected else " "
        you = " (you)" if person.get("id") == ctx.me_id else ""
        place = _place(person, ctx)
        where = {"L": "local", "R": "REMOTE", "?": "place ?"}[place]
        review = reviews[id(person)]
        tail = f" · {review}" if review and not apart else ""
        if compact:
            out.append((f"{mark}{dot} {name}{you} {place} {word} · {_figures(person, ctx)}{tail}", tone))
        else:
            out.append((f"{mark}{dot} {name}{you}  {where}  {word}", tone))
            out.append((f"    {_figures(person, ctx)}{tail}", "dim"))
            if review and apart:
                out.append((f"    {review}", "dim"))
    if len(out) > height:
        hidden = len(roster) - (height - 1) // (1 if compact else 2)
        out = out[:height - 1] + [(f"  +{hidden} more", "dim")]
    return out
