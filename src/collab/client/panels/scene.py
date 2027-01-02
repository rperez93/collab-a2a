"""SCENE: the chosen scene, drawn from hub events this viewer may see (`dashboard_scene`; `collab scene use`).

A built-in, or one from a file of the person's own (``scene_files``), which is
drawn in ASCII. A file that is not good any more leaves the team map, with why.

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
                                  "sent", env.words()[:40], seq=env.seq, audience=audience,
                                  started=0))
        elif env.kind == KIND_TASK:
            body = env.body or {}
            column = {"submitted": "open", "working": "claimed", "completed": "done"}.get(
                short_state(body.get("state", "")), "open")
            out.append(SceneEvent("task_move", str(body.get("id", "?")), column, "accepted",
                                  str(body.get("id", "?")), seq=env.seq))
    return out


def render(ctx: Context, width: int, height: int) -> list[Line]:
    import os

    from .. import scene_files
    from ..scenes import BUILTINS, SceneError, builtin, render as draw
    if ctx.over and ctx.over.get("preview"):                # `:preview NAME`, over the panels: the command's own frame
        from ...scene_cli import previewed
        try:
            return [(text, "text") for text in previewed(ctx.over["preview"], max(width, 1))][:height]
        except SceneError as exc:
            return [(f"{ctx.over['preview']}: {exc}", "bad")]
    name, why = scene_files.chosen(), ""
    try:
        scene = scene_files.load(name)
    except SceneError as exc:
        scene, why = builtin("team-map"), f"{name}: {exc}"
    shown = visible(ctx)
    revision = (shown[-1].seq if shown else None, len(shown))
    key = (revision, ctx.tick, width, height, ctx.reduced_motion, ctx.me_id, scene, why)
    cached = ctx.scene_cache.get("frame")
    if ctx.scene_cache.get("key") != key or cached is None:
        viewer = ctx.me_id or ctx.me_name
        cached = draw(scene, scene_events(ctx), width, max(height - 1, 1), viewer=viewer, tick=ctx.tick,
                      reduced=ctx.reduced_motion, monochrome="NO_COLOR" in os.environ,
                      ascii_only=not why and name not in BUILTINS)
        ctx.scene_cache.update(key=key, frame=cached)
    lines = [(text, tone) for text, tone in zip(cached.lines, cached.tones or ("text",) * len(cached.lines))]
    return lines[:max(height - 1, 0)] + [(why, "warn") if why else (cached.text, "dim")]
