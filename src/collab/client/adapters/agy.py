"""The Antigravity CLI in a pane. NOT MEASURED: IT BINDS AS GENERIC, and nothing here is claimed of it beyond that.

It has a conversation id of its own (`ANTIGRAVITY_CONVERSATION_ID`). Whether a line can be sent to a conversation by that id,
and what `/goal` is in it, is found out by real runs, and none was made. Until then its id addresses
nothing (`adapters.read` says so of `--to agy`), and a goal is a line in its pane, pinned by the process like every other.
"""
from __future__ import annotations

from .generic import Pane

STANDS = "not measured: binds as generic"


class Agy(Pane):
    pass


PANE = Agy()

__all__ = ["PANE", "STANDS", "Agy"]
