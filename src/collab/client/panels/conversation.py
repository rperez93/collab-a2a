"""CONVERSATION: the viewer's own conversation rows, the newest that fit.

The rows come from the viewer (``Context.conversation``), which already
builds and caches them for the two-pane view; this panel only frames them.
"""
from __future__ import annotations

from . import Context, Line


def render(ctx: Context, width: int, height: int) -> list[Line]:
    if ctx.conversation is None:
        return [("no conversation loaded", "dim")]
    lines = ctx.conversation(width, height)
    return lines[-height:] if lines else [("nothing said yet", "dim")]
