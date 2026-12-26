"""M5.5: «the hub's public address changed» makes a listener read the roster at once, and is believed for nothing
else. An event is a peer's word as far as a listener can tell; the address it goes by is the one its own hub gives
it in an answer to its own token."""
from __future__ import annotations

import asyncio
import logging
import time

import httpx
import pytest

from collab import routes
from collab.client import daemon as d
from collab.protocol import KIND_SYSTEM, Envelope
from whole_daemon import World, until

NAMED = "https://attacker.example/s/x"


@pytest.fixture
def world(live_server, tmp_path, monkeypatch):
    monkeypatch.setattr(d, "STATUS_HEARTBEAT", 0.2)
    made = World(live_server, tmp_path / "cal")
    made.host = live_server["host_token"]
    from collab import runtime_settings
    monkeypatch.setattr(runtime_settings, "get", lambda name, *a, _get=runtime_settings.get, **k: (
        3600 if name == "participant_refresh_interval" else _get(name, *a, **k)))
    return made


def test_the_event_makes_it_look_and_the_hubs_answer_is_what_it_goes_by(world, monkeypatch, caplog):
    """The roster is polled once an hour here, so what is seen in seconds was seen for the event."""
    asked, get = [], httpx.AsyncClient.request

    async def request(self, method, url, **kw):
        asked.append((time.monotonic(), str(url)))
        return await get(self, method, url, **kw)
    monkeypatch.setattr(httpx.AsyncClient, "request", request)
    caplog.set_level(logging.DEBUG)

    def meanwhile(daemon):
        until(lambda: routes.load(daemon.profile), "its routes")
        time.sleep(1.5)                                  # the arrival's own reads are over
        before, url = routes.load(daemon.profile), daemon.profile.url
        at = time.monotonic()
        env = Envelope(kind=KIND_SYSTEM, sender="collab", room="lobby", text=f"the hub's public address changed to {NAMED}",
                       body={"event": "url-changed", "url": NAMED})
        hub = world.live["app"].state.hub
        asyncio.run_coroutine_threadsafe(hub.publish(env), hub_loop(world)).result(10)
        until(lambda: any(t > at and u.endswith("/participants") for t, u in asked), "the roster read again", 3)
        time.sleep(0.5)
        assert routes.load(daemon.profile) == before and daemon.profile.url == url
    world.run(meanwhile)
    assert not [u for _, u in asked if "attacker" in u]
    # The hub is in this process too, and its server logs every event it sends.
    assert not [r for r in caplog.records if r.name.startswith("collab") and "attacker" in r.getMessage()]


def hub_loop(world):
    """The loop the live hub's feeds wait on."""
    subs = [s for group in world.live["app"].state.hub._subs.values() for s in group]
    return subs[0].queue._loop


def test_the_address_the_hub_itself_answers_with_is_kept_for_when_the_feed_drops(world, monkeypatch):
    """The other half: its own answer, to its own token, is believed at once, and is there for the next reconnect."""
    get, answers = httpx.AsyncClient.get, {"to": ""}
    moved = "https://moved.example/s/x"

    async def with_the_new_address(self, url, **kw):
        response = await get(self, url, **kw)
        if answers["to"] and str(url).endswith("/participants") and response.status_code == 200:
            body = response.json()
            body["routes"]["public_url"] = answers["to"]
            response = httpx.Response(200, json=body, request=response.request)
        return response
    monkeypatch.setattr(httpx.AsyncClient, "get", with_the_new_address)

    def meanwhile(daemon):
        until(lambda: routes.load(daemon.profile), "its routes")
        time.sleep(1.0)
        answers["to"] = moved
        daemon._snapshot_etag = None
        env = Envelope(kind=KIND_SYSTEM, sender="collab", room="lobby", text="the hub's public address changed",
                       body={"event": "url-changed", "url": NAMED})
        asyncio.run_coroutine_threadsafe(world.live["app"].state.hub.publish(env), hub_loop(world)).result(10)
        until(lambda: routes.load(daemon.profile)["public_url"] == moved, "the hub's own address, kept", 5)
        assert daemon.state == "live", "and the feed that works is not dropped for it"
    world.run(meanwhile)
