"""TIMELINE: what happened to the work, newest last – task moves, joins, files.

Chat is the conversation panel's; this is the rest, filtered by the same
privacy rule. While a question to the record is open (`?`), its rows are here
instead.
"""
from __future__ import annotations

from . import Context, Line, visible


def render(ctx: Context, width: int, height: int) -> list[Line]:
    if ctx.asked is not None:
        from ..ask_record import render as answered
        return answered(ctx.asked, ctx.asked_up, width, height)
    from ...names import label
    from ...protocol import (KIND_ACTIVITY, KIND_CHAT, KIND_EXCERPT, KIND_HELLO, KIND_OP, KIND_PRESENCE, KIND_PROJECT, excerpt_line,
                             local_clock, named_in, op_line, project_line, scrub, task_line)
    rows: list[Line] = []
    names = {p["id"]: str(p["name"]) for p in ctx.snapshot.get("participants") or []
             if isinstance(p, dict) and isinstance(p.get("id"), str) and p.get("name")}
    for env in visible(ctx):
        if env.kind in (KIND_CHAT, KIND_ACTIVITY, KIND_PRESENCE):
            continue
        when = local_clock(env.ts)
        # IN THE SAME WORDS as the transcript and `collab watch`. An operation has no text: every goal set, given on,
        # reported or verified stood here as «op», and nothing more.
        said = {"task": task_line, KIND_PROJECT: project_line, KIND_EXCERPT: excerpt_line}.get(env.kind)
        what = scrub(op_line(env.body, {**named_in(env), **names})) if env.kind == KIND_OP and isinstance(env.body, dict) else \
            scrub(said(env.body)) if said is not None and isinstance(env.body, dict) else (env.text or env.kind)
        if env.kind == KIND_HELLO:
            what = "joined"                             # and not «hello», the name of the event
        # A FILE, A COMMENT AND AN ANSWER wait on their sender's machine as a message does, and stood here as new.
        what = " ".join(filter(None, (env.mark(), what)))
        rows.append((f"{when} {label(env.sender or 'hub')} {what}", "text"))
    if ctx.over is not None and ctx.over.get("name") == "timeline":
        ctx.over["above"] = max(len(rows) - height, 0)
        rows = rows[:len(rows) - min(ctx.over["up"], ctx.over["above"])]
    return rows[-height:] or [("nothing yet", "dim")]
