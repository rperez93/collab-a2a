"""The question is asked on the connection that is then used, when it is opened (`client/asks_first`).

WHAT EACH CALLER DOES with the two refusals (reviews R29-1 and R29-3). In all of them ONE bad answer – an
error, a closed connection, nonsense – is asked about again on a new connection within the same five seconds, and whoever got
through a single 503 in 2.4.3 gets through it here. SILENCE is not: it takes the five seconds whole.

| caller                          | «it names another session»                        | «no usable answer», twice                       |
|---------------------------------|---------------------------------------------------|-------------------------------------------------|
| `collab join`, a saved member   | goes on as somebody new; what is saved is kept    | ends, exit 1, «try again»; nothing changes      |
| `collab join`, anybody else     | has no token to keep back, and is not asked       | the same                                        |
| `collab resume` of a guest      | refused; nothing is saved                         | refused; nothing is saved                       |
| `collab host`, resuming         | cannot be: our own hub is known to listen there   | the word to the room is a warning; it is hosted |
| `collab send` and every command | ends, exit 1, says where to look                  | ends, exit 1, «try again»                       |
| a listener, host's or guest's   | drops the feed, looks for its hub, tries again    | drops the feed, looks for its hub, tries again  |
| approvals                       | «could not be confirmed», nothing sent; tried anew| the same                                        |
| remote delivery                 | the pass ends, every row kept; the next pass      | the same                                        |

A guest's `collab resume` looks for a route first (`routes.healthy`), which takes one bad answer for «not reachable», as in
2.4.3. ONLY the join acts on the difference, and only on the first column.
"""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import resource
import socket
import ssl
import threading
import time
from types import SimpleNamespace
from urllib.parse import parse_qsl

import httpx
import pytest

from collab import succession
from collab.client.asks_first import WrongHub, install
from collab.client.hub_client import HubClient, HubError, SessionUnproven, WrongSession
from collab.client.light_http import LightError
from collab.compatibility import advertisement

OURS, PREFIX = "s_ours", "/ext/collab/v1"
KEY = succession.new_signing_key()


class Server:
    """Plain sockets, so that a test says which connection each request came on and how it is answered."""
    #: The member's token, for a host that proves itself to it, as every one does from 3.0 on at a plain address of the network.
    proves = ""

    def __init__(self, session=OURS, *, close_after_health=False, silent_close=0, chunked=False, tls=None, raw=None, times=-1):
        self.session, self.close, self.chunked, self.raw, self.silent_close = session, close_after_health, chunked, raw, silent_close
        self.seen, self.heads, self.connections, self.tls = [], [], 0, tls
        self.times = times                              # how often `raw` answers; always, if below 0
        self.listener = socket.create_server(("127.0.0.1", 0))
        self.port = self.listener.getsockname()[1]
        self.open, self.threads = [], []
        self._start(self._serve)

    def _start(self, what, *args):
        thread = threading.Thread(target=what, args=args, daemon=True)
        self.threads.append(thread)
        thread.start()

    def _serve(self):
        while True:
            try:
                conn, _ = self.listener.accept()
            except OSError:
                return
            self.connections += 1
            self.open.append(conn)
            self._start(self._talk, conn, self.connections)

    def _talk(self, conn, number):
        try:
            if self.tls:                                # which takes the socket's file from it
                conn = self.open[number - 1] = self.tls.wrap_socket(conn, server_side=True)
            with conn, conn.makefile("rb") as lines:
                while first := lines.readline():
                    head = {}
                    while (line := lines.readline()) not in (b"\r\n", b""):
                        name, _, value = line.decode().partition(":")
                        head[name.lower()] = value.strip()
                    lines.read(int(head.get("content-length") or 0))
                    path, proof = first.decode().split()[1], {}
                    if self.proves and "/identity?" in path:
                        proof = {"term": 1, **succession.answer(dict(parse_qsl(path.partition("?")[2])), session=self.session, term=1, key=KEY,
                                                                token_hash=hashlib.sha256(self.proves.encode()).hexdigest())}
                    if "/identity?" in path:            # whose hub, asked by a request: with a number that is new each time
                        path = path.partition("?")[0]
                    whose = path.endswith(("/health", "/identity"))
                    self.seen.append((number, path, bool(head.get("authorization"))))
                    self.heads.append(head)
                    if whose and self.raw and self.times:
                        self.times -= 1
                        return self.raw(conn)
                    said = {"session_id": self.session, **proof} if whose else advertisement() if path.endswith("/compatibility") else {"tasks": []}
                    body, end = json.dumps(said).encode(), path.endswith("/health") and self.close
                    how = b"transfer-encoding: chunked" if self.chunked else b"content-length: %d" % len(body)
                    conn.sendall(b"HTTP/1.1 200 OK\r\n" + how + (b"\r\nconnection: close" if end else b"") + b"\r\n\r\n"
                                 + (b"%x\r\n%s\r\n0\r\n\r\n" % (len(body), body) if self.chunked else body))
                    if end:
                        return
                    if self.silent_close:
                        self.silent_close -= 1
                        return
        except OSError:
            pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        """Nothing of it outlives its test. CLOSED ALONE, a listener goes on for a thread that waits in `accept`: 91 of them
        stood in one suite to its end. `shutdown` is what wakes them."""
        self._end(self.listener)
        self.threads[0].join(5)                         # it opens no other after this
        for conn in self.open:
            self._end(conn)
        for thread in self.threads:
            thread.join(5)
        assert not [t for t in self.threads if t.is_alive()], "a thread of the stand-in hub was left"

    @staticmethod
    def _end(sock):
        with contextlib.suppress(OSError):
            sock.shutdown(socket.SHUT_RDWR)
        sock.close()

    def url(self, path=""):
        return f"{'https' if self.tls else 'http'}://127.0.0.1:{self.port}{path}"


@pytest.mark.parametrize("chunked", [False, True])
@pytest.mark.parametrize("path", ["", "/s/s_ours"])
def test_the_token_travels_on_the_connection_that_was_asked(chunked, path):
    with Server(chunked=chunked) as there, HubClient(there.url(path), "tok", session=OURS) as hub:
        hub.tasks(), hub.tasks()
        assert there.connections == 1
        assert [p for _, p, _ in there.seen] == [path + PREFIX + p for p in ("/health", "/compatibility", "/identity", "/tasks?open_only=false&limit=500", "/tasks?open_only=false&limit=500")]


@pytest.mark.parametrize("session", ["s_theirs", "", None, 3])
def test_nothing_is_sent_to_another_sessions_hub_or_one_that_does_not_say(session):
    error, words = ((WrongSession, "answers for another session") if session == "s_theirs" else
                    (SessionUnproven, "did not say which session it is .its answer names no session.*nothing was sent to it.*try again"))
    with Server(session) as there, HubClient(there.url(), "tok", session=OURS) as hub:
        for _ in range(2):
            with pytest.raises(error, match=words):
                hub.tasks()
        assert there.seen and {p for _, p, _ in there.seen} == {PREFIX + "/health"}


@pytest.mark.parametrize("by_a_request", [False, True])
@pytest.mark.parametrize("status", [404, 429, 502, 503])
def test_an_outage_is_told_as_one_and_not_as_another_sessions_hub(status, by_a_request):
    """«Another session answers …, this session's hub is on another port now» sent people looking for a hub that was
    away for a minute (review R29-3)."""
    with Server(raw=lambda conn: conn.sendall(b"HTTP/1.1 %d Away\r\ncontent-length: 0\r\n\r\n" % status)) as there, \
            HubClient(there.url(), "tok", session=OURS) as hub:
        if by_a_request:
            hub._asks = None
            hub._client._transport._pool._network_backend = hub._client._transport._pool._network_backend.inner
        with pytest.raises(SessionUnproven, match="did not say which session it answers for" if by_a_request else f"did not say which session it is.*{status}.*try again") as refused:
            hub.tasks()
        assert "another session" not in str(refused.value) and "another port" not in str(refused.value)


def _503(conn):
    # One bad answer. This stand-in closes as soon as it sends the 503.
    # Without saying so, it could also lose the fallback request to that
    # close. The silent_close cases exercise that separate failure.
    conn.sendall(b"HTTP/1.1 503 Away\r\nconnection: close\r\ncontent-length: 0\r\n\r\n")


def _command(url):
    with HubClient(url, "tok", session=OURS) as hub:
        hub.tasks()


def _command_that_cannot_ask_its_connections(url):
    with HubClient(url, "tok", session=OURS) as hub:
        hub._client._transport._pool._network_backend, hub._asks = hub._asks.inner, None
        hub.tasks()


def _listener(url, asked=True):
    from collab.client.asks_first import prove
    from collab.compatibility import check_host

    async def run():
        async with httpx.AsyncClient() as client:
            asks = install(client, lambda: url, lambda: OURS) if asked else None
            await prove(client, url, OURS, asks, check_host)
            await client.get(url + PREFIX + "/events", headers={"Authorization": "Bearer tok"})
    asyncio.run(run())


def _listener_that_cannot(url):
    _listener(url, asked=False)


def _approvals(url):
    from types import SimpleNamespace

    from collab.client import passkey_adapter

    async def run():
        with pytest.MonkeyPatch.context() as patched:
            patched.setattr(passkey_adapter.routes, "options", lambda profile: {})
            patched.setattr(passkey_adapter.routes, "generation", lambda profile: 1)
            hub = passkey_adapter.ApprovalTransport(SimpleNamespace(url=url, participant_id="p_" + "a" * 12, session_id=OURS, token="tok"))
            try:
                with pytest.raises(passkey_adapter.AdapterError) as end:
                    await hub.request("GET", "capabilities")
                if "could not be confirmed" in str(end.value) or "nothing was sent" in str(end.value):
                    raise end.value                     # else it was answered, by a server that knows no approvals
            finally:
                await hub.close()
    asyncio.run(run())


def _profile(url, session=OURS):
    return SimpleNamespace(url=url, token="tok", session_id=session, dir=None)


def _read(url):
    """What the dashboard, its panels, the reviews' senders and a standby read with (`light_http`): no httpx in it."""
    from collab.client import light_http
    light_http.get_json(_profile(url), PREFIX + "/tasks", maximum=65536)


CALLERS = [_command, _command_that_cannot_ask_its_connections, _listener, _listener_that_cannot, _approvals, _read]


@pytest.mark.parametrize("who", CALLERS)
@pytest.mark.parametrize("bad", [_503, lambda conn: None, lambda conn: conn.sendall(b"no\r\n\r\n")], ids=["503", "closed", "nonsense"])
def test_everybody_comes_through_one_bad_answer(who, bad):
    with Server(raw=bad, times=1) as there:
        who(there.url())
        first = next(n for n, (_, _, token) in enumerate(there.seen) if token)
        assert len([p for _, p, _ in there.seen[:first] if p.endswith(("/health", "/identity"))]) >= 2, there.seen


@pytest.mark.parametrize("who", CALLERS)
def test_an_answer_that_names_another_session_is_not_asked_about_again(who):
    with Server("s_theirs") as there:
        with pytest.raises((HubError, httpx.ConnectError, WrongHub, ValueError, LightError)):
            who(there.url())
        assert len([p for _, p, _ in there.seen if p.endswith(("/health", "/identity"))]) == 1 and not any(token for _, _, token in there.seen)


@pytest.mark.parametrize("silent", [0, 1000])
def test_an_approval_goes_out_behind_something_that_ends_every_connection(silent):
    with Server(silent_close=silent) as there:
        _approvals(there.url())
        assert [token for _, _, token in there.seen].count(True) == 1, there.seen


def test_a_connection_opened_later_is_asked_too():
    """The port was passed on between two requests of one client, and the first one's answer was still believed."""
    with Server() as there, HubClient(there.url(), "tok", session=OURS) as hub:
        hub.tasks()
        there.session = "s_theirs"
        hub._client._transport._pool._connections[0].close()        # as the hub's end leaves it
        with pytest.raises(WrongSession):
            hub.tasks()
        assert [token for _, _, token in there.seen].count(True) == 1


def test_an_honest_hub_behind_something_that_ends_connections_is_not_locked_out():
    with Server(close_after_health=True) as there, HubClient(there.url(), "tok", session=OURS) as hub:
        assert hub.tasks() == []
        assert [(number, path.rsplit("/", 1)[-1].split("?")[0]) for number, path, _ in there.seen] == [(1, "health"), (2, "compatibility"), (2, "identity"), (2, "tasks")]


@pytest.mark.parametrize("session", [OURS, "s_theirs"])
def test_one_that_ends_every_connection_without_a_word_is_asked_on_one_before_each(session):
    """The connection was handed over as good, the first request on it failed, and everybody behind such a front was locked
    out, where 2.4.3 works (review R29-4)."""
    with Server(session, silent_close=1000) as there, HubClient(there.url(), "tok", session=OURS) as hub:
        if session == OURS:
            assert hub.tasks() == [] and hub.tasks() == []
            asked = [there.seen[n - 1] for n, (_, _, token) in enumerate(there.seen) if token]
            assert len(asked) == 2 and all(path.endswith("/health") for _, path, _ in asked), there.seen
        else:
            with pytest.raises(WrongSession):
                hub.tasks()
            assert not any(token for _, _, token in there.seen)


@pytest.mark.parametrize("session", [OURS, "s_theirs"])
def test_so_does_a_listener(session):
    from collab.client.asks_first import prove
    from collab.compatibility import check_host

    async def run(there):
        async with httpx.AsyncClient() as client:
            asks = install(client, there.url, lambda: OURS)
            await prove(client, there.url(), OURS, asks, check_host)
            assert asks.apart
            return (await client.get(there.url(PREFIX + "/tasks"), headers={"Authorization": "Bearer tok"})).status_code
    with Server(session, silent_close=1000) as there:
        if session == OURS:
            assert asyncio.run(run(there)) == 200
        else:
            with pytest.raises((WrongHub, httpx.ConnectError), match="another session answers there"):
                asyncio.run(run(there))
            assert not any(token for _, _, token in there.seen)


def test_a_listener_that_met_two_silent_closes_goes_on_asking():
    """It asked nobody any more while its stream lived, also where the front had long mended its ways (review R29b-1)."""
    from collab.client.asks_first import prove
    from collab.compatibility import check_host

    async def run(there):
        async with httpx.AsyncClient() as client:
            asks = install(client, there.url, lambda: OURS)
            await prove(client, there.url(), OURS, asks, check_host)
            assert asks.apart and there.silent_close == 0
            assert (await client.get(there.url(PREFIX + "/tasks"), headers={"Authorization": "Bearer tok"})).status_code == 200
            there.session = "s_theirs"
            for _ in range(3):
                with pytest.raises(httpx.ConnectError, match="another session answers there"):
                    await client.get(there.url(PREFIX + "/tasks"), headers={"Authorization": "Bearer tok"})
    with Server(silent_close=2) as there:
        asyncio.run(run(there))
        assert [token for _, _, token in there.seen].count(True) == 1, there.seen


def test_one_connection_that_ended_does_not_stop_the_asking():
    """A hub that ends in the moment between the question and the first request: whoever has the port next is asked."""
    from collab.client.asks_first import prove
    from collab.compatibility import check_host

    async def run(there):
        async with httpx.AsyncClient() as client:
            asks = install(client, there.url, lambda: OURS)
            await prove(client, there.url(), OURS, asks, check_host)
            return asks.apart
    with Server(silent_close=1) as there:
        assert asyncio.run(run(there)) is False
    with Server(silent_close=1) as there, HubClient(there.url(), "tok", session=OURS) as hub:
        assert hub.tasks() == [] and hub._asks and not hub._asks.apart


def _later(url):
    """The second read of a round, or a piece of a copy: the round's first read has asked who it is."""
    from collab.client import light_http
    light_http.get_json(_profile(url), PREFIX + "/tasks", maximum=65536, checked=True)
    light_http.get_bytes(_profile(url), PREFIX + "/tasks", maximum=65536)


def test_a_read_of_the_dashboards_sends_its_token_only_on_a_connection_that_was_asked():
    """The question went on one connection and the token on the next, and the later reads of a round asked nothing at all:
    a standby's round may take ten minutes, and the port can be another session's by then."""
    with Server() as there:
        _read(there.url()), _later(there.url())
        carried = [n for n, (_, _, token) in enumerate(there.seen) if token]
        assert len(carried) == 3, there.seen
        for n in carried:
            assert there.seen[n - 1] == (there.seen[n][0], PREFIX + "/health", False), there.seen
        there.session, there.seen[:] = "s_theirs", []
        from collab.client import light_http
        for ask in (lambda **kw: light_http.get_json(_profile(there.url()), PREFIX + "/tasks", checked=True, **kw),
                    lambda **kw: light_http.get_bytes(_profile(there.url()), PREFIX + "/tasks", **kw)):
            with pytest.raises(LightError, match="another session") as refused:
                ask(maximum=65536)
            assert refused.value.status == 0            # a status is the hub's own answer to the read, and none was asked
        assert [path for _, path, _ in there.seen] == [PREFIX + "/health"] * 2, there.seen


@pytest.mark.parametrize("status", [404, 503])
def test_a_later_read_is_not_sent_where_nobody_says_whose_hub_it_is(status):
    from collab.client import light_http
    with Server(raw=lambda conn: conn.sendall(b"HTTP/1.1 %d Away\r\ncontent-length: 0\r\n\r\n" % status)) as there:
        with pytest.raises(LightError, match="did not say which session") as refused:
            light_http.get_json(_profile(there.url()), PREFIX + "/tasks", maximum=65536, checked=True)
        # Its callers take a 404 for «this hub has no such route», and would have shown an empty list.
        assert refused.value.status == 0 and not any(token for _, _, token in there.seen)


@pytest.mark.parametrize("front", [{"close_after_health": True}, {"silent_close": 1000}, {"silent_close": 1}])
def test_a_read_comes_through_something_that_ends_connections(front):
    """Each read had a connection to itself and worked behind any of them; asked on the one it uses, it must go on to."""
    with Server(**front) as there:
        _read(there.url()), _later(there.url())
        carried = [n for n, (_, _, token) in enumerate(there.seen) if token]
        assert len(carried) == 3 and all(there.seen[n - 1][1].endswith("/health") for n in carried), there.seen


def test_a_read_through_a_proxy_of_the_environments_asks_there_too(monkeypatch):
    """A hub elsewhere, over plain http: the connection is the proxy's, and the question goes the way the token will, with
    what the proxy itself wants to be shown."""
    from collab.client import light_http
    for name in ("no_proxy", "NO_PROXY", "all_proxy", "ALL_PROXY", "HTTP_PROXY"):
        monkeypatch.delenv(name, raising=False)
    for session in (OURS, "s_theirs"):
        with Server(session) as proxy:
            monkeypatch.setenv("http_proxy", proxy.url().replace("//", "//me:secret@"))
            read = lambda: light_http.get_json(_profile("http://hub.example/s/x"), PREFIX + "/tasks", maximum=65536, checked=True)
            if session == OURS:
                read()
            else:
                with pytest.raises(LightError, match="another session"):
                    read()
            assert [(path, token) for _, path, token in proxy.seen] == [("http://hub.example/s/x" + PREFIX + "/health", False)] + (
                [("http://hub.example/s/x" + PREFIX + "/tasks", True)] if session == OURS else []), proxy.seen
            assert all(head.get("proxy-authorization") for head in proxy.heads), proxy.heads


def test_without_a_session_nothing_is_asked():
    with Server("s_theirs") as there, HubClient(there.url()) as hub:
        hub.health()
        assert len(there.seen) == 1


def _flood(conn):
    conn.sendall(b"HTTP/1.1 200 OK\r\ntransfer-encoding: chunked\r\n\r\n")
    while True:
        conn.sendall(b"100000\r\n" + b" " * 0x100000 + b"\r\n")


def _no_line(conn):
    while True:
        conn.sendall(b"H" * 65536)


def _drip(conn):
    conn.sendall(b"HTTP/1.1 200 OK\r\ncontent-length: 100000\r\n\r\n")
    while True:
        conn.sendall(b" ")
        time.sleep(0.05)


def _goes_on(conn):
    while True:
        conn.sendall(b"HTTP/1.1 100 Continue\r\n\r\n" * 400)


def _extensions(conn):
    conn.sendall(b"HTTP/1.1 200 OK\r\ntransfer-encoding: chunked\r\n\r\n")
    while True:
        conn.sendall(b"1;" + b"x" * 10000 + b"\r\n \r\n")


def _single_bytes(conn):
    conn.sendall(b"HTTP/1.1 200 OK\r\ntransfer-encoding: chunked\r\n\r\n")
    while True:
        conn.sendall(b"1\r\n \r\n" * 1000)


def _hints(conn):
    while True:
        conn.sendall(b"HTTP/1.1 103 Early Hints\r\n\r\n" * 400)


@pytest.mark.parametrize("raw, seconds", [(_flood, 1.5), (_hints, 1.5), (_goes_on, 1.5), (_extensions, 1.5), (_single_bytes, 2), (_no_line, 1.5), (_drip, 7), (lambda conn: conn.recv(1), 7), (lambda conn: conn.sendall(b"no\r\n\r\n"), 1.5)],
                         ids=["a flood", "hints without an end", "continues without an end", "long extensions", "chunks of a byte", "no line's end", "a drip", "silence", "nonsense"])
def test_one_that_answers_badly_costs_little_and_is_sent_nothing(raw, seconds):
    """With the body alone counted: «100» or «103» without an end 5.0 s and a whole core, long chunk extensions 3.1 s,
    chunks of a byte 1.0 s (review R29-5). With every byte counted: 0.07, 0.00 and 0.20 s, the server's part included."""
    with Server(raw=raw) as there, HubClient(there.url(), "tok", session=OURS) as hub:
        before, started = resource.getrusage(resource.RUSAGE_SELF), time.monotonic()
        with pytest.raises(SessionUnproven):
            hub.tasks()
        after, took = resource.getrusage(resource.RUSAGE_SELF), time.monotonic() - started
        print(f"\n{took:.2f} s, {after.ru_utime - before.ru_utime:.3f} s CPU, {(after.ru_maxrss - before.ru_maxrss) / 1024:.1f} MiB more at the highest")
        assert took < seconds and after.ru_maxrss - before.ru_maxrss < 32 * 1024
        assert not any(token for _, _, token in there.seen)


@pytest.mark.parametrize("raw, seconds", [(_flood, 1.5), (_hints, 1.5), (_goes_on, 1.5), (_extensions, 1.5), (_single_bytes, 3), (_no_line, 1.5), (_drip, 7), (lambda conn: conn.recv(1), 7), (lambda conn: conn.sendall(b"no\r\n\r\n"), 1.5)],
                         ids=["a flood", "hints without an end", "continues without an end", "long extensions", "chunks of a byte", "no line's end", "a drip", "silence", "nonsense"])
def test_so_does_one_that_answers_a_read_badly(raw, seconds):
    from collab.client import light_http
    with Server(raw=raw) as there:
        before, started = resource.getrusage(resource.RUSAGE_SELF), time.monotonic()
        with pytest.raises(LightError, match="did not say which session"):
            light_http.get_json(_profile(there.url()), PREFIX + "/tasks", maximum=65536, checked=True)
        after, took = resource.getrusage(resource.RUSAGE_SELF), time.monotonic() - started
        print(f"\n{took:.2f} s, {after.ru_utime - before.ru_utime:.3f} s CPU, {(after.ru_maxrss - before.ru_maxrss) / 1024:.1f} MiB more at the highest")
        assert took < seconds and after.ru_maxrss - before.ru_maxrss < 32 * 1024
        assert not any(token for _, _, token in there.seen)


def test_over_tls_it_is_asked_inside(tmp_path):
    trustme = pytest.importorskip("collab.server.local_tls")
    del trustme
    from datetime import datetime, timedelta, timezone
    from ipaddress import ip_address

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    key, now = ec.generate_private_key(ec.SECP256R1()), datetime.now(timezone.utc)
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "test")])
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key()).serial_number(1)
            .not_valid_before(now - timedelta(days=1)).not_valid_after(now + timedelta(days=1))
            .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ip_address("127.0.0.1"))]), critical=False).sign(key, hashes.SHA256()))
    pem = cert.public_bytes(serialization.Encoding.PEM)
    (tmp_path / "both").write_bytes(pem + key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(tmp_path / "both")
    trust = ssl.create_default_context(cadata=pem.decode())
    for session, close in ((OURS, False), (OURS, True), ("s_theirs", False)):
        with Server(session, tls=context, close_after_health=close) as there, HubClient(there.url(), "tok", session=OURS, verify=trust) as hub:
            if session == OURS:
                assert hub.tasks() == [] and there.connections == 1 + close
            else:
                with pytest.raises(WrongSession):
                    hub.tasks()
                assert {p for _, p, _ in there.seen} == {PREFIX + "/health"}
            from collab import routes
            from collab.client import light_http
            there.seen.clear()
            with pytest.MonkeyPatch.context() as patched:
                patched.setattr(routes, "options", lambda profile: {"verify": trust})
                with contextlib.nullcontext() if session == OURS else pytest.raises(LightError, match="another session"):
                    light_http.get_bytes(_profile(there.url()), PREFIX + "/tasks", maximum=65536)
            assert [p.rsplit("/", 1)[-1] for _, p, _ in there.seen] == ["health"] + ["tasks"] * (session == OURS), there.seen


def test_through_a_proxy_of_the_environments_it_is_asked_by_a_request(monkeypatch):
    """There the connection is the proxy's. Everybody behind one would else have been refused, or not asked at all."""
    class Proxy(Server):
        pass
    for session, ends in ((OURS, False), ("s_theirs", True)):
        with Proxy(session) as proxy:
            monkeypatch.setenv("http_proxy", proxy.url())
            monkeypatch.delenv("no_proxy", raising=False)
            monkeypatch.delenv("NO_PROXY", raising=False)
            with HubClient("http://hub.example", "tok", session=OURS) as hub:
                assert hub._asks is None
                if ends:
                    with pytest.raises(WrongSession):
                        hub.tasks()
                    assert not any(token for _, _, token in proxy.seen)
                else:
                    assert hub.tasks() == []
                assert any(p.endswith("/identity") for _, p, _ in proxy.seen)


@pytest.mark.parametrize("ours", [True, False])
def test_a_listener_behind_a_proxy_of_the_environments_asks_before_its_first_token(tmp_path, monkeypatch, ours):
    """There no connection could be asked, nobody asked instead, and the token went out. The answer to `select` is this
    session's here, and the next one is not: the address changed hands in between."""
    from collab.client import daemon as d
    from collab.config import SessionProfile

    class Proxy(Server):
        proves = "tok"

        @property
        def session(self):
            return OURS if ours or not any(p.endswith("/compatibility") for _, p, _ in self.seen) else "s_theirs"

        @session.setter
        def session(self, value):
            pass
    monkeypatch.setenv("COLLAB_HOME", str(tmp_path / ".collab"))
    for name in ("no_proxy", "NO_PROXY", "HTTP_PROXY", "all_proxy", "ALL_PROXY"):
        monkeypatch.delenv(name, raising=False)
    with Proxy() as proxy:
        monkeypatch.setenv("http_proxy", proxy.url())
        listener = d.Daemon(SessionProfile(OURS, "http://hub.example", "cal", "alice", "tok", home=str(tmp_path / ".collab")))

        async def a_while():
            task = asyncio.create_task(listener._connect_forever())
            await asyncio.sleep(1.2)
            listener._stop.set()
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        asyncio.run(a_while())
        paths = [(p.split(PREFIX)[-1].split("?")[0], token) for _, p, token in proxy.seen]
        assert ("/compatibility", False) in paths, paths
        first = next((n for n, (_, token) in enumerate(paths) if token), None)
        if ours:
            assert first is not None and paths[first - 1] == ("/health", False), paths
        else:
            # The first proof after compatibility is now /identity. By
            # cancellation a reconnect may already be asking again. Check
            # the proof and every request for a token, not the last path.
            assert first is None, paths
            after = paths.index(("/compatibility", False)) + 1
            assert any(path in ("/identity", "/health") for path, _ in paths[after:]), paths


def test_an_address_of_this_machine_is_gone_to_directly_whatever_proxy_the_environment_names(tmp_path, monkeypatch):
    """Through the proxy the listener's later connections were not asked: 27 requests with the token in forty seconds went
    to another session's hub that had the port by then."""
    from collab import routes
    from collab.client import daemon as d
    from collab.config import SessionProfile
    monkeypatch.setenv("COLLAB_HOME", str(tmp_path / ".collab"))
    for name in ("no_proxy", "NO_PROXY", "all_proxy", "ALL_PROXY"):
        monkeypatch.delenv(name, raising=False)
    with Server() as proxy, Server() as there:
        monkeypatch.setenv("http_proxy", proxy.url())
        with HubClient(there.url(), "tok", session=OURS) as hub:
            assert hub._asks and hub.tasks() == []
        _read(there.url())                      # the dashboard's reads went to the proxy, the host's token with them
        listener = d.Daemon(SessionProfile(OURS, there.url(), "cal", "alice", "tok", home=str(tmp_path / ".collab")))

        async def a_while():
            assert await routes.healthy(there.url(), OURS)
            task = asyncio.create_task(listener._connect_forever())
            await asyncio.sleep(1)
            listener._stop.set()
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        asyncio.run(a_while())
        assert proxy.seen == [], proxy.seen
        asked = {number for number, path, _ in there.seen if path.endswith("/health")}
        assert {number for number, _, token in there.seen if token} <= asked and any(p.endswith("/events") for _, p, _ in there.seen)


def test_an_httpx_without_the_place_is_said_once_and_the_question_asked_by_a_request(monkeypatch, caplog):
    from collab.client import asks_first
    monkeypatch.setattr(asks_first, "_said", False)
    with Server() as there:
        for _ in range(2):
            client = httpx.Client()
            transport = client._transport
            pool = transport._pool
            del transport._pool
            assert install(client, there.url, lambda: OURS) is None
            pool.close()
    assert [r.message for r in caplog.records if "no place known" in r.message] == [caplog.records[0].message]


def test_an_async_client_asks_on_every_one_of_its_connections():
    async def run(there):
        async with httpx.AsyncClient() as client:
            assert install(client, there.url, lambda: OURS)
            got = await asyncio.gather(*(client.get(there.url(PREFIX + "/tasks"), headers={"Authorization": "Bearer tok"}) for _ in range(4)), return_exceptions=True)
            return [type(one).__name__ if isinstance(one, Exception) else one.status_code for one in got]
    with Server() as there:
        assert asyncio.run(run(there)) == [200] * 4
        asked = {number for number, path, _ in there.seen if path.endswith("/health")}
        assert {number for number, _, token in there.seen if token} <= asked and len(asked) == there.connections > 1
    with Server("s_theirs") as there:
        assert asyncio.run(run(there)) == ["ConnectError"] * 4 and not any(token for _, _, token in there.seen)


def test_a_client_with_another_transport_is_let_be_and_one_that_goes_elsewhere_is_refused():
    with httpx.Client(transport=httpx.MockTransport(lambda request: httpx.Response(204))) as client:
        assert not install(client, lambda: "http://127.0.0.1:1", lambda: OURS) and client.get("http://127.0.0.1:1").status_code == 204
    with Server("s_theirs") as there, httpx.Client() as client:
        assert install(client, lambda: "http://127.0.0.1:1", lambda: OURS)
        with pytest.raises(httpx.ConnectError):
            client.get(there.url(PREFIX + "/tasks"))
        assert {p for _, p, _ in there.seen} == {PREFIX + "/health"}


#: However the address of one's hub is written: the name it is connected to by is httpx's own spelling of it.
SPELLINGS = ["http://münchen.test:{}", "http://MÜNCHEN.test:{}", "http://xn--mnchen-3ya.test:{}", "http://Hub.Example:{}", "HTTP://hub.example:{}",
             "http://hub.example.:{}", "http://user:pw@hub.example:{}", "http://127.0.0.1:{}/", "http://127.0.0.1:{}/s/s ours/", "http://127.1:{}"]


@pytest.mark.parametrize("spelling", SPELLINGS)
@pytest.mark.parametrize("session", [OURS, "s_theirs"])
def test_whatever_the_address_is_called_it_is_asked(monkeypatch, spelling, session):
    real = socket.getaddrinfo
    monkeypatch.setattr(socket, "getaddrinfo", lambda host, *a, **k: real("127.0.0.1", *a, **k))
    with Server(session) as there, HubClient(spelling.format(there.port), "tok", session=OURS) as hub:
        if session == OURS:
            assert hub.tasks() == [] and there.connections == 1 and there.seen[0][1].endswith("/health"), there.seen
        else:
            with pytest.raises(WrongSession):
                hub.tasks()
            assert not any(token for _, _, token in there.seen), there.seen


@pytest.mark.parametrize("session", [OURS, "s_theirs"])
def test_so_is_an_address_of_ipv6_and_one_without_a_port(monkeypatch, session):
    """`[::1]` is written with brackets and connected to without; a port left out is 80. Neither can be had by a test, so
    the connection goes to the server here, whatever it was for."""
    real, went = socket.create_connection, []

    def connect(address, *args, **kwargs):
        went.append(address[:2])
        return real(("127.0.0.1", there.port), *args, **kwargs)
    with Server(session) as there:
        monkeypatch.setattr(socket, "create_connection", connect)
        for base, where in (("http://[::1]:4321", ("::1", 4321)), ("http://[0:0:0:0:0:0:0:1]", ("::1", 80)), ("http://hub.example", ("hub.example", 80)),
                            ("http://hub.example:80", ("hub.example", 80))):
            there.seen.clear()
            with HubClient(base, "tok", session=OURS) as hub:
                if session == OURS:
                    assert hub.tasks() == []
                else:
                    with pytest.raises(WrongSession):
                        hub.tasks()
            assert there.seen[0][1].endswith("/health") and any(t for _, _, t in there.seen) is (session == OURS), (base, there.seen)
            assert went[-1][1] == where[1] and went[-1][0].strip("[]") in (where[0], "0:0:0:0:0:0:0:1"), went


def test_an_async_client_asks_a_name_in_other_letters_too(monkeypatch):
    real = asyncio.base_events.BaseEventLoop.getaddrinfo

    async def here(self, host, *a, **k):
        return await real(self, "127.0.0.1", *a, **k)
    monkeypatch.setattr(asyncio.base_events.BaseEventLoop, "getaddrinfo", here)

    async def run(there):
        base = f"http://münchen.test:{there.port}"
        async with httpx.AsyncClient() as client:
            assert install(client, lambda: base, lambda: OURS)
            await client.get(base + PREFIX + "/events", headers={"Authorization": "Bearer tok"})
    with Server("s_theirs") as there:
        with pytest.raises(httpx.ConnectError):
            asyncio.run(run(there))
        assert there.seen and not any(token for _, _, token in there.seen)


@pytest.mark.parametrize("how, waits", [("drips", True), ("floods", False)])
async def test_the_question_by_a_request_has_a_limit_for_the_whole_answer(monkeypatch, how, waits):
    """Each read had its five seconds, and an answer that came a byte at a time held the listener for as long as it did."""
    from collab.client import asks_first
    monkeypatch.setattr(asks_first, "SECONDS", 1.0)

    async def answer(reader, writer):
        try:
            await reader.readuntil(b"\r\n\r\n")
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 900000000\r\n\r\n")
            while True:
                writer.write(b" " if how == "drips" else b" " * 65536)
                await writer.drain()
                if how == "drips":
                    await asyncio.sleep(0.05)
        except OSError:
            pass
    server = await asyncio.start_server(answer, "127.0.0.1", 0)
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            began, spent = time.monotonic(), resource.getrusage(resource.RUSAGE_SELF).ru_utime
            with pytest.raises(asks_first.NotSaid, match="no answer within" if waits else "names no session"):
                await asyncio.wait_for(asks_first.by_a_request(client, f"http://127.0.0.1:{server.sockets[0].getsockname()[1]}", "s_mine"), 10)
            assert (0.9 < time.monotonic() - began < 3) if waits else time.monotonic() - began < 1
            assert resource.getrusage(resource.RUSAGE_SELF).ru_utime - spent < 0.5
    finally:
        server.close()


@pytest.mark.parametrize("variable, base, said", [("HTTP_PROXY", "http://127.0.0.1:1", "HTTP_PROXY"), ("all_proxy", "http://localhost:1", "ALL_PROXY"),
                                                  ("HTTPS_PROXY", "http://127.0.0.1:1", ""), ("HTTP_PROXY", "http://hub.invalid:1", ""), ("", "http://127.0.0.1:1", "")])
def test_a_proxy_that_was_passed_by_is_named_where_nobody_answers(monkeypatch, variable, base, said):
    """Where this machine's address is reached only through it, 2.4.3 worked, and nothing said why this does not (R29b-2)."""
    for one in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy", "NO_PROXY", "no_proxy"):
        monkeypatch.delenv(one, raising=False)
    if variable:
        monkeypatch.setenv(variable, "http://me:secret@127.0.0.1:1")

    def refused(*_, **__):
        raise HubError("connection refused")
    monkeypatch.setattr(HubClient, "_bounded_request", refused)     # a closed port takes five seconds to say so on some machines
    with HubClient(base, "tok", session=OURS) as hub, pytest.raises(HubError, match="cannot establish host compatibility") as end:
        hub.tasks()
    assert ("did not use the proxy" in str(end.value)) is bool(said) and said in str(end.value) and "secret" not in str(end.value)
