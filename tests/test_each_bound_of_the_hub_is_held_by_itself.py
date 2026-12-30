"""The bounds of `server/paced.py` and `server/connections.py`, one test for one rule. A reader took each rule out by itself, on
2026-12-27, and for thirteen of them no test failed: the sums of what may be under way were never reached, the deadline of a
body never came, and whatever ends connections was shown with rules that hid one another."""
from __future__ import annotations

import asyncio
import contextlib
import time
from types import SimpleNamespace

import pytest

from collab.protocol import EXT_PREFIX
from collab.server import connections, paced
from collab.server.connections import CONNECTION, Crowd
from test_a_member_that_reads_nothing_holds_little_of_the_hub import _send
from test_a_standby_that_reads_nothing_holds_little_of_the_hub import hub, pytestmark  # noqa: F401

MIB = 1024 ** 2


class Asked:
    """One request in the layer, whose body comes when the test says so."""

    def __init__(self, layer, who="p_1", path="/messages", method="POST", length=10 * MIB, crowd=None, connection=None, stream=False):
        self.coming, self.said, self.status, self.done = asyncio.Queue(), b"", None, False
        app = SimpleNamespace(state=SimpleNamespace(connections=crowd))
        headers = [] if method == "GET" else [(b"content-length", str(length).encode())]
        self.scope = {"type": "http", "method": method, "path": EXT_PREFIX + path, "headers": headers, "app": app, CONNECTION: connection,
                      "user": SimpleNamespace(id=who, is_host=False) if who else None, "stream": stream}
        self.task = asyncio.create_task(layer(self.scope, self.coming.get, self.send))

    async def send(self, message):
        if message["type"] == "http.response.start":
            self.status = message["status"]
        else:
            self.said += message.get("body", b"")
            self.done = not message.get("more_body")

    async def comes(self, size, last=False):
        await self.coming.put({"type": "http.request", "body": b"x" * size, "more_body": not last})
        await asyncio.sleep(0)
        await asyncio.sleep(0)


def _layer(go=None, begun=None):
    """Reads the whole body and answers; `begun`: what it was asked to do; with `go`, waits before it answers."""
    async def app(scope, receive, send):
        size = 0
        while (message := await receive())["type"] == "http.request":
            size += len(message.get("body") or b"")
            if not message.get("more_body"):
                break
        else:
            return
        if begun is not None:
            begun.append(scope["path"])
        await send({"type": "http.response.start", "status": 200, "headers": [] if scope["stream"] else [(b"content-length", b"2")]})
        if go is not None:
            await go.wait()
        await send({"type": "http.response.body", "body": b"ok"})
    return paced.PacedAnswers(app)


async def _settle():
    for _ in range(20):
        await asyncio.sleep(0)


# --- what has not arrived whole ---------------------------------------------------------------


def test_one_participant_has_so_much_of_unfinished_bodies_in_memory():
    """32 MiB, far below what all may have together: with that one alone, one participant had all of it."""
    async def run():
        layer = _layer()
        asked = [Asked(layer) for _ in range(20)]
        for one in asked:
            for _ in range(3):
                await one.comes(MIB)
        await _settle()
        assert paced.CALLER - 3 * MIB < layer.arrived["p_1"] <= paced.CALLER
        other = Asked(layer, "p_2")
        for _ in range(3):
            await other.comes(MIB)
        await _settle()
        assert other.status is None, "somebody else's are not counted with them"
        for one in [*asked, other]:
            await one.comes(1, last=True)
        await asyncio.gather(*(one.task for one in [*asked, other]))
        assert layer.arrived == {}, "and all of it is given back"
        # Those that were too much are heard out, and told so then.
        refused = [one for one in asked if one.status == 413]
        assert 8 <= len(refused) <= 12 and all(b"has not arrived whole yet" in one.said for one in refused) and other.status == 200
    asyncio.run(run())


def test_all_together_have_so_much_and_what_is_small_passes_all_the_same():
    """Five who each stay below their own share. And while it is full a message goes through, or whoever fills it keeps
    everybody silent."""
    async def run():
        layer = _layer()
        asked = [Asked(layer, f"p_{n % 5}") for n in range(50)]
        for one in asked:
            for _ in range(3):
                await one.comes(MIB)
        await _settle()
        assert paced.ALL - 3 * MIB < sum(layer.arrived.values()) <= paced.ALL
        assert max(layer.arrived.values()) <= paced.CALLER, "nobody had come to a share of its own"
        small = Asked(layer, "p_9", length=paced.PIECE)
        await small.comes(paced.PIECE, last=True)
        await _settle()
        assert small.status == 200
        for one in asked:
            one.task.cancel()
        await asyncio.gather(*(one.task for one in asked), return_exceptions=True)
        assert layer.arrived == {}
    asyncio.run(run())


def test_a_members_body_that_stops_coming_is_given_up(monkeypatch):
    """The one deadline here that holds while nothing arrives. Without it a member's unfinished request stays for as long as
    its connection does, with what it holds."""
    monkeypatch.setattr(paced, "ARRIVING", 0.2)

    async def run():
        begun = []
        layer = _layer(begun=begun)
        one = Asked(layer)
        await one.comes(MIB)
        await asyncio.wait_for(one.task, 5)
        assert one.status == 408 and begun == [] and layer.arrived == {} and layer.open == {}
    asyncio.run(run())


def test_a_feed_that_two_wait_on_is_not_held_to_the_time_of_a_body(monkeypatch):
    """The feed's own library waits for the reader to go, and so does the hub's side of it. Under Python 3.10 both were in before the one message there is
    had come, and the one without it had the minute of a body: every listener was dropped once a minute (2026-12-28; 2.5.1 did it too). Said here by a message
    that comes a moment late, so that it is so on every Python."""
    monkeypatch.setattr(paced, "ARRIVING", 0.2)
    heard = []

    async def feed(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})

        async def waits():
            heard.append((await receive())["type"])
        two = [asyncio.create_task(waits()) for _ in range(2)]
        await asyncio.wait(two, timeout=1.0)
        for one in two:
            one.cancel()
        await asyncio.gather(*two, return_exceptions=True)

    async def life():
        asked = Asked(paced.PacedAnswers(feed), path="/events", method="GET")
        await asyncio.sleep(0.05)
        await asked.comes(0, last=True)
        await asked.task
    asyncio.run(life())
    assert heard == ["http.request"]


def test_of_a_file_only_the_beginning_is_counted_and_only_on_the_two_ways_that_take_one():
    async def run():
        layer = _layer()
        file, other = Asked(layer, path="/files", length=10 * MIB), Asked(layer, "p_2", path="/files/f_1/ack")
        for _ in range(8):
            await file.comes(MIB)
        for _ in range(3):
            await other.comes(MIB)
        await _settle()
        assert layer.arrived == {"p_1": paced.IN_MEMORY, "p_2": 3 * MIB}
        for one in (file, other):
            await one.comes(1, last=True)
            await one.task
        assert layer.arrived == {}
    asyncio.run(run())


def test_the_fields_of_a_form_do_not_fill_the_hub(hub):  # noqa: F811
    """Shown by a reader: sixty uploads of ten fields of a megabyte that never ended took the hub from 98 to 707 MiB, and no
    count knew of it. The framework keeps a field in memory and writes a file to the disk."""
    before, field = hub.mib, b"--b\r\nContent-Disposition: form-data; name=\"f\"\r\n\r\n" + b"x" * (MIB - 1024) + b"\r\n"
    for _ in range(60):
        s = _send(hub, "/files", "multipart/form-data; boundary=b", 11 * 10 ** 6, b"")
        s.settimeout(20)
        with contextlib.suppress(OSError):                  # it is refused at the first
            for _ in range(10):
                s.sendall(field)
    time.sleep(2)
    held = hub.mib
    s = _send(hub, "/files", "application/x-www-form-urlencoded", 11, b"file=whatever"[:11])
    s.settimeout(10)
    assert s.recv(12) == b"HTTP/1.1 422"
    print(f"\n{before} -> {held} MiB")
    assert held - before < 60


# --- places -----------------------------------------------------------------------------------------


def test_whoever_waits_for_a_place_gets_it_before_one_that_comes_later(monkeypatch):
    monkeypatch.setattr(paced, "OPEN", 1)

    async def run():
        go, begun = asyncio.Event(), []
        layer = _layer(go, begun)
        first = Asked(layer, path="/first", length=1)
        await first.comes(1, last=True)
        waits = Asked(layer, path="/waits", length=1)
        await waits.comes(1, last=True)
        await _settle()
        assert begun == [EXT_PREFIX + "/first"] and len(layer.waiting["p_1"]) == 1
        # THE PLACE COMES FREE and a newcomer is there in the same moment.
        layer.open["p_1"].clear()
        late = Asked(layer, path="/late", length=1)
        await late.comes(1, last=True)
        await _settle()
        assert EXT_PREFIX + "/late" not in begun
        go.set()
        await asyncio.wait_for(asyncio.gather(first.task, waits.task, late.task), 10)
        assert begun == [EXT_PREFIX + p for p in ("/first", "/waits", "/late")]
    asyncio.run(run())


def test_a_place_that_nobody_told_of_is_found_by_looking(monkeypatch):
    """One that hangs is known by two looks at it, a second apart, and by nothing else that would wake those who wait."""
    monkeypatch.setattr(paced, "OPEN", 1)

    async def run():
        go, begun = asyncio.Event(), []
        layer = _layer(go, begun)
        first, waits = Asked(layer, path="/first", length=1), Asked(layer, path="/waits", length=1)
        await first.comes(1, last=True)
        await waits.comes(1, last=True)
        await _settle()
        assert begun == [EXT_PREFIX + "/first"] and len(layer.waiting["p_1"]) == 1
        layer.open["p_1"].clear()
        until = time.monotonic() + paced.WAIT / 2           # the first is not let go before that: its end would wake the other
        while len(begun) == 1 and time.monotonic() < until:
            await asyncio.sleep(0.02)
        found = begun[1:]
        go.set()
        await asyncio.wait_for(asyncio.gather(first.task, waits.task), 30)
        assert found == [EXT_PREFIX + "/waits"], "a place was there, and nobody looked"
    asyncio.run(run())


def test_whoever_leaves_the_line_wakes_the_next(monkeypatch):
    """With the look of every second put out of use: two places that come free together are both taken, and those whose time is over are all refused, by one that
    comes and may not even wait."""
    whole, ahead = asyncio.wait_for, [0.0]
    monkeypatch.setattr(paced, "OPEN", 2)
    monkeypatch.setattr(paced, "WAITING", 2)
    monkeypatch.setattr(paced, "time", SimpleNamespace(monotonic=lambda: time.monotonic() + ahead[0]))
    monkeypatch.setattr(asyncio, "wait_for", lambda what, seconds: whole(what, None))

    async def run(over):
        go, later, asked, begun = asyncio.Event(), asyncio.Event(), [], []

        async def app(scope, receive, send):
            await receive()
            begun.append(scope["path"])
            await (go if len(begun) <= 2 else later).wait()     # and nothing is answered before: one whose answer nobody takes gives its place up
            await send({"type": "http.response.start", "status": 200, "headers": [(b"content-length", b"2")]})
            await send({"type": "http.response.body", "body": b"ok"})
        layer = paced.PacedAnswers(app)
        for n in range(4):
            asked.append(Asked(layer, path=f"/{n}", length=1))
            await asked[-1].comes(1, last=True)
        await _settle()
        assert len(layer.open["p_1"]) == len(layer.waiting["p_1"]) == 2
        if over:
            ahead[0] += paced.WAIT
            asked.append(Asked(layer, path="/one too many", length=1))
            await _settle()
            assert [one.status for one in asked] == [None, None, 503, 503, 503]
        go.set()                                            # the first two end, together; the others not before both have begun
        if not over:
            await _settle()
            assert len(begun) == 4, "one place is taken, and nobody woke the next for the other"
        later.set()
        _, left = await asyncio.wait([one.task for one in asked], timeout=10)
        for one in left:
            one.cancel()
        assert not left, "nobody woke them"
        assert over or [one.status for one in asked] == [200] * 4
    asyncio.run(run(False))
    asyncio.run(run(True))


class Line:
    """A connection as `Crowd` sees one."""

    def __init__(self, crowd, name, owner="", since=0.0, carried=False, waits=False, host=False):
        self.crowd, self.ends, self.owner, self.since, self.carried, self.host, self.shows = crowd, name, owner, since, carried, host, False
        self.cut, self.asked, self.aborted, self.loop = False, not waits, False, SimpleNamespace(time=lambda: 1000.0)
        self.transport = SimpleNamespace(abort=self.abort, get_write_buffer_size=lambda: 0, get_extra_info=lambda _: None)
        crowd.here[name] = self

    def waits(self):
        return not self.asked

    def abort(self):
        self.aborted = True


@pytest.mark.parametrize("feeds, ends", [(1, None), (2, "feed 0")])
def test_a_participants_only_feed_makes_no_room_for_its_other_requests(monkeypatch, feeds, ends):
    """It is its listener's. Of two the older one is the one whose other end is gone."""
    monkeypatch.setattr(paced, "OPEN", 3)
    monkeypatch.setattr(paced, "WAIT", 0.0)

    async def run():
        go, crowd = asyncio.Event(), Crowd(99)
        layer = _layer(go)
        asked = []
        for n in range(3):
            name = f"feed {n}" if n < feeds else f"other {n}"
            Line(crowd, name, "p_1")
            asked.append(Asked(layer, path="/x", length=1, crowd=crowd, connection=name, stream=n < feeds))
            await asked[-1].comes(1, last=True)
        await _settle()
        assert sum(one.feed for one in layer.open["p_1"]) == feeds
        Line(crowd, "one more", "p_1")
        more = Asked(layer, path="/x", length=1, crowd=crowd, connection="one more")
        await more.comes(1, last=True)
        await _settle()
        assert {f"feed {n}" for n in range(feeds)} - set(crowd.here) == ({ends} if ends else set())
        assert more.status == (None if not ends else 200) or more.status == 503
        assert (more.status == 503) is (ends is None)
        go.set()
        await asyncio.gather(more.task, *(one.task for one in asked))
    asyncio.run(run())


@pytest.mark.parametrize("when", ["while it waits for a place", "while it waits, and it has no body", "before its body was read"])
def test_a_request_whose_connection_was_ended_is_not_carried_out(monkeypatch, when):
    """Its body may be here all the same, read before. Its sender hears nothing, and sends it again."""
    monkeypatch.setattr(paced, "OPEN", 1)

    async def run():
        go, begun, crowd = asyncio.Event(), [], Crowd(99)
        layer = _layer(go, begun)
        first = None
        if when.startswith("while"):
            Line(crowd, "first", "p_1")
            first = Asked(layer, path="/first", length=1, crowd=crowd, connection="first")
            await first.comes(1, last=True)
        line = Line(crowd, "it", "p_1")
        # WITHOUT A BODY nothing is asked for that would tell of it: a DELETE did its work on a connection that was gone.
        it = Asked(layer, path="/it", length=0 if when.endswith("no body") else 1, method="DELETE", crowd=crowd, connection="it")
        await _settle()
        crowd.end(line)
        await it.comes(1, last=True)
        go.set()
        await asyncio.wait_for(asyncio.gather(it.task, *([first.task] if first else [])), 10)
        assert EXT_PREFIX + "/it" not in begun
    asyncio.run(run())


def test_a_post_that_is_answered_with_a_stream_may_be_ended_once_it_streams():
    """Its peer has been told how it went; from then on it is a feed. Sixty-four of them whose other end is gone kept a
    participant out for good."""
    async def run():
        go, crowd = asyncio.Event(), Crowd(99)
        layer = _layer(go)
        line = Line(crowd, "a2a", "p_1")
        one = Asked(layer, path="/x", length=1, crowd=crowd, connection="a2a", stream=True)
        await one.comes(1, last=True)
        await _settle()
        [asked] = layer.open["p_1"]
        assert one.status == 200 and asked.feed and not asked.carried and not line.carried
        go.set()
        await one.task
    asyncio.run(run())


def test_what_a_body_is_too_large_by_a_little_is_heard_to_its_end():
    """Hung up on while it still sends, its sender sees a broken connection and not the sentence that says why."""
    async def run():
        layer = _layer()
        one = Asked(layer)
        for _ in range(5):
            await one.comes(MIB)
        await _settle()
        assert one.status is None, "still being heard out"
        await one.comes(1, last=True)
        await asyncio.wait_for(one.task, 5)
        assert one.status == 413 and b"over 4 MB" in one.said and layer.arrived == {}
    asyncio.run(run())


# --- who is ended to make room ----------------------------------------------------------------------


def test_a_change_that_is_being_carried_out_is_never_ended_to_make_room():
    """36 of 36 messages that were cut off to make room had been stored. A stranger's too: `/join` changes something."""
    crowd = Crowd(2)
    writes, asks, new = Line(crowd, "writes", carried=True), Line(crowd, "asks", since=5.0), Line(crowd, "new", since=9.0)
    crowd.make_room(new)
    assert asks.aborted and not writes.aborted
    crowd.make_room(new)
    assert not writes.aborted and set(crowd.here) == {"writes", "new"}


def test_nor_where_participants_share_what_there_is():
    crowd = Crowd(3)
    writes = [Line(crowd, f"w{n}", "p_1", since=n, carried=True) for n in range(2)]
    reads = Line(crowd, "reads", "p_1", since=7.0)
    new = Line(crowd, "new", "p_2", since=9.0)
    assert crowd.share(new) and reads.aborted and not any(w.aborted for w in writes)
    assert not crowd.share(new), "of the rest none may be ended, so the new one is told to come again"


def test_the_next_request_on_a_connection_is_not_carried_out_yet():
    """The mark is the request's and not the connection's: with it left there, a stranger that had once posted something
    was never ended again."""
    class Loop:
        def time(self):
            return 5.0

        def call_later(self, *_):
            return SimpleNamespace(cancel=lambda: None)
    crowd = Crowd(9)
    one = object.__new__(crowd.protocol)
    one.loop, one.cycle, one.late = Loop(), "the first", object()
    one.carried, one.owner, one.host, one.shows = True, "p_1", True, True
    parent = crowd.protocol.__mro__[1]
    real = parent.data_received
    try:
        parent.data_received = lambda self, data: setattr(self, "cycle", "the second")
        one.data_received(b"GET / HTTP/1.1\r\n\r\n")
    finally:
        parent.data_received = real
    assert (one.carried, one.owner, one.host, one.shows, one.since) == (False, "", False, False, 5.0)


def test_who_shows_a_token_makes_room_after_who_shows_none_and_before_a_participant():
    crowd = Crowd(9)
    lines = {name: Line(crowd, name, owner, since) for name, owner, since in (("member", "p_1", 0.0), ("shows", "", 1.0), ("shows none", "", 2.0))}
    lines["shows"].shows = True
    idle, new = Line(crowd, "idle", since=3.0, waits=True), Line(crowd, "new", since=9.0)
    order = []
    for _ in range(4):
        before = set(crowd.here)
        crowd.make_room(new)
        order += before - set(crowd.here)
    assert order == ["idle", "shows none", "shows"] and idle.aborted and not lines["member"].aborted
    assert connections.CONNECTION


# --- whether a peer takes what waits for it ---------------------------------------------------


class Watched:
    """`Crowd.watch` with a clock and a peer that the test moves; nothing of the network."""

    def __init__(self):
        self.now, self.waits, self.cut, self.next = 0.0, 0, None, None
        self.crowd, self.connection = Crowd(9), "it"
        self.one = SimpleNamespace(ends=self.connection, handed=0, began=0, look=None, seen=None, longer=False, transport=None, loop=self)
        self.crowd.here[self.connection] = self.one
        self.crowd.unsent = lambda connection: self.waits
        self.crowd.drop = lambda connection: setattr(self, "cut", self.now)

    def time(self):
        return self.now

    def call_later(self, seconds, *what):
        self.next = self.now + seconds
        return SimpleNamespace(cancel=lambda: None)

    async def given(self, size, taken=False):
        """An answer of `size` bytes, taken at once or not at all."""
        self.one.look = object()                # its timer, which the test is
        self.waits = 0 if taken else self.waits
        await self.crowd.timed(self.connection, self._sent)({"type": "http.response.body", "body": b"x" * size})
        self.waits = 0 if taken else self.waits + size

    async def _sent(self, message):
        pass

    def look(self):
        self.crowd.watch(self.connection, self.one)


def test_a_feed_whose_few_bytes_are_on_their_way_at_each_look_is_no_stalled_one():
    """A line of 100 ms and an event now and then: something waits whenever one looks, and far less than 1 KB a second goes.
    All that waited at the look before is gone each time."""
    async def run():
        w = Watched()
        send = w.crowd.timed(w.connection, w._sent)
        for n in range(30):
            w.one.look = object()
            await send({"type": "http.response.body", "body": b"x" * 5000, "more_body": True})
            w.waits, w.now = 5000, w.now + connections.STALLED
            w.look()
            assert w.cut is None, f"cut off at look {n}"
    asyncio.run(run())


def test_what_an_earlier_answer_took_buys_the_next_one_no_time():
    """One that read five megabytes and now reads nothing, with a small buffer, had the long time for what it had read before."""
    async def run():
        w = Watched()
        await w.given(5 * MIB, taken=True)
        await w.given(MIB)
        w.look()
        for _ in range(3):
            w.now += connections.STALLED
            w.look()
            if w.cut is not None:
                break
        assert w.cut == connections.STALLED
    asyncio.run(run())


# --- an answer that is on its way ---------------------------------------------------------------


@contextlib.asynccontextmanager
async def _an_answer_on_its_way(size, keep_alive=5):
    """`(crowd, its connection, the peer's socket)`: all of the answer handed to the system, and its peer has read nothing."""
    import socket

    import uvicorn
    crowd, given = Crowd(99), asyncio.Event()

    async def app(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": [(b"content-length", str(size).encode())]})
        await send({"type": "http.response.body", "body": b"x" * size})
        given.set()
    listening = socket.create_server(("127.0.0.1", 0))
    listening.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, MIB)      # its connections have it too
    server = uvicorn.Server(uvicorn.Config(connections.behind_a_proxy(app, crowd), http=crowd.protocol, lifespan="off",
                                           proxy_headers=False, log_level="error", timeout_keep_alive=keep_alive))
    serving = asyncio.create_task(server.serve(sockets=[listening]))
    peer = socket.socket()
    peer.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
    peer.connect(listening.getsockname())
    try:
        peer.sendall(b"GET / HTTP/1.1\r\nHost: x\r\n\r\n")
        await asyncio.wait_for(given.wait(), 10)
        [one] = crowd.here.values()
        until = time.monotonic() + 5
        while one.transport.get_write_buffer_size():        # what the hub itself still holds is lost either way
            assert time.monotonic() < until
            await asyncio.sleep(0.01)
        assert one.waits() and crowd.unsent(one.ends), "given, and not all of it taken"
        yield crowd, one, peer
    finally:
        peer.close()
        server.should_exit = True
        await serving


async def _all_it_gets(peer):
    def read():
        got = 0
        with contextlib.suppress(ConnectionResetError):
            while piece := peer.recv(MIB):
                got += len(piece)
        return got
    return await asyncio.wait_for(asyncio.to_thread(read), 20)

#: What a system takes at once whoever reads: its own limit may be 208 KiB.
ANSWER = 200 * 1024


@pytest.mark.parametrize("ended, whole", [("end", True), ("drop", False)], ids=["to make room", "because it stalled"])
def test_an_answer_on_its_way_arrives_whole_from_a_connection_that_is_ended_to_make_room(ended, whole):
    """To the hub the answer is given; all of it is in the system, and its peer has read nothing yet. Closed then with a
    reset, as a stalled one is, it was cut in the middle of an honest answer. The other case is the control: the same moment,
    and the reset that belongs to it."""
    async def run():
        async with _an_answer_on_its_way(ANSWER) as (crowd, one, peer):
            getattr(crowd, ended)(one if ended == "end" else one.ends)
            await asyncio.sleep(0.05)
            got = await _all_it_gets(peer)
            assert (got > ANSWER) is whole, got                 # its head besides
    asyncio.run(run())


@pytest.mark.parametrize("head, keep_alive", [(0.3, 60), (60, 0.3)], ids=["the time for the next head", "the server's own time"])
def test_a_connection_is_not_idle_while_its_peer_still_takes_the_answer(monkeypatch, head, keep_alive):
    """Two clocks begin when the last of an answer was handed to the system, megabytes before its peer has it: ours for the next
    request's head, and the server's for an idle connection. Ended by either, the rest was out of our sight and had only the
    system's limit. And once the answer is taken each ends the connection as before."""
    monkeypatch.setattr(connections, "HEAD", head)

    async def run():
        async with _an_answer_on_its_way(ANSWER, keep_alive) as (crowd, one, peer):
            await asyncio.sleep(1.5)
            assert crowd.here.get(one.ends) is one, "ended while its peer had not all of it"
            assert await _all_it_gets(peer) > ANSWER            # and the end: it is idle now
            assert not crowd.here
    asyncio.run(run())
