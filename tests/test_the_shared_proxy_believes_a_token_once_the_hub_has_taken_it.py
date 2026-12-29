"""Who may hold the shared proxy's connections, before a real hub, and in the real process.

A reader of the bounds showed it on 2026-12-27: 120 heads of a POST with «Authorization: x» and no body, on a proxy with 40
places, and a member had 503 for 30 seconds: any word in that header made a member of a stranger."""
from __future__ import annotations

import contextlib
import os
import re
import resource
import socket
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx
import pytest
import uvicorn

import collab
from collab import proxy, proxy_main
from collab.server import connections
from collab.server.session import update_fields
from test_a_standby_that_reads_nothing_holds_little_of_the_hub import HEADERS, V1, hub, pytestmark  # noqa: F401

PLACES = 40


class _OneRoute:
    def __init__(self, session, base):
        self.t = {session: base}

    def lookup(self, session):
        return self.t.get(session)

    def table(self):
        return self.t


@pytest.fixture()
def door(hub):  # noqa: F811
    """The proxy's own app and its own bound, with forty places, before a real hub."""
    crowd = connections.Crowd(PLACES)
    app = proxy.build_app(_OneRoute(hub.cfg.session_id, hub.cfg.local_url), primary=lambda: "")
    listener, held = socket.create_server(("127.0.0.1", 0), backlog=512), []
    server = uvicorn.Server(uvicorn.Config(proxy_main.at_the_door(app, crowd), interface="asgi3", lifespan="on", log_level="critical",
                                           proxy_headers=False, http=crowd.protocol, ws="none"))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
    thread.start()
    server.port, server.crowd, server.base = listener.getsockname()[1], crowd, f"/s/{hub.cfg.session_id}"

    def head(path, shown="", length=1000, method="POST"):
        s = socket.create_connection(("127.0.0.1", server.port), timeout=10)
        s.sendall(f"{method} {server.base}{path} HTTP/1.1\r\nHost: x\r\n{shown}Content-Length: {length}\r\n\r\n".encode())
        held.append(s)
        return s
    server.head = head
    yield server
    for s in held:
        s.close()
    server.should_exit = server.force_exit = True
    thread.join(20)


BOB = "".join(f"{k}: {v}\r\n" for k, v in {**HEADERS, "Authorization": "Bearer bob-token"}.items())


def _member(door, token="bob-token", path="/participants"):
    try:
        return httpx.get(f"http://127.0.0.1:{door.port}{door.base}{V1}{path}", timeout=10,
                         headers={**HEADERS, "Authorization": f"Bearer {token}"}).status_code
    except httpx.HTTPError as exc:
        return type(exc).__name__


@pytest.mark.parametrize("path", [f"{V1}/messages", f"{V1}/join", "/a2a"])
@pytest.mark.parametrize("shown", ["", "Authorization: x\r\n", "Authorization: Bearer nobody\r\n"], ids=["no token", "any word", "a false token"])
def test_a_word_in_the_header_makes_no_member_of_a_stranger(door, shown, path):
    for _ in range(PLACES * 3):
        door.head(path, shown)
    time.sleep(0.5)
    assert [_member(door) for _ in range(8)] == [200] * 8, "the first one too, whose token was not known here yet"


def test_a_members_open_feed_and_its_slow_upload_outlive_strangers_who_show_a_false_token(door):
    """The upload has no answer yet, and is a member's from its first byte: the hub has taken that token before."""
    assert _member(door) == 200
    feed = door.head(f"{V1}/events", BOB, 0, "GET")
    feed.settimeout(10)
    assert feed.recv(15) == b"HTTP/1.1 200 OK"
    body = b'{"text": "' + b"x" * 500 + b'", "room": "general"}'
    slow = door.head(f"{V1}/messages", BOB + "Content-Type: application/json\r\n", len(body))
    slow.sendall(body[:10])
    time.sleep(0.3)
    for _ in range(PLACES * 3):
        door.head(f"{V1}/messages", "Authorization: x\r\n")
    time.sleep(0.5)
    slow.sendall(body[10:])
    slow.settimeout(20)
    assert slow.recv(15) == b"HTTP/1.1 200 OK"
    feed.settimeout(5)
    heard, until = b"", time.monotonic() + 10
    while b"x" * 500 not in heard and time.monotonic() < until:
        heard += feed.recv(65536)
    assert b"x" * 500 in heard, "the feed is there and hears it"


def test_a_feed_that_is_the_first_a_token_was_shown_for_is_a_members_once_it_is_answered(door):
    """After the proxy was started anew every listener's first request is its feed: nobody's as it comes, and theirs as soon
    as the hub has opened it."""
    feed = door.head(f"{V1}/events", BOB, 0, "GET")
    feed.settimeout(10)
    assert feed.recv(15) == b"HTTP/1.1 200 OK"
    for _ in range(PLACES * 3):
        door.head(f"{V1}/messages", "Authorization: x\r\n")
    time.sleep(0.5)
    assert _member(door) == 200
    feed.settimeout(1)
    with contextlib.suppress(TimeoutError):
        while True:
            assert feed.recv(65536), "it was ended for a stranger"


def test_what_the_hub_gives_to_anybody_proves_no_token(door):
    """The agent card is given to whoever asks and the token beside it is not looked at. Taken for a proof, one such question
    made a member of its sender, for every request after it."""
    token = "Authorization: Bearer made up\r\n"
    s = door.head("/.well-known/agent-card.json", token, 0, "GET")
    assert s.recv(15) == b"HTTP/1.1 200 OK"
    for _ in range(PLACES * 3):
        door.head(f"{V1}/messages", token)
    time.sleep(0.5)
    assert [_member(door) for _ in range(5)] == [200] * 5


def test_no_way_that_the_hub_answers_without_a_token_proves_one_at_the_proxy(live_server):
    """TWO LISTS IN TWO FILES that must never meet: what the hub gives to anybody (`app._PUBLIC`) and what the proxy takes for
    a proof (`_PROVES`). Whoever adds a public way to the hub, under the extension's prefix above all, has to come by here:
    with it left as a proof, one question there makes a member of any stranger. By the list, and by asking the hub."""
    from collab.server.app import _PUBLIC
    assert len(_PUBLIC) >= 9
    both = [f"{before}{path}" for path in sorted(_PUBLIC) for before in ("", "/s/s_1")]
    meet = [path for path in both if proxy_main._PROVES.search(path)]
    assert not meet, f"public at the hub, and a proof at the proxy: {meet}"
    assert proxy_main._PROVES.search(f"/s/s_1{V1}/rooms") and proxy_main._PROVES.search("/s/s_1/a2a"), "else it proves nothing at all"
    # EVERY ROUTE THERE IS, with a token that is false and with none: whatever is answered with a 2xx may prove nothing.
    answered = set()
    with httpx.Client(base_url=live_server["base"], timeout=20) as client:
        for path in {getattr(route, "path", "") for route in live_server["app"].routes}:
            way = re.sub(r"{[^}]*}", "x", path) or "/"
            for method in ("GET", "POST"):
                for token in ({}, {"Authorization": "Bearer nobody"}):
                    if 200 <= client.request(method, way, headers={**HEADERS, **token}).status_code < 300:
                        answered.add(way)
    assert "/.well-known/agent-card.json" in answered and f"{V1}/health" in answered
    open_ways = sorted(way for way in answered if proxy_main._PROVES.search(way))
    assert not open_ways, open_ways


def test_a_token_that_the_hub_refuses_is_a_strangers_again(door, hub):  # noqa: F811
    assert _member(door) == 200
    r = httpx.post(f"{hub.cfg.local_url}{V1}/revoke", json={"name": "bob"}, timeout=20,
                   headers={**HEADERS, "Authorization": f"Bearer {hub.cfg.host_token}"})
    assert r.status_code == 200
    assert _member(door) == 401
    for _ in range(PLACES * 3):
        door.head(f"{V1}/messages", BOB)
    time.sleep(0.5)
    assert _member(door, hub.cfg.host_token) == 200


# --- the process that `collab host` starts ----------------------------------------------------


def _proxy(tmp_path, hub, descriptors):  # noqa: F811
    update_fields(hub.cfg.dir, tunnel="proxy")
    with socket.create_server(("127.0.0.1", 0)) as s:
        port = s.getsockname()[1]
    env = {**os.environ, "PYTHONPATH": str(Path(collab.__file__).resolve().parents[1])}
    process = subprocess.Popen([sys.executable, "-m", "collab.proxy_main", "--no-tunnel", "--port", str(port), "--idle-exit", "600"], env=env,
                               stdin=subprocess.DEVNULL, stdout=open(tmp_path / "proxy.out", "w"), stderr=subprocess.STDOUT,
                               preexec_fn=lambda: resource.setrlimit(resource.RLIMIT_NOFILE, (descriptors, descriptors)))
    url, until = f"http://127.0.0.1:{port}/s/{hub.cfg.session_id}", time.monotonic() + 30
    while True:
        with contextlib.suppress(httpx.HTTPError):
            if httpx.get(url + V1 + "/rooms", timeout=5, headers={**HEADERS, "Authorization": "Bearer bob-token"}).status_code == 200:
                return process, port, url
        assert process.poll() is None and time.monotonic() < until, (tmp_path / "proxy.out").read_text()
        time.sleep(0.1)


def _here(port):
    rows = [line.split() for line in Path("/proc/net/tcp").read_text().splitlines()[1:]]
    return len({r[2] for r in rows if r[1].endswith(f":{port:04X}") and r[3] == "01"})


def test_the_real_process_keeps_so_many_and_serves_a_member_beside_them(tmp_path, hub):  # noqa: F811
    """The bound stood in a function that every test called by itself: with it taken out of the process they all passed. With
    256 descriptors the door is 64 wide. A member's open feed is what strangers would end without it."""
    descriptors, come, most = 256, 400, 64
    process, held = None, []
    try:
        process, port, url = _proxy(tmp_path, hub, descriptors)
        feed = socket.create_connection(("127.0.0.1", port), timeout=10)
        held.append(feed)
        feed.sendall(f"GET /s/{hub.cfg.session_id}{V1}/events HTTP/1.1\r\nHost: x\r\n{BOB}\r\n".encode())
        assert feed.recv(15) == b"HTTP/1.1 200 OK"
        began = time.monotonic()

        def comes(n):
            s = socket.socket()
            held.append(s)
            s.settimeout(5)
            with contextlib.suppress(OSError):
                s.connect(("127.0.0.1", port))
        with ThreadPoolExecutor(16) as many:
            list(many.map(comes, range(come)))
        # A SECOND, in which those that have just come may still be about to ask: they are let stand, an eighth over the number.
        time.sleep(1.5)
        kept = _here(port)
        said = [httpx.get(url + V1 + "/rooms", timeout=20, headers={**HEADERS, "Authorization": "Bearer bob-token"}).status_code for _ in range(5)]
        print(f"\n{come} came in {time.monotonic() - began:.1f} s, {kept} were there, then {said}")
        assert said == [200] * 5 and most // 2 < kept <= most + most // 8 + 5
        r = httpx.post(url + V1 + "/messages", timeout=20, json={"text": "a word for the feed", "room": "general"},
                       headers={**HEADERS, "Authorization": "Bearer bob-token"})
        heard, until = b"", time.monotonic() + 10
        while b"a word for the feed" not in heard and time.monotonic() < until:
            more = feed.recv(65536)
            assert more, "a member's feed was ended for strangers"
            heard += more
        assert r.status_code == 200
        # AND NO WEBSOCKETS: an upgrade is a request like any other, and its place is given back.
        s = socket.create_connection(("127.0.0.1", port), timeout=10)
        held.append(s)
        s.sendall(b"GET /s/s_nobody/ws HTTP/1.1\r\nHost: x\r\nConnection: Upgrade\r\nUpgrade: websocket\r\nSec-WebSocket-Version: 13\r\n"
                  b"Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\n\r\n")
        assert s.recv(12) == b"HTTP/1.1 404"
    finally:
        for s in held:
            s.close()
        if process is not None:
            process.terminate()
            process.wait(30)


@pytest.mark.parametrize("door, keeps", [(448, 448), (20_000, 4_000)])
def test_the_process_is_given_the_bound_that_the_page_names(tmp_path, monkeypatch, door, keeps):
    seen, real = [], connections.Crowd
    monkeypatch.setenv("COLLAB_PEERS_DIR", str(tmp_path / "peers"))
    monkeypatch.setenv("COLLAB_CONFIG", str(tmp_path / "c.json"))
    monkeypatch.setattr(connections, "Crowd", lambda most: (seen.append(most), real(most))[1])
    monkeypatch.setattr(proxy_main, "descriptor_budget", lambda: (door, 65_536))
    with socket.create_server(("127.0.0.1", 0)) as s:
        port = s.getsockname()[1]
    assert proxy_main.main(["--no-tunnel", "--port", str(port), "--idle-exit", "0.1"]) == 0
    assert seen == [keeps]
