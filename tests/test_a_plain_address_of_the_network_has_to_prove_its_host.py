"""At a plain address that crosses a network, a member that keeps its host's key sends nothing of its own before the key is shown there.

Run between hosts on 2.5.0: the host's machine left the network, another took its address and answered with the session's id, which every
hub tells to anybody. The member's listener sent it the token sixteen times in 75 seconds. The proof was asked for only in a
session that had been handed over once. Here the address is loopback and is SAID to be of the network (`in_the_open`)."""
from __future__ import annotations

import contextlib
import hashlib
import json
import socket
import struct
import threading
import time
from types import SimpleNamespace
from urllib.parse import parse_qsl

import httpx
import pytest

from collab import compatibility, succession, worker
from collab.client import asks_first, host_term, light_http
from collab.client import hub_client as H
from collab.client.inbox import Inbox
from collab.client.worker_service import Conversation
from collab.compatibility import advertisement
from test_a_token_never_reaches_another_sessions_hub import MINE, TOKEN, StandIn, _profile

#: What a hub keeps of the member's token, by which it shows a first contact that it is this session's.
HASH = hashlib.sha256(TOKEN.encode()).hexdigest()
KEY = succession.new_signing_key()
ANOTHER = succession.new_signing_key()


def _said(host, conn, body, status=200):
    out = json.dumps(body).encode()
    ends = ("Connection: close\r\n" if host.ends_each else "") + (f"Retry-After: {host.free_in}\r\n" if status == 429 and host.free_in else "")
    conn.sendall(f"HTTP/1.1 {status} X\r\nContent-Type: application/json\r\nContent-Length: {len(out)}\r\n{ends}\r\n".encode() + out)


class Host(StandIn):
    """Whoever answers at the address: `how` it speaks for the session is the case's."""

    def __init__(self, how="host", place=("127.0.0.1", 0)):
        self.open, self.how, self.said_before = {}, how, None
        super().__init__(identity=MINE, health=MINE, served=True, place=place)

    def identity_for(self, query):
        asked = dict(parse_qsl(query))
        real = {"session_id": MINE, "term": 1, **succession.answer(asked, session=MINE, term=1, key=KEY, token_hash=HASH)}
        if self.how == "host":
            self.said_before = real
            return 200, real
        return {"names no key": (200, {"session_id": MINE, "term": 1}),
                "names the key, which anybody can read": (200, {"session_id": MINE, "term": 1, "key": KEY[1]}),
                "signs with a key of its own": (200, {**real, **succession.answer(asked, session=MINE, term=1, key=ANOTHER)}),
                "is the host, with a key made anew": (200, {**real, **succession.answer(asked, session=MINE, term=1, key=ANOTHER, token_hash=HASH)}),
                "names the key and signs with its own": (200, {**real, "signature": succession.answer(asked, session=MINE, term=1, key=ANOTHER)["signature"]}),
                "says again what the host said before": (200, self.said_before or {}),
                "says that it knows of no such question": (404, {"detail": "Not Found"}),
                "is asked too often": (429, {"detail": "slow down"})}[self.how]

    #: In how many seconds it says that it answers again, where it is asked too often; None for a host that does not say.
    free_in = None
    #: Does it end each connection after one answer, as something in front of a hub may? A hub does not.
    ends_each = False

    def __setattr__(self, name, value):
        """ANOTHER IS ANOTHER MACHINE: who comes to the address gets none of the connections that the one before had."""
        changed = name == "how" and getattr(self, "how", value) != value
        super().__setattr__(name, value)
        if changed:
            self.hang_up_all()

    def hang_up_all(self):
        others = {conn: of for conn, of in list(self.open.items()) if of is not threading.current_thread()}
        for conn in others:
            with contextlib.suppress(OSError):
                conn.shutdown(socket.SHUT_RDWR)
        # WAITED FOR: a thread that was closing its own just then had not told the client yet, which went on using it. AND ITS CLOSE WAITS FOR THE CLIENT'S END
        # (`_one`): that the thread is over was taken for «the client knows», and of 60,000 hang-ups on a test machine half were not there yet at that instant,
        # the longest 5.6 to 11.8 ms. One run of this file was red, with the error of `late` below.
        for of in others.values():
            of.join(timeout=5)

    def close(self):
        super().close()
        self.hang_up_all()

    def _one(self, conn):
        self.open[conn], how = threading.current_thread(), self.how
        with conn, contextlib.suppress(OSError):
            conn.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 5))      # closed once the other end has the word of it, or after 5 s
            while self.alive and how == self.how and (data := self.whole(conn)):
                self.raw.append(data)
                self.answer(conn, data)
                if self.ends_each:
                    break
        self.open.pop(conn, None)

    def answer(self, conn, data):
        """To one request that was read. What a kind of host does otherwise is said HERE, by the request it is given: put in for a moment in place of
        `whole`, on the object that every connection shares, it answered the next connection by the request of the one before, now and then."""
        path, _, query = data.split(b" ")[1].decode().partition("?")
        status, body = 200, {"participants": [], "tasks": []}
        if path.endswith("/compatibility"):
            body = {**advertisement(), "orchestration": {"versions": [1], "kinds": []}}
        elif path.endswith("/identity"):
            status, body = self.identity_for(query)
        elif path.endswith("/health"):
            body = {"status": "ok", "session_id": MINE}
        _said(self, conn, body, status)


NO_PROOF = ["names no key", "names the key, which anybody can read", "signs with a key of its own", "names the key and signs with its own",
            "says again what the host said before", "says that it knows of no such question", "is asked too often"]


@pytest.fixture
def at():
    """`at(how)`: somebody at an address."""
    made = []

    def one(how="host", *place):
        made.append(Host(how, *place))
        return made[-1]
    yield one
    for host in made:
        host.close()


@pytest.fixture
def member(tmp_path, monkeypatch):
    """`member(address)`: a profile that keeps the host's key, at an address of the network."""
    monkeypatch.setattr(compatibility, "in_the_open", lambda address: address.startswith("http://"))
    monkeypatch.setattr(asks_first, "PAUSE", 0.01)

    def one(address, key=KEY[1]):
        profile = _profile(tmp_path, address)
        if key:
            host_term.remember(profile.dir, succession.Term(1, key), address)
        return profile
    return one


def _by_a_command(profile):
    with H.HubClient(profile.url, profile.token, session=profile.session_id, state_dir=profile.dir) as hub:
        hub.participants()


def _by_the_status_line(profile):
    light_http.check(profile)
    light_http.get_json(profile, "/ext/collab/v1/participants", maximum=65536)


def _by_the_listener(profile):
    """Its own two steps (`Daemon._connect_forever`): the question to the host, and then a request with the token."""
    import asyncio

    async def go():
        async with httpx.AsyncClient() as client:
            asks = asks_first.install(client, lambda: profile.url, lambda: MINE, lambda: host_term.known(profile.dir), lambda: profile.token)
            await asks_first.prove(client, profile.url, MINE, asks, lambda c, base: compatibility.check_host(
                c, base, session=MINE, known_term=host_term.known(profile.dir), token=profile.token, shown=asks.shown if asks else None))
            await client.get(profile.url + "/ext/collab/v1/participants", headers={"Authorization": f"Bearer {profile.token}"})
    asyncio.run(go())


WAYS = [_by_a_command, _by_the_status_line, _by_the_listener]


@pytest.mark.parametrize("way", WAYS)
@pytest.mark.parametrize("how", NO_PROOF)
def test_nothing_of_the_members_goes_to_one_that_does_not_show_the_key(at, member, way, how):
    somebody = at("host")
    profile = member(somebody.url)
    if how.startswith("says again"):
        way(profile)                                    # the host was here once, and was overheard
        assert somebody.leaked()
        somebody.raw.clear()
    somebody.how = how
    with pytest.raises((H.HubError, light_http.LightError, httpx.HTTPError, RuntimeError)) as end:
        way(profile)
    assert not somebody.leaked() and somebody.raw, "it was asked, and given nothing"
    said = str(end.value)
    assert ("asked too often" in said) if how == "is asked too often" else said.startswith("whoever answers at the saved address"), said
    assert "fresh link" not in said, "the first thing to try would be a plain link again"


@pytest.mark.parametrize("way", [_by_a_command, _by_the_listener])
@pytest.mark.parametrize("how", NO_PROOF)
def test_the_check_before_the_first_token_holds_it_too_where_no_connection_can_be_asked(at, member, monkeypatch, way, how):
    """Through a proxy of the environment's, or with an httpx that has no place for it (`asks_first.install` says None). The status line has a
    client of its own, which can always ask."""
    monkeypatch.setattr(asks_first, "install", lambda *args: None)
    somebody = at("host")
    profile = member(somebody.url)
    if how.startswith("says again"):
        way(profile)
        assert somebody.leaked()
        somebody.raw.clear()
    somebody.how = how
    with pytest.raises((H.HubError, light_http.LightError, RuntimeError)) as end:
        way(profile)
    assert not somebody.leaked() and somebody.raw
    said = str(end.value)
    assert ("asked too often" in said) if how == "is asked too often" else said.startswith("whoever answers at the saved address"), said


def test_the_status_lines_own_read_asks_on_its_connection(at, member):
    """`light_http.check` comes before it, on another connection."""
    somebody = at("names the key, which anybody can read")
    profile = member(somebody.url)
    with pytest.raises(light_http.LightError, match="whoever answers"):
        light_http._get(profile, "/ext/collab/v1/participants", maximum=65536, token=profile.token, timeout=5, deadline=5)
    assert not somebody.leaked()


def _busy(host, times, says=1):
    """The host refuses the first so many questions for their number."""
    class Busy(type(host)):
        free_in = says

        def identity_for(self, query):
            self.refused = getattr(self, "refused", 0) + 1
            return (429, {"detail": "slow down"}) if self.refused <= times else super().identity_for(query)
    host.__class__ = Busy
    return host


@pytest.mark.parametrize("says", [1, None, "soon"])
def test_a_command_waits_for_a_host_that_is_asked_too_often(at, member, monkeypatch, says):
    """One member that sent 70 messages in 35 seconds had 24 of them refused, and a script that does not read exit codes lost what they said. It waits as long as the host says,
    or a guess where it does not, tells whoever is there, and the request then goes once."""
    monkeypatch.setattr(compatibility, "ASK_AGAIN", 1)
    host, told = _busy(at("host"), 2, says), []
    profile = member(host.url)
    with H.HubClient(profile.url, profile.token, session=profile.session_id, state_dir=profile.dir) as hub:
        hub.be_patient(20.0, told.append)
        hub._request("POST", "/ext/collab/v1/messages", json={"text": "x"})
    assert len(told) == 2 and all(1 <= one < 2 for one in told), "a little later than it says, and not all at the same moment"
    assert sum(b"/messages" in raw for raw in host.raw) == 1


def test_it_does_not_wait_for_ever_and_then_says_when_to_come_back(at, member):
    host = _busy(at("host"), 10 ** 6, 2)
    profile, began = member(host.url), time.monotonic()
    with H.HubClient(profile.url, profile.token, session=profile.session_id, state_dir=profile.dir) as hub:
        hub.be_patient(3.5)
        with pytest.raises(H.HubError, match="asked too often.*nothing was sent.*It answers again in 2 s"):
            hub.participants()
    assert 2 <= time.monotonic() - began < 3.5 and not host.leaked()


def test_a_wait_that_is_longer_than_it_has_is_not_begun(at, member):
    host = _busy(at("host"), 10 ** 6, 40)
    profile, began = member(host.url), time.monotonic()
    with pytest.raises(H.HubError, match="It answers again in 40 s"):
        _by_a_command(profile)
    assert time.monotonic() - began < 2


@pytest.mark.parametrize("asked", ["_bounded_get", "_coded", "submit_op", "approval"])
def test_the_wait_is_none_of_the_requests_own_time(at, member, monkeypatch, asked):
    """Each clock for a whole answer begins before the connection does: what had waited its fifteen seconds was then ended for being late, one of 70 messages to
    a 2.5.0 host, and the person was told to upgrade it. Here the time jumps by as much in the wait."""
    from collab.client import approval
    host = _busy(at("host"), 1, 1)
    profile, real, ahead = member(host.url), time.monotonic, [0.0]
    monkeypatch.setattr(time, "monotonic", lambda: real() + ahead[0])
    # IN THAT WAIT AND IN NO OTHER: the short pause before a question is put a second time sleeps by the same name, and so does whatever else runs here.
    # On a busy machine one of them came first, and the question itself was late: «no answer within 5 seconds».
    rest = time.sleep
    monkeypatch.setattr(asks_first.time, "sleep", lambda seconds: ahead.__setitem__(0, ahead[0] + 40.0) if seconds > 10 else rest(seconds))
    monkeypatch.setattr(asks_first.random, "random", lambda: 39.0)
    with H.HubClient(profile.url, profile.token, session=profile.session_id, state_dir=profile.dir) as hub:
        hub.be_patient(60.0)
        # This host's answer is not what those two can read. That one was had, and in time, is what is asked here.
        with {"submit_op": pytest.raises(H.HubError, match="has no outcome"), "approval": pytest.raises(approval.Uncertain, match="not a v1 answer")}.get(
                asked, contextlib.nullcontext()):
            {"_bounded_get": lambda: hub._bounded_get("/x", params={}, maximum=65536, label="it"), "_coded": lambda: hub._coded("GET", "/x"),
             "submit_op": lambda: hub.submit_op({"op_id": "op_1", "kind": "x"}), "approval": lambda: approval.ApprovalClient(hub)._call("GET", "/x")}[asked]()
    assert ahead == [40.0] and host.leaked()


def test_a_listener_does_not_wait_in_there(at, member):
    """It tries again by itself, and does other things meanwhile."""
    host = _busy(at("host"), 10 ** 6, 1)
    began = time.monotonic()
    with pytest.raises((httpx.HTTPError, RuntimeError), match="asked too often"):
        _by_the_listener(member(host.url))
    assert time.monotonic() - began < 0.9


def test_a_typed_command_waits_as_long_as_a_host_can_ask_for(member, capsys):
    from collab import cli
    from collab.server.identity_limit import Questions
    with cli._client(member("http://192.0.2.7:1")) as hub:
        assert hub._asks.patience == H.AS_LONG_AS_IT_TAKES > Questions(list)._each.window
        hub._asks.told(30.2)
        hub._asks.told(1.0)
    out, err = capsys.readouterr()
    assert not out and err.count("\n") == 1 and "waiting 30 s" in err, "what a command answers stays what it was"
    with H.HubClient("http://192.0.2.7:1", TOKEN, timeout=3.0, session=MINE) as hub:
        assert hub._asks.patience == 0, "who wants an answer soon wants a refusal soon too"


@pytest.mark.parametrize("first", [0, 1], ids=["the host first", "the stranger first"])
@pytest.mark.parametrize("way", WAYS)
def test_a_connection_that_ends_after_its_proof_is_not_replaced_unasked(at, member, monkeypatch, way, first):
    """A name with two addresses, the host's and a stranger's, and something in front of the host that ends each connection: the proof came from the one, and
    the token went to the other on the next connection, which nobody asked. The command said that all was well."""
    host = at("host")
    port = int(host.url.rpartition(":")[2])
    stranger = at("names the key, which anybody can read", ("127.0.0.2", port))
    host.ends_each = True
    real, turn = socket.getaddrinfo, [first]

    def by_turns(name, port, *args, **more):
        if name not in ("hub.example", b"hub.example"):
            return real(name, port, *args, **more)
        turn[0] += 1
        return real("127.0.0.2" if turn[0] % 2 == 0 else "127.0.0.1", port, *args, **more)
    monkeypatch.setattr(socket, "getaddrinfo", by_turns)
    profile = member(f"http://hub.example:{port}")
    for _ in range(3):
        with pytest.raises((H.HubError, light_http.LightError, httpx.HTTPError, RuntimeError)):
            way(profile)
    assert host.raw and stranger.raw and not host.leaked() and not stranger.leaked()


@pytest.mark.parametrize("way", WAYS)
def test_and_the_person_reads_what_ends_it(at, member, way):
    host = at("host")
    host.ends_each = True
    with pytest.raises((H.HubError, light_http.LightError, httpx.HTTPError, RuntimeError), match="ended the connection at once.*a reverse proxy.*https link"):
        way(member(host.url))
    assert not host.leaked() and 2 <= sum(b"/identity" in raw for raw in host.raw) <= 4, "asked once more, since a hub that ends just then does this too"


@pytest.mark.parametrize("way", WAYS)
def test_one_that_ended_once_is_asked_again_and_served(at, member, way):
    host = at("host")

    class Once(type(host)):
        def answer(self, conn, data):
            self.ends_each = b"/identity" in data and not any(b"/identity" in raw for raw in self.raw[:-1])
            super().answer(conn, data)
    host.__class__ = Once
    way(member(host.url))
    assert host.leaked()


@pytest.mark.parametrize("way", WAYS)
def test_where_no_key_is_kept_such_a_host_is_served_as_before(at, member, way):
    host = at("host")
    host.ends_each = True
    way(member(host.url, key=""))
    assert host.leaked()


@pytest.mark.parametrize("way", WAYS)
def test_the_host_itself_is_served_as_before(at, member, way):
    """Every host that gave its key signs, from 2.5.0 on: nobody is shut out of a session by this."""
    host = at("host")
    way(member(host.url))
    assert host.leaked(), "the token went to the host"


@pytest.mark.parametrize("way", WAYS)
def test_a_member_that_keeps_no_key_is_given_only_to_who_knows_its_token(at, member, way):
    """HELD UNTIL 3.0: «there is nothing to hold it to», and its token went to whoever answered there, a machine that took the host's word of its entrance out of the
    answer included. It has its own token to hold them to: a hub shows that it knows it (`first`), and says of its entrance."""
    host = at("host")
    way(member(host.url, key=""))
    assert host.leaked()
    host.raw.clear()
    for how in ("names no key", "names the key, which anybody can read", "signs with a key of its own", "says that it knows of no such question"):
        host.how = how
        with pytest.raises((H.HubError, light_http.LightError, httpx.HTTPError, RuntimeError)):
            way(member(host.url, key=""))
        assert not host.leaked(), how


@pytest.mark.parametrize("way", WAYS)
def test_elsewhere_the_first_term_is_served_without_proof(at, member, monkeypatch, way):
    """Loopback here; https alike. Held to 2.5.0's sixty questions a minute, eight listeners would have locked each other out."""
    monkeypatch.setattr(compatibility, "in_the_open", lambda address: False)
    host = at("names no key")
    way(member(host.url))
    assert host.leaked()


@pytest.mark.parametrize("asynchronous", [False, True], ids=["a command", "the listener"])
def test_each_new_connection_is_asked_and_not_the_first_alone(at, member, asynchronous):
    """The host goes while a client is in use, and another machine has its address: the stream has not noticed yet, and what the listener asks
    beside it goes out on connections of its own. ASKED ON THE CONNECTION, so without `check_host` at all."""
    import asyncio
    somebody = at("host")
    profile = member(somebody.url)
    known = lambda: host_term.known(profile.dir)            # noqa: E731
    headers = {"Authorization": f"Bearer {TOKEN}"}

    async def listener():
        async with httpx.AsyncClient() as client:
            asks_first.install(client, lambda: profile.url, lambda: MINE, known)
            assert (await client.get(profile.url + "/x", headers=headers)).status_code == 200
            somebody.how = "names the key, which anybody can read"
            somebody.raw.clear()
            await client.get(profile.url + "/x", headers=headers)

    def command():
        with httpx.Client() as client:
            asks_first.install(client, lambda: profile.url, lambda: MINE, known)
            assert client.get(profile.url + "/x", headers=headers).status_code == 200
            somebody.how = "names the key, which anybody can read"
            somebody.raw.clear()
            client.get(profile.url + "/x", headers=headers)
    with pytest.raises(httpx.ConnectError, match="whoever answers"):
        asyncio.run(listener()) if asynchronous else command()
    assert len(somebody.raw) == 1 and not somebody.leaked(), "one question, not put again, and nothing else"


@pytest.fixture
def late(monkeypatch):
    """`late(host)`: another machine is at its address now, and the client sees the hang-up of the one before LATE, once. Asked whether the other side has closed
    (httpcore, before it uses a connection again), its socket says «no»."""
    told, on = [], []
    for backend in ("anyio", "sync"):
        module = __import__(f"httpcore._backends.{backend}", fromlist=["is_socket_readable"])

        def asks(sock, really=module.is_socket_readable):
            closed = really(sock)
            if closed and on and not told:
                told.append("still open")
                return False
            return closed
        monkeypatch.setattr(module, "is_socket_readable", asks)

    def another(host):
        host.how = "names the key, which anybody can read"
        host.raw.clear()
        on.append(True)
        return told
    return another


def _asked(host):
    return [data.split(b" ")[1].partition(b"?")[0].rpartition(b"/")[2].decode() for data in host.raw]


def test_a_command_that_sees_the_hang_up_late_fails_once_and_asks_from_then_on(at, member, late):
    """Its request goes into the connection of the host that had proved itself, and to nobody. The next is asked about on a new one, and refused."""
    host = at("host")
    profile = member(host.url)
    with H.HubClient(profile.url, profile.token, session=profile.session_id, state_dir=profile.dir) as hub:
        hub.snapshot()
        told = late(host)
        with pytest.raises(H.HubError, match="disconnected without sending a response"):
            hub.snapshot()
        assert told and host.raw == []
        for n in (1, 2):
            with pytest.raises(H.HubError, match="whoever answers"):
                hub.snapshot()
            assert _asked(host) == ["identity"] * n and not host.leaked()


def test_a_listener_that_sees_it_late_keeps_its_message_for_the_real_host(at, member, late):
    """Its sender, with the worker's outbox. What was on its way then may have arrived, and is kept as such; it goes out once the host is back, once."""
    import asyncio
    host = at("host")
    profile = member(host.url)
    store = worker.Store(profile.dir)
    store.configure({"agent": "codex", "scope": "Coordinate"})
    known = lambda: host_term.known(profile.dir)            # noqa: E731

    async def listener():
        async with httpx.AsyncClient() as client:
            asks_first.install(client, lambda: profile.url, lambda: MINE, known, lambda: profile.token)
            sender = Conversation(SimpleNamespace(profile=profile, inbox=Inbox(profile.dir), snapshot={"participants": []}, _http=client))

            async def sends():
                await sender._flush(store, store.snapshot()["generation"])
                waits = store.outbox()
                for message in waits:
                    store.defer(message["id"], retry_at=0, error=message["error"])      # its wait is over
                return [(message["error"], message["unsure"]) for message in waits]
            store.send("the port is 7700", to="", room="general")
            # A connection that is in use again and again, as the listener's reads leave one.
            assert (await client.get(profile.url + "/x", headers={"Authorization": f"Bearer {TOKEN}"})).status_code == 200
            told = late(host)
            # ANY OF THE THREE NAMES IS RIGHT: it was written into a connection that the other side had closed, and ends cleanly or by a reset, as it happens to come.
            ((error, may_have_arrived),) = await sends()
            assert may_have_arrived and error in ("RemoteProtocolError", "ReadError", "WriteError") and told and host.raw == []
            for n in (1, 2):
                assert await sends() == [("ConnectError", True)] and _asked(host) == ["identity"] * n
            assert not host.leaked() and not any(b"7700" in data for data in host.raw)
            host.how = "host"
            host.raw.clear()
            assert await sends() == [] and sum(b"the port is 7700" in data for data in host.raw) == 1
    asyncio.run(listener())


@pytest.mark.parametrize("address, open_", [
    ("https://192.168.1.50:7700", False), ("http://127.0.0.1:7700", False), ("http://localhost:7700", False), ("http://[::1]:7700", False),
    ("http://192.0.2.7:7700", True), ("HTTP://192.0.2.7:7700", True), ("http://hub.example:7700", True), ("http://0.0.0.0:7700", True)])
def test_what_crosses_the_network_in_the_open(address, open_):
    """192.0.2.0/24 is nobody's, and so not this machine's either (RFC 5737)."""
    assert compatibility.in_the_open(address) is open_


def test_an_address_of_this_machines_own_is_not_the_network():
    """A hub bound to the network is gone to there by its own host as well, and by every agent beside it: that never leaves the machine."""
    import socket
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as out:
        try:
            out.connect(("192.0.2.1", 9))                   # sends nothing: it only has the system choose the address it would use
        except OSError:
            pytest.skip("this machine has no address on a network")
        mine = out.getsockname()[0]
    assert compatibility.in_the_open(f"http://{mine}:7700") is False


@pytest.mark.parametrize("way", WAYS)
def test_no_request_costs_the_host_more_than_one_proof(at, member, way):
    """A host answers sixty a minute to one address on 2.5.0, and to one member later. ONE FOR EACH CONNECTION: this one ends every connection
    after its answer, so each request that is counted here had one of its own. By name, so that a later host counts it for the member.

    MEASURED BETWEEN TWO HOSTS (benchmarks/hosts, `plain-only`), all members behind one address and at the plain port alone. Proofs in the busiest
    minute, idle and with one command every two seconds among them all; and how many of those commands were refused for the number:

        members                 1         4         8          12
        a host of 2.5.0      8 / 37   27 / 58   65 / 89   100 / 112     refused  0 of 61   2 of 60   17 of 64   43 of 72
        this one             8 / 37   26 / 57   52 / 83    78 / 109     refused  none

    After a cut of a minute the last of them was back within 7 s in every case. Asked for twice, on the connection and by a request, and by nobody's
    name, eight asked 187 in a minute of joining, and with a host of 2.5.0 not all were back in four."""
    host = at("host")
    way(member(host.url))
    lines = [raw.split(b"\r\n")[0].split(b" ")[1].decode() for raw in host.raw]
    proofs, others = [one for one in lines if "/identity" in one], [one for one in lines if "/identity" not in one and "/health" not in one]
    assert len(proofs) <= len(others) and all("who=" in one for one in proofs), lines
