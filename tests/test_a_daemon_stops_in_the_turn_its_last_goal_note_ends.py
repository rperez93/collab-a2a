"""A daemon could hang for good as it stopped: `_goal_notes_drained` waited for a set that a callback empties,
and never gave the loop the turn in which the callback runs.

EACH CASE RUNS IN A PROCESS OF ITS OWN WITH A DEADLINE. In this one a failure would be a suite that never ends,
which is how it was met.
"""
from __future__ import annotations

import subprocess
import sys

import pytest

SETUP = """
import asyncio, time
from collab.client.daemon import Daemon

class D(Daemon):
    GOAL_DRAIN_SECONDS = 0.5

daemon = D.__new__(D)
daemon._goal_notes = None
"""

#: The stop goes on in the same turn of the loop as the note ends.
SAME_TURN = SETUP + """
async def main():
    gate = asyncio.get_running_loop().create_future()
    async def note(): await gate
    async def stop():
        await gate
        await daemon._finish_goal_notes()
    daemon._keep_goal_task(asyncio.create_task(note()))
    stopping = asyncio.create_task(stop())
    await asyncio.sleep(0.01)
    gate.set_result(None)
    await stopping
    print("stopped", len(daemon._goal_notes))
asyncio.run(main())
"""

#: Every note that ends has put another, ended already, in its place: only the deadline can end this one.
NEVER_EMPTY = SETUP + """
class Refilled(set):
    def difference_update(self, over):
        super().difference_update(over)
        self.add(ended)

async def main():
    global ended
    ended = asyncio.get_running_loop().create_future()
    ended.set_result(None)
    daemon._goal_notes = Refilled({ended})
    began = time.monotonic()
    await daemon._finish_goal_notes()
    print("stopped", 0.4 < time.monotonic() - began < 3)
asyncio.run(main())
"""

#: What is in flight is still waited for, and what does not end is not waited for past the deadline.
IN_FLIGHT = SETUP + """
async def main():
    told = []
    async def note():
        await asyncio.sleep(0.1); told.append("noted")
    async def stuck(): await asyncio.sleep(60)
    daemon._keep_goal_task(asyncio.create_task(note()))
    daemon._keep_goal_task(asyncio.create_task(stuck()))
    began = time.monotonic()
    await daemon._finish_goal_notes()
    print("stopped", told, time.monotonic() - began < 3)
asyncio.run(main())
"""


@pytest.mark.parametrize("script, said", [
    (SAME_TURN, "stopped 0"), (NEVER_EMPTY, "stopped True"), (IN_FLIGHT, "stopped ['noted'] True")],
    ids=["in the turn the note ends", "with notes that never run out", "with a note in flight and one stuck"])
def test_the_stop_ends(script, said):
    try:
        done = subprocess.run([sys.executable, "-c", script], capture_output=True, text=True, timeout=20)
    except subprocess.TimeoutExpired:
        pytest.fail("the stop never ended", pytrace=False)
    assert done.returncode == 0 and done.stdout.strip() == said, done.stdout + done.stderr[-1500:]
