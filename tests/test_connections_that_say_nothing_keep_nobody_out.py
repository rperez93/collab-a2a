"""How many connections the hub keeps open, and which it lets go (`server/connections.py`, `paced.OPEN`).

Measured 2026-12-22 on a real hub: 300 connections that said nothing were all there after 30 s, 300 open feeds
were 14 MiB (48 KiB each), and each of either was a descriptor. Out of descriptors, the hub answers nobody.
"""

from __future__ import annotations

import asyncio
import contextlib
import resource
import socket
import subprocess
import threading
import time

import httpx
import pytest
import uvicorn

from collab.server import connections, paced
from test_a_member_that_reads_nothing_holds_little_of_the_hub import _ask_and_read_nothing, _send
from test_a_standby_that_reads_nothing_holds_little_of_the_hub import (FORWARDED, HEADERS, V1, Hub,  # noqa: F401
                                                                         _connections, hub, pytestmark)


@contextlib.contextmanager
def _served(most, monkeypatch, head=1.0, bind="127.0.0.1"):
    """The protocol alone before an app that answers at once, and at `/slow` when told."""
    monkeypatch.setattr(connections, "HEAD", head)
    go = threading.Event()

    crowd = connections.Crowd(most)

    async def app(scope, receive, send):
        who = dict(scope["headers"]).get(b"x-who", b"").decode()        # what authentication would say
        if not crowd.admit(connections.ends(scope), who, who == "host"):
            await send({"type": "http.response.start", "status": 503, "headers": [(b"content-length", b"0")]})
            return await send({"type": "http.response.body", "body": b""})
        if scope["path"] == "/feed":
            await send({"type": "http.response.start", "status": 200, "headers": []})
            await send({"type": "http.response.body", "body": b"first", "more_body": True})
        while scope["path"] in ("/slow", "/feed") and not go.is_set():
            await asyncio.sleep(0.01)
        if scope["path"] == "/feed":
            return await send({"type": "http.response.body", "body": b"last"})
        await send({"type": "http.response.start", "status": 200, "headers": [(b"content-length", b"2")]})
        await send({"type": "http.response.body", "body": b"ok"})
    listener = socket.create_server((bind, 0), backlog=256)
    server = uvicorn.Server(uvicorn.Config(app, interface="asgi3", lifespan="off", log_level="critical",
                                           http=crowd.protocol))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
    thread.start()
    server.go, server.port, server.crowd, held = go, listener.getsockname()[1], crowd, []

    def connect(say=b""):
        s = socket.create_connection(("127.0.0.1", server.port), timeout=10)
        held.append(s)
        with contextlib.suppress(ConnectionError):      # it may have made room already, on a busy machine
            s.sendall(say)
        return s
    server.connect = connect
    try:
        yield server
    finally:
        go.set()
        [s.close() for s in held]
        server.should_exit = True
        thread.join(20)


def test_one_port_that_comes_to_two_addresses_of_the_machine_is_two_connections(monkeypatch):
    """Review R32-1. All of 127.0.0.0/8 is this machine's: two addresses, as a hub on 0.0.0.0 has them."""
    with _served(20, monkeypatch, head=1.0, bind="0.0.0.0") as server:
        held = []
        try:
            for n in range(40):
                source = None
                for where in ("127.0.0.1", "127.0.0.2", "127.0.0.3"):
                    s = socket.socket()
                    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                    s.bind(("127.0.0.1", source or 0))
                    source = s.getsockname()[1]
                    s.connect((where, server.port))
                    s.settimeout(10)
                    held.append(s)
            assert _get(server, who="bob") == 200           # HE COMES AFTER THEM ALL: they are taken in the order they came, so all of them have been by now
            assert len(server.crowd.here) <= 20 + 20 // 8
            assert all(_ended(s) for s in held), "each of them was timed"
        finally:
            for s in held:
                s.close()


def _come_to(hub, count, seconds=5):  # noqa: F811
    """Whether the hub comes to have just so many: letting go of forty takes it 0.2 s, and more on a busy machine."""
    until = time.monotonic() + seconds
    while (seen := _connections(hub)) != count:
        assert time.monotonic() < until, f"{seen} connections and not {count}"
        time.sleep(0.1)
    return True


def _until(so, what, seconds=10):
    """Waited for by what the server has done, and not for a time: it runs on a thread of its own, and a machine may stand still for longer than any pause here."""
    until = time.monotonic() + seconds
    while not so():
        assert time.monotonic() < until, f"not within {seconds} s: {what}"
        time.sleep(0.02)


def _owners(server):
    return [line.owner for line in list(server.crowd.here.values())]


def _get(server, path="/", who=""):
    return httpx.get(f"http://127.0.0.1:{server.port}{path}", timeout=10, headers={"X-Who": who}).status_code


def _asks(path, who=""):
    return f"GET {path} HTTP/1.1\r\nHost: x\r\nX-Who: {who}\r\n\r\n".encode()


def _ended(s):
    try:
        return s.recv(1) == b""
    except ConnectionResetError:
        return True


def test_the_one_that_waited_longest_without_a_request_makes_room(monkeypatch):
    with _served(20, monkeypatch, head=60) as server:
        first = server.connect()
        time.sleep(0.1)
        for _ in range(200):                    # ten times what there is room for, many in one turn of the loop
            server.connect(b"GET / HT")
        assert _ended(first)
        assert _get(server) == 200 and len(server.crowd.here) <= 20 + 20 // 8, "looked at when one that came after all of them has been answered"
        assert [_get(server) for _ in range(30)] == [200] * 30, "and nobody is kept out by them"


def test_one_whose_request_is_being_answered_is_never_the_one(monkeypatch):
    with _served(20, monkeypatch, head=60) as server:
        slow = [server.connect(_asks("/slow", "bob")) for _ in range(10)]
        _until(lambda: _owners(server).count("bob") == 10, "it is known whose they are")
        for _ in range(100):
            server.connect()
        time.sleep(0.3)
        server.go.set()
        assert [s.recv(15) for s in slow] == [b"HTTP/1.1 200 OK"] * 10


def test_a_feed_with_nothing_to_say_is_not_ended_by_newer_strangers(monkeypatch):
    """Nor by its own silence: it is older than all of them, and quiet for longer than a head may take."""
    with _served(20, monkeypatch) as server:
        feed = server.connect(_asks("/feed", "bob"))
        while b"first" not in feed.recv(4096):
            pass
        for _ in range(3):
            for _ in range(100):
                server.connect(b"GET / HT")
            time.sleep(0.6)
        server.go.set()
        assert b"last" in feed.recv(4096)


def test_a_strangers_unfinished_request_makes_room_for_anybody(monkeypatch):
    """Review R10Q-1: it counted as busy, and as many as there is room for kept everybody out."""
    with _served(20, monkeypatch, head=60) as server:
        feed = server.connect(_asks("/feed", "bob"))
        while b"first" not in feed.recv(4096):          # until the server has read whose it is, it is nobody's
            pass
        for _ in range(200):
            server.connect(_asks("/slow"))
        assert _get(server, who="bob") == 200 and len(server.crowd.here) <= 20 + 20 // 8, "looked at when one that came after all of them has been answered"
        assert [_get(server, who="bob") for _ in range(30)] == [200] * 30 and _get(server) == 200
        server.go.set()
        assert b"last" in feed.recv(4096)


def test_a_server_whose_every_connection_is_busy_says_so(monkeypatch):
    with _served(5, monkeypatch, head=60) as server:
        for _ in range(5):
            server.connect(_asks("/slow", "bob"))
        _until(lambda: _owners(server).count("bob") == 5, "it is known whose they are")
        assert _get(server) == 503
        server.go.set()
        _until(lambda: _get(server) == 200, "they are answered, and somebody else is let in")


def test_whoever_has_most_open_makes_room_for_one_who_has_fewer_and_for_the_host(monkeypatch):
    with _served(20, monkeypatch, head=60) as server:
        many = [server.connect(_asks("/feed", who)) for who in ["ann"] * 11 + ["bob"] * 9]
        _until(lambda: sorted(_owners(server)) == ["ann"] * 11 + ["bob"] * 9, "it is known whose they are")
        assert _get(server) == 503, "a stranger ends nobody's"
        for who in ("cal", "host"):
            assert server.connect(_asks("/feed", who)).recv(15) == b"HTTP/1.1 200 OK"
        owners = [c.owner for c in server.crowd.here.values()]
        assert owners.count("ann") == 9 and owners.count("bob") == 9, "the one with most, twice"
        assert b"first" in many[0].recv(4096)
        with contextlib.suppress(ConnectionResetError):
            assert many[0].recv(4096) == b"", "its oldest"
        hosts = []
        for _ in range(19):
            hosts.append(server.connect(_asks("/feed", "host")))
            assert hosts[-1].recv(15) == b"HTTP/1.1 200 OK"
        _until(lambda: _owners(server) == ["host"] * 20, "all of them the host's")
        assert _get(server, who="ann") == 503 and _get(server, who="host") == 503, "and never the host's own"


def test_a_flood_of_silent_strangers_ends_no_members_feed_and_keeps_no_member_out(monkeypatch):
    """Not even where every place but one is a member's: what comes in this moment is nobody's yet."""
    with _served(20, monkeypatch, head=60) as server:
        feeds = [server.connect(_asks("/feed", f"m{n % 5}")) for n in range(19)]
        _until(lambda: "" not in (whose := _owners(server)) and len(whose) == 19, "it is known whose they are")
        got = []
        for _ in range(20):
            for _ in range(20):
                server.connect()
            got.append(_get(server, who="m1"))
        assert got == [200] * 20
        server.go.set()
        for feed in feeds:
            said = b""
            while b"last" not in said:
                said += feed.recv(4096) or pytest.fail("a member's feed was ended")


def test_a_request_has_its_time_to_be_said_and_an_answer_has_more(monkeypatch):
    with _served(20, monkeypatch) as server:
        began = time.monotonic()                        # BEFORE THEM: the time of each begins as it comes, and not when the server has got round to the last
        silent, begun = server.connect(), server.connect(b"GET / HTTP/1.1\r\nHost: ")
        slow = server.connect(b"GET /slow HTTP/1.1\r\nHost: x\r\n\r\n")
        again = server.connect(b"GET / HTTP/1.1\r\nHost: x\r\n\r\n")
        assert again.recv(4096).startswith(b"HTTP/1.1 200")
        again.sendall(b"GET / HTTP/1.1\r\nHo")            # the second on it is never finished
        assert _ended(silent) and _ended(begun)
        assert 0.5 < time.monotonic() - began < 5
        again.settimeout(10)
        while again.recv(4096):
            pass
        assert time.monotonic() - began < 5
        server.go.set()
        assert slow.recv(15) == b"HTTP/1.1 200 OK", "one that is being answered is not timed"


@pytest.mark.parametrize("soft, hard, asked, most", [
    (1024, 1 << 20, 4096, 1000), (256, resource.RLIM_INFINITY, 4096, 1000), (1 << 20, 1 << 20, None, 1000),
    (resource.RLIM_INFINITY, resource.RLIM_INFINITY, None, 1000), (1024, 1024, None, 256), (1024, 2048, 2000, 500)])
def test_the_limit_leaves_descriptors_over(monkeypatch, soft, hard, asked, most):
    """A connection through the hub's TLS listener is three of them. The system's own limit is asked up, never down."""
    now = [soft]

    def set_to(_, pair):
        if hard != resource.RLIM_INFINITY and pair[0] > hard:
            raise ValueError("over the hard limit")
        now[0] = pair[0]
    monkeypatch.setattr(resource, "getrlimit", lambda _: (now[0], hard))
    monkeypatch.setattr(resource, "setrlimit", set_to)
    assert connections.limit() == most and now[0] == (asked or soft)


@pytest.mark.parametrize("extra", ["", FORWARDED], ids=["direct", "through a proxy"])
def test_a_participant_has_so_many_open_and_its_newest_are_the_ones_kept(hub, extra):  # noqa: F811
    """After a broken line the old ones are dead feeds: its daemon must get in, and nobody else notices."""
    _ask_and_read_nothing(hub, paced.OPEN + 40, path="/events", extra=extra)
    time.sleep(2)
    assert _come_to(hub, paced.OPEN)
    hub.sockets[0].settimeout(5)
    with contextlib.suppress(ConnectionResetError):
        while hub.sockets[0].recv(65536):
            pass                                          # the oldest was ended, and does not merely say nothing
    for _ in range(paced.OPEN + 40):                      # uploads that never arrive are requests like any other
        _send(hub, "/messages", "application/json", 1000, b"{")
    time.sleep(2)
    assert _come_to(hub, paced.OPEN)
    assert hub.ask("GET", "/rooms").status_code == 200
    assert hub.ask("GET", "/rooms", token=hub.cfg.host_token).status_code == 200


@pytest.fixture()
def small(tmp_path, monkeypatch):
    """A real hub with 1,024 descriptors and no more: it keeps 256 connections."""
    spawn = subprocess.Popen
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: spawn(
        *a, preexec_fn=lambda: resource.setrlimit(resource.RLIMIT_NOFILE, (1024, 1024)), **k))
    for name in ("COLLAB_HOME", "COLLAB_PEERS_DIR"):
        monkeypatch.setenv(name, str(tmp_path / name))
    monkeypatch.setenv("COLLAB_CONFIG", str(tmp_path / "config.json"))
    h = Hub(tmp_path)
    yield h
    h.close()


@pytest.mark.parametrize("path, kind", [("/a2a", "application/json"), (f"{V1}/files", "multipart/form-data; boundary=b"),
                                        (f"{V1}/files/by-id", "multipart/form-data; boundary=b"),
                                        ("/rest/message:stream", "application/json"), (f"{V1}/join", "application/json")])
def test_strangers_with_unfinished_requests_keep_nobody_out(small, path, kind):
    """Review R10Q-1, run: 261 of them, and bob and the host had 503 for as long as they stayed. All but `/join`
    are answered 401 now before their body is looked at (`app.TokenGate`); the time for a body is held below."""
    head = "".join(f"{k}: {v}\r\n" for k, v in {**HEADERS, "Host": "x", "Content-Type": kind, "Content-Length": 5000}.items())
    for _ in range(300):
        s = socket.create_connection(("127.0.0.1", small.cfg.port), timeout=10)
        s.sendall(f"POST {path} HTTP/1.1\r\n{head}\r\n{{".encode())
        small.sockets.append(s)
    for token in ("bob-token", small.cfg.host_token):
        began = time.monotonic()
        assert small.ask("GET", "/rooms", token=token).status_code == 200 and time.monotonic() - began < 5
    until = time.monotonic() + paced.STRANGER + 15
    while _connections(small):
        assert time.monotonic() < until, f"{_connections(small)} still there: a stranger's request has a time to arrive"
        time.sleep(0.5)


@pytest.mark.parametrize("who, path, asked", [("", "/openapi.json", 300), ("Bearer bob-token", f"{V1}/snapshot", 300),
                                              ("Bearer nobody", f"{V1}/rooms", 60_000)],
                         ids=["a stranger", "a participant", "a wrong token, answered before the pacing"])
def test_small_answers_nobody_reads_end_too(hub, who, path, asked):  # noqa: F811
    """Review R10Q-3, run: asked for many times on one connection, 5 of 5 were there after a minute."""
    head = "".join(f"{k}: {v}\r\n" for k, v in {**HEADERS, "Host": "x", **({"Authorization": who} if who else {})}.items())
    for _ in range(5):
        s = socket.socket()
        s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
        s.connect(("127.0.0.1", hub.cfg.port))
        s.settimeout(3)
        with contextlib.suppress(OSError):              # the hub stops taking them, too
            s.sendall(f"GET {path} HTTP/1.1\r\n{head}\r\n".encode() * asked)
        hub.sockets.append(s)
    time.sleep(1)
    assert _come_to(hub, 5)
    until = time.monotonic() + paced.STALLED + 15
    while _connections(hub):
        assert time.monotonic() < until, f"{_connections(hub)} of 5 are still there"
        time.sleep(0.5)


def test_a_strangers_body_has_a_time_on_a_route_that_waits_for_it(monkeypatch):
    """In the layer itself, for the next public route with a body: `/join` keeps a time of its own."""
    monkeypatch.setattr(paced, "STRANGER", 0.2)
    said, seen = [], []

    async def app(scope, receive, send):
        while (message := await receive())["type"] == "http.request" and message.get("more_body"):
            pass
        seen.append(message["type"])
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"late"})

    async def ask(**scope):
        first = [{"type": "http.request", "body": b"{", "more_body": True}]

        async def receive():
            if first:
                return first.pop()
            await asyncio.sleep(1)
            return {"type": "http.request", "body": b"}", "more_body": False}

        async def send(message):
            said.append(message.get("status"))
        await paced.PacedAnswers(app)({"type": "http", "method": "POST", "headers": [(b"transfer-encoding", b"chunked")], **scope}, receive, send)
    asyncio.run(ask())
    assert (said, seen) == ([408, None], ["http.disconnect"]), "one answer, and the route is told that nobody is there"
    said.clear()
    asyncio.run(ask(user=type("Member", (), {"id": "p_1"})()))
    assert said == [200, None], "a participant's may be as slow as its line"


def test_the_host_can_remove_those_who_took_every_connection(small):
    """Review R10Q-2, run: four participants with 64 feeds each, and the host had 503 for this too."""
    from collab.server.store import Store
    store = Store(small.cfg.db_path)
    names = [f"m{n}" for n in range(4)]
    for name in names:
        store.add_participant(name, f"{name}-token", meta={"orchestration": 1})
    store.close()
    for name in names:
        _ask_and_read_nothing(small, paced.OPEN, path="/events", said=f"Bearer {name}-token")
    time.sleep(2)
    assert _connections(small) >= 250
    assert small.ask("GET", "/rooms").status_code == 200, "somebody with fewer open"
    for name in names:
        r = httpx.post(f"{small.cfg.local_url}{V1}/revoke", json={"name": name}, timeout=20,
                       headers={**HEADERS, "Authorization": f"Bearer {small.cfg.host_token}"})
        assert r.status_code == 200, r.text
    until = time.monotonic() + 30                       # they are gone in 5 s; with the machine at a load of 30 it took a little over 10
    while _connections(small):
        assert time.monotonic() < until
        time.sleep(0.2)


def test_a_real_hub_lets_go_of_whoever_says_nothing(hub):  # noqa: F811
    """And of a join whose body does not come: nobody the hub knows, ten a minute from one address."""
    for _ in range(200):
        hub.sockets.append(socket.create_connection(("127.0.0.1", hub.cfg.port)))
    s = socket.create_connection(("127.0.0.1", hub.cfg.port), timeout=connections.HEAD + 10)
    head = "".join(f"{k}: {v}\r\n" for k, v in {**HEADERS, "Host": "x", "Content-Length": 1000,
                                               "Content-Type": "application/json"}.items())
    s.sendall(f"POST {V1}/join HTTP/1.1\r\n{head}\r\n{{".encode())
    hub.sockets.append(s)
    assert _come_to(hub, 201) and hub.ask("GET", "/rooms").status_code == 200
    assert s.recv(12) == b"HTTP/1.1 408"
    until = time.monotonic() + connections.HEAD + 5
    while _connections(hub):
        assert time.monotonic() < until
        time.sleep(0.5)


def test_an_upgrade_that_is_refused_leaves_no_place_taken(hub):  # noqa: F811
    """Review R32-5: 10,000 of them by a stranger left the hub full with nobody there, and 19 MiB larger."""
    for _ in range(30):
        s = socket.create_connection(("127.0.0.1", hub.cfg.port), timeout=10)
        s.sendall(b"GET /ws HTTP/1.1\r\nHost: x\r\nConnection: Upgrade\r\nUpgrade: websocket\r\nSec-WebSocket-Version: 13\r\n"
                  b"Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\n\r\n")
        assert s.recv(12) == b"HTTP/1.1 401", "a request like any other, whose place is given back; an upgrade had 403"
        hub.sockets.append(s)
