"""What stands in for the hub's side of a listener in tests that build one without a server."""

from __future__ import annotations

import contextlib
import time

import httpx


class Told:
    """For a stand-in of the listener's `httpx.AsyncClient` with a `post` of its own: what the listener tells its hub goes out as a stream,
    since the answer is read under a bound (`daemon._tell`). `post` may answer with a status alone, or with nothing."""

    def stream(self, method, url, *, headers=None, json=None, timeout=None, **_):
        @contextlib.asynccontextmanager
        async def answered():
            answer = await self.post(url, headers=headers, json=json, timeout=timeout)
            yield httpx.Response(getattr(answer, "status_code", 200), stream=httpx.ByteStream(b"{}"), request=httpx.Request(method, url))
        return answered()


def feed_of(events, then=None):
    """The hub's answer on `/events`, with these (name, data) in it; `then` is awaited before its end."""
    class Feed(httpx.AsyncByteStream):
        async def __aiter__(self):
            for name, data in events:
                yield f"event: {name}\r\ndata: {data}\r\n\r\n".encode()
            if then is not None:
                await then()
    return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=Feed(), request=httpx.Request("GET", "http://hub/events"))


def between(monkeypatch, *, asked=None, change=None):
    """Between a real listener and its hub. EVERY REQUEST OF A LISTENER GOES OUT AS A STREAM, for its answers are read under a bound; `.get`, `.post` and
    `.request` of the client are asked for nothing any more, and a stand-in for one of those stood by and saw nothing. `asked` is a list for (when,
    method, address) of each. `change(path, said)` gives the JSON that the listener is to have in place of a 200's, or None for what was said; the feed
    is left alone."""
    real = httpx.AsyncClient.stream

    @contextlib.asynccontextmanager
    async def stream(self, method, url, **how):
        if asked is not None:
            asked.append((time.monotonic(), method, str(url)))
        async with real(self, method, url, **how) as answer:
            if change is None or answer.status_code != 200 or "json" not in answer.headers.get("content-type", ""):
                yield answer
                return
            await answer.aread()
            other = change(answer.request.url.path, answer.json())
            headers = {k: v for k, v in answer.headers.items() if k not in ("content-encoding", "content-length", "transfer-encoding", "etag")}
            yield httpx.Response(200, headers=headers, request=answer.request,
                                 stream=httpx.ByteStream(answer.content if other is None else httpx.Response(200, json=other).content))
    monkeypatch.setattr(httpx.AsyncClient, "stream", stream)
