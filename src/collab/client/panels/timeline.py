"""TIMELINE: what happened to the work, newest last – task moves, joins, files.

Chat is the conversation panel's; this is the rest, filtered by the same
privacy rule.
"""
from __future__ import annotations

from . import Context, Line, visible


def render(ctx: Context, width: int, height: int) -> list[Line]:
    from ...protocol import KIND_CHAT, KIND_ACTIVITY, KIND_PRESENCE, local_clock, task_line
    rows: list[Line] = []
    for env in visible(ctx):
        if env.kind in (KIND_CHAT, KIND_ACTIVITY, KIND_PRESENCE):
            continue
        when = local_clock(env.ts)
        what = task_line(env.body) if env.kind == "task" else (env.text or env.kind)
        rows.append((f"{when} {env.sender or 'hub'} {what}", "text"))
    return rows[-height:] or [("nothing yet", "dim")]
