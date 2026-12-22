"""Which connection a request came by, and how to end it.

A peer that takes nothing loses its connection (`paced`, `replica_routes`). ASGI
has no word for that, so the server is asked, and the request must say which
connection it came by. `scope["client"]` does not: uvicorn puts the address of
`X-Forwarded-For` there, with port 0, whenever the peer is on loopback – every
request through `collab proxy` or a tunnel. Nothing matched, nothing was ended,
and 120 stalled answers stayed for as long as their peer liked (review R10P-3).

THE FORWARDED ADDRESS IS STILL WANTED: `/join` and the identity check count tries
by it, and without it everybody behind a tunnel is one caller. So both are kept.

HOW MANY MAY BE OPEN. Nothing said, and uvicorn waits for a first request for
ever: 300 connections that said nothing were all there after 30 s, by nobody the
hub knows. They cost no memory to speak of (an open feed is 48 KiB, one that
says nothing less than 1), but each is a descriptor, and a hub that has none
left answers nobody. Three rules:

* a connection says its whole request head within `HEAD` seconds;
* there are `limit()` of them; when more come, the one that has waited longest
  without a request makes room, and where every one is busy the new one is
  answered 503. Being silent keeps nobody out, which a plain limit would do
  (`standby_main.Door`, review R9-5);
* one participant has `paced.OPEN` of those, so that a few cannot have them all.
"""

from __future__ import annotations

import os
from typing import Any

from uvicorn.protocols.http.auto import AutoHTTPProtocol

#: Where a request's scope names its connection: the socket's own peer, host and
#: port, taken before any header is read. No two open connections share one.
CONNECTION = "collab.connection"


#: Seconds from an open connection to the end of a request's head, the next one's
#: on a connection kept open included. A tunnel sends a head whole.
HEAD = 20.0

#: Open connections at most: 1,000 feeds are 47 MiB. One through the hub's own TLS
#: listener is three descriptors in this process, so a quarter of what there is.
MOST = 1000


def limit() -> int:
    """How many connections this process may have open, its descriptors asked for
    first: the usual 1,024 (256 on a Mac) would leave few."""
    try:
        import resource
    except ImportError:                         # Windows counts none
        return MOST
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    for want in (4 * MOST + 96, 4 * MOST // 2):
        if soft == resource.RLIM_INFINITY or soft >= want:
            break
        try:
            resource.setrlimit(resource.RLIMIT_NOFILE, (want, hard))
        except (ValueError, OSError):
            continue
        soft = want
    return MOST if soft == resource.RLIM_INFINITY else max(32, min(MOST, soft // 4))


def bounded(most: int) -> type:
    """uvicorn's own protocol, with the first two rules. Serve it with
    `limit_concurrency=most + 1`, which answers 503 when all are busy."""

    class Bounded(AutoHTTPProtocol):            # type: ignore[misc, valid-type]
        _late: Any = None
        _since = 0.0

        def connection_made(self, transport: Any) -> None:
            super().connection_made(transport)
            self._since = self.loop.time()
            self._expect()
            if len(self.connections) > most:
                # Not itself: where every other is busy it stays to be told so.
                silent = [c for c in self.connections if c is not self and c.waits()]
                if silent:
                    first = min(silent, key=lambda c: c._since)
                    # TAKEN OFF HERE, not when its loss is told: all that came in
                    # one turn of the loop would end the same one (review R9c-2).
                    self.connections.discard(first)
                    first.transport.abort()

        def waits(self) -> bool:
            """No request is being answered on it."""
            return self.cycle is None or self.cycle.response_complete

        def data_received(self, data: bytes) -> None:
            super().data_received(data)
            self._expect()

        def _expect(self) -> None:
            if self._late is None and self.waits():
                self._since = self.loop.time()
                self._late = self.loop.call_later(HEAD, self._ended, self.cycle)

        def _ended(self, was: Any) -> None:
            self._late = None
            if self not in self.connections:    # gone, or no longer HTTP
                return
            if self.cycle is was and self.waits():
                self.transport.abort()
            else:
                self._expect()

        def connection_lost(self, exc: Exception | None) -> None:
            if self._late is not None:
                self._late.cancel()
            super().connection_lost(exc)
    return Bounded


def behind_a_proxy(app: Any) -> Any:
    """`app` with the forwarded address as its client, as uvicorn's `proxy_headers`
    gives it, and the connection beside it. Serve it with `proxy_headers=False`."""
    from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware
    inner = ProxyHeadersMiddleware(app, trusted_hosts=os.environ.get("FORWARDED_ALLOW_IPS", "127.0.0.1"))

    async def served(scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "lifespan":
            scope[CONNECTION] = scope.get("client")
        await inner(scope, receive, send)
    return served


def dropper(server: Any) -> Any:
    """What ends one connection of `server`, with everything that waits in it."""
    def drop(connection: object) -> None:
        if connection is None:
            return
        for protocol in list(server.server_state.connections):
            if getattr(protocol, "client", None) == connection:
                # ABORTED: one merely closed waits for its peer for good.
                protocol.transport.abort()
    return drop


__all__ = ["CONNECTION", "behind_a_proxy", "bounded", "dropper", "limit"]
