"""The dashboard's panels: one renderer each, all pure functions of one Context.

Plan section 3, «Dashboard at 120×40» and «at 80×24», row D4.2. The viewer
(``client/tui.py``, view ``dashboard``) lays the panels out with
``layout.arrange`` and asks each renderer for the lines of its rectangle.
A renderer reads only the ``Context`` it is given – the daemon's snapshot,
the events already in this participant's inbox, its own figures – and returns
``Line``s; it never touches the network, the disk or the terminal, which is
what lets the 80×24 and 120×40 acceptance tests run without a terminal.

Public surface
--------------

``Line = tuple[str, str]`` – text and a tone: ``accent``, ``dim``, ``good``,
``bad``, ``warn`` or ``text``.

``Context`` – everything a frame knows; built once per frame by the viewer.

``render(name, ctx, width, height) -> list[Line]`` – one panel's lines,
clipped to its rectangle in display columns.

``TITLES`` – the heading drawn above each panel.

``private_to_others(env, ctx) -> bool`` – the one privacy rule every panel
applies: a direct message the viewer is neither sender nor recipient of does
not exist here – not its text, timing, endpoints or count.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

Line = tuple[str, str]

TITLES = {"team": "TEAM", "conversation": "CONVERSATION", "tasks": "TASKS", "goal": "GOAL",
          "timeline": "TIMELINE", "health": "HEALTH", "scene": "SCENE",
          "since_you_left": "SINCE YOU LEFT", "needs_you": "NEEDS YOU"}


@dataclass
class Context:
    snapshot: dict[str, Any]
    events: list[Any]
    me_id: str
    me_name: str
    now: float
    local_machine: str = ""
    own_stats: dict[str, Any] = field(default_factory=dict)
    daemon_state: str = "unknown"
    status: dict[str, Any] = field(default_factory=dict)
    blocked_only: bool = False
    recap: Any = None
    conversation: Callable[[int, int], list[Line]] | None = None
    tick: int = 0
    reduced_motion: bool = False
    selected: str = ""
    scene_cache: dict[str, Any] = field(default_factory=dict)
    diagnostics: dict[str, Any] = field(default_factory=dict)
    #: The station's own `status()` – `listener_left`, `journal_error` – read
    #: off the UI thread by the viewer; empty when there is no station or it
    #: has not answered yet.
    station: dict[str, Any] = field(default_factory=dict)
    #: Private intake (S2.12), read off the UI thread by the viewer:
    #: `{"open": [{id, revision, requester_id, created_at}], "mine": [intake]}`
    #: – `mine` only intakes this participant is a party to, as the hub serves
    #: them. Empty for an older hub, which has no intake routes.
    intakes: dict[str, Any] = field(default_factory=dict)
    #: Goals held on THIS machine for this participant (`goal_delivery.figures`):
    #: pending count, uncertain and unsupported rows by id and revision. Read off
    #: the UI thread; empty until read.
    held_goals: dict[str, Any] = field(default_factory=dict)
    #: What this person calls their own agents here (`orchestrator_name.called`): id → name. Known on this
    #: machine alone; drawn with the participant's own name beside it.
    own_names: dict[str, str] = field(default_factory=dict)
    #: This participant's agent's own sub-agents (`own_agents.said`): `{"line", "left"}`, {} for none.
    own_agents: dict[str, Any] = field(default_factory=dict)
    #: Remote requests waiting on this machine for this person's approval:
    #: `{"waiting": [{id, sender_id, kind, expires_at}], "more": n}`, no words.
    offers: dict[str, Any] = field(default_factory=dict)
    #: What the hub lists of reviews (`dashboard._listed_reviews`): `{"assigned":
    #: {participant: {reviewer, coverage, counts}}, "issues": [...], "open": n}`,
    #: `none` when there are neither, and `more_…` where a list was cut.
    reviews: dict[str, Any] = field(default_factory=dict)
    #: `{"rows": [{id, yours, about, goal, tie_breaker, parties}], "open": n}`:
    #: only the disputes the hub lets this participant read.
    disputes: dict[str, Any] = field(default_factory=dict)
    #: A question to the record and its rows (`ask_record`), drawn in TIMELINE while it is
    #: open; None when none is. `asked_up`: how many lines the reader has gone back.
    asked: dict[str, Any] | None = None
    asked_up: int = 0
    #: This person's own answers that wait for the hub (`answering.StillQueued`): (request, question) → (to whom, the words).
    queued_answers: dict[tuple[str, str], tuple[str, str]] = field(default_factory=dict)
    #: Where the session stands, as the hub and this machine's own proof have it (`dashboard.poll_standing`):
    #: `{"term", "asked", "ahead", "standby"}`, {} where nobody said; and when it was last heard.
    standing: dict[str, Any] = field(default_factory=dict)
    standing_at: float = 0.0
    #: Whom this person expects from elsewhere (`team_remote`).
    expected: list[dict[str, str]] = field(default_factory=list)
    #: The panel open over the others (`dashboard.State.over`); None for none.
    over: dict[str, Any] | None = None


def private_to_others(env: Any, ctx: Context) -> bool:
    """A direct message between two OTHER participants.

    The inbox holds what the hub delivered to this participant, so such an
    event should never be there; this is the second wall, applied by every
    panel, so a future change upstream cannot turn into a disclosure here.
    """
    to, to_id = getattr(env, "to", None), getattr(env, "to_id", "")
    if not (to or to_id):
        return False
    me = {ctx.me_id, ctx.me_name} - {""}
    parties = {getattr(env, "sender_id", ""), getattr(env, "sender", ""), to_id or "", to or ""} - {""}
    return not (me & parties)


def visible(ctx: Context) -> list[Any]:
    return [env for env in ctx.events if not private_to_others(env, ctx)]


def fit(text: str, width: int) -> str:
    from ...columns import clip
    from ...terminal_text import display_line
    return clip(display_line(text), max(width, 0))


def wrap(text: str, width: int, indent: str = "  ") -> list[str]:
    """`text` over as many rows as it needs, by words, in display columns; the rows after the first stand in by
    `indent`. A word wider than a row is broken: an id has no spaces, and one cut off cannot be typed."""
    from ...columns import width as columns
    from ...terminal_text import display_line
    if width < 2 * len(indent) + 2 or width < 2 * (len(text) - len(text.lstrip(" "))) + 2:
        return [fit(text, width)]           # narrower than its own indent, a row held nothing else and this never ended
    text = display_line(text)
    out, line, room = [], text[:len(text) - len(text.lstrip(" "))], width
    for word in text.split():
        if line.strip() and columns(line) + 1 + columns(word) > room:
            out.append(line)
            line = indent
        line += (" " if line.strip() else "") + word
        while columns(line) > room:
            piece = fit(line, room + 1)[:-1]            # `fit` ends in «…», which is no part of a word
            out.append(piece)
            line = indent + line[len(piece):]
    return [*out, line] if line.strip() or not out else out


def flow(lines: list[Line], width: int, height: int) -> list[Line]:
    """`lines` over the rows there are: a long one goes on in the next row while the panel has rows to spare, and is
    cut only where it has none – what wants somebody first. TEAM and HEALTH cut theirs above half a panel of nothing."""
    spare = height - len(lines)
    if spare <= 0:
        return lines
    laid: dict[int, list[str]] = {}
    for at in sorted(range(len(lines)), key=lambda at: lines[at][1] not in ("bad", "warn")):
        text = lines[at][0]
        rows = wrap(text, width, " " * (len(text) - len(text.lstrip(" ")) + 2))
        if len(rows) > 1 and spare > 0:
            if len(rows) - 1 > spare:
                rows = [*rows[:spare], fit(" ".join([rows[spare], *(r.strip() for r in rows[spare + 1:])]), width)]
            laid[at], spare = rows, spare - len(rows) + 1
    return [(row, tone) for at, (text, tone) in enumerate(lines) for row in laid.get(at, [text])]


def render(name: str, ctx: Context, width: int, height: int) -> list[Line]:
    """One panel's lines, at most ``height`` of them, each at most ``width`` columns."""
    from . import conversation, goal, health, needs_you, scene, since, tasks, team, timeline
    renderers = {"team": team.render, "tasks": tasks.render, "conversation": conversation.render,
                 "needs_you": needs_you.render, "since_you_left": since.render,
                 "health": health.render, "goal": goal.render, "scene": scene.render,
                 "timeline": timeline.render}
    renderer = renderers.get(name)
    if renderer is None or width <= 0 or height <= 0:
        return []
    lines = renderer(ctx, width, height)
    return [(fit(text, width), tone) for text, tone in lines[:height]]
