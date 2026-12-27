"""Whose hub is it? Asked on every connection as it is opened, before anything else is sent on it.

A port of this machine is passed on: a hub that comes back while its own is taken goes on another, and the next session's
may have the old one. A command, and the listener for a moment after its hub had ended, sent their token to whoever was
there. Asked by a request of its own the question proves little: the listener keeps several connections and opens new
ones as it goes, and what carried the token did not travel on the one that was asked. So it is asked HERE, where a
connection is opened, and on that connection: no request can go out on one that has not answered.

WHAT IT PROTECTS AGAINST is another session's hub that has the port by accident. Every hub since 2.0.0 names its session
in `/health` to anybody. A program that lies gives back the id, which is no secret on this machine.

ONE EXCHANGE A CONNECTION, about a millisecond on this machine and one round trip through a tunnel. A hub, or something
in front of it, that ends the connection after its answer is connected to once more and not asked again: milliseconds
lie between, and an honest one must not be locked out for how it answers. One that ends it WITHOUT A WORD, twice, is found out
by the first request, which carries no token: from then on that client asks on a connection of its own, each time it opens
one, and uses the next.

ONE BAD ANSWER IS ASKED ABOUT AGAIN, on a new connection and within the same five seconds: a tunnel says 503 for a moment,
and whoever got through that before this question existed gets through it now. An answer that names ANOTHER session is
an answer, and is not asked about again.

WHAT IT DOES NOT ASK is the term and the proof (`compatibility.HostProof`): those are asked by a request, before the first
that carries the token and again as they age. A former host of the same session on the port passes here, and not there.
EXCEPT AT A PLAIN ADDRESS OF THE NETWORK (`compatibility.in_the_open`), for a client that keeps the host's key: there the connection
itself has to answer with that key's signature. The host can go, and another machine take its address, while a listener's
stream has not noticed yet, and the connections it opened meanwhile carried the token.

httpx has no public place for this, and httpcore under it has one: `network_backend`. Where it is not found, or the
address is reached through a proxy of the environment's, `install` says so and the caller asks by a request.
"""

from __future__ import annotations

import json
import logging
import time
from typing import Any, Callable, Generator

import httpcore

from ..protocol import EXT_PREFIX

logger = logging.getLogger(__name__)
_said = False

#: The whole exchange: a hub answers it from memory.
SECONDS = 5.0
#: Between a bad answer and the second try, both within `SECONDS`.
PAUSE = 0.25
#: How long a proof on a connection stands for the check that comes before the first token: that check follows within the same exchange.
SHOWN_SECONDS = 15.0
#: What `/health` may weigh. Hubs before 2.4.1 list who is connected.
MOST = 256 * 1024


class NotSaid(httpcore.ConnectError):
    """No answer that names a session: silence, an error, something that is no hub. It says nothing of whose address
    this is, and is no reason to do anything but wait. Nothing but the question was sent."""


class NotShown(NotSaid):
    """It names this session, and does not prove to be its host where that is asked for. Its text is whole, for a person. Nothing
    but the question was sent, and it is not put twice: this was an answer."""


class Former(NotShown):
    """It names this session under a lower term than the one kept: a host the session has moved away from. Its text says so, and how to undo it."""


class _Proof:
    """What a connection to a plain address of the network is asked for: the signature of the key that `known` came with."""

    def __init__(self, session: str, known: Any, token: str = "", base: str = "") -> None:
        from ..compatibility import HostProof
        # BY NAME (a digest of the token's digest), as the other question goes: a host counts them for each member, and those that name nobody
        # for the whole address together.
        self.known, self.judged = known, HostProof(session, known, token, base=base)
        self.path = self.judged.asked("/identity")
        if self.judged.unread:
            raise NotShown(self.judged.why)

    def refused(self, status: int) -> str:
        """Why such a status is no proof, for a person; "" for one that `_settle` speaks of itself."""
        from ..compatibility import ASKED_TOO_OFTEN, NOT_SHOWN
        return ASKED_TOO_OFTEN if status == 429 else NOT_SHOWN if status == 404 else ""

    def given(self, said: dict[str, Any]) -> Any:
        """The term that is proved, with its key; else `Former`, or `NotShown` with the reason. JUDGED WHERE EVERY OTHER READER HAS IT
        JUDGED (`HostProof`): with a rule of its own here, a session that had moved was told of as a host that is off, and a
        machine that cannot check signatures blamed the host."""
        self.judged.take(200, said)
        if not (fault := self.judged.fault):
            return self.judged.proved
        if fault == "stale":
            from . import host_term
            raise Former(host_term.said_of(self.known))
        raise NotShown(self.judged.why)


class WrongHub(httpcore.ConnectError):
    """ANOTHER SESSION'S HUB: its answer names one that is not ours. Nothing but the question was sent."""


def _exchange(base: str, path: str = "/health") -> Generator[bytes | None, bytes, tuple[int, bytes, bool]]:
    """The question over any stream: yields what to write, or None for «read», and returns (status, body, may it be used
    again). h11 is what httpcore itself speaks."""
    import h11
    import httpx

    from ..compatibility import request_headers
    # AS httpx SPELLS IT, for the address and the name in it: a name in other letters, a path with a space.
    url = httpx.URL(base)
    talk = h11.Connection(h11.CLIENT)
    yield (talk.send(h11.Request(method="GET", target=url.raw_path.partition(b"?")[0].rstrip(b"/") + (EXT_PREFIX + path).encode(), headers=[
        ("Host", url.netloc), *request_headers(extra={"Accept": "application/json", "Accept-Encoding": "identity"}).items()]))
        or b"") + (talk.send(h11.EndOfMessage()) or b"")
    status, body, taken = 0, bytearray(), 0
    while True:
        event = talk.next_event()
        if event is h11.NEED_DATA:
            data = yield None
            # EVERY BYTE COUNTED, and not the body alone: «103» without an end before the
            # answer cost two thirds of a core for as long as the question was out.
            if (taken := taken + len(data)) > MOST + 65536:
                raise ValueError("too long")
            talk.receive_data(data)
        elif isinstance(event, h11.Response):
            status = event.status_code
        elif isinstance(event, h11.Data):
            body += event.data
            if len(body) > MOST:
                raise ValueError("too long")
        elif isinstance(event, h11.EndOfMessage):
            return status, bytes(body), talk.our_state is h11.DONE and talk.their_state is h11.DONE and not talk.trailing_data[0]
        elif not isinstance(event, h11.InformationalResponse):
            raise ValueError("no answer")


def _settle(answer: tuple[int, bytes, bool], session: str, proof: _Proof | None = None, shown: Callable[[Any], None] | None = None) -> bool:
    """Is it this session's? Then whether the connection can be used; else `WrongHub`, or `NotSaid` with what was seen."""
    status, body, again = answer
    if proof is not None and (why := proof.refused(status)):
        raise NotShown(why)
    if status != 200:
        raise NotSaid(f"it answered {status}")
    try:
        said = json.loads(body)
    except (ValueError, RecursionError):
        said = None
    named = said.get("session_id") if isinstance(said, dict) else None
    if not isinstance(named, str) or not named:
        raise NotSaid("its answer names no session")
    if named != session:
        raise WrongHub("another session answers there")
    if proof is not None:
        shown(proof.given(said))
    return again


def _failed(exc: BaseException) -> NotSaid:
    """What went wrong while it was asked, in words for a person."""
    # BY NAME TOO: asyncio's is a class of its own on Python 3.10, and a host that let one wait was «no usable answer
    # (TimeoutError)». This module does without asyncio until it is needed.
    if isinstance(exc, (httpcore.TimeoutException, TimeoutError)) or type(exc).__name__ == "TimeoutError":
        return NotSaid(f"no answer within {SECONDS:.0f} seconds")
    return NotSaid(f"no usable answer ({type(exc).__name__})")


class _Asks:
    def __init__(self, inner: Any, base: Callable[[], str], session: Callable[[], str], known: Callable[[], Any] | None = None,
                 token: Callable[[], str] | None = None) -> None:
        self.inner, self.base, self.session, self.known, self.token = inner, base, session, known, token
        self._shown: tuple[str, Any, float] | None = None
        #: Set where a connection that was asked is of no use afterwards (`prove`): it is asked, and the next one used.
        self.apart = False

    def _about(self) -> tuple[str, str, bool]:
        """(address, session, over TLS) to ask about; "" for the session where nothing is asked.

        EVERY CONNECTION OF THIS CLIENT, and none let pass because its address looks like another: a client made for one
        hub goes nowhere else. The two were compared, and a name with letters outside ASCII is connected to in another
        spelling: it was never asked, in silence, and the token went out (review R29-2)."""
        base = self.base()
        return base, self.session(), base[:8].lower() == "https://"

    def _proof(self, base: str, session: str) -> _Proof | None:
        """A new question for each connection: an answer that was read on the way is no answer to the next."""
        from ..compatibility import in_the_open
        known = self.known() if self.known is not None else None
        asked = (getattr(known, "key", "") or getattr(known, "unread", "")) and in_the_open(base)
        return _Proof(session, known, (self.token() or "") if self.token is not None else "", base) if asked else None

    def _was_shown(self, base: str) -> Callable[[Any], None]:
        def note(term: Any) -> None:
            self._shown = base, term, time.monotonic()
        return note

    def shown(self, base: str) -> Any:
        """The term that the host at this plain address has just proved on a connection of this client's, else None. NOBODY ASKS FOR IT
        A SECOND TIME by a request: it is counted at the host, sixty a minute, and eight members at one address of a 2.5.0 host asked
        187 in one; two commands of three were refused, and after a cut not all of them had come back in four minutes."""
        at = self._shown
        return at[1] if at is not None and at[0] == base and time.monotonic() - at[2] < SHOWN_SECONDS else None


class Asks(_Asks, httpcore.NetworkBackend):
    def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        def connect():
            return self.inner.connect_tcp(host, port, timeout=timeout, local_address=local_address, socket_options=socket_options)
        base, session, tls = self._about()
        stream = connect()
        if not session:
            return stream
        return _Tls(self, stream, connect, base, session) if tls else self.asked(stream, connect, base, session)

    def asked(self, stream, connect, base, session):
        until = time.monotonic() + SECONDS
        try:
            return self._ask(stream, connect, base, session, until)
        except NotSaid as exc:
            if isinstance(exc, NotShown) or time.monotonic() + PAUSE >= until:
                raise
        time.sleep(PAUSE)
        return self._ask(connect(), connect, base, session, until)

    def _ask(self, stream, connect, base, session, until):
        try:
            proof = self._proof(base, session)
            talk, data = _exchange(base, proof.path if proof else "/health"), None
            while True:
                left = until - time.monotonic()
                if left <= 0:
                    raise TimeoutError
                if (out := talk.send(data)) is not None:
                    stream.write(out, timeout=left)
                    data = None
                else:
                    data = stream.read(65536, timeout=left)
        except StopIteration as done:
            try:
                if _settle(done.value, session, proof, self._was_shown(base)) and not self.apart:
                    return stream
            except BaseException:
                stream.close()
                raise
            stream.close()
            return connect()
        except BaseException as exc:
            stream.close()
            if isinstance(exc, Exception) and not isinstance(exc, NotShown):
                raise _failed(exc) from exc
            raise

    def connect_unix_socket(self, *args, **kwargs):
        return self.inner.connect_unix_socket(*args, **kwargs)

    def sleep(self, seconds):
        self.inner.sleep(seconds)


class _Tls(httpcore.NetworkStream):
    """A connection that will speak TLS: asked once it does."""

    def __init__(self, asks, stream, connect, base, session) -> None:
        self.asks, self.stream, self.connect, self.about = asks, stream, connect, (base, session)

    #: A REQUEST THAT WAS BUILT FOR A PLAIN ADDRESS, while the client's own had become an `https://` one: no TLS comes, so no question
    #: does, and it took its token to a connection that nobody had asked.
    UNASKED = "a request for a plain address, by a client whose hub is at an https one"

    def start_tls(self, ssl_context, server_hostname=None, timeout=None):
        def again():
            return self.connect().start_tls(ssl_context, server_hostname=server_hostname, timeout=timeout)
        return self.asks.asked(self.stream.start_tls(ssl_context, server_hostname=server_hostname, timeout=timeout), again, *self.about)

    def read(self, max_bytes, timeout=None):
        return self.stream.read(max_bytes, timeout=timeout)

    def write(self, buffer, timeout=None):
        raise NotSaid(self.UNASKED)

    def close(self):
        self.stream.close()

    def get_extra_info(self, info):
        return self.stream.get_extra_info(info)


class AsyncAsks(_Asks, httpcore.AsyncNetworkBackend):
    async def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        async def connect():
            return await self.inner.connect_tcp(host, port, timeout=timeout, local_address=local_address, socket_options=socket_options)
        base, session, tls = self._about()
        stream = await connect()
        if not session:
            return stream
        return _AsyncTls(self, stream, connect, base, session) if tls else await self.asked(stream, connect, base, session)

    async def asked(self, stream, connect, base, session):
        until = time.monotonic() + SECONDS
        try:
            return await self._ask(stream, connect, base, session, until)
        except NotSaid as exc:
            if isinstance(exc, NotShown) or time.monotonic() + PAUSE >= until:
                raise
        await self.inner.sleep(PAUSE)
        return await self._ask(await connect(), connect, base, session, until)

    async def _ask(self, stream, connect, base, session, until):
        try:
            proof = self._proof(base, session)
            talk, data = _exchange(base, proof.path if proof else "/health"), None
            while True:
                left = until - time.monotonic()
                if left <= 0:
                    raise TimeoutError
                try:
                    out = talk.send(data)
                except StopIteration as done:
                    again = _settle(done.value, session, proof, self._was_shown(base)) and not self.apart
                    break
                if out is not None:
                    await stream.write(out, timeout=left)
                    data = None
                else:
                    data = await stream.read(65536, timeout=left)
        except BaseException as exc:
            await stream.aclose()
            if isinstance(exc, Exception) and not isinstance(exc, (WrongHub, NotSaid)):
                raise _failed(exc) from exc
            raise
        if again:
            return stream
        await stream.aclose()
        return await connect()

    async def connect_unix_socket(self, *args, **kwargs):
        return await self.inner.connect_unix_socket(*args, **kwargs)

    async def sleep(self, seconds):
        await self.inner.sleep(seconds)


class _AsyncTls(httpcore.AsyncNetworkStream):
    def __init__(self, asks, stream, connect, base, session) -> None:
        self.asks, self.stream, self.connect, self.about = asks, stream, connect, (base, session)

    async def start_tls(self, ssl_context, server_hostname=None, timeout=None):
        async def again():
            return await (await self.connect()).start_tls(ssl_context, server_hostname=server_hostname, timeout=timeout)
        return await self.asks.asked(await self.stream.start_tls(ssl_context, server_hostname=server_hostname, timeout=timeout), again, *self.about)

    async def read(self, max_bytes, timeout=None):
        return await self.stream.read(max_bytes, timeout=timeout)

    async def write(self, buffer, timeout=None):
        raise NotSaid(_Tls.UNASKED)

    async def aclose(self):
        await self.stream.aclose()

    def get_extra_info(self, info):
        return self.stream.get_extra_info(info)


def install(client: Any, base: Callable[[], str], session: Callable[[], str], known: Callable[[], Any] | None = None,
            token: Callable[[], str] | None = None) -> _Asks | None:
    """Let an httpx client ask on every connection it opens whether `base()` is `session()`'s hub; "" for the session asks
    nothing. `known()` is the term kept of its host, with its key (`host_term.known`), and `token()` whose question it is, for a plain
    address of the network. None where it cannot: another transport, or a proxy of the environment's in between. AT A PLAIN ADDRESS OF
    THE NETWORK it is then asked before every request (`_before_each`)."""
    import httpx

    def cannot() -> None:
        _before_each(client, base, session, known, token)
    transport = getattr(client, "_transport", None)
    pool = getattr(transport, "_pool", None)
    inner = getattr(pool, "_network_backend", None)
    if type(pool) not in (httpcore.ConnectionPool, httpcore.AsyncConnectionPool) or inner is None:
        if isinstance(transport, (httpx.HTTPTransport, httpx.AsyncHTTPTransport)):
            _say_that_it_cannot(httpx.__version__)
        return cannot()
    try:
        if client._transport_for_url(httpx.URL(base())) is not transport:
            return cannot()                                 # through a proxy of the environment's
    except httpx.InvalidURL:
        return None
    except AttributeError:
        _say_that_it_cannot(httpx.__version__)
        return cannot()
    pool._network_backend = asks = (AsyncAsks if isinstance(pool, httpcore.AsyncConnectionPool) else Asks)(inner, base, session, known, token)
    return asks


def _before_each(client: Any, base: Callable[[], str], session: Callable[[], str], known: Callable[[], Any] | None,
                 token: Callable[[], str] | None) -> None:
    """Where no connection can be asked, and the address is a plain one of the network whose host's key is kept: the proof BY A REQUEST BEFORE
    EACH REQUEST, but for the public questions themselves. Asked once, as the older question is there, a host that changed behind a
    proxy was sent the token by whatever came next, for as long as a listener's feed lived. Milliseconds are left between the two,
    and twice the requests; it is asked in no other case."""
    import asyncio

    import httpx

    from ..compatibility import request_headers
    asks = _Asks(None, base, session, known, token)
    public = tuple(EXT_PREFIX + path for path in ("/compatibility", "/health", "/identity"))

    def question(request: Any) -> tuple[Any, dict[str, Any]] | None:
        if request.method == "GET" and "authorization" not in request.headers and request.url.path.endswith(public):
            return None
        at, of = base(), session()
        try:
            proof = asks._proof(at, of) if of else None
        except NotShown as exc:
            raise httpx.ConnectError(str(exc), request=request) from exc
        return None if proof is None else (proof, dict(
            method="GET", url=at.rstrip("/") + EXT_PREFIX + proof.path, timeout=SECONDS, follow_redirects=False,
            headers=request_headers(extra={"Accept": "application/json", "Accept-Encoding": "identity"})))

    def settled(request: Any, proof: Any, status: int, body: bytes) -> None:
        try:
            _settle((status, body, True), session(), proof, asks._was_shown(base()))
        except httpcore.ConnectError as exc:
            raise httpx.ConnectError(str(exc), request=request) from exc

    def ask(request: Any) -> None:
        if (wanted := question(request)) is None:
            return
        body, until = bytearray(), time.monotonic() + SECONDS
        with client.stream(**wanted[1]) as response:
            for chunk in response.iter_raw():
                body.extend(chunk)
                if len(body) > MOST or time.monotonic() > until:
                    raise httpx.ConnectError(f"no usable answer within {SECONDS:.0f} seconds", request=request)
        settled(request, wanted[0], response.status_code, bytes(body))

    async def ask_too(request: Any) -> None:
        if (wanted := question(request)) is None:
            return
        body = bytearray()

        async def read() -> int:
            async with client.stream(**wanted[1]) as response:
                async for chunk in response.aiter_raw():
                    body.extend(chunk)
                    if len(body) > MOST:
                        break
            return response.status_code
        try:
            status = await asyncio.wait_for(read(), SECONDS)
        except asyncio.TimeoutError as exc:
            raise httpx.ConnectError(f"no answer within {SECONDS:.0f} seconds", request=request) from exc
        settled(request, wanted[0], status, bytes(body))
    client.event_hooks["request"].append(ask_too if isinstance(client, httpx.AsyncClient) else ask)


def _say_that_it_cannot(version: str) -> None:
    """Once in a process, and where a person or a log has it: the question is then asked once, by a request, and what
    travels on a later connection is not asked about."""
    global _said
    if not _said:
        _said = True
        logger.warning("httpx %s has no place known to collab for a question on each connection; whose hub it is, is asked once", version)


async def by_a_request(client: Any, base: str, session: str) -> None:
    """The same question by a request of its own, for a client that `install` said False of; `WrongHub` or `NotSaid` as
    there. What is sent after it may travel on another connection."""
    import asyncio

    from ..compatibility import request_headers

    async def ask() -> None:
        body = bytearray()
        async with client.stream("GET", base.rstrip("/") + EXT_PREFIX + "/health", timeout=SECONDS, follow_redirects=False,
                                 headers=request_headers(extra={"Accept-Encoding": "identity"})) as response:
            async for chunk in response.aiter_raw():
                body.extend(chunk)
                if len(body) > MOST:
                    break
        _settle((response.status_code, bytes(body), True), session)

    async def twice() -> None:
        try:
            return await ask()
        except Exception as exc:
            if not isinstance(exc, NotSaid) and not ended_without_a_word(exc):
                raise
        await asyncio.sleep(PAUSE)
        await ask()
    try:
        # THE WHOLE OF IT IN `SECONDS`: httpx counts them anew for each read, and an answer that came a byte at a time
        # held the listener for as long as it dripped.
        await asyncio.wait_for(twice(), SECONDS)
    except asyncio.TimeoutError as exc:
        raise _failed(exc) from exc


def ended_without_a_word(exc: BaseException | None) -> bool:
    """Is this how a request fails on a connection that the other side had closed after its last answer?"""
    import httpx
    return isinstance(exc, (httpx.RemoteProtocolError, httpx.ReadError, httpx.WriteError))


def ask_apart(client: Any, asks: _Asks) -> None:
    """Every connection of this client is asked for by one before it, and none is kept: one that the other side is about to
    close looks usable until the word arrives, and the test of this lost a request to that in two runs of eight.

    IT GOES ON ASKING. Once it did not, and a listener that had met two such closes asked nobody for as long as its stream
    lived, days perhaps: another session's hub on that port was then sent three tokens (review R29b-1)."""
    logger.info("what is in front of the hub ends a connection after each answer; whose hub it is, is asked on one of its own")
    asks.apart = True
    client.headers["Connection"] = "close"


async def prove(client: Any, base: str, session: str, asks: _Asks | None, check: Callable[..., Any]) -> Any:
    """Before a listener's first token: `check` (`compatibility.check_host`, with the session, its term and the proof), which
    is its first request, and whose answer is given back; and the question by a request where no connection is asked."""
    for again in (True, False):
        try:
            found = await check(client, base)
            break
        except Exception as exc:
            if asks is None or not ended_without_a_word(exc):
                raise
            # TWICE, AND THEN IT IS HOW IT ALWAYS IS THERE. Once is also a hub that ended in that moment.
            if not again:
                ask_apart(client, asks)
                found = await check(client, base)
    if asks is None and session:
        await by_a_request(client, base, session)
    return found


__all__ = ["NotSaid", "WrongHub", "ask_apart", "by_a_request", "ended_without_a_word", "install", "prove"]
