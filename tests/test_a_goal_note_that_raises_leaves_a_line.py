"""The listener notes each goal event on a task that nobody waits for, and the next one passes its fault over on purpose. What it ended in was
said only by asyncio, «Task exception was never retrieved», on another logger and whenever the task happened to be collected."""
from __future__ import annotations

import asyncio
import gc
import logging

import pytest

from collab.client import daemon as d
from collab.protocol import KIND_OP, Envelope


@pytest.mark.parametrize("raises", [True, False])
def test_a_note_that_raises_is_a_line_in_the_listeners_log(monkeypatch, caplog, raises):
    noted, crashes = [], []

    def note(self, env, outcome=None):
        noted.append(env.seq)
        if raises and env.seq == 1:
            raise RuntimeError("secret words of somebody's")
    monkeypatch.setattr(d.Daemon, "_note_goal_once", note)
    monkeypatch.setattr(d, "_log_crash", lambda where, exc: crashes.append((where, type(exc))))
    daemon = d.Daemon.__new__(d.Daemon)

    async def life():
        for seq in (1, 2):
            daemon._note_goal(Envelope(seq=seq, kind=KIND_OP, sender="hal", body={"op": {"kind": "goal.set", "body": {}}}))
        await asyncio.wait(list(daemon._goal_notes))
        await asyncio.sleep(0)
        daemon._goal_tail = None
        gc.collect()

    with caplog.at_level(logging.DEBUG):
        asyncio.run(life())
        gc.collect()
    lines = [r.getMessage() for r in caplog.records if r.name == "collab.client.daemon"]
    assert noted == [1, 2], "the one after it is noted all the same"
    assert lines == (["a goal event could not be noted (RuntimeError)"] if raises else [])
    assert crashes == ([("noting a goal event", RuntimeError)] if raises else [])
    assert "never retrieved" not in caplog.text and "secret" not in caplog.text
