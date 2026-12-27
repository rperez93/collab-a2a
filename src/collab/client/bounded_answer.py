"""What a host answers, read under three bounds: so many bytes, so long for the whole, so long with nothing coming.

THE HOST IS NOT BELIEVED TO STOP. A plain request keeps whatever comes until it ends, and has a limit only between two pieces: a megabyte a
second without end is memory without end, and a byte every ten seconds is a command that never returns. Three limits, three jobs: `maximum`
holds the memory, `within` the whole exchange, and the client's own timeout the silence between two pieces, which no clock here could
interrupt.

COMPRESSED OR NOT, WHAT COUNTS IS WHAT IT BECOMES: a kilobyte of gzip is a megabyte of zeros. It is taken apart a piece at a time and never
further than the bound.
"""

from __future__ import annotations

import time
import zlib
from typing import Any


class Over(Exception):
    """Past one of the bounds. In words that go behind «the hub's answer»."""


class Taking:
    """The bytes of one answer as they come. `take` raises `Over`."""

    def __init__(self, encoding: str, maximum: int, within: float) -> None:
        if encoding not in ("", "identity", "gzip"):
            raise Over("came in an encoding that was not asked for")
        self._maximum, self._within, self._until = maximum, within, time.monotonic() + within
        self._gunzip, self.data = zlib.decompressobj(16 + zlib.MAX_WBITS) if encoding == "gzip" else None, bytearray()

    def take(self, piece: bytes) -> None:
        if time.monotonic() > self._until:
            raise Over(f"was not at its end after {self._within:.0f} seconds")
        room = self._maximum - len(self.data)
        if self._gunzip is not None:
            try:
                piece = self._gunzip.decompress(piece, room + 1)
            except zlib.error as exc:
                raise Over("could not be unpacked") from exc
        if len(piece) > room:
            raise Over(f"was over {self._maximum // (1024 * 1024)} MiB")
        self.data += piece

    def end(self) -> bytes:
        if self._gunzip is not None and not self._gunzip.eof:
            raise Over("ended before its end")
        return bytes(self.data)


def _answer(response: Any, data: bytes) -> Any:
    """The same answer with its whole body, for whoever reads `.json()`, `.text` and the headers."""
    import httpx
    kept = [(k, v) for k, v in response.headers.multi_items() if k.lower() not in ("content-encoding", "content-length", "transfer-encoding")]
    return httpx.Response(response.status_code, headers=kept, content=data, request=response.request)


def request(client: Any, method: str, url: str, *, headers: dict[str, str], maximum: int, within: float, **how: Any) -> Any:
    """An `httpx.Client`'s answer. No redirect is followed."""
    with client.stream(method, url, headers={"Accept-Encoding": "gzip", **headers}, follow_redirects=False, **how) as response:
        taking = Taking(response.headers.get("content-encoding", ""), maximum, within)
        for piece in response.iter_raw():
            taking.take(piece)
        return _answer(response, taking.end() if response.headers.get("content-encoding") and taking.data else bytes(taking.data))


async def get(client: Any, url: str, *, headers: dict[str, str], maximum: int, within: float, timeout: float) -> Any:
    """The same of an `httpx.AsyncClient`, for the listener."""
    async with client.stream("GET", url, headers={"Accept-Encoding": "gzip", **headers}, timeout=timeout) as response:
        taking = Taking(response.headers.get("content-encoding", ""), maximum, within)
        async for piece in response.aiter_raw():
            taking.take(piece)
        return _answer(response, taking.end() if response.headers.get("content-encoding") and taking.data else bytes(taking.data))


__all__ = ["Over", "Taking", "get", "request"]
