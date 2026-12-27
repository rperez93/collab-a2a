"""`collab proxy` in front of every session of a machine: who may hold its connections (`proxy_main.at_the_door`).

Measured 2026-12-23 on a real proxy before a real hub, in a network of its own, for 40 s with one honest member asking:

| connections that say nothing | 2.4.4 | now |
|---|---|---|
| 24,000 | all there at the end, 15 of 215 requests served, the rest 503 | none there, 188 of 188 served |
"""

from __future__ import annotations

import asyncio
import contextlib
import socket
import threading
import time

import httpx
import pytest
import uvicorn

from collab import proxy_main
from collab.server import connections

#: A way whose answer only a participant gets: by it the proxy knows a token for one that the hub has taken.
WAY = "/s/s_1/ext/collab/v1"


@pytest.fixture()
def door(monkeypatch):
    """Twenty places, before a stand-in for what the proxy forwards to: `/feed` stays open, `/slow` waits to be told."""
    monkeypatch.setattr(connections, "HEAD", 1.0)
    go, crowd, held = threading.Event(), connections.Crowd(20), []

    async def app(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"first", "more_body": True})
        while scope["path"].endswith(("/feed", "/slow")) and not go.is_set():
            await asyncio.sleep(0.01)
        await send({"type": "http.response.body", "body": b"last"})
    listener = socket.create_server(("127.0.0.1", 0), backlog=256)
    server = uvicorn.Server(uvicorn.Config(proxy_main.at_the_door(app, crowd), interface="asgi3", lifespan="off", log_level="critical",
                                           proxy_headers=False, http=crowd.protocol))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
    thread.start()
    server.port, server.go, server.crowd = listener.getsockname()[1], go, crowd

    def connect(path="", token=""):
        s = socket.create_connection(("127.0.0.1", server.port), timeout=10)
        if path:
            s.sendall(f"GET {path} HTTP/1.1\r\nHost: x\r\n{f'Authorization: Bearer {token}' if token else 'X-No: token'}\r\n\r\n".encode())
        held.append(s)
        return s
    server.connect = connect
    yield server
    go.set()
    for s in held:
        with contextlib.suppress(OSError):
            s.close()
    server.should_exit = True
    thread.join(20)


def _get(door, token=""):
    with contextlib.suppress(httpx.HTTPError):
        return httpx.get(f"http://127.0.0.1:{door.port}{WAY}/rooms", timeout=10, headers={"Authorization": f"Bearer {token}"} if token else {}).status_code


def _until_last(s):
    said = b""
    while b"last" not in said:
        said += (got := s.recv(4096))
        if not got:
            return False
    return True


def test_connections_that_say_nothing_are_let_go_and_keep_nobody_out(door):
    for _ in range(200):
        door.connect()
    assert [_get(door, "tok") for _ in range(10)] == [200] * 10
    deadline = time.monotonic() + 10
    while door.crowd.here:
        assert time.monotonic() < deadline, len(door.crowd.here)
        time.sleep(0.05)


def test_strangers_requests_end_no_members_feed_and_keep_no_member_out(door):
    feeds = [door.connect(f"{WAY}/feed", "tok") for _ in range(10)]
    time.sleep(0.3)
    for _ in range(100):
        door.connect(f"{WAY}/slow")
    time.sleep(0.3)
    assert [_get(door, "tok") for _ in range(10)] == [200] * 10
    door.go.set()
    assert all(_until_last(s) for s in feeds)


def test_where_every_place_is_a_members_the_next_is_told_so(door):
    for _ in range(20):
        door.connect(f"{WAY}/feed", "tok")
    time.sleep(0.3)
    assert _get(door, "tok") == 503
    door.go.set()
    time.sleep(0.5)
    assert _get(door, "tok") == 200


def test_the_forwarded_address_is_still_the_clients(monkeypatch):
    """As uvicorn gave it before: the hub counts tries to join by it."""
    seen = []

    async def app(scope, receive, send):
        seen.append(scope["client"][0])
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b""})

    async def ask():
        async def send(message):
            pass
        await proxy_main.at_the_door(app, connections.Crowd(5))({"type": "http", "client": ("127.0.0.1", 5), "scheme": "http", "path": "/",
                                                                 "headers": [(b"x-forwarded-for", b"203.0.113.9")]}, None, send)
    asyncio.run(ask())
    assert seen == ["203.0.113.9"]
