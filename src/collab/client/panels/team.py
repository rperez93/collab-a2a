"""TEAM: who is here, where they run, what they are doing, and what is known of their limits.

Local or REMOTE is decided by machine id, as the composer decides it. A
figure nobody reported is «?», never 0; a quota carries its age.
"""
from __future__ import annotations

from ... import parties, unheard
from .. import orchestrator_name
from . import Context, Line, flow


def _place(person: dict, ctx: Context) -> str:
    machine = str(person.get("machine_id") or "")
    if not machine or not ctx.local_machine:
        return "?"
    return "L" if machine == ctx.local_machine else "R"


#: What the daemon says for an agent whose woken turn has ended (`daemon._said_idle_again`): no word of the agent's own.
NOT_ITS_WORD = "waiting to be woken"


def _state(person: dict, ctx: Context) -> tuple[str, str, str]:
    """(dot, word, tone): what it says it is doing; else the last word there is of its goal, if that is the newer; else
    that it has said nothing. An agent whose last progress was a minute old stood here as «idle · waiting to be woken»,
    and one that works on a goal without `collab working` as «activity unknown»."""
    from ...activity import QUIET, STALE_AFTER, describe, is_working
    from . import work
    if not person.get("connected"):
        return "○", "offline", "dim"
    if quiet := unheard.said(person, unheard.hub_now(ctx.snapshot, ctx.now)):
        return "◌", quiet, "warn"                           # before what it said it does: nothing was heard since
    activity = person.get("activity")
    if is_working(activity):
        return "●", describe(activity) or "working", "good"
    said, activity = describe(activity), activity if isinstance(activity, dict) else {}
    theirs = said and activity.get("state") != QUIET and activity.get("what") != NOT_ITS_WORD
    when = next((activity[k] for k in ("stated_at", "since") if type(activity.get(k)) in (int, float)), 0)
    at = work.of(ctx, person.get("id"))
    if at is not None and not (theirs and when > at.at):
        busy = at.word in (*work.BUSY, "settling")
        return ("●" if busy and ctx.now - at.at < STALE_AFTER else "◐", work.words(ctx, at),
                "warn" if at.word in work.WANTS else "good" if busy else "text")
    if said and not theirs and activity.get("what") == NOT_ITS_WORD:
        return "◐", said.replace(f" · {NOT_ITS_WORD}", ""), "text"     # how it is brought back is collab's business
    if said or person.get("id") == ctx.me_id:           # who looks at this knows what they are doing
        return "◐", said, "text"
    return "◐", "has not said what it is doing", "dim"


def _figures(person: dict, ctx: Context) -> str:
    """"" for the viewer themselves where nothing was ever reported: a person has no context to fill."""
    from ...stats import quota_summary, reported_age, is_stale, usable_pct
    stats = dict(person.get("stats") or {})
    if person.get("id") == ctx.me_id and ctx.own_stats:
        stats = {**stats, **ctx.own_stats}
    ctx_pct = usable_pct(stats.get("context_pct"))
    bits = [f"ctx {ctx_pct:.0f}%" if ctx_pct is not None else "ctx ?"]
    quota = quota_summary(stats)
    if ctx_pct is None and not quota and person.get("id") == ctx.me_id:
        return ""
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
                        "" if row.get("counts") else "OFFLINE" if not reviewer.get("connected") else "not reviewing now",
                        unheard.said(reviewer, unheard.hub_now(ctx.snapshot, ctx.now)) if reviewer.get("connected") else "") if b]
    return f"reviewed by {reviewer.get('name') or '?'}" + (f" ({', '.join(bits)})" if bits else "")


def uncovered(ctx: Context) -> list[str]:
    """Names of the connected participants who hold a goal that is not over and whom nobody is looking at: with no reviewer
    assigned, or one that does not count now.

    ONLY WHO HOLDS ONE, since a review looks at the goals that its subject holds and at nothing else of theirs. Said of everybody, a
    person who had started a team a minute ago read their own name there in yellow, until each listener had taken those it reviews.
    WHAT IS LOST: that somebody without a goal has no reviewer is not said before a goal is given to them; and a goal that whoever
    looks may not see, or of whose giving they have no event here, is not counted.

    Empty while NOBODY is assigned – a session that does not review is not one
    with eight gaps in it, and HEALTH says it – and where the hub's list was cut,
    because who is missing from it cannot then be told."""
    found = ctx.reviews or {}
    assigned = found.get("assigned")
    if not assigned or found.get("more_assigned"):
        return []
    from . import work
    holding = {goal.holder for goal in work.goals(ctx).values() if not goal.over}
    return [str(p.get("name") or "?") for p in people(ctx) if p.get("connected") and p.get("id") in holding
            and not (reviewed(p, ctx) and assigned[p["id"]].get("counts"))]


def render(ctx: Context, width: int, height: int) -> list[Line]:
    roster = people(ctx)
    gaps = uncovered(ctx)
    if gaps and height > 2:
        more = f" +{len(gaps) - 6}" if len(gaps) > 6 else ""
        # SHORT, because this panel is 24 columns wide at 80×24 and 38 at 120×40.
        return flow([("nobody reviews: " + ", ".join(gaps[:6]) + more, "warn"),
                     *_rows(ctx, roster, height - 1)], width, height)
    return flow(_rows(ctx, roster, height), width, height)


def _rows(ctx: Context, roster: list[dict], height: int) -> list[Line]:
    """Each participant over as many rows as there are: a row for each thing, else two for each, else one."""
    if not roster:
        return [("no roster yet – the daemon has not written a snapshot", "dim")]
    names = {p["id"]: str(p.get("name") or "?") for p in roster if isinstance(p.get("id"), str)}
    apart: list[Line] = []
    two: list[Line] = []
    one: list[Line] = []
    for person in roster:
        dot, word, tone = _state(person, ctx)
        name = orchestrator_name.beside(str(person.get("name") or "?"), ctx.own_names.get(str(person.get("id")), ""))
        mark = "▸" if person.get("id") and person.get("id") == ctx.selected else " "
        you = " (you)" if person.get("id") == ctx.me_id else ""
        place = _place(person, ctx)
        who = f"{mark}{dot} {name}{you}"
        where = {"L": "local", "R": "REMOTE", "?": "place ?"}[place]
        figures = _figures(person, ctx)
        #: Beside who reviews it, whose machine an agent came in from (S2.6): it is that member's.
        review = " · ".join(filter(None, (parties.tag(person.get("launched"), names), reviewed(person, ctx))))
        beside = " · ".join(filter(None, (figures, review)))
        apart.append((f"{who}  {where}" + ("  offline" if word == "offline" else ""), tone))
        apart += [(f"    {text}", kind) for text, kind in ((word if word != "offline" else "", tone), (figures, "dim"), (review, "dim")) if text]
        two += [(f"{who}  {where}  {word}".rstrip(), tone), (f"    {beside}", "dim")]
        one.append((" · ".join(filter(None, (f"{who} {place} {word}".rstrip(), beside))), tone))
    # EXPECTED FROM ELSEWHERE AND NOT HERE (`team_remote`): last, and only in the rows that whoever is here leaves. Nine of them cut each
    # of four members to a line.
    absent: list[Line] = []
    here = {name.casefold() for name in names.values()}
    for wanted in ctx.expected:
        name, machine = str(wanted.get("name") or ""), str(wanted.get("machine") or "")
        if name and name.casefold() not in here:
            absent.append((f" ○ {name}  expected" + (f" from {machine}" if machine else "") + ", not here yet", "dim"))
    for rows in (apart, two, one):
        if len(rows) + bool(absent) <= height:              # one row for them all the same: that somebody is missing is news
            room = height - len(rows)
            return rows + (absent if len(absent) <= room else [*absent[:room - 1], (f"  +{len(absent) - room + 1} expected, not here yet", "dim")])
    return [*one[:height - 1], (f"  +{len(one) + len(absent) - height + 1} more", "dim")]
