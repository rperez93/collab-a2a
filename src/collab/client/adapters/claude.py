"""Claude Code in a pane: pinned as any agent in one, and the one CLI that is given a goal as its own `/goal`.

BY THE PROGRAM'S NAME IN THE PANE, `claude`. One that runs under another name (`node`) is a pane like any other and gets the
goal as a line. How `/goal` is given, and when it is not, is `native_goal`'s, which has the measurements.

ITS SESSION'S ID IS NO ADDRESS. A listen stream proves no thread, and to resume a session that is still open does not reach
it: another process answers and the open one is never told (measured, docs/orchestration-protocol.md). So the pane it is.
"""
from __future__ import annotations

from .generic import Pane


class Claude(Pane):
    own_goal = True


PANE = Claude()

__all__ = ["PANE", "Claude"]
