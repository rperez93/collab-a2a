"""Which connection a request came by, and how to end it.

A peer that takes nothing loses its connection (`paced`, `replica_routes`). ASGI
has no word for that, so the server is asked, and the request must say which
connection it came by. `scope["client"]` does not: uvicorn puts the address of
`X-Forwarded-For` there, with port 0, whenever the peer is on loopback – every
request through the shared proxy or a tunnel. Nothing matched, nothing was ended,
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
  busy in the sense that protects it, and never makes a member's request end;
* where every one is a participant's, whoever has MOST open ends its oldest for
  one who has fewer, and for the host always. Four with 64 feeds each had all of
  256, and the host's request to remove one of them was answered 503 (review
  R10Q-2). The host's own are never the ones that end.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import socket
import struct
from typing import Any

from uvicorn.protocols.http.auto import AutoHTTPProtocol

from .unheard import UNHEARD_SECONDS

#: Where a request's scope names its connection: BOTH ENDS of the socket, taken before
#: any header is read. No two open connections share those. The peer's end alone two do,
#: where the hub is reached at two addresses of its machine (`--bind 0.0.0.0`): one port
#: over there may connect to each. The second took the first one's place, which was then
#: never counted, timed or ended: 681 ports to six addresses had all 4,096 descriptors of
#: a hub in four seconds, and its host got no answer (review R32-1).
CONNECTION = "collab.connection"


#: Seconds from an open connection to the end of a request's head, the next one's
#: on a connection kept open included. A tunnel sends a head whole.
HEAD = 20.0

#: Seconds in which a peer must take something of what is sent to it.
STALLED = 20.0

#: And in which one must whose system has taken `ROOMY` bytes of the answer. THE HUB IS NOT TOLD WHAT A PROGRAM READS, only
#: when its system has room again, and one with a large receive buffer says so in large steps. With 1 MiB asked for, a
#: reader that never paused was silent for 33 s at 12 KB/s, 50 at 8 and 66 at 6, and at 20 s all were cut off in the middle
#: of a file (2026-12-27; GitHub's runners too). So one that reads nothing and has such a buffer is kept this long as well:
#: until then the two look the same. STILL CUT OFF: a slower one, one with much more room (4 MiB: 196 s of silence at
#: 12 KB/s), and below some 3 KB/s one whose system took less than `ROOMY` (44 s at 3 KB/s), which has `STALLED`.
STALLED_ROOMY, ROOMY = 80.0, 256 * 1024

#: Bytes a second below which a peer counts as taking nothing, unless it took all there was. «Any at all» let one that
#: takes 3,000 bytes every 9 s, with 4 KiB of room, hold megabytes for as long as it liked.
TAKES = 1024

#: What a head and the sizes of chunks may weigh in what still waits for a peer: they are in it, and not in what was handed over.
AROUND = 4096

#: Seconds in which one just accepted is expected to begin its request.
NEW = 1.0

#: Open connections at most: 1,000 feeds are 47 MiB. One through the hub's own TLS
#: listener is three descriptors in this process, so a quarter of what there is.
MOST = 1000


def limit() -> int:
    """How many connections this process may have open, its descriptors asked for
    first: the usual 1,024 (256 on a Mac) would leave few.

    A tunnel started again later inherits the higher number (review R10Q-4) and is
    left with it: it is a ceiling, not a use, and programs written in Go, as ngrok
    is, ask theirs up to the hard limit themselves when they start."""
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


def ends(scope: Any) -> tuple[Any, Any]:
    """Both ends of the socket a request came by, as the server gives them."""
    return tuple(scope.get("client") or ()), tuple(scope.get("server") or ())


class Crowd:
    """The connections of one server, which of them are whose, and who makes room."""

    def __init__(self, most: int) -> None:
        self.most, self.here = most, {}         # both ends of a socket -> its connection
        crowd = self

        class Bounded(AutoHTTPProtocol):        # type: ignore[misc, valid-type]
            """uvicorn's own protocol, with a time for a request's head."""

            late: Any = None
            since, owner, host = 0.0, "", False
            shows = False                       # nobody's yet, and has shown a token that nobody has looked at (the proxy)
            carried = False                     # its request changes something and has arrived whole (`carries`)
            ends: Any = None
            cut = False                         # ended by a rule here, and not by its peer
            handed, began = 0, 0                # bytes of answers given to it, and how many were taken before this answer
            look: Any = None                    # the timer that looks whether its peer takes them (`Crowd.watch`)
            seen: Any = None                    # what the last look found that found something taken
            longer = False                      # the system's own limit is raised for it

            def connection_made(self, transport: Any) -> None:
                super().connection_made(transport)
                self.since = self.loop.time()
                self.ends = ends({"client": self.client, "server": self.server})
                crowd.here[self.ends] = self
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
                    self.since, self.owner, self.host, self.carried, self.shows = self.loop.time(), "", False, False, False
                self.expect()

            def expect(self) -> None:
                if self.late is None and self.waits():
                    self.since = self.loop.time()
                    self.late = self.loop.call_later(HEAD, self.ended, self.cycle)

            def ended(self, was: Any) -> None:
                self.late = None
                if crowd.here.get(self.ends) is not self or self not in self.connections:
                    return                      # gone, or no longer HTTP
                if self.cycle is was and self.waits() and not crowd.unsent(self.ends):
                    self.transport.abort()
                else:
                    self.expect()

            def timeout_keep_alive_handler(self) -> None:
                """NOT WHILE ITS PEER STILL TAKES THE ANSWER. To the server an answer is done when the last of it was handed to
                the system, megabytes before its peer has it; five seconds later it closed the connection, and what was left
                had the system's 45 s: a reader at 6 KB/s got 2.07 of 3.5 MB. `ended` above goes by the same."""
                if crowd.unsent(self.ends):
                    self.timeout_keep_alive_task = self.loop.call_later(self.timeout_keep_alive, self.timeout_keep_alive_handler)
                    return
                super().timeout_keep_alive_handler()

            def connection_lost(self, exc: Exception | None) -> None:
                if self.late is not None:
                    self.late.cancel()
                crowd.gone(self)
                super().connection_lost(exc)
        self.protocol = Bounded

    def gone(self, one: Any) -> None:
        if (look := getattr(one, "look", None)) is not None:
            look.cancel()
            one.look = None
        if self.here.get(one.ends) is one:
            del self.here[one.ends]

    def end(self, one: Any) -> None:
        # TAKEN OFF HERE, not when its loss is told: all that came in one turn of
        # the loop would end the same one (review R9c-2). ABORTED: one merely
        # closed waits for its peer for good.
        self.gone(one)
        one.cut = True
        one.transport.abort()

    def drop(self, connection: object) -> None:
        """End one connection, and everything that waits in it.

        IN THE SYSTEM TOO. A socket closed with something unsent stays there with all of it for as long as the system's limit
        allows, 40 of them with 102 MiB for 20 s after they were cut, outside every count here. NOT IN `end`: that also makes
        room with connections whose answer is given and still on its way, and a reset would cut that answer off."""
        if connection in self.here:
            one = self.here[connection]
            with contextlib.suppress(AttributeError, OSError):
                one.transport.get_extra_info("socket").setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
            self.end(one)

    def carries(self, connection: object, still: bool = True) -> None:
        """The request on it is being CARRIED OUT, and no rule here ends it any more: 36 of 36 messages that were cut
        off, to make room for others of their sender, had been stored, and were reported as failed (review R32-2)."""
        if connection in self.here:
            self.here[connection].carried = still

    def unsent(self, connection: object) -> int | None:
        """Bytes its peer has not taken yet, here and in the system; None for one that is gone."""
        one = self.here.get(connection)
        if one is None:
            return None
        left, held = one.transport.get_write_buffer_size(), one.transport.get_extra_info("socket")
        try:
            import fcntl
            import termios
            left += struct.unpack("i", fcntl.ioctl(held.fileno(), termios.TIOCOUTQ, bytes(4)))[0]
        except (ImportError, AttributeError, OSError, ValueError):
            pass                                # a system that does not say: ours alone
        return left

    def silence(self, one: Any, seconds: float) -> None:
        """How long the SYSTEM lets this one take nothing (`unheard`). After those 45 s it ends one without room too,
        though that peer answers every question: with no word here they were gone at 47 s."""
        option = getattr(socket, "TCP_USER_TIMEOUT", None)
        if option is not None:
            with contextlib.suppress(AttributeError, OSError):
                one.transport.get_extra_info("socket").setsockopt(socket.IPPROTO_TCP, option, int(seconds * 1000))

    def timed(self, connection: object, send: Any) -> Any:
        """`send`, whose connection ends when its peer takes NOTHING, or next to it (`TAKES`), for `STALLED` seconds, or
        for `STALLED_ROOMY`. A timer and no `wait_for`: this is every event of every feed."""
        if (one := self.here.get(connection)) is not None:
            one.began = one.handed - (self.unsent(connection) or 0)     # by the answers before this one

        async def sent(message: dict[str, Any]) -> None:
            if one is not None:
                one.handed += len(message.get("body") or b"")
                if one.look is None and self.here.get(connection) is one:
                    one.seen, one.look = None, asyncio.get_running_loop().call_later(1.0, self.watch, connection, one)
            await send(message)
        return sent

    def watch(self, connection: object, one: Any) -> None:
        """Does its peer take what waits for it? Asked again until nothing waits.

        FOR AS LONG AS THAT, and not while a `send` waits: the last megabytes of an answer are in the system when the last
        `send` returns. Nobody looked at those, and the system's own 45 s ended readers at 4 to 6 KB/s in the tail of a
        file (review of the slow reader, 2). One timer a connection, however many events it is sent meanwhile.

        ASKED OF THE SOCKET when the time is up. That there is no room yet for the next
        part does not say it: Linux says «room» when a third of what it holds is gone,
        it held 3.6 MB, and a file read without a pause at 45 KB/s was cut off (R10R-1)."""
        one.look = None
        left, at = self.unsent(connection), one.loop.time()
        if not left or self.here.get(connection) is not one:
            if one.longer:
                one.longer = False
                self.silence(one, UNHEARD_SECONDS)
            return
        took = one.handed - left
        # ALL THAT WAITED AT THE LAST LOOK IS GONE, or enough of it: a feed whose few bytes are on their way at each look by
        # chance takes less than `TAKES`, and is no stalled one.
        if one.seen is None or took + AROUND >= one.seen[1] or took - one.seen[0] >= TAKES * (at - one.seen[2]):
            one.seen = took, one.handed, at
        else:
            most = STALLED_ROOMY if took - one.began >= ROOMY else STALLED
            # Half a second of grace: a timer may be early by a clock's tick, and would then wait for a whole look more.
            if at - one.seen[2] + 0.5 >= most:
                self.drop(connection)
                return
            if not one.longer:                  # ours ends it first, also where nobody is there any more
                one.longer = True
                self.silence(one, STALLED_ROOMY + STALLED)
        # MORE OFTEN ONCE IT STALLS, so that the system's own limit is back soon after it has the answer.
        one.look = one.loop.call_later(2.0 if one.longer else STALLED, self.watch, connection, one)

    def make_room(self, new: Any) -> None:
        """End one that is nobody's, where there are too many: the longest without a
        request, else the oldest whose request is nobody's, those that show a token after those that show none.

        One that came in this moment is not «without a request» yet: what comes in one
        turn of the loop would each end the one before it, a member's among them. For
        those there is an eighth over the number, and beyond that they go too."""
        now, full, rows = new.loop.time(), len(self.here) > self.most + self.most // 8, []
        for c in self.here.values():
            if c is new or (c.owner or c.carried) and not c.waits():
                continue
            rank = (2 if c.shows else 1) if not c.waits() else 0 if now - c.since >= NEW else 3
            if rank < 3 or full:
                rows.append((rank, c.since, id(c), c))
        if rows:
            self.end(min(rows)[3])

    def share(self, new: Any) -> bool:
        """End the oldest of the participant with most open, if this one has fewer: the oldest that may be."""
        open_now: dict[str, list[Any]] = {}
        for c in self.here.values():
            if not c.host:
                open_now.setdefault(c.owner, []).append(c)
        most = max(open_now.values(), key=len, default=[])
        if not new.owner or not most or not (new.host or len(most) > len(open_now[new.owner])):
            return False
        ends = [c for c in most if not c.carried]
        if not ends:
            return False
        self.end(min(ends, key=lambda c: c.since))
        return True

    def owned(self, connection: object, member: str) -> None:
        """The request on it turned out to be a participant's after it was let in: the proxy hears it of the hub."""
        if connection in self.here:
            self.here[connection].owner = member

    def admit(self, connection: object, member: str, host: bool = False, shows: bool = False) -> bool:
        """Whether this request, `member`'s or nobody's (""), is answered at all."""
        one = self.here.get(connection)
        if one is None:
            return True                         # served by something else, a test's client
        one.owner, one.host, one.shows = member, host, shows
        if len(self.here) <= self.most:
            return True
        self.make_room(one)
        # ONLY PARTICIPANTS' REQUESTS fill it for a participant: strangers who came
        # in this moment are no reason to end a member's feed.
        busy = sum(1 for c in self.here.values() if c.owner and not c.waits())
        return busy < self.most + bool(member) or self.share(one)


def behind_a_proxy(app: Any, crowd: Crowd) -> Any:
    """`app` with the forwarded address as its client, as uvicorn's `proxy_headers`
    gives it, and the connection beside it. Serve it with `proxy_headers=False`.

    THE TIME FOR AN ANSWER TO BE TAKEN is kept here, in front of everything: a wrong
    token's 401 and a former host's 503 never reach the layer that paces (R10R-2)."""
    from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware
    inner = ProxyHeadersMiddleware(app, trusted_hosts=os.environ.get("FORWARDED_ALLOW_IPS", "127.0.0.1"))

    async def served(scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "lifespan":
            scope[CONNECTION] = ends(scope)
            send = crowd.timed(scope[CONNECTION], send)
        await inner(scope, receive, send)
    return served


__all__ = ["CONNECTION", "Crowd", "STALLED", "STALLED_ROOMY", "behind_a_proxy", "ends", "limit"]
