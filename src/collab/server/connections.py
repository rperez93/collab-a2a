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
left answers nobody. So:

* a connection says its whole request head within `HEAD` seconds, and one that no
  participant's token came by its body within `paced.STRANGER`;
* there are `limit()` of them. When more come, one makes room: the one longest
  without a request, else the oldest whose request is NOBODY'S. Unfinished posts
  without a token counted as busy, and a thousand of them kept every member and
  the host out for as long as they stayed (review R10Q-1). So a stranger is never
  busy in the sense that protects it, and never makes a member's request end.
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


class Crowd:
    """The connections of one server, which of them are whose, and who makes room."""

    def __init__(self, most: int) -> None:
        self.most, self.here = most, {}         # the socket's peer -> its connection
        crowd = self

        class Bounded(AutoHTTPProtocol):        # type: ignore[misc, valid-type]
            """uvicorn's own protocol, with a time for a request's head."""

            late: Any = None
            since, owner = 0.0, ""

            def connection_made(self, transport: Any) -> None:
                super().connection_made(transport)
                self.since = self.loop.time()
                crowd.here[self.client] = self
                self.expect()
                if len(crowd.here) > crowd.most:
                    # NOT ITSELF: who it is, is known only by its request.
                    crowd.make_room(self)

            def waits(self) -> bool:
                """No request is being answered on it."""
                return self.cycle is None or self.cycle.response_complete

            def data_received(self, data: bytes) -> None:
                before = self.cycle
                super().data_received(data)
                if self.cycle is not before:    # a new request: nobody's until its token was read
                    self.since, self.owner = self.loop.time(), ""
                self.expect()

            def expect(self) -> None:
                if self.late is None and self.waits():
                    self.since = self.loop.time()
                    self.late = self.loop.call_later(HEAD, self.ended, self.cycle)

            def ended(self, was: Any) -> None:
                self.late = None
                if crowd.here.get(self.client) is not self or self not in self.connections:
                    return                      # gone, or no longer HTTP
                if self.cycle is was and self.waits():
                    self.transport.abort()
                else:
                    self.expect()

            def connection_lost(self, exc: Exception | None) -> None:
                if self.late is not None:
                    self.late.cancel()
                crowd.gone(self)
                super().connection_lost(exc)
        self.protocol = Bounded

    def gone(self, one: Any) -> None:
        if self.here.get(one.client) is one:
            del self.here[one.client]

    def end(self, one: Any) -> None:
        # TAKEN OFF HERE, not when its loss is told: all that came in one turn of
        # the loop would end the same one (review R9c-2). ABORTED: one merely
        # closed waits for its peer for good.
        self.gone(one)
        one.transport.abort()

    def drop(self, connection: object) -> None:
        """End one connection, and everything that waits in it."""
        if connection in self.here:
            self.end(self.here[connection])

    def make_room(self, new: Any) -> bool:
        """End one that is nobody's: the longest without a request, else the oldest."""
        others = [c for c in self.here.values() if c is not new and (c.waits() or not c.owner)]
        if others:
            self.end(min(others, key=lambda c: (not c.waits(), c.since)))
        return bool(others)

    def admit(self, connection: object, member: str) -> bool:
        """Whether this request, `member`'s or nobody's (""), is answered at all."""
        one = self.here.get(connection)
        if one is None:
            return True                         # served by something else, a test's client
        one.owner = member
        return len(self.here) <= self.most or self.make_room(one)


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


__all__ = ["CONNECTION", "Crowd", "behind_a_proxy", "limit"]
