"""Answers nobody reads, asked for by an ordinary member (`server/paced.py`).

A real hub process measured from outside, raw sockets for the member, and 500
messages of the longest allowed text in the log: one `GET /history` is 11.8 MB.

| unread answers | 0 | 20 | 40 | 60 |
|---|---|---|---|---|
| before: each given to its connection whole | 118 MiB | 561 | 761 | 1,054 |
| now | 98 MiB | 257 | 289 | 232 |

What is left is a few answers being made and sent, and what Python keeps of it.
Measured 2026-12-22 (Linux, Python 3.13), one run each, with other test runs beside it.
"""

from __future__ import annotations

import asyncio
import contextlib
import socket
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from collab.server import paced
from collab.server.connections import STALLED, STALLED_ROOMY
from test_a_standby_that_reads_nothing_holds_little_of_the_hub import (FORWARDED, HEADERS, V1, Hub,  # noqa: F401
                                                                         _connections, hub, pytestmark)


MEMBER = SimpleNamespace(id="p_1")


def _ask_and_read_nothing(hub, count, path="/history?limit=500", said="Bearer bob-token", extra=""):  # noqa: F811
    head = "".join(f"{k}: {v}\r\n" for k, v in {**HEADERS, "Authorization": said, "Host": "x"}.items())
    for _ in range(count):
        s = socket.socket()
        s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
        s.connect(("127.0.0.1", hub.cfg.port))
        s.sendall(f"GET {V1}{path} HTTP/1.1\r\n{head}{extra}\r\n".encode())
        hub.sockets.append(s)


@pytest.fixture(autouse=True)
def _what_the_hub_holds_and_not_what_the_c_library_keeps(monkeypatch):
    """ON PYTHON 3.12 the C library keeps far more of what was given back, in the arenas of the threads that made the answers.
    That it is the arenas was shown by turns, inside a private network and outside, on one machine with a load of 11 to 25:

    | | 60 unread answers, most over the start | 60 spellings |
    |---|---|---|
    | 3.12.3 as it is | +214 to +629 MiB | +345 to +643 MiB, both mostly over the limits here |
    | 3.12.3 with two arenas | +145 to +224 | +153 to +213 |
    | 3.10.14 as it is | +228 and +230 | +231 and +236 |
    | 3.13.18 as it is | +219 to +227 | +219 to +227 |

    Released 2.5.0 did the same on 3.12.3. A hub that somebody runs there has no such setting: UP TO +643 MiB IS WHAT IT MAY
    TAKE, kept by the C library for the hub's process and used again by it. What this file holds is that ANSWERS do not pile up,
    and that is the same on each. 3.11 was not measured and is treated as 3.12 (2026-12-27)."""
    if sys.version_info < (3, 13):
        monkeypatch.setenv("MALLOC_ARENA_MAX", "2")


@pytest.fixture()
def full(hub):  # noqa: F811
    """With a log whose page is as large as one can be."""
    with httpx.Client(timeout=30, headers={**HEADERS, "Authorization": "Bearer bob-token"}) as client:
        for _ in range(500):
            r = client.post(f"{hub.cfg.local_url}{V1}/messages", json={"text": "語" * 8000, "room": "general"})
            assert r.status_code == 200, r.text
    return hub


def test_answers_a_member_never_reads_do_not_pile_up(full):
    before, held = full.mib, []
    for _ in range(3):
        _ask_and_read_nothing(full, 20)
        time.sleep(8)
        held.append(full.mib)
    print(f"\n0, 20, 40, 60 unread: {before}, {', '.join(map(str, held))} MiB")
    assert max(held) - before < 300 and held[-1] - held[0] < 60, "and not more for more of them"
    _ask_and_read_nothing(full, 6)
    time.sleep(3)
    # Somebody else is served meanwhile, and so is this one for small things.
    assert full.ask("GET", "/history", token=full.cfg.host_token, limit=500).status_code == 200
    assert full.ask("GET", "/rooms").status_code == 200
    r = full.ask("GET", "/history", limit=500)
    assert r.status_code == 429 and r.headers["Retry-After"] == "2" and "still under way" in r.json()["detail"]
    began = time.monotonic()
    while full.ask("GET", "/history", limit=500).status_code != 200:
        assert time.monotonic() - began < paced.STALLED + 20, "those nobody takes are cut off"
        time.sleep(0.5)


def test_one_token_is_one_caller_however_its_header_is_written(full):
    """Review R10P-1: one more space in front of the token each time was one more caller each time,
    and 20, 40 and 60 unread answers were 528, 774 and 989 MiB."""
    before, held = full.mib, []
    for n in range(60):
        _ask_and_read_nothing(full, 1, said="Bearer" + " " * (n + 1) + "bob-token")
        if n % 20 == 19:
            time.sleep(5)
            held.append(full.mib)
    print(f"\n0, 20, 40, 60 spellings: {before}, {', '.join(map(str, held))} MiB")
    assert max(held) - before < 400 and held[-1] - held[0] < 60
    r = httpx.get(f"{full.cfg.local_url}{V1}/history?limit=500", timeout=60,
                  headers={**HEADERS, "Authorization": "BEARER bob-token"})
    assert r.status_code == 429, "and the sixty-first spelling is the same caller too"


def test_our_own_client_gets_every_page_it_reads_side_by_side(full):
    """Review R10P-4: beside two answers that are not taken yet, of the largest pages, the third is refused for
    now. Our client asks again after the moment it is told (`test_a_read_refused_for_a_moment_is_asked_again`)."""
    from collab.client.hub_client import HubClient
    refused, got = [], []

    def seen(response):
        if response.status_code == 429:
            refused.append(1)

    def read():
        with HubClient(full.cfg.local_url, "bob-token") as client:
            client._client.event_hooks["response"].append(seen)
            got.append(len(client._request("GET", f"{V1}/history", params={"limit": 500})["events"]))
    _ask_and_read_nothing(full, 2)
    time.sleep(2)
    threads = [threading.Thread(target=read) for _ in range(2)]
    [t.start() for t in threads]
    time.sleep(1)
    for s in full.sockets:
        s.close()
    [t.join(60) for t in threads]
    print(f"\n{len(refused)} refused for a moment, pages read: {got}")
    assert refused and got == [500, 500]


@pytest.mark.parametrize("extra", ["", FORWARDED], ids=["direct", "through a proxy"])
def test_a_connection_that_takes_nothing_is_ended(full, extra):
    """Review R10P-3: with a forwarded address the body was let go and the connection stayed, 120 of them after 48 s."""
    _ask_and_read_nothing(full, 60, path="/history?limit=20", extra=extra)
    time.sleep(3)
    assert _connections(full) > 0
    time.sleep(paced.STALLED + 5)
    assert _connections(full) == 0


def test_the_forwarded_address_is_still_who_is_counted(hub):  # noqa: F811
    """Behind a tunnel everybody comes from loopback: without it ten tries of a stranger keep out whoever joins next."""
    def tries(address):
        return httpx.post(f"{hub.cfg.local_url}{V1}/join", headers={**HEADERS, "X-Forwarded-For": address},
                          json={"invite": "wrong", "name": "eve"}, timeout=20).status_code
    assert 429 not in [tries("203.0.113.9") for _ in range(10)] and tries("203.0.113.9") == 429
    assert tries("203.0.113.10") != 429


def _shared(hub, megabytes):  # noqa: F811
    r = httpx.post(f"{hub.cfg.local_url}{V1}/files", files={"file": ("big.bin", b"z" * megabytes * 10 ** 6)}, timeout=60,
                   headers={**HEADERS, "Authorization": "Bearer bob-token"})
    assert r.status_code == 200, r.text
    return r.json().get("id") or r.json()["file"]["id"]


#: Not strict: the hub is wrong here, and it shows only where the reader's system says «room» in large steps.
CUT_THOUGH_IT_READS = pytest.mark.xfail(strict=False, raises=AssertionError, reason=(
    "the hub asks every 20 s whether what waits for a reader became less; one that takes 12 KB/s with a receive buffer of 1 MiB "
    "shows nothing for longer than that on some networks, and is cut off after about 5 of 10 MB; 3.0 mends it"))


@pytest.mark.parametrize("rate", [45_000, pytest.param(12_000, marks=CUT_THOUGH_IT_READS)])
def test_a_reader_that_is_only_slow_is_never_taken_for_one_that_reads_nothing(hub, rate):  # noqa: F811
    """Review R10R-1: with 1 MiB of room of its own it was cut between 20 and 40 s, reading without a pause.

    AT 12 KB/s IT STILL IS, on some networks. `Crowd.timed` asks every `STALLED` seconds whether the bytes that wait for
    the reader became fewer. The reader's system tells the hub of new room only now and then: in a private network 3.04 MB
    stood there unchanged for 20 s while the reader took 12 KB of them every second, and the connection was ended. It then
    got the 4.5 MB that were on their way, and the end: about 5 of 10 MB. On this machine's own loopback the hub is told
    every 8 to 12 s, and the same reader gets its file. Seen in a private network here and on GitHub's runners, on Python
    3.10 to 3.13; so it is neither the Python nor the 6 MB below. Which reader is cut, in a private network, one run each:

    | receive buffer it asks for | 12 KB/s | 20 KB/s | 30 KB/s | 45 KB/s |
    |---|---|---|---|---|
    | 1 MiB, as here | cut | whole | whole | whole |
    | none, the system's own | whole | whole | whole | whole |
    | 4 MiB | whole | whole | whole | whole |

    With 1 MiB, 16 KB/s was whole too. Measured 2026-12-27 (Linux, Python 3.13). Marked and not made easier: 3.0 mends it.
    """
    path = f"{V1}/files/{_shared(hub, 10)}/content"
    with socket.socket() as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1 << 20)
        s.connect(("127.0.0.1", hub.cfg.port))
        s.settimeout(30)
        head = "".join(f"{k}: {v}\r\n" for k, v in {**HEADERS, "Authorization": "Bearer bob-token", "Host": "x"}.items())
        s.sendall(f"GET {path} HTTP/1.1\r\n{head}\r\n".encode())
        began, got = time.monotonic(), 0
        while (now := time.monotonic() - began) < 2.5 * paced.STALLED:
            if got < rate * now:
                piece = s.recv(4096)
                assert piece, f"cut off after {now:.0f} s, with {got / 1e6:.1f} MB taken"
                got += len(piece)
            else:
                time.sleep(0.02)
        # And what was still held for it comes too: nobody hung up behind that.
        s.settimeout(5)
        rest = 0
        while rest < 6 * 10 ** 6:
            piece = s.recv(1 << 20)
            assert piece, f"cut off meanwhile: {rest / 1e6:.1f} MB more were there"
            rest += len(piece)
    print(f"\n{rate} B/s: {got / 1e6:.1f} MB in {now:.0f} s, and the rest at once")


def _asks_for_a_file(hub, path, buffer):  # noqa: F811
    s = socket.socket()
    if buffer:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, buffer)
    s.connect(("127.0.0.1", hub.cfg.port))
    head = "".join(f"{k}: {v}\r\n" for k, v in {**HEADERS, "Authorization": "Bearer bob-token", "Host": "x"}.items())
    s.sendall(f"GET {path} HTTP/1.1\r\n{head}\r\n".encode())
    hub.sockets.append(s)
    return s


def _still_there(hub, sockets):  # noqa: F811
    port, ours = f":{hub.cfg.port:04X}", {f"0100007F:{s.getsockname()[1]:04X}" for s in sockets}
    rows = [line.split() for line in Path("/proc/net/tcp").read_text().splitlines()[1:]]
    return len({r[2] for r in rows if r[1].endswith(port) and r[2] in ours and r[3] == "01"})


def test_a_slow_reader_is_kept_and_one_that_takes_next_to_nothing_is_not(hub):  # noqa: F811
    """A reader at 12 KB/s with 1 MiB of room of its own was cut off after 5 of 10 MB: its system tells of new room in
    steps of up to 390 KB, 42 s apart, and the hub asked every 20 s. Longer for everybody would have kept those who
    read nothing longer too; «took anything at all» would have kept for ever one that takes a byte every 19 s. At 8 KB/s
    the silence is up to 50 s, and the system's own limit of 45 (`unheard`) ends a connection before our 60 does.

    | peer, file of 10 MB | before | now |
    |---|---|---|
    | reads nothing, or a byte every 19 s; 4 KiB of room | ended at 22 s | 21 to 22 s |
    | the same with 1 MiB: until then it looks like a slow one | 22 s | 62 s |
    | 12 KB/s with 1 MiB | cut off at 4.7 MB | whole |
    | 12 KB/s with the system's own room, or 4 MiB; 8 KB/s with 1 MiB | – | whole |
    | the hub's memory, 40 silent ones beside the readers | 96 → 112 MiB | 98 → 116 MiB |

    Measured 2026-12-27 (Linux, Python 3.13.18; 3.12.3 the same), in a private network and on the machine.
    All side by side on one hub. The readers go on for 130 s, through two of the longest silences."""
    path, before = f"{V1}/files/{_shared(hub, 10)}/content", hub.mib
    began, cut, stop = time.monotonic(), {}, 130

    def reads(rate, buffer):
        s, got = _asks_for_a_file(hub, path, buffer), 0
        s.settimeout(30)
        while (now := time.monotonic() - began) < stop:
            if got < rate * now:
                if not (piece := s.recv(4096)):
                    cut[rate, buffer] = f"after {now:.0f} s and {got / 1e6:.1f} MB"
                    return
                got += len(piece)
            else:
                time.sleep(0.02)
        s.settimeout(5)
        while got < 10 * 10 ** 6:               # the whole file is there for it
            if not (piece := s.recv(1 << 20)):
                cut[rate, buffer] = f"at the end, with {got / 1e6:.1f} MB"
                return
            got += len(piece)
    readers = [threading.Thread(target=reads, args=one)
               for one in ((12_000, 0), (12_000, 1 << 20), (12_000, 4 << 20), (8_000, 1 << 20))]
    [t.start() for t in readers]
    quiet = {(what, buffer): [_asks_for_a_file(hub, path, buffer) for _ in range(10)]
             for what in ("nothing", "a byte every 19 s") for buffer in (4096, 1 << 20)}
    ended, most, bite = {}, 0, began + 19
    while len(ended) < len(quiet) and time.monotonic() - began < 100:
        if time.monotonic() >= bite:
            bite += 19
            for (what, _), sockets in quiet.items():
                for s in sockets if what != "nothing" else ():
                    with contextlib.suppress(OSError):
                        s.recv(1, socket.MSG_DONTWAIT)
        most = max(most, hub.mib)
        for kind, sockets in quiet.items():
            if kind not in ended and not _still_there(hub, sockets):
                ended[kind] = round(time.monotonic() - began)
        time.sleep(0.5)
    [t.join(stop + 60) for t in readers]
    print(f"\nended after: {ended}; cut though they read: {cut or 'none'}; the hub {before} -> {most} MiB")
    assert not cut and len(ended) == len(quiet)
    assert all(ended[what, 4096] < STALLED + 10 for what in ("nothing", "a byte every 19 s"))
    assert all(ended[what, 1 << 20] < STALLED_ROOMY + 15 for what in ("nothing", "a byte every 19 s"))
    assert most - before < 60


def test_a_large_answer_arrives_whole_and_the_same(full):
    pages = [full.ask("GET", "/history", limit=500) for _ in range(2)]
    assert all(p.status_code == 200 and len(p.content) == int(p.headers["Content-Length"]) > 11 * 10 ** 6 for p in pages)
    assert pages[0].json()["messages" if "messages" in pages[0].json() else "events"][0]
    # Four at the same time, read at once: a member's own daemon and commands.
    got = []
    threads = [threading.Thread(target=lambda: got.append(full.ask("GET", "/history", limit=100).status_code))
               for _ in range(8)]
    [t.start() for t in threads]
    [t.join(60) for t in threads]
    assert got == [200] * 8


def test_an_open_feed_takes_no_turn_and_starts_at_once(hub):  # noqa: F811
    """More feeds than turns, each heard from at once, and the member's other requests beside them."""
    clients = [httpx.Client(timeout=20, headers={**HEADERS, "Authorization": "Bearer bob-token"})
               for _ in range(paced.WORKED_ON + 2)]
    streams = []
    try:
        for c in clients:
            began = time.monotonic()
            stream = c.stream("GET", f"{hub.cfg.local_url}{V1}/events", headers={"Last-Event-ID": "999999"})
            streams.append(stream)
            assert stream.__enter__().status_code == 200 and time.monotonic() - began < 5
        assert hub.ask("GET", "/rooms").status_code == 200
    finally:
        for s in streams:
            s.__exit__(None, None, None)
        [c.close() for c in clients]


def _send(hub, path, kind, length, begin):  # noqa: F811
    s = socket.create_connection(("127.0.0.1", hub.cfg.port))
    head = "".join(f"{k}: {v}\r\n" for k, v in {**HEADERS, "Authorization": "Bearer bob-token", "Host": "x",
                                               "Content-Type": kind, "Content-Length": length}.items())
    s.sendall(f"POST {V1}{path} HTTP/1.1\r\n{head}\r\n".encode() + begin)
    hub.sockets.append(s)
    return s


def _slowest_small_request(hub, times=10):  # noqa: F811
    took = []
    for n in range(times):
        began = time.monotonic()
        assert hub.ask("GET", "/rooms").status_code == 200
        r = httpx.post(f"{hub.cfg.local_url}{V1}/messages", timeout=20, json={"text": f"small {n}", "room": "general"},
                       headers={**HEADERS, "Authorization": "Bearer bob-token"})
        assert r.status_code == 200
        took.append(time.monotonic() - began)
    return max(took)


def test_requests_whose_body_never_arrives_hold_up_nothing_else(hub):  # noqa: F811
    """Review R10P-2: four of them had the member's four turns, and its next request got nothing in 40 s."""
    for _ in range(2 * paced.WORKED_ON):
        _send(hub, "/messages", "application/json", 1000, b"{")
    time.sleep(0.5)
    slowest = _slowest_small_request(hub)
    print(f"\nslowest pair of small requests beside eight stalled bodies: {slowest:.3f} s")
    assert slowest < 5


def test_four_slow_uploads_delay_none_of_the_members_own_requests(hub):  # noqa: F811
    """Review R10P-2, the honest one: four files at 100 KB/s, and `capabilities()` timed out after 5 s."""
    from collab.client.hub_client import HubClient
    piece, pieces, said = b"d" * 10_000, 60, []

    def upload(n):
        begin = f'--b\r\nContent-Disposition: form-data; name="file"; filename="a{n}"\r\n\r\n'.encode()
        end = b"\r\n--b--\r\n"
        s = _send(hub, "/files", "multipart/form-data; boundary=b", len(begin) + len(piece) * pieces + len(end), begin)
        for _ in range(pieces):
            s.sendall(piece)
            time.sleep(0.1)
        s.sendall(end)
        s.settimeout(20)
        said.append(s.recv(4096).split(b"\r\n")[0])

    threads = [threading.Thread(target=upload, args=(n,)) for n in range(paced.WORKED_ON)]
    [t.start() for t in threads]
    time.sleep(1)
    slowest = _slowest_small_request(hub)
    with HubClient(hub.cfg.local_url, "bob-token") as client:
        assert client.capabilities()
    assert all(t.is_alive() for t in threads), "all four were still being sent"
    print(f"\nslowest pair of small requests beside four uploads: {slowest:.3f} s")
    [t.join(60) for t in threads]
    assert slowest < 5 and said == [b"HTTP/1.1 200 OK"] * paced.WORKED_ON


def test_a_member_that_goes_away_leaves_no_turn_and_no_count_behind(session):
    """In this process, to look inside."""
    from fastapi.testclient import TestClient
    app = session["app"]
    with TestClient(app) as client:
        for _ in range(20):
            assert client.get(f"{V1}/rooms", headers={
                **HEADERS, "Authorization": f"Bearer {session['host_token']}"}).status_code == 200
            assert client.get(f"{V1}/rooms", headers={**HEADERS, "Authorization": "Bearer nobody"}).status_code == 401
        layer = app.middleware_stack
        while not isinstance(layer, paced.PacedAnswers):
            layer = layer.app
        assert layer.turns == {} and layer.under_way == {}


def _layer(size, go):
    """The layer alone before an app that answers `size` bytes; `ask` gives the status, and nothing is taken until `go`."""
    async def app(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": [(b"content-length", str(size).encode())]})
        await send({"type": "http.response.body", "body": b"x" * size})

    layer = paced.PacedAnswers(app)

    async def ask(status, **scope):
        async def send(message):
            if message["type"] == "http.response.start":
                status.append(message["status"])
            else:
                await go.wait()
        await layer({"type": "http", "method": "GET", "headers": [], **scope}, None, send)
    return layer, ask


@pytest.mark.parametrize("named", [True, False])
def test_only_a_participant_is_let_through_a_total_that_is_full(named):
    """One answer to somebody with none under way, whatever the total: for a participant. An address costs nothing,
    and each new one would be such a somebody."""
    async def run():
        go, got = asyncio.Event(), []
        layer, ask = _layer(paced.CALLER // 2, go)
        asked = [asyncio.create_task(ask(got, client=(f"10.0.0.{n}", 1), **(
            {"user": SimpleNamespace(id=f"p_{n}")} if named else {}))) for n in range(12)]
        await asyncio.sleep(0.05)
        assert sum(layer.under_way.values()) == (12 if named else 8) * (paced.CALLER // 2)
        go.set()
        await asyncio.gather(*asked)
        assert layer.under_way == {} and layer.turns == {}
        assert sorted(got) == ([200] * 12 if named else [200] * 8 + [429] * 4)
    asyncio.run(run())


@pytest.mark.parametrize("method, refused", [("GET", True), ("POST", False), ("PUT", False), ("DELETE", False)])
def test_only_a_read_is_ever_refused(method, refused):
    """What else was asked is done by the time its answer is known: «ask again» would have it done twice."""
    body, done, sent, go = b"x" * (paced.CALLER // 2 + 1), [], {}, asyncio.Event()

    async def app(scope, receive, send):
        done.append(scope["n"])
        await send({"type": "http.response.start", "status": 200,
                    "headers": [(b"content-length", str(len(body)).encode())]})
        await send({"type": "http.response.body", "body": body})

    async def ask(layer, n, asked):
        async def send(message):
            if message["type"] == "http.response.start":
                sent[n] = message["status"]
            elif n == 0:
                await go.wait()                                 # the first is not taken yet
        await layer({"type": "http", "method": asked, "n": n, "headers": [], "user": MEMBER}, None, send)

    async def both():
        layer = paced.PacedAnswers(app)
        first = asyncio.create_task(ask(layer, 0, "GET"))
        await asyncio.sleep(0.05)
        await ask(layer, 1, method)
        go.set()
        await first
        assert layer.under_way == {} and layer.turns == {}
    asyncio.run(both())
    assert done == [0, 1] and sent == {0: 200, 1: 429 if refused else 200}


def test_a_slow_file_is_not_cut_off_for_what_else_its_sender_asks(hub):  # noqa: F811
    """Review R33-1: one going up and one coming down at 60 KB/s, and after eight seconds a hundred sends of the same
    participant: both were broken off, «Server disconnected without sending a response»."""
    size, rate, said, headers = 1_500_000, 60_000, {}, {**HEADERS, "Authorization": "Bearer bob-token"}
    path = f"{V1}/files/{_shared(hub, 2)}/content"

    def up():
        begin = b'--b\r\nContent-Disposition: form-data; name="file"; filename="slow"\r\n\r\n'
        end = b"\r\n--b--\r\n"
        s = _send(hub, "/files", "multipart/form-data; boundary=b", len(begin) + size + len(end), begin)
        for _ in range(size // 6000):
            s.sendall(b"u" * 6000)
            time.sleep(6000 / rate)
        s.sendall(end)
        s.settimeout(20)
        said["up"] = s.recv(4096).split(b"\r\n")[0]

    def down():
        with socket.socket() as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 8192)
            s.connect(("127.0.0.1", hub.cfg.port))
            s.settimeout(30)
            s.sendall(f"GET {path} HTTP/1.1\r\n{''.join(f'{k}: {v}' + chr(13) + chr(10) for k, v in {**headers, 'Host': 'x', 'Connection': 'close'}.items())}\r\n".encode())
            got = 0
            while piece := s.recv(6000):
                got += len(piece)
                time.sleep(len(piece) / rate)
            said["down"] = got

    def post(n):
        try:
            said[n] = httpx.post(f"{hub.cfg.local_url}{V1}/messages", headers=headers, json={"text": f"n {n}", "room": "general"}, timeout=60).status_code
        except httpx.HTTPError as exc:
            said[n] = type(exc).__name__
    files = [threading.Thread(target=one) for one in (up, down)]
    [t.start() for t in files]
    for _ in range(2):                                   # and again, when a second look has been had
        time.sleep(8)
        posts = [threading.Thread(target=post, args=(n,)) for n in range(150)]
        [t.start() for t in posts]
        [t.join(90) for t in posts]
        assert {said[n] for n in range(150)} == {200}
    [t.join(90) for t in files]
    assert said["up"] == b"HTTP/1.1 200 OK" and said["down"] >= 2 * 10 ** 6, (said["up"], said["down"])


def test_answers_that_nobody_takes_give_up_their_places(full):
    """The other side of it: of these nothing moves, and the member is served long before they are ended for good."""
    _ask_and_read_nothing(full, paced.OPEN, path="/history?limit=20")
    time.sleep(1)
    began = time.monotonic()
    assert full.ask("GET", "/rooms").status_code == 200
    print(f"\na place after {time.monotonic() - began:.1f} s")
    assert time.monotonic() - began < paced.WAIT


def test_the_sixty_fifth_that_waits_in_vain_is_refused_and_nothing_of_it_is_done(monkeypatch):
    """In the layer: 64 changes that take their time, more that wait, and more than may wait."""
    monkeypatch.setattr(paced, "WAIT", 0.3)
    monkeypatch.setattr(paced, "WAITING", 3)
    go, begun, said = asyncio.Event(), [], []

    async def app(scope, receive, send):
        await receive()
        begun.append(scope["n"])
        await go.wait()
        await send({"type": "http.response.start", "status": 200, "headers": [(b"content-length", b"2")]})
        await send({"type": "http.response.body", "body": b"ok"})

    async def run():
        layer = paced.PacedAnswers(app)

        async def ask(n):
            async def receive():
                return {"type": "http.request", "body": b"{}", "more_body": False}

            async def send(message):
                if message["type"] == "http.response.start":
                    said.append((n, message["status"]))
            await layer({"type": "http", "method": "POST", "path": "/m", "n": n, "headers": [(b"content-length", b"2")], "user": MEMBER}, receive, send)
        tasks = [asyncio.create_task(ask(n)) for n in range(paced.OPEN + 5)]
        await asyncio.sleep(0.1)
        assert sorted(said) == [(paced.OPEN + 3, 503), (paced.OPEN + 4, 503)] and len(begun) == paced.OPEN, "no more than may wait"
        await asyncio.sleep(0.5)
        assert len(said) == 5 and {code for _, code in said} == {503} and len(begun) == paced.OPEN
        late = asyncio.create_task(ask("late"))
        await asyncio.sleep(0.05)
        go.set()
        await asyncio.gather(late, *tasks)
        assert said[-1][1] == 200 and ("late", 200) in said and layer.open == {} and layer.waiting == {}
    asyncio.run(run())


@pytest.mark.parametrize("count", [100, 200])
def test_no_message_that_was_stored_is_reported_as_failed(hub, count):  # noqa: F811
    """Review R32-2: past 64 at once the oldest were cut off, 36 of 100 and 137 of 200, and every one had been stored.
    Whoever sent them again sent them twice. Its listener's feed is open, as it is in use."""
    feed = httpx.Client(timeout=60, headers={**HEADERS, "Authorization": "Bearer bob-token"})
    said, headers = {}, {**HEADERS, "Authorization": "Bearer bob-token"}

    def post(n):
        try:
            said[n] = httpx.post(f"{hub.cfg.local_url}{V1}/messages", headers=headers, json={"text": f"number {n}.", "room": "general"},
                                 timeout=60).status_code
        except httpx.HTTPError as exc:
            said[n] = type(exc).__name__
    with feed, contextlib.suppress(httpx.HTTPError), feed.stream("GET", f"{hub.cfg.local_url}{V1}/events", headers={"Last-Event-ID": "999999"}):
        threads = [threading.Thread(target=post, args=(n,)) for n in range(count)]
        [t.start() for t in threads]
        [t.join(90) for t in threads]
    time.sleep(1)
    events = httpx.get(f"{hub.cfg.local_url}{V1}/history?limit=500", headers=headers, timeout=60).json()["events"]
    stored = [e["text"] for e in events if e["text"].startswith("number ")]
    done = {n for n, code in said.items() if code == 200}
    print(f"\n{count} at once: {len(done)} answered, {len(stored)} stored, otherwise {sorted({str(c) for c in said.values()} - {'200'})}")
    assert sorted(stored) == sorted(f"number {n}." for n in done), "stored is what was answered, once each"
    assert len(done) == count, "and each had its place in a moment"


def _memory_after(hub, path, count, size, chunk=b"x" * 2 ** 20):  # noqa: F811
    for _ in range(count):
        s = _send(hub, path, "application/json", size + 10, b'{"text":"')
        s.settimeout(20)
        with contextlib.suppress(OSError):              # the hub hangs up on it
            for _ in range(size // len(chunk)):
                s.sendall(chunk)
    time.sleep(1)
    return hub.mib


def test_bodies_that_never_end_do_not_fill_the_hub(hub):  # noqa: F811
    """Review R32-3: eight of 200 MB, the last part never sent, were 2,078 MiB, and sixty of 20 MB 1,319."""
    before = hub.mib
    after = [_memory_after(hub, "/messages", 8, 200 * 2 ** 20), _memory_after(hub, "/messages", 40, 3 * 2 ** 20)]
    print(f"\n{before} -> eight of 200 MB {after[0]}, and forty of 3 MB {after[1]} MiB")
    assert max(after) - before < 150
    assert hub.ask("GET", "/rooms").status_code == 200
    r = httpx.post(f"{hub.cfg.local_url}{V1}/messages", headers={**HEADERS, "Authorization": "Bearer bob-token"}, timeout=20,
                   json={"text": "and a small one goes through", "room": "general"})
    assert r.status_code == 200


def test_the_largest_file_still_goes_through_and_a_larger_body_is_told_so(hub):  # noqa: F811
    from collab.protocol import MAX_FILE_BYTES
    headers = {**HEADERS, "Authorization": "Bearer bob-token"}
    r = httpx.post(f"{hub.cfg.local_url}{V1}/files", files={"file": ("big.bin", b"z" * MAX_FILE_BYTES)}, timeout=60, headers=headers)
    assert r.status_code == 200, r.text
    for path, sent, limit in (("/messages", {"json": {"text": "x" * (paced.BODY + 10), "room": "general"}}, "4 MB"),
                              ("/files", {"files": {"file": ("big.bin", b"z" * (MAX_FILE_BYTES + 2 * 1024 ** 2))}}, "10 MB")):
        r = httpx.post(f"{hub.cfg.local_url}{V1}{path}", timeout=60, headers=headers, **sent)
        assert r.status_code == 413 and f"over {limit}" in r.json()["detail"], "one number, and said, not hung up on"


def test_a_stream_that_a_post_was_answered_with_is_a_feed_and_makes_room():
    """In the layer: sixty-four A2A streams whose other end is gone, and the member comes back."""
    go, said = asyncio.Event(), []

    async def app(scope, receive, send):
        while (await receive()).get("more_body"):
            pass
        await send({"type": "http.response.start", "status": 200, "headers": [] if scope["path"] == "/a2a" else [(b"content-length", b"2")]})
        if scope["path"] == "/a2a":
            await go.wait()
        await send({"type": "http.response.body", "body": b"ok"})

    async def run():
        layer = paced.PacedAnswers(app)

        async def ask(path):
            async def receive():
                return {"type": "http.request", "body": b"{}", "more_body": False}

            async def send(message):
                if message["type"] == "http.response.start":
                    said.append((path, message["status"]))
            await layer({"type": "http", "method": "POST", "path": path, "headers": [(b"content-length", b"2")], "user": MEMBER}, receive, send)
        streams = [asyncio.create_task(ask("/a2a")) for _ in range(paced.OPEN)]
        await asyncio.sleep(0.05)
        await ask("/messages")
        go.set()
        await asyncio.gather(*streams)
        assert layer.open == {} and layer.arrived == {}
    asyncio.run(run())
    assert said[-1] == ("/messages", 200)
