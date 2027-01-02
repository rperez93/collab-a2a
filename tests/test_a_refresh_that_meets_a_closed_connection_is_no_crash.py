"""A connection that goes is no fault of the listener's: its log says so in one line, and no traceback stands there.

The figures of usage are sent beside the feed, on its client. As the feed drops the client is closed, and what had begun and not asked yet met a closed one:
httpx says that in a bare RuntimeError, which nobody took for a lost connection. Tried again a moment later it went, and the log had a crash.
"""
from __future__ import annotations

import asyncio

import httpx
import pytest

from collab.client import daemon as listener
from collab.config import SessionProfile


@pytest.fixture
def one(tmp_path, monkeypatch):
    made = listener.Daemon(SessionProfile(session_id="s_1", url="http://127.0.0.1:9", name="bob", host_name="alice", token="t", home=str(tmp_path)))
    made.crashes = []
    monkeypatch.setattr(listener, "_log_crash", lambda where, exc: made.crashes.append((where, repr(exc))))
    return made


async def _refreshed(one, name, operation):
    one._schedule_refresh(name, operation)
    await asyncio.wait_for(one._refresh_tasks[name], 30)


@pytest.mark.parametrize("which", ["the figures", "any other"])
def test_a_client_that_was_closed_a_moment_before_is_one_line_and_no_traceback(one, caplog, which):
    """NO TIMING IN IT: begun, and closed before its first step, as `run` closes it when the feed drops."""
    async def go():
        client = httpx.AsyncClient()
        operation = (lambda: one._report_stats(client)) if which == "the figures" else (lambda: client.get("http://127.0.0.1:9/"))
        one._schedule_refresh("stats-publish", operation)
        await client.aclose()
        await asyncio.wait_for(one._refresh_tasks["stats-publish"], 30)
    with caplog.at_level("INFO"):
        asyncio.run(go())
    said = [r.getMessage() for r in caplog.records if "stats-publish" in r.getMessage()]
    assert said == ["stats-publish refresh: the connection had just gone; made again on the next one"], [r.getMessage() for r in caplog.records]
    assert not [r for r in caplog.records if r.exc_info] and one.crashes == []


def test_it_is_made_again_at_the_next_beat(one):
    asked = []

    async def go():
        gone = httpx.AsyncClient()
        await gone.aclose()
        await _refreshed(one, "stats-publish", lambda: gone.get("http://127.0.0.1:9/"))

        async def again():
            asked.append(1)
        await _refreshed(one, "stats-publish", again)
    asyncio.run(go())
    assert asked == [1]


def test_a_fault_of_our_own_is_told_with_its_traceback_as_before(one, caplog):
    """Not every RuntimeError is a lost connection."""
    async def wrong():
        raise RuntimeError("dictionary changed size during iteration")
    asyncio.run(_refreshed(one, "stats-publish", wrong))
    assert [r.exc_info[0] for r in caplog.records if r.exc_info] == [RuntimeError] and len(one.crashes) == 1
