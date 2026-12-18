"""SCENE: the built-in team map, drawn from hub events this viewer may see.

Events map to ``scenes.SceneEvent``: a chat is a message from its sender to
its recipient (or the room), its audience the two parties of a direct
message; a task event is a task move into its column. The scene's own rule –
an event whose audience excludes the viewer is never drawn – is the second
wall behind ``private_to_others``. The frame number comes from the viewer's
existing 4 Hz loop (``Context.tick``); the frame is cached by (events
revision, tick, width, height), so an idle dashboard renders nothing new.
"""
from __future__ import annotations

from . import Context, Line, visible

#: The most recent events a scene draws from. A map holds a handful of edges.
RECENT = 12


def scene_events(ctx: Context) -> list:
    from ..scenes import SceneEvent
    from ...protocol import KIND_CHAT, KIND_TASK, short_state
    out = []
    for env in visible(ctx)[-RECENT:]:
        if env.kind == KIND_CHAT:
            direct = bool(env.to or env.to_id)
            audience = (tuple(x for x in (env.sender_id, env.to_id, env.sender, env.to) if x)
                        if direct else None)
            out.append(SceneEvent("message", env.sender or "?", (env.to or "room") if direct else "room",
                                  "sent", (env.text or "")[:40], seq=env.seq, audience=audience,
                                  started=0))
        elif env.kind == KIND_TASK:
            body = env.body or {}
            column = {"submitted": "open", "working": "claimed", "completed": "done"}.get(
                short_state(body.get("state", "")), "open")
            out.append(SceneEvent("task_move", str(body.get("id", "?")), column, "accepted",
                                  str(body.get("id", "?")), seq=env.seq))
    return out


def render(ctx: Context, width: int, height: int) -> list[Line]:
    from ..scenes import builtin, render as draw
    shown = visible(ctx)
    revision = (shown[-1].seq if shown else None, len(shown))
    key = (revision, ctx.tick, width, height, ctx.reduced_motion, ctx.me_id)
    cached = ctx.scene_cache.get("frame")
    if ctx.scene_cache.get("key") != key or cached is None:
        viewer = ctx.me_id or ctx.me_name
        cached = draw(builtin("team-map"), scene_events(ctx), width, max(height - 1, 1),
                      viewer=viewer, tick=ctx.tick, reduced=ctx.reduced_motion)
        ctx.scene_cache.update(key=key, frame=cached)
    lines = [(text, tone) for text, tone in zip(cached.lines, cached.tones or ("text",) * len(cached.lines))]
    return lines[:max(height - 1, 0)] + [(cached.text, "dim")]
