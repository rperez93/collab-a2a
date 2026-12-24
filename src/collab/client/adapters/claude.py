"""Claude Code in a pane: pinned as any agent in one, and the one CLI that is given a goal as its own `/goal`.

BY THE PROGRAM'S NAME IN THE PANE, `claude`. One that runs under another name (`node`) is a pane like any other and gets the
goal as a line. How `/goal` is given, and when it is not, is `native_goal`'s, which has the measurements.

ITS OWN SESSION IS NOT ADDRESSED. A listen stream proves no thread, and what `--resume` does to a conversation that is open
was not measured, so the pane it is.
"""
from __future__ import annotations

from .generic import Pane


class Claude(Pane):
    own_goal = True


PANE = Claude()

__all__ = ["PANE", "Claude"]
