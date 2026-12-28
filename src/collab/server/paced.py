"""Large answers sent as fast as they are taken, and few at a time for one caller.

An answer was given to its connection whole. A caller that asked and never read
kept it in the HUB's memory for as long as it kept the connection, and nothing
counted how many: with 500 long messages in the log one `GET /history` is 11.8
MB, and sixty unread ones took a hub from 118 to 1,054 MiB. Any member could,
guests included. (`replica_routes.Paced` is the same cure for a standby's copy,
which is sealed for one peer and has a tighter count of its own.)

IN FRONT OF EVERY ROUTE, so that one added later is covered. What answers before
it, the authority gate and authentication, answers in a sentence. Three rules, and
only for a body larger than `PIECE` – almost no answer is:

* it goes out piece by piece, each once the one before was taken;
* a peer that takes nothing for `STALLED` seconds, or takes it more slowly than
  `SLOWEST`, loses the connection and what waits in it;
* one caller has at most `CALLER` bytes under way, and all together `ALL`. More
  is refused with 429 – not queued, a queue is the same memory. One answer is
  always let through to a participant that has none, however large.

And for every READ of a member: at most `WORKED_ON` are being answered at the same
time. It ends with the answer's head, so an open event feed counts for nothing.
Not for a write: its body arrives as slowly as its sender likes, and four slow
uploads were a member's four turns – its other requests, its daemon's among them,
waited for minutes or for ever (review R10P-2). A turn taken only once a body had
arrived could be waited for by a route that holds a lock which the four with a
turn want. And writes answer in a few hundred bytes, A2A's included – but for
`/join`, whose snapshot was 460 KB in a full session: ten a minute for one
address, sent piece by piece and cut off like the rest.

WHO A CALLER IS: the participant its token was accepted for, which is why this
stands behind authentication. The digest of its header came before, and one
token has as many spellings as it has spaces in front: sixty of them were sixty
callers, each with an answer let through whatever the total was, and the hub
was at 989 MiB again (review R10P-1). Without a participant, its address – and
then nothing is let through beyond the total: addresses cost nothing.

EVERYTHING ELSE, small answers, the event feed and file downloads, goes out as it
is made and waits for its peer – no longer than `STALLED` for one that takes none
of it, which `connections.Crowd.timed` sees to, for what never comes this far too.
Without that, 300 small answers asked for on one connection and never read kept
it busy for as long as their peer liked, with no token (review R10Q-3).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import time
from collections import deque
from typing import Any

from ..protocol import EXT_PREFIX, MAX_FILE_BYTES
from .connections import CONNECTION, STALLED

#: A body up to this is passed on as it is. It is also what one write leaves
#: waiting in a connection at most.
PIECE = 64 * 1024

#: Bytes under way for one caller, and for all. A daemon that comes back reads a
#: page of the log and a snapshot side by side: far below the first.
CALLER, ALL = 32 * 1024 ** 2, 128 * 1024 ** 2

#: Reads of one member worked on at once; the rest wait their turn, which
#: holds nothing yet. The size of an answer is known only when it is made, and
#: twenty made at the same moment were 200 MiB before any could be refused.
WORKED_ON = 4

#: Requests of one participant open at once, feeds and uploads included. When there
#: are more its oldest FEED ends, if it has more than one: after a broken line that is
#: one whose other end is gone, and refusing the new one would keep its daemon out until
#: the system gave the dead ones up. A daemon has one feed and a few requests, and that
#: one is not taken from it. Else the oldest of which nothing has moved for `HUNG` seconds,
#: neither on its way here nor of its answer: a slow file is no dead one. NEVER ONE
#: THAT CHANGES SOMETHING AND HAS ARRIVED: it is done by the time it could be ended, and
#: 36 of 36 messages that were cut had been stored. Where there is none of these the new
#: one waits for a place, `WAIT` seconds at most and `WAITING` of them, and is then
#: refused before anything of it is done. Refused at once, 97 of 200 `collab send` that
#: somebody ran side by side failed; a place comes free every few milliseconds.
OPEN, HUNG = 64, 5.0
WAITING, WAIT = 256, 10.0

#: What a member's request may weigh: a file as large as one may be, with what goes
#: around it, and anything else. The largest of those that we send is a published
#: skill, 1 MiB. The framework reads a body whole before the route sees it, and eight
#: of 200 MB, the last part never sent, were 2 GB of the hub's memory (review R32-3).
FILE_BODY, BODY = MAX_FILE_BYTES + 1024 ** 2, 4 * 1024 ** 2

#: What of a file is in memory before the framework begins to write it to the disk.
IN_MEMORY = 1024 ** 2

#: Seconds in which some more of a member's body arrives. Its line may be slow.
ARRIVING = 60.0

#: Seconds in which a request that is no participant's has arrived whole. Only
#: `/join` had one: the framework reads a body before the route asks who is calling.
STRANGER = 10.0

#: The slowest rate at which a large answer is still sent, in bytes a second, after
#: a minute's grace.
SLOWEST, GRACE = 32 * 1024, 60.0


class _Asked:
    """One request, and whether the hub has begun to carry it out: from then on nobody ends it to make room."""

    __slots__ = ("connection", "crowd", "one", "writes", "bodyless", "carried", "kept", "moved", "whole", "answered", "feed", "left")

    def __init__(self, scope: Any, crowd: Any) -> None:
        self.connection, self.crowd, self.carried, self.kept = scope.get(CONNECTION), crowd, False, 0
        self.moved, self.whole, self.answered = time.monotonic(), False, False
        self.feed, self.left = False, None      # `feed`: its answer has begun and has no end yet
        self.one = crowd.here.get(self.connection) if crowd is not None else None
        self.writes = scope.get("method") not in ("GET", "HEAD", "OPTIONS")
        # Without a body a route may do its work and never ask for one.
        self.bodyless = not any(name == b"transfer-encoding" or name == b"content-length" and value.strip() != b"0"
                                for name, value in scope.get("headers") or ())

    @property
    def hangs(self) -> bool:
        """Has nothing of it moved for so long that another of its member's may have its place?

        COUNTED FROM THE LAST PART THAT ARRIVED OR WAS TAKEN, and not from when it was asked: two files at 60 KB/s were
        cut off as soon as their sender had more than 64 requests open (review R33-1). Whether an answer is being
        taken is asked of the socket, and needs two looks: the system holds megabytes of it, and says «room» seldom.
        While the hub itself is at work on it, nobody hangs."""
        now = time.monotonic()
        if self.feed or self.carried and not self.answered or self.whole and not self.answered:
            return False
        if self.answered:
            left = self.crowd.unsent(self.connection) if self.crowd is not None else None
            if left != self.left:
                self.left, self.moved = left, now
        return now - self.moved > HUNG

    @property
    def cut(self) -> bool:
        """Was its connection ended to make room? Its body may be here all the same, read before."""
        return self.one is not None and self.one.cut

    def carry(self, still: bool = True) -> None:
        if self.writes and self.carried is not still:
            self.carried = still
            if self.crowd is not None:
                self.crowd.carries(self.connection, still)


class PacedAnswers:
    """Plain ASGI, for the reason `app.AuthorityGate` gives."""

    def __init__(self, app: Any) -> None:
        self.app = app
        self.under_way: dict[str, int] = {}
        self.arrived: dict[str, int] = {}       # a member -> bytes of its requests' bodies that are kept
        self.open: dict[str, dict[object, _Asked]] = {}    # a member -> its open requests, oldest first
        self.waiting: dict[str, deque[Any]] = {}        # a member -> its requests that wait for a place, first come first
        self.turns: dict[str, list[Any]] = {}     # a member -> [its turns, requests that hold or want one]

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        member = getattr(scope.get("user"), "id", "")
        crowd = _crowd(scope)
        if crowd is not None and not crowd.admit(scope.get(CONNECTION), member, getattr(scope.get("user"), "is_host", False)):
            await _say(send, 503, "this hub has all the connections it keeps; try again shortly")
            return
        asked = _Asked(scope, crowd)
        if not member:
            await self._received(scope, receive, send, "", asked, lambda: True)
            return
        mine = self.open.setdefault(member, {})
        try:
            if not await self._place(scope, member, mine):
                await _say(send, 503, f"{OPEN} of your requests are being carried out; nothing was done of this one, ask again",
                           (b"retry-after", b"1"))
                return
            if asked.cut:                       # ended meanwhile, to make room for somebody else
                return
            asked.moved = time.monotonic()      # what it waited for its place is not its own doing
            mine[asked] = asked
            await self._received(scope, receive, send, member, asked, lambda: asked in mine)
        finally:
            mine.pop(asked, None)
            if member in self.waiting:
                self.waiting[member][0].set()
            if not mine and self.open.get(member) is mine and member not in self.waiting:
                del self.open[member]

    def _free(self, scope: Any, mine: dict[object, _Asked]) -> bool:
        """Is there a place among these: one that is free, or that another has to give up."""
        if len(mine) >= OPEN:
            feeds, hung = [one for one in mine if one.feed], [one for one in mine if one.hangs]
            old = feeds[0] if len(feeds) > 1 else hung[0] if hung else None
            if old is None:
                return False
            _drop(scope, mine.pop(old).connection)
        return True

    async def _place(self, scope: Any, member: str, mine: dict[object, _Asked]) -> bool:
        """A place for one more request of this member's, or one that comes free in time. FIRST COME, FIRST SERVED: a
        newcomer goes behind those who wait, and takes no place that was freed for them (review R33-3)."""
        queue = self.waiting.get(member)
        if not queue and self._free(scope, mine):
            return True
        if queue and len(queue) >= WAITING:
            return False
        queue, me, until = self.waiting.setdefault(member, deque()), asyncio.Event(), time.monotonic() + WAIT
        queue.append(me)
        try:
            while not (queue[0] is me and self._free(scope, mine)):
                left = until - time.monotonic()
                if left <= 0:
                    return False
                me.clear()
                # A look at least every second: one that hangs is known by two of them.
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(me.wait(), min(left, 1.0))
            return True
        finally:
            queue.remove(me)
            if queue:
                queue[0].set()
            else:
                self.waiting.pop(member, None)

    async def _received(self, scope: Any, receive: Any, send: Any, member: str, asked: _Asked, wanted: Any) -> None:
        """`_answer`, with a body that arrives in its time and is no larger than it may be."""
        # WITHOUT A BODY IT HAS ARRIVED. A feed is read by two at once, who both wait for its end; under Python 3.10 the second came in before the first had
        # its message, was held to the time of a body, and every feed was ended after a minute.
        until, whole, said, refused, size = time.monotonic() + STRANGER, asked.bodyless, False, False, 0
        a_file = scope.get("method") == "POST" and scope.get("path", "") in (EXT_PREFIX + "/files", EXT_PREFIX + "/files/by-id")
        most = FILE_BODY if a_file else BODY

        async def no_more(status: int, detail: str) -> dict[str, Any]:
            nonlocal whole, refused
            whole = refused = True
            if not said:
                await _say(send, status, detail)
            return {"type": "http.disconnect"}

        async def in_time() -> Any:
            nonlocal whole, size
            if whole:
                return await receive()
            try:
                message = await asyncio.wait_for(receive(), ARRIVING if member else max(0.0, until - time.monotonic()))
            except asyncio.TimeoutError:
                return await no_more(408, "the request did not arrive in time")
            asked.moved = time.monotonic()
            if message["type"] == "http.request" and member:
                size += (more := len(message.get("body") or b""))
                if a_file:                      # goes to the disk as it comes, after the first of it
                    more = max(0, min(size, IN_MEMORY) - (size - more))
                kept = self.arrived.get(member, 0) + more
                # WHAT IS SMALL ALWAYS PASSES: whoever fills the total keeps nobody's messages out.
                if size > most or size > PIECE and (kept > CALLER or sum(self.arrived.values()) + more > ALL):
                    said_why = (f"the request is over {(MAX_FILE_BYTES if a_file else BODY) // 1024 ** 2} MB" if size > most else
                                "too much of your other requests has not arrived whole yet; ask again when it has")
                    # HEARD OUT, and dropped as it comes, if it is only somewhat too large: hung up on while it
                    # still sends, an honest client sees a broken connection and not the sentence that says why.
                    while message.get("more_body") and size <= 4 * most:
                        try:
                            message = await asyncio.wait_for(receive(), ARRIVING)
                        except asyncio.TimeoutError:
                            break
                        size, asked.moved = size + len(message.get("body") or b""), time.monotonic()
                    return await no_more(413, said_why)
                if more:
                    self.arrived[member] = kept
                    asked.kept += more
            if asked.cut and not asked.carried:
                return await no_more(503, "ended to make room")     # said to nobody; and nothing of it is done
            whole = message["type"] != "http.request" or not message.get("more_body")
            if whole:
                asked.whole = True
                asked.carry()
            return message

        async def once(message: dict[str, Any]) -> None:
            nonlocal said
            if not refused:                 # it has its answer
                said = True
                if not asked.answered:
                    asked.answered, asked.moved = True, time.monotonic()
                await send(message)
                if message["type"] == "http.response.start" and not _length(message) and message.get("status", 0) not in (204, 304):
                    # A STREAM, as A2A gives one to a POST: its peer has been told how it went, and
                    # from here on it is a feed. Sixty-four dead ones would keep a member out for good.
                    asked.carry(False)
                    asked.feed = True
        if asked.bodyless:
            asked.whole = True
            asked.carry()
        try:
            await self._answer(scope, in_time, once, member, wanted)
        except Exception:                   # noqa: BLE001 – the route's, about a peer that «went»
            if not refused:
                raise
        finally:
            if asked.kept:
                left = self.arrived[member] - asked.kept
                if left > 0:
                    self.arrived[member] = left
                else:
                    del self.arrived[member]

    async def _answer(self, scope: Any, receive: Any, send: Any, member: str, wanted: Any) -> None:
        who = member or f"address {(scope.get('client') or ('',))[0]}"      # an id has no space in it
        started: list[dict[str, Any]] = []      # the head of a large answer, until its body is let through
        refused, reading = False, scope.get("method") in ("GET", "HEAD")

        async def paced(message: dict[str, Any]) -> None:
            nonlocal refused
            if refused:
                return
            if message["type"] == "http.response.start" and _length(message) > PIECE:
                started.append(message)     # it may be refused yet
                return
            if message["type"] != "http.response.body":
                await send(message)
                return
            body = message.get("body", b"")
            if len(body) <= PIECE:
                if started:
                    await send(started.pop())
                await send(message)
                return
            mine = self.under_way.get(who, 0)
            # ONLY A READ IS REFUSED: whatever else was asked is done by now, and
            # «ask again» would have it done twice. And only while the head has
            # not gone out: after it there is no other answer to give.
            full = mine + len(body) > CALLER or sum(self.under_way.values()) + len(body) > ALL
            if reading and started and full and (mine or not member):
                refused = True
                started.clear()
                del body, message
                await _refuse(send)
                return
            self.under_way[who] = mine + len(body)
            try:
                if started:
                    await send(started.pop())
                await _pieces(scope, send, message, body)
            finally:
                left = self.under_way[who] - len(body)
                if left > 0:
                    self.under_way[who] = left
                else:
                    del self.under_way[who]
        # A MEMBER'S OWN TURNS, FOR READS: they wait for no body. Not for somebody the hub does not know: behind a
        # tunnel they are one address, and a few slow strangers would keep out the rest.
        if not member or not reading:
            await self.app(scope, receive, paced)
        else:
            turn = self.turns.setdefault(who, [asyncio.Semaphore(WORKED_ON), 0])
            turn[1] += 1
            holding = False

            def let_go() -> None:
                nonlocal holding
                if holding:
                    holding = False
                    turn[0].release()

            async def counted(message: dict[str, Any]) -> None:
                if message["type"] == "http.response.start":
                    let_go()
                await paced(message)
            try:
                await turn[0].acquire()
                holding = True
                if wanted():                    # it may have made room for another meanwhile
                    await self.app(scope, receive, counted)
            finally:
                let_go()
                turn[1] -= 1
                if not turn[1]:
                    self.turns.pop(who, None)
        if started:                             # a head and no body at all
            await send(started.pop())


def _length(start: dict[str, Any]) -> int:
    """What a head says of its body; 0 for one that says nothing, as a feed's."""
    for name, value in start.get("headers") or ():
        if name.lower() == b"content-length" and value.isdigit():
            return int(value)
    return 0


async def _pieces(scope: Any, send: Any, message: dict[str, Any], body: bytes) -> None:
    until = time.monotonic() + GRACE + len(body) / SLOWEST
    try:
        for at in range(0, len(body), PIECE):
            more = at + PIECE < len(body) or bool(message.get("more_body"))
            await asyncio.wait_for(send({"type": "http.response.body", "body": body[at:at + PIECE], "more_body": more}),
                                   max(0.0, until - time.monotonic()))
    except asyncio.TimeoutError:
        # ABORTED, not closed: a closed connection keeps its unsent bytes for as
        # long as the peer keeps it open. Only the server can (`connections`).
        _drop(scope, scope.get(CONNECTION))


def _crowd(scope: Any) -> Any:
    return getattr(getattr(scope.get("app"), "state", None), "connections", None)


def _drop(scope: Any, connection: Any) -> None:
    crowd = _crowd(scope)
    if crowd is not None:
        crowd.drop(connection)


async def _refuse(send: Any) -> None:
    await _say(send, 429, "answers to you are still under way; read those first, then ask again", (b"retry-after", b"2"))


async def _say(send: Any, status: int, detail: str, header: tuple[bytes, bytes] = (b"connection", b"close")) -> None:
    body = json.dumps({"detail": detail}).encode()
    await send({"type": "http.response.start", "status": status, "headers": [
        (b"content-type", b"application/json"), (b"content-length", str(len(body)).encode()), header]})
    await send({"type": "http.response.body", "body": body})


__all__ = ["ALL", "CALLER", "OPEN", "PIECE", "PacedAnswers", "STALLED", "WORKED_ON"]
