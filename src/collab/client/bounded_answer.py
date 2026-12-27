"""What a host answers, read under three bounds: so many bytes, so long for the whole, so long with nothing coming.

THE HOST IS NOT BELIEVED TO STOP. A plain request keeps whatever comes until it ends, and has a limit only between two pieces: a megabyte a
second without end is memory without end, and a byte every ten seconds is a command that never returns. Three limits, three jobs: `maximum`
holds the memory, `within` the whole exchange, and the client's own timeout the silence between two pieces, which no clock here could
interrupt.

COMPRESSED OR NOT, WHAT COUNTS IS WHAT IT BECOMES: a kilobyte of gzip is a megabyte of zeros. It is taken apart a piece at a time and never
further than the bound. AND WHAT CAME, too: gzip of empty blocks becomes nothing at all, and bytes behind the end of one are kept by zlib;
either held a core for the whole minute.

THE CLOCK SITS UNDER httpx (`install`), where the bytes come off the socket. Above it only the body was timed: a status line at a byte a
second was not ended at ninety, and «103» without an end took a core for as long.
"""

from __future__ import annotations

import contextlib
import contextvars
import time
import zlib
from collections.abc import AsyncIterator, Callable, Iterator
from typing import Any

import httpcore

#: What may cross the wire before there is a body, and beside it: the head, interim answers, the sizes of chunks. A hub's own head is under
#: 2 KiB. Beyond it an answer may take twice its body: one of a byte a chunk takes six times, and costs a core rather than memory.
SLACK = 128 * 1024

#: The most the hub's answer to something of ours may be: a number, an id, a word on why not.
SMALL = 64 * 1024

#: One event of the feed, and one line of it. The largest a hub sends is a chat with a body of 80 KiB and words of 32.
EVENT_MOST = 2 * 1024 * 1024


class Over(Exception):
    """Past one of the bounds. In words that go behind «the hub's answer»."""


class Clock:
    """What is left of one exchange. `waited` tells how long it was held up by something that is none of its own time."""

    def __init__(self, within: float, waited: Callable[[], float]) -> None:
        self._within, self._until, self._waited, self._before = within, time.monotonic() + within, waited, waited()
        self._wire = self.body = 0

    def left(self) -> float:
        left = self._until + self._waited() - self._before - time.monotonic()
        if left <= 0:
            raise Over(f"was not at its end after {self._within:.0f} seconds")
        return left

    def took(self, size: int) -> None:
        self._wire += size
        if self._wire > SLACK + 2 * self.body:
            raise Over("was far larger on the wire than what it carries")


_NOW: contextvars.ContextVar[Clock | None] = contextvars.ContextVar("collab-answer-clock", default=None)


@contextlib.contextmanager
def clocked(within: float, waited: Callable[[], float] = lambda: 0.0) -> Iterator[Clock]:
    """All that this thread or task reads and writes meanwhile, on a client with `install`, is one exchange. The reader of its body adds to
    `body` as it takes it."""
    clock = Clock(within, waited)
    token = _NOW.set(clock)
    try:
        yield clock
    finally:
        _NOW.reset(token)


def _late(clock: Clock | None, exc: Exception) -> None:
    """Raise `Over` where it was the exchange's time that ended, and not the silence."""
    if clock is not None:
        clock.left()
    raise exc


class _Stream(httpcore.NetworkStream):
    def __init__(self, inner: Any) -> None:
        self.inner = inner

    def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
        if (clock := _NOW.get()) is None:
            return self.inner.read(max_bytes, timeout)
        left = clock.left()
        try:
            data = self.inner.read(max_bytes, left if timeout is None else min(timeout, left))
        except httpcore.TimeoutException as exc:
            _late(clock, exc)
        clock.took(len(data))
        return data

    def write(self, buffer: bytes, timeout: float | None = None) -> None:
        if (clock := _NOW.get()) is None:
            return self.inner.write(buffer, timeout)
        left = clock.left()
        try:
            return self.inner.write(buffer, left if timeout is None else min(timeout, left))
        except httpcore.TimeoutException as exc:
            _late(clock, exc)

    def close(self) -> None:
        self.inner.close()

    def start_tls(self, ssl_context: Any, server_hostname: str | None = None, timeout: float | None = None) -> Any:
        return _Stream(self.inner.start_tls(ssl_context, server_hostname, timeout))

    def get_extra_info(self, info: str) -> Any:
        return self.inner.get_extra_info(info)


class _Backend(httpcore.NetworkBackend):
    def __init__(self, inner: Any) -> None:
        self.inner = inner

    def connect_tcp(self, *args: Any, **kw: Any) -> Any:
        return _Stream(self.inner.connect_tcp(*args, **kw))

    def connect_unix_socket(self, *args: Any, **kw: Any) -> Any:
        return _Stream(self.inner.connect_unix_socket(*args, **kw))

    def sleep(self, seconds: float) -> None:
        self.inner.sleep(seconds)


class _AsyncStream(httpcore.AsyncNetworkStream):
    def __init__(self, inner: Any) -> None:
        self.inner = inner

    async def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
        if (clock := _NOW.get()) is None:
            return await self.inner.read(max_bytes, timeout)
        left = clock.left()
        try:
            data = await self.inner.read(max_bytes, left if timeout is None else min(timeout, left))
        except httpcore.TimeoutException as exc:
            _late(clock, exc)
        clock.took(len(data))
        return data

    async def write(self, buffer: bytes, timeout: float | None = None) -> None:
        if (clock := _NOW.get()) is None:
            return await self.inner.write(buffer, timeout)
        left = clock.left()
        try:
            return await self.inner.write(buffer, left if timeout is None else min(timeout, left))
        except httpcore.TimeoutException as exc:
            _late(clock, exc)

    async def aclose(self) -> None:
        await self.inner.aclose()

    async def start_tls(self, ssl_context: Any, server_hostname: str | None = None, timeout: float | None = None) -> Any:
        return _AsyncStream(await self.inner.start_tls(ssl_context, server_hostname, timeout))

    def get_extra_info(self, info: str) -> Any:
        return self.inner.get_extra_info(info)


class _AsyncBackend(httpcore.AsyncNetworkBackend):
    def __init__(self, inner: Any) -> None:
        self.inner = inner

    async def connect_tcp(self, *args: Any, **kw: Any) -> Any:
        return _AsyncStream(await self.inner.connect_tcp(*args, **kw))

    async def connect_unix_socket(self, *args: Any, **kw: Any) -> Any:
        return _AsyncStream(await self.inner.connect_unix_socket(*args, **kw))

    async def sleep(self, seconds: float) -> None:
        await self.inner.sleep(seconds)


def install(client: Any) -> None:
    """Put the clock under every connection of an httpx client, through a proxy too. BEFORE `asks_first.install`, whose question then goes over
    it as well; `request`, `ask` and `begun` do it for a client that nobody did it for. The backend is httpcore's own part with no public way to
    it from httpx: where it is not found the body alone is timed."""
    for transport in (getattr(client, "_transport", None), *getattr(client, "_mounts", {}).values()):
        pool = getattr(transport, "_pool", None)
        if (inner := getattr(pool, "_network_backend", None)) is not None and not getattr(pool, "_collab_clock", False):
            pool._collab_clock = True
            pool._network_backend = (_AsyncBackend if hasattr(pool, "aclose") else _Backend)(inner)


class Taking:
    """The bytes of one answer as they come. `take` raises `Over`."""

    def __init__(self, encoding: str, maximum: int, within: float, clock: Clock | None = None) -> None:
        if encoding not in ("", "identity", "gzip"):
            raise Over("came in an encoding that was not asked for")
        self._maximum, self._clock, self._came = maximum, clock or Clock(within, lambda: 0.0), 0
        self._gunzip, self.data = zlib.decompressobj(16 + zlib.MAX_WBITS) if encoding == "gzip" else None, bytearray()

    def take(self, piece: bytes) -> None:
        self._clock.left()
        self._clock.body += len(piece)
        self._came += len(piece)
        if self._came > self._maximum:
            self._too_large()
        room = self._maximum - len(self.data)
        if self._gunzip is not None:
            try:
                piece = self._gunzip.decompress(piece, room + 1)
            except zlib.error as exc:
                raise Over("could not be unpacked") from exc
            if self._gunzip.unused_data:
                raise Over("went on behind its end")
        if len(piece) > room:
            self._too_large()
        self.data += piece

    def _too_large(self) -> None:
        most = self._maximum
        raise Over(f"was over {most // (1024 * 1024)} MiB" if most >= 1024 * 1024 else f"was over {most // 1024} KiB")

    def end(self) -> bytes:
        if self._gunzip is not None and not self._gunzip.eof:
            raise Over("ended before its end")
        return bytes(self.data)


def _answer(response: Any, data: bytes) -> Any:
    """The same answer with its whole body, for whoever reads `.json()`, `.text` and the headers."""
    import httpx
    kept = [(k, v) for k, v in response.headers.multi_items() if k.lower() not in ("content-encoding", "content-length", "transfer-encoding")]
    return httpx.Response(response.status_code, headers=kept, content=data, request=response.request)


def _whole(response: Any, taking: Taking) -> Any:
    return _answer(response, taking.end() if response.headers.get("content-encoding") and taking.data else bytes(taking.data))


def request(client: Any, method: str, url: str, *, headers: dict[str, str], maximum: int, within: float,
            waited: Callable[[], float] = lambda: 0.0, **how: Any) -> Any:
    """An `httpx.Client`'s answer. No redirect is followed: the token would go wherever one points."""
    install(client)
    with clocked(within, waited) as clock, client.stream(
            method, url, headers={"Accept-Encoding": "gzip", **headers}, follow_redirects=False, **how) as response:
        return _whole(response, taken(response, maximum, within, clock))


def taken(response: Any, maximum: int, within: float, clock: Clock) -> Taking:
    """The body of an answer that has begun."""
    taking = Taking(response.headers.get("content-encoding", ""), maximum, within, clock)
    for piece in response.iter_raw():
        taking.take(piece)
    return taking


async def ask(client: Any, method: str, url: str, *, headers: dict[str, str], maximum: int = SMALL, within: float, timeout: float,
              **how: Any) -> Any:
    """The same of an `httpx.AsyncClient`, for the listener."""
    install(client)
    with clocked(within) as clock:
        async with client.stream(method, url, headers={"Accept-Encoding": "gzip", **headers}, timeout=timeout, follow_redirects=False,
                                 **how) as response:
            taking = Taking(response.headers.get("content-encoding", ""), maximum, within, clock)
            async for piece in response.aiter_raw():
                taking.take(piece)
            return _whole(response, taking)


@contextlib.asynccontextmanager
async def begun(client: Any, opening: Any, within: float) -> AsyncIterator[Any]:
    """`opening`, an answer without an end of its own, whose HEAD has a time and a size all the same."""
    install(client)
    with clocked(within):
        answer = await opening.__aenter__()
    try:
        yield answer
    except BaseException as exc:
        if not await opening.__aexit__(type(exc), exc, exc.__traceback__):
            raise
    else:
        await opening.__aexit__(None, None, None)


async def events(response: Any, most: int = EVENT_MOST) -> AsyncIterator[Any]:
    """The events of a feed, none of them and no line of it over `most` bytes: `httpx_sse` keeps a line until it ends and an event until the
    empty line, and a host that sent neither had 1.4 GiB of a listener in five seconds. NO END OF ITS OWN: a feed is open for as long as the
    session is. Lines end as collab's hub ends them, with a line feed."""
    from httpx_sse import ServerSentEvent
    if "text/event-stream" not in response.headers.get("content-type", "").partition(";")[0]:
        raise Over("was no feed")
    if response.headers.get("content-encoding", "identity") != "identity":
        raise Over("came in an encoding that was not asked for")
    pieces: list[bytes] = []            # of the line that has not ended
    held, name, last, data = 0, "", "", []
    async for piece in response.aiter_raw():
        held += len(piece)
        *lines, rest = piece.split(b"\n")
        for line in lines:
            line = b"".join((*pieces, line)).removesuffix(b"\r").decode("utf-8", "replace")
            pieces.clear()
            if line:
                field, _, value = line.partition(":")
                value = value.removeprefix(" ")
                if field == "data":
                    data.append(value)
                elif field == "event":
                    name = value
                elif field == "id" and "\0" not in value:
                    last = value
            else:
                if name or data:
                    yield ServerSentEvent(event=name, data="\n".join(data), id=last)
                held, name, data = len(rest), "", []
        if rest:
            pieces.append(rest)
        if held > most:
            raise Over(f"had one event of over {most // (1024 * 1024)} MiB")


__all__ = ["Clock", "Over", "Taking", "ask", "begun", "clocked", "events", "install", "request", "taken"]
