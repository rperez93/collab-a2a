"""What stands in for the hub's side of a listener in tests that build one without a server."""

from __future__ import annotations

import contextlib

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
