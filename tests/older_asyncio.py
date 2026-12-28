"""`asyncio` as Python 3.10 has it, for collab alone.

Three tests hold that collab does not use `asyncio.timeout`, which came with 3.11. They took it off the module itself,
and with it from everybody in the process: uvicorn uses it, from 0.55 on, when it stops, and the tests failed on
3.11 and later over somebody else's code while collab's was in order.
"""
from __future__ import annotations

import asyncio
import sys

#: What came with 3.11 and collab must not use.
NEWER = ("timeout", "timeout_at", "TaskGroup", "Runner", "Barrier")


class _Older:
    """The real module, whatever a test puts in it later too, but for what is newer."""

    def __getattr__(self, name):
        if name in NEWER:
            raise AttributeError(f"module 'asyncio' has no attribute {name!r} on Python 3.10")
        return getattr(asyncio, name)


def for_collab_alone(monkeypatch) -> list[str]:
    """Every module of collab that is loaded sees the older one; the names of those that do."""
    changed = [name for name, module in sorted(sys.modules.items())
               if name.partition(".")[0] == "collab" and vars(module).get("asyncio") is asyncio]
    for name in changed:
        monkeypatch.setattr(sys.modules[name], "asyncio", _Older())
    return changed
