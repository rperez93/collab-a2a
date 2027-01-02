"""To end a task of ours, and to know that it has ended.

ONE CANCEL MAY BE DROPPED. Before Python 3.12 `asyncio.wait_for` answers a cancel that comes in the turn in which its own wait is over with the result of that wait
(3.10.14, `asyncio/tasks.py`: `except CancelledError: if fut.done(): return fut.result()`). The task has not heard it, and goes on. Whoever cancelled it once and then
waited for its end waited for as long as it liked: a connection that the hub had closed kept its place at the TLS entrance, and a hub that was to stop did not.
"""
from __future__ import annotations

import asyncio


#: Seconds after which a task that has not ended is told once more.
AGAIN = 0.1


async def cancelled(*tasks: asyncio.Task) -> None:
    """Cancel these until each has ended. What one of them ended with is still there to be asked for.

    NOT FOR ONE THAT TAKES TIME TO PUT ITS THINGS AWAY, as a turn of a model does that ends its program first: the second cancel would end that."""
    while going := {task for task in tasks if not task.done()}:
        for task in going:
            task.cancel()
        await asyncio.wait(going, timeout=AGAIN)
