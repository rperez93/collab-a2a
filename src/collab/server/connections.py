"""Which connection a request came by, and how to end it.

A peer that takes nothing loses its connection (`paced`, `replica_routes`). ASGI
has no word for that, so the server is asked, and the request must say which
connection it came by. `scope["client"]` does not: uvicorn puts the address of
`X-Forwarded-For` there, with port 0, whenever the peer is on loopback – every
request through `collab proxy` or a tunnel. Nothing matched, nothing was ended,
and 120 stalled answers stayed for as long as their peer liked (review R10P-3).

THE FORWARDED ADDRESS IS STILL WANTED: `/join` and the identity check count tries
by it, and without it everybody behind a tunnel is one caller. So both are kept.
"""

from __future__ import annotations

import os
from typing import Any

#: Where a request's scope names its connection: the socket's own peer, host and
#: port, taken before any header is read. No two open connections share one.
CONNECTION = "collab.connection"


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


__all__ = ["CONNECTION", "behind_a_proxy", "dropper"]
