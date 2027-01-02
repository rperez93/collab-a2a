"""Under Python 3.10 and 3.11 a cancel that comes in the turn in which an `asyncio.wait_for` is over is dropped (`collab.ended`). The TLS entrance kept the place of a
connection that the hub had closed, and a hub that was to stop waited for its alarms (2026-12-28). `deaf` makes that turn last, on every Python."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from collab.ended import cancelled
from collab.server import approval_alarms, local_tls

LASTS = 0.05


@pytest.fixture
def deaf(monkeypatch):
    """`asyncio.wait_for` as it was, with the turn in which it does not hear a cancel drawn out to `LASTS` seconds; how many it did not hear."""
    whole, unheard = asyncio.wait_for, []

    async def wait_for(awaitable, timeout):
        found = await whole(awaitable, timeout)
        try:
            await asyncio.sleep(LASTS)
        except asyncio.CancelledError:
            unheard.append(1)
        return found
    monkeypatch.setattr(asyncio, "wait_for", wait_for)
    return unheard


async def _ends(what, seconds=2.0):
    """Does it end by itself? Whatever it is, it is ended here."""
    task = asyncio.ensure_future(what)
    done, _ = await asyncio.wait({task}, timeout=seconds)
    while not task.done():
        task.cancel()
        await asyncio.wait({task}, timeout=0.2)
    return bool(done)


async def test_one_that_does_not_hear_it_is_told_again_and_what_it_ended_with_is_kept():
    heard = []

    async def deaf_at_first():
        while True:
            try:
                await asyncio.sleep(60)
            except asyncio.CancelledError:
                heard.append(1)
                if len(heard) == 3:
                    raise

    async def fails():
        raise ValueError("its own")
    one, two = asyncio.create_task(deaf_at_first()), asyncio.create_task(fails())
    await asyncio.sleep(0)
    assert await _ends(cancelled(one, two))
    assert one.cancelled() and len(heard) == 3 and str(two.exception()) == "its own"
    assert await _ends(cancelled(one, two)) and await _ends(cancelled())


class End:
    """The writing end of a connection."""
    transport = SimpleNamespace(abort=lambda: None)

    def __init__(self, name, closed, drained=lambda: None):
        self.name, self.closed, self.drained = name, closed, drained

    def write(self, piece):
        assert piece == b"the last piece"

    async def drain(self):
        self.drained()

    def close(self):
        self.closed.append(self.name)

    async def wait_closed(self):
        pass


async def test_the_entrance_lets_go_of_a_connection_that_the_hub_has_closed(deaf, monkeypatch):
    """Closed as the last piece from the client went through; the client says nothing after it."""
    client, hub, closed = asyncio.StreamReader(), asyncio.StreamReader(), []

    async def connected(*args, **how):
        return hub, End("hub", closed, hub.feed_eof)
    monkeypatch.setattr(asyncio, "open_connection", connected)
    client.feed_data(b"the last piece")
    entrance = SimpleNamespace(target_host="", target_port=0, _closing=False)
    assert await _ends(local_tls.LocalTLS._forward(entrance, client, End("client", closed))), "it waits for the client's next piece"
    assert deaf and sorted(closed) == ["client", "hub"]


async def test_an_entrance_closes_as_a_connection_to_its_hub_comes_through(deaf, monkeypatch):
    """The one that came through was forwarded all the same, and the entrance waited for its end."""
    closed, came = [], asyncio.Event()

    async def connected(*args, **how):
        came.set()
        return asyncio.StreamReader(), End("hub", closed)
    monkeypatch.setattr(asyncio, "open_connection", connected)
    entrance = local_tls.LocalTLS("http://127.0.0.1:1", "127.0.0.1", None)
    forwards = asyncio.create_task(entrance._forward(asyncio.StreamReader(), End("client", closed)))
    entrance.tasks.add(forwards)
    await came.wait()
    await asyncio.sleep(LASTS / 5)
    assert await _ends(entrance.close()), "it waits for a connection that it has just let in"
    assert deaf and forwards.done() and sorted(closed) == ["client", "hub"] and not entrance.tasks


async def test_a_hub_stops_as_an_alarm_is_told(deaf, monkeypatch):
    hooks, drained = {}, []
    app = SimpleNamespace(state=SimpleNamespace(), router=SimpleNamespace(add_event_handler=hooks.__setitem__))

    async def drain(*args, **how):
        drained.append(1)
    monkeypatch.setattr(approval_alarms, "drain", drain)
    monkeypatch.setattr(approval_alarms, "RETRY_SECONDS", 60)
    wake = approval_alarms.install(app, None, None)
    await hooks["startup"]()
    while not drained:
        await asyncio.sleep(0)
    await asyncio.sleep(LASTS / 5)
    wake.set()
    await asyncio.sleep(LASTS / 5)
    try:
        assert await _ends(hooks["shutdown"]()), "it waits for its alarms"
        assert deaf and app.state.approval_alarm_task.cancelled()
    finally:
        while not app.state.approval_alarm_task.done():
            app.state.approval_alarm_task.cancel()
            await asyncio.sleep(LASTS)
