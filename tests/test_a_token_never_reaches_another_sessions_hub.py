"""A bearer token is never handed to a hub that answers for another session (review L8).

The fault, verified by running it (daemon lane): session A's hub restarted on a
new port; until A's listener rewrote `profile.url`, A's commands read the old
one. Session B's hub had taken that port. `/compatibility` names no session, so
A's client passed its only check and sent A's bearer to B – which answered 401
«invalid or revoked token», and A's outbox op was SETTLED refused, «not run»,
though A's hub never saw it. Two harms: the bearer disclosed to another hub
(another session on this machine, possibly another user's), and an op lost.

Here a recording stand-in holds the «old port»: it answers `/compatibility` as
a real hub, `/identity` and `/health` for ANOTHER session, and 401 to anything
else. The assertions read the RAW request bytes it received.

The cost, against the suite's real hub on loopback: the check is one
unauthenticated GET per client object, of some 400 bytes. It added 0.5 to 1.7 ms
to a command as it was written (2026-12-20). Since then the host signs its
answer and the client verifies it: 6 to 8 ms by the clock, 3.5 to 7 ms of
processor for both sides together and 1.3 to 1.5 of that for the client
(2026-12-28, the least of 20 or 30, Python 3.10 to 3.13, load 15 to 52).
`test_the_right_session_costs_one_small_read` holds what it asks, what comes
back and what it computes, and not how long that took: 25 ms by the clock were
passed twice in one night by a busy machine.
"""
from __future__ import annotations

from this_version import OUR_JOIN

import json
import socket
import threading
import time
from pathlib import Path

import pytest

from collab.compatibility import advertisement
from collab.config import SessionProfile
from collab.client import hub_client as H
from collab.client import light_http, operations
from stand_in import hang_up

TOKEN = "tok-L8-" + "z" * 24
MINE, OTHER = "s_mine0001", "s_other002"


class StandIn:
    """A raw HTTP server on loopback that records every request's bytes."""

    def __init__(self, *, identity=OTHER, health=OTHER, served=False, place=("127.0.0.1", 0)):
        self.identity, self.health, self.served = identity, health, served
        self.raw: list[bytes] = []
        self.sock = socket.socket()
        self.sock.bind(place)
        self.sock.listen(16)
        self.url = "http://%s:%d" % self.sock.getsockname()
        self.alive = True
        self.serving = threading.Thread(target=self._serve, daemon=True)
        self.serving.start()

    def _serve(self):
        while self.alive:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._one, args=(conn,), daemon=True).start()

    @staticmethod
    def whole(conn) -> bytes:
        """One request, body and all: the body often comes in a packet of its own, and a
        token in it would be missed – or missing, for a test that expects one."""
        conn.settimeout(5)
        data = b""
        while b"\r\n\r\n" not in data:
            chunk = conn.recv(65536)
            if not chunk:
                return data
            data += chunk
        head, _, rest = data.partition(b"\r\n\r\n")
        length = 0
        for line in head.split(b"\r\n"):
            if line.lower().startswith(b"content-length:"):
                length = int(line.split(b":")[1])
        while len(rest) < length and (chunk := conn.recv(65536)):
            rest += chunk
        return head + b"\r\n\r\n" + rest

    def _one(self, conn):
        with conn:
            data = self.whole(conn)
            if not data:
                return
            head = data.partition(b"\r\n\r\n")[0]
            self.raw.append(data)
            path = head.split(b" ")[1].split(b"?")[0].decode()
            status, body = (200, {"api_version": 1}) if self.served else (401, {"detail": "invalid or revoked token"})
            if path.endswith("/compatibility"):
                status, body = 200, {**advertisement(), "orchestration": {"versions": [1], "kinds": []}}
            elif path.endswith("/identity"):
                status, body = (200, {"session_id": self.identity, "term": 1}) if self.identity else (404, {"detail": "Not Found"})
            elif path.endswith("/health"):
                status, body = 200, {"status": "ok", **({"session_id": self.health} if self.health else {})}
            out = json.dumps(body).encode()
            reason = {200: "OK", 401: "Unauthorized", 404: "Not Found"}[status]
            conn.sendall(f"HTTP/1.1 {status} {reason}\r\nContent-Type: application/json\r\n"
                         f"Content-Length: {len(out)}\r\nConnection: close\r\n\r\n".encode() + out)

    def close(self):
        self.alive = False
        # SHUT DOWN, and only then closed (`stand_in.hang_up`): closing a listening
        # socket does not wake a thread that waits in `accept` on Linux. Without it these
        # two files left 79 threads behind, and tests that count or read the threads of
        # the whole run failed. Then WAITED FOR: a close that returns while the thread
        # still serves is the same leak, only later.
        hang_up(self.sock)
        self.serving.join(timeout=5)
        assert not self.serving.is_alive(), "the stand-in still serves after it was closed"

    def leaked(self) -> list[bytes]:
        return [r for r in self.raw if b"authorization" in r.lower() or TOKEN.encode() in r]


@pytest.fixture()
def old_port():
    servers = []

    def make(**kw):
        servers.append(StandIn(**kw))
        return servers[-1]
    yield make
    for s in servers:
        s.close()


def _profile(tmp_path, url, session=MINE):
    p = SessionProfile(session_id=session, url=url, name="ann", host_name="alice", token=TOKEN,
                       home=str(tmp_path / "home"))
    p.dir.mkdir(parents=True, exist_ok=True)
    return p


def test_a_snapshot_read_sends_no_bearer_to_another_sessions_hub(tmp_path, old_port):
    hub = old_port()
    profile = _profile(tmp_path, hub.url)
    with H.HubClient(profile.url, profile.token, session=profile.session_id) as client:
        with pytest.raises(H.WrongSession) as caught:
            client.snapshot()
        with pytest.raises(H.WrongSession):
            client.bounded_snapshot()
    assert hub.raw, "the stand-in was never asked anything"
    assert hub.leaked() == [], hub.leaked()
    said = str(caught.value)
    assert "another session" in said and OTHER not in said


def test_an_outbox_op_stays_queued_and_unsent_when_the_port_holds_another_session(tmp_path, old_port):
    """Not settled «refused»: queued, with no attempt counted (nothing was sent), so the
    listener sends the same op once it has the hub's new address."""
    hub = old_port()
    profile = _profile(tmp_path, hub.url)
    op = {"op_id": "op_" + "8" * 32, "kind": "launch.request", "session": MINE, "v": 1,
          "body": {"slot": "builder"}}
    outcome = operations.submit(profile, op)
    assert outcome["state"] == "queued" and outcome["error"] == "WrongSession", outcome
    assert OTHER not in json.dumps(outcome)
    row = operations.Outbox(profile.dir).get(op["op_id"])
    assert row["state"] == "queued" and not int(row.get("attempts") or 0), row
    assert hub.leaked() == [], hub.leaked()


def test_the_goal_and_intake_readers_and_the_dashboard_send_no_bearer_there(tmp_path, old_port):
    from collab.client import goal_delivery, intake
    hub = old_port()
    profile = _profile(tmp_path, hub.url)
    with pytest.raises(H.HubError):
        goal_delivery.resolve_brief(profile, {"goal_id": "g_1", "revision": 1,
                                              "brief": json.dumps({"fetch": True})})
    for read in (lambda: intake.listing(profile), lambda: intake.claim(profile, "in_1")):
        try:
            read()
        except Exception:  # noqa: BLE001 – refused or «no answer»: either way, what was SENT is the point
            pass
    with pytest.raises(light_http.LightError) as caught:
        light_http.get_json(profile, "/ext/collab/v1/intakes", maximum=64 * 1024)
    assert "another session" in str(caught.value) and OTHER not in str(caught.value)
    assert hub.leaked() == [], hub.leaked()


def test_one_that_names_no_session_anywhere_is_no_hub_of_ours(tmp_path, old_port):
    """It was let be, as a hub from before the question. There is none among those this
    client works with: every hub since 2.0.0 names its session in /health, and 2.4.4 asks
    that of each connection before a token goes out on it."""
    hub = old_port(identity=None, health=None)
    profile = _profile(tmp_path, hub.url)
    with H.HubClient(profile.url, profile.token, session=profile.session_id) as client:
        with pytest.raises(H.SessionUnproven):
            client.snapshot()
    assert hub.leaked() == []


def test_an_older_hub_that_has_no_identity_route_keeps_working(tmp_path, old_port):
    hub = old_port(identity=None, health=MINE, served=True)
    profile = _profile(tmp_path, hub.url)
    with H.HubClient(profile.url, profile.token, session=profile.session_id) as client:
        client.snapshot()
    assert hub.leaked()


def test_an_older_hub_without_identity_is_checked_through_health(tmp_path, old_port):
    hub = old_port(identity=None, health=OTHER)
    profile = _profile(tmp_path, hub.url)
    with H.HubClient(profile.url, profile.token, session=profile.session_id) as client:
        with pytest.raises(H.WrongSession):
            client.snapshot()
    assert hub.leaked() == []


def test_a_client_made_without_an_expected_session_behaves_as_before(tmp_path, old_port):
    """Join, discovery and the route probe do not name a session: no check is added."""
    hub = old_port()
    with H.HubClient(hub.url, TOKEN) as client:
        with pytest.raises(H.HubError) as caught:
            client.snapshot()
    assert not isinstance(caught.value, H.WrongSession)
    assert not any(b"/identity" in r for r in hub.raw)


def test_the_check_is_asked_once_per_client(tmp_path, old_port):
    hub = old_port(identity=MINE, health=MINE, served=True)
    with H.HubClient(hub.url, TOKEN, session=MINE) as client:
        for _ in range(3):
            client.snapshot()
    assert sum(b"/identity" in r for r in hub.raw) == 1
    assert sum(b"/compatibility" in r for r in hub.raw) == 1


def test_the_right_session_costs_one_small_read(live_server, monkeypatch):
    """Against the suite's real hub: the right session passes, and a command pays ONE request more for it, with no token in it and under a kilobyte for
    an answer, however much it asks afterwards; it waits for nothing, and computes little.

    BY WHAT IS DONE AND NOT BY THE CLOCK. What this is for is a check that begins to ask for each request, asks again, reads something large or works
    hard. The clock said 26 and 53 ms of the same check, for 25 allowed, on a machine at a load above 20. A hub that lets the question WAIT is not seen here:
    `test_the_identity_route_does_not_wait_for_a_writer`."""
    import httpx
    r = httpx.post(f"{live_server['base']}/ext/collab/v1/join", timeout=10, json={
        **OUR_JOIN, "invite": live_server["invite"], "name": "lee",
        "hello": {}})
    token = r.json()["token"]
    session = httpx.get(f"{live_server['base']}/ext/collab/v1/identity", timeout=5).json()["session_id"]
    asked, waited, here = [], [], threading.get_ident()
    request, sleep = httpx.HTTPTransport.handle_request, time.sleep

    def noted(self, one):
        answer = request(self, one)
        asked.append((one.url.path.rpartition("/")[2], "authorization" in one.headers, answer.headers))
        return answer

    def slept(seconds):
        if threading.get_ident() == here:
            waited.append(seconds)
        sleep(seconds)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", noted)
    monkeypatch.setattr(time, "sleep", slept)

    def once(expected):
        """What a command with two reads asks for, and what this process, the hub in it too, computes meanwhile."""
        asked.clear()
        began = time.process_time()
        with H.HubClient(live_server["base"], token, session=expected) as client:
            client.snapshot()
            client.snapshot()
        return time.process_time() - began, [(path, with_token) for path, with_token, _ in asked]
    _, plain = once("")
    _, checked = once(session)
    assert plain == [("compatibility", False), ("snapshot", True), ("snapshot", True)]
    assert checked == [plain[0], ("identity", False), *plain[1:]]
    assert int(asked[1][2]["content-length"]) < 1024, "and what comes back is small"
    assert waited == []
    # THE LEAST OF TWENTY: what else the machine does only ever adds. Measured 3.5 to 7 ms more with the check, at a load of up to 52 too.
    without, with_it = (min(once(expected)[0] for _ in range(20)) for expected in ("", session))
    print(f"\nL8 cost: {without * 1000:.2f} ms of processor without the check, {with_it * 1000:.2f} ms with it")
    assert with_it - without < 0.025, f"the check computes for {(with_it - without) * 1000:.1f} ms"


def test_the_listener_reconnecting_to_the_old_port_refuses_before_its_bearer_goes(old_port):
    """The daemon's own preflight (`compatibility.check_host`) asks the same question
    before its authenticated client reads the snapshot; a mismatch is a reconnect."""
    import asyncio
    import httpx
    from collab.compatibility import check_host
    hub = old_port()
    ours = old_port(identity=MINE, health=MINE)

    async def run(url):
        async with httpx.AsyncClient() as client:
            await check_host(client, url, MINE)
    with pytest.raises(RuntimeError, match="another session") as caught:
        asyncio.run(run(hub.url))
    assert OTHER not in str(caught.value)
    asyncio.run(run(ours.url))
    asyncio.run(run(old_port(identity=None, health=MINE).url))     # one without `/identity`
    with pytest.raises(RuntimeError, match="did not say which session"):
        asyncio.run(run(old_port(identity=None, health=None).url))
    assert hub.leaked() == [] and ours.leaked() == []


def test_one_that_names_no_session_is_sent_nothing_where_only_a_request_can_ask(tmp_path, old_port, monkeypatch):
    """A 404 to both questions, or an answer without the field, was «an older hub» and was sent the token wherever the
    connection itself could not be asked: by the dashboard's reads, and by every command behind a proxy of the
    environment's. No hub that passes `/compatibility` is so old: 2.0.0 names its session in `/health`."""
    for health in (None, MINE):
        hub = old_port(identity=None, health=health, served=True)
        profile = _profile(tmp_path, hub.url)
        with H.HubClient(profile.url, profile.token, session=profile.session_id) as client:
            client._client._transport._pool._network_backend, client._asks = client._asks.inner, None
            if health:
                client.snapshot()
                light_http.get_json(profile, "/ext/collab/v1/intakes", maximum=64 * 1024)
                assert len(hub.leaked()) == 2           # the right one is served
                continue
            with pytest.raises(H.SessionUnproven):
                client.snapshot()
        with pytest.raises(light_http.LightError, match="did not say which session"):
            light_http.get_json(profile, "/ext/collab/v1/intakes", maximum=64 * 1024)
        assert hub.leaked() == [], hub.leaked()


# --- the passkey approval transport (review R6-4) ---------------------------------------------

def _approval(tmp_path, url):
    from collab.client.passkey_adapter import ApprovalTransport
    profile = _profile(tmp_path, url)
    profile.participant_id = "p_aaaaaaaaaaaa"
    return ApprovalTransport(profile)


def _approval_requests(hub) -> list[bytes]:
    return [r for r in hub.raw if b"/approval/" in r.split(b"\r\n")[0]]


def test_the_approval_transport_sends_no_bearer_to_another_sessions_hub(tmp_path, old_port):
    """It built its own client and compared the local profile with itself, so the token went to
    whatever held the port: GET /approval/capabilities, with it, was the first thing sent."""
    import asyncio
    from collab.client.passkey_adapter import AdapterError
    hub = old_port()

    async def run():
        transport = _approval(tmp_path, hub.url)
        said = []
        try:
            for ask in (lambda: transport.ready(), lambda: transport.request("GET", "keys"),
                        lambda: transport.request("POST", "enrol/begin", {"method": "passkey"})):
                with pytest.raises(AdapterError) as caught:
                    await ask()
                said.append(str(caught.value))
        finally:
            await transport.close()
        return said
    said = asyncio.run(run())
    assert hub.leaked() == [] and _approval_requests(hub) == [], hub.raw
    assert any(b"/health" in r for r in hub.raw), "the stand-in was never asked who it is"
    assert all("nothing was sent" in line and OTHER not in line for line in said), said


def test_an_approval_window_asks_again_after_the_wait_for_a_person(tmp_path, old_port, monkeypatch):
    """The window stays open for minutes. A port that changed hands since it opened is caught
    before the next operation's bearer; within one operation the question is asked once."""
    import asyncio
    from types import SimpleNamespace
    from collab.client import passkey_adapter
    hub = old_port(identity=MINE, health=MINE, served=True)
    clock = {"now": 100.0}
    monkeypatch.setattr(passkey_adapter, "time", SimpleNamespace(
        monotonic=lambda: clock["now"], time=time.time))

    async def run():
        transport = _approval(tmp_path, hub.url)
        try:
            for _ in range(2):                              # one operation: two requests, one check
                await transport.request("GET", "keys")
            assert len(hub.leaked()) == 2                   # the right hub is given the bearer
            assert sum(b"/identity" in r for r in hub.raw) == 1
            hub.identity = OTHER                            # another session's hub took the port ...
            clock["now"] += passkey_adapter.VERIFIED_SECONDS    # ... while a person was reading
            with pytest.raises(passkey_adapter.AdapterError, match="nothing was sent"):
                await transport.request("POST", "requests/ar_1/approve", {"receipt": "x"})
        finally:
            await transport.close()
    asyncio.run(run())
    assert len(hub.leaked()) == 2 and not any(b"/approve " in r for r in hub.raw), hub.leaked()


# --- a host that does not say whose it is (review R6-6) ---------------------------------------

class Mute(StandIn):
    """Answers /compatibility as a real hub; to `/identity` and `/health`, only `how`."""

    def __init__(self, how):
        self.how = how
        super().__init__()

    def _one(self, conn):
        import struct
        first = conn.recv(65536, socket.MSG_PEEK)
        if not any(p in first.split(b"\r\n")[0] for p in (b"/identity", b"/health")):
            return super()._one(conn)
        with conn:
            self.raw.append(self.whole(conn))
            if self.how == "reset":
                conn.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
            elif self.how == "silent":
                time.sleep(1.5)
            else:
                status, body = self.how
                conn.sendall(b"HTTP/1.1 %d X\r\nContent-Length: %d\r\nConnection: close\r\n\r\n"
                             % (status, len(body)) + body)


NO_ANSWER = {"reset": "reset", "503": (503, b'{"detail":"starting"}'), "429": (429, b'{"detail":"slow down"}'),
             "not JSON": (200, b"<html>"), "a list": (200, b"[]"), "a null id": (200, b'{"session_id":null}'),
             "a redirect": (302, b"{}"), "too large": (200, b'{"x":"' + b"y" * 300_000 + b'"}')}


@pytest.mark.parametrize("how", NO_ANSWER.values(), ids=NO_ANSWER.keys())
def test_a_host_that_does_not_say_whose_it_is_gets_no_bearer_from_any_reader(tmp_path, how):
    """Every reader took a missing answer for an older hub and sent the token: another
    session's hub, busy or broken on both routes, was handed it, and its 401 settled the
    queued op `refused`. All four readers, one kind of silence each run."""
    import asyncio
    import httpx
    from collab.client.passkey_adapter import AdapterError
    from collab.compatibility import check_host
    hub = Mute(how)
    try:
        profile = _profile(tmp_path, hub.url)
        op = {"op_id": "op_" + "6" * 32, "kind": "launch.request", "session": MINE, "v": 1,
              "body": {"slot": "builder"}}
        outcome = operations.submit(profile, op)
        assert outcome["state"] == "queued" and "did not say which session" in outcome["detail"], outcome
        row = operations.Outbox(profile.dir).get(op["op_id"])
        assert row["state"] == "queued" and not int(row.get("attempts") or 0), row
        with pytest.raises(light_http.LightError, match="did not say which session"):
            light_http.get_json(profile, "/ext/collab/v1/intakes", maximum=64 * 1024)

        async def daemon_and_approval():
            async with httpx.AsyncClient() as client:
                with pytest.raises(RuntimeError, match="did not say which session"):
                    await check_host(client, hub.url, MINE)
            transport = _approval(tmp_path, hub.url)
            try:
                with pytest.raises(AdapterError, match="nothing was sent"):
                    await transport.ready()
            finally:
                await transport.close()
        asyncio.run(daemon_and_approval())
    finally:
        hub.close()
    assert sum(b"/health" in r.split(b"\r\n")[0] for r in hub.raw) == 6, \
        "a reader skipped the question: twice on the connections of an operation and of an approval, once by the other two"
    assert hub.leaked() == [], hub.leaked()


def test_a_host_silent_on_both_questions_is_no_answer_too(tmp_path):
    hub = Mute("silent")
    try:
        with pytest.raises(light_http.LightError, match="did not say which session"):
            light_http.get_json(_profile(tmp_path, hub.url), "/ext/collab/v1/intakes", maximum=64 * 1024,
                                timeout=0.3)
    finally:
        hub.close()
    assert hub.leaked() == [], hub.leaked()


def test_only_a_404_or_an_object_without_the_field_says_that_no_session_is_named():
    from collab.compatibility import named_session
    assert named_session(200, {"session_id": MINE}) == MINE
    assert named_session(404, None) == "" == named_session(200, {"status": "ok"})
    for status, answer in ((0, None), (200, None), (200, []), (200, {"session_id": ""}),
                           (200, {"session_id": 7}), (302, {}), (401, {}), (429, {}), (500, {})):
        assert named_session(status, answer) is None, (status, answer)


def test_one_route_that_answers_is_enough(tmp_path, old_port, monkeypatch):
    """`/identity` over its rate bound (429) with `/health` answering: the right session is
    served and the wrong one refused – a busy hub is not a silent one."""
    real = H.HubClient._bounded_request

    def limited(self, method, path, **kw):
        if path.endswith("/identity"):
            raise H._with_status(H.HubError("slow down"), type("R", (), {"status_code": 429, "headers": {}})())
        return real(self, method, path, **kw)
    monkeypatch.setattr(H.HubClient, "_bounded_request", limited)
    for health, right in ((MINE, True), (OTHER, False)):
        hub = old_port(identity=None, health=health)
        with H.HubClient(hub.url, TOKEN, session=MINE) as client:
            with pytest.raises(H.HubError) as caught:
                client.snapshot()
        assert isinstance(caught.value, H.WrongSession) is not right
        assert bool(hub.leaked()) is right


# --- the proof a returning guest sends in the /join body (review R6-5) ------------------------

def _guest(tmp_path, monkeypatch, url):
    monkeypatch.setenv("COLLAB_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("COLLAB_CONFIG", str(tmp_path / "config.json"))
    _profile(tmp_path, url).save()


def _join(url, invite="inv_" + "k" * 24):
    from collab.client import onboard
    return onboard.join_session(f"{url}/#{invite}", name="ann", start_daemon=False)


def _joins(hub) -> list[bytes]:
    return [r for r in hub.raw if r.startswith(b"POST") and b"/join " in r.split(b"\r\n")[0]]


def test_a_new_session_on_an_old_address_is_not_given_the_old_sessions_token(tmp_path, old_port, monkeypatch):
    """The saved profile matched by URL, so the hub of ANOTHER session, on a reused address and
    joined under the same name, received the old token before anybody asked who it was."""
    hub = old_port()
    _guest(tmp_path, monkeypatch, hub.url)
    with pytest.raises(H.HubError):                         # the stand-in refuses every join
        _join(hub.url)
    assert len(_joins(hub)) == 1, "the join itself must still go"
    assert hub.leaked() == [], hub.leaked()


def test_an_older_hub_that_names_no_session_is_joined_without_the_proof(tmp_path, old_port, monkeypatch):
    hub = old_port(identity=None, health=None)
    _guest(tmp_path, monkeypatch, hub.url)
    with pytest.raises(H.HubError):
        _join(hub.url)
    assert len(_joins(hub)) == 1 and hub.leaked() == [], hub.leaked()


def test_a_join_whose_host_does_not_say_whose_it_is_sends_nothing(tmp_path, monkeypatch):
    hub = Mute("reset")
    try:
        _guest(tmp_path, monkeypatch, hub.url)
        with pytest.raises(H.HubError, match="did not say which session.*nothing was joined"):
            _join(hub.url)
    finally:
        hub.close()
    assert _joins(hub) == [] and hub.leaked() == [], hub.raw


def test_the_session_the_token_belongs_to_is_given_it_at_its_own_address(tmp_path, old_port, monkeypatch):
    """The other side: the proof still reaches its own session at the address it was saved
    for, and a name never used here asks no extra question."""
    hub = old_port(identity=MINE, health=MINE)
    _guest(tmp_path, monkeypatch, hub.url)
    with pytest.raises(H.HubError):
        _join(hub.url)
    assert len(_joins(hub)) == 1 and hub.leaked() == _joins(hub)
    from collab.client import onboard
    before = len(hub.raw)
    with pytest.raises(H.HubError):
        onboard.join_session(f"{hub.url}/#inv_{'k' * 24}", name="new", start_daemon=False)
    asked = [r.split(b"\r\n")[0] for r in hub.raw[before:]]
    assert not any(b"/identity" in r for r in asked) and len(hub.leaked()) == 1, asked


def test_a_strangers_hub_that_claims_our_sessions_id_is_not_given_its_token(tmp_path, old_port, monkeypatch):
    """Review R7C-1, a regression of the R6-5 fix. Chosen by the session a host NAMES, the
    token went to any hub that named it: a stranger's, joined through its own link, answering
    /identity with the id of a session this person had joined under the same name – an id the
    public agent card shows. What a host says of itself is said without credentials; the
    token goes back only to the address it was saved for. The join itself still goes, with no
    proof, and no question is even asked of a hub over plain http, which can sign no address."""
    hub = old_port(identity=MINE, health=MINE)              # a stranger, claiming to be MINE
    _guest(tmp_path, monkeypatch, "https://where-mine-really-is.example")
    with pytest.raises(H.HubError) as refused:
        _join(hub.url)
    assert len(_joins(hub)) == 1, f"the join itself must still go: {refused.value} | {hub.raw}"
    assert hub.leaked() == [], hub.leaked()
    assert not any(b"who=" in r.split(b"\r\n")[0] for r in hub.raw)


def test_the_address_is_compared_as_what_is_connected_to():
    from collab.client.onboard import _place
    assert _place("HTTP://Example.TEST/") == _place("http://example.test:80") == ("http", "example.test", 80, "")
    assert _place("https://example.test/a/") == _place("https://example.test:443/a")
    assert _place("http://[::1]:80/a") == ("http", "::1", 80, "/a")
    # Every one of these is a place of its own: behind one name, each path may be somebody else's (R15-1).
    apart = ["http://example.test", "https://example.test", "https://example.test:8443", "http://127.0.0.1:8001",
             "http://127.0.0.1:8002", "https://h.test", "https://h.test/evil", "https://h.test/teamA", "https://h.test/teama",
             "https://h.test/hubs/a", "https://h.test/hubs/b", "https://h.test/s/s_one", "https://h.test/s/s_two",
             "https://h.test/s/s_one/a", "https://h.test/s/s_one/b"]
    assert len({_place(one) for one in apart}) == len(apart)


@pytest.mark.parametrize("url", [
    "", "//h.test", "h.test", "ftp://h.test", "http://a.test:notaport/", "https://h.test:8443 ", " https://h.test", "https://h.test\t",
    "https://me@h.test", "https://h.test?x", "https://h.test/a?b", "https://h.test/a#b", "https://h.test\\evil",
    "https://h.test/s/real/../evil", "https://h.test/s/real/..", "https://h.test/x/../s/evil", "https://h.test/../s/evil",
    "https://h.test/s/./evil", "https://h.test//s/evil", "https://h.test/%73/evil", "https://h.test/s/real/%2e%2e/evil",
    "https://h.test/a;b", "https://h.test/\u00e4", None])
def test_an_address_that_is_not_plainly_one_place_is_none(url):
    """Two that read it would not agree where it leads. None is equal to no recorded address, nor to another None."""
    from collab.client.onboard import _place
    assert _place(url) is None


@pytest.mark.parametrize("recorded, link", [("https://h.test/teamA", "https://h.test/teamB"), ("https://h.test", "https://h.test/evil"),
                                            ("https://h.test/s/a/../b", "https://h.test/s/a/../b")])
def test_a_neighbour_behind_one_name_is_not_the_address_we_had(tmp_path, monkeypatch, recorded, link):
    """By the addresses on record the token went there without even a proof being asked for."""
    from collab.client import onboard
    _guest(tmp_path, monkeypatch, recorded)

    class Client:
        base_url = link

        def check_host(self):
            pass

        def _ask_host(self):
            return type("Nothing", (), {"named": "", "term": None})

        def host_session(self, known):
            return MINE
    assert onboard._resume_proof(Client(), "ann") == ""
    if ".." not in recorded:
        Client.base_url = recorded
        assert onboard._resume_proof(Client(), "ann") != ""


def test_a_guest_comes_back_by_its_own_link_after_its_address_was_rewritten(tmp_path, old_port, monkeypatch):
    """Review R8C-1, a regression of the R7C-1 fix. A join – and the daemon after it – rewrite
    the profile's address to the hub's local TLS route. Matched against that address alone,
    the very link the guest first joined by was «another address», the proof stayed home and
    the hub answered that the name belongs to somebody offline. Every address this profile
    recorded for the session's hub counts; the one the person first joined by is in its route
    record."""
    import json
    hub = old_port(identity=MINE, health=MINE)
    _guest(tmp_path, monkeypatch, "https://127.0.0.1:1")           # the rewritten address
    profile = _profile(tmp_path, "https://127.0.0.1:1")
    (profile.dir / "routes.json").write_text(json.dumps({
        "session_id": MINE, "original_user_url": hub.url, "public_url": "", "local_url": "",
        "secure_local_url": "", "local_certificate": ""}))
    with pytest.raises(H.HubError):
        _join(hub.url)
    assert len(_joins(hub)) == 1 and hub.leaked() == _joins(hub)
    # A route record that belongs to ANOTHER session vouches for nothing.
    (profile.dir / "routes.json").write_text(json.dumps({
        "session_id": OTHER, "original_user_url": hub.url}))
    hub.raw.clear()
    with pytest.raises(H.HubError):
        _join(hub.url)
    assert hub.leaked() == []


def test_a_guest_who_comes_back_to_a_real_hub_is_the_same_participant(tmp_path, live_server, monkeypatch):
    """Against the suite's real hub: the proof is chosen by session and still gives the row back."""
    monkeypatch.setenv("COLLAB_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("COLLAB_CONFIG", str(tmp_path / "config.json"))
    first, _, _ = _join(live_server["base"], live_server["invite"])
    again, _, _ = _join(live_server["base"], live_server["invite"])
    assert again.participant_id == first.participant_id and again.name == "ann"
    assert again.token != first.token


# --- a port that changes hands after the check (review R6-7) ----------------------------------

class Taken(StandIn):
    """This session's hub to the first question, another's from the first `after` request on."""

    def __init__(self, after):
        self.after = after
        super().__init__(identity=MINE, health=MINE)

    def _one(self, conn):
        first = conn.recv(65536, socket.MSG_PEEK).split(b"\r\n")[0]
        if self.after in first:
            self.identity = self.health = OTHER
        super()._one(conn)


def _op(digit):
    return {"op_id": "op_" + digit * 32, "kind": "launch.request", "session": MINE, "v": 1,
            "body": {"slot": "builder"}}


def test_a_401_from_a_hub_that_took_the_port_settles_nothing(tmp_path):
    """One client sends a whole outbox round. The port changed hands after its check, the new
    hub answered 401, and every op of the round was settled `refused` and lost. Now the first
    401 is questioned, that op waits with no attempt counted, and the next sends no bearer."""
    hub = Taken(b"/ops")
    try:
        profile = _profile(tmp_path, hub.url)
        box = operations.Outbox(profile.dir)
        for digit in "12":
            box.enqueue(_op(digit))
        with H.HubClient(profile.url, profile.token, session=profile.session_id) as client:
            outcomes = [operations.send(box, _op(d)["op_id"], client, background=True) for d in "12"]
        assert [o["state"] for o in outcomes] == ["queued", "queued"], outcomes
        assert all("another session" in o["detail"] for o in outcomes), outcomes
        for digit in "12":
            row = box.get(_op(digit)["op_id"])
            assert row["state"] == "queued" and not int(row.get("attempts") or 0), row
    finally:
        hub.close()
    # The one that was already on its way when the port moved cannot be unsent; no second one goes.
    assert len(hub.leaked()) == 1 and b"/ops" in hub.leaked()[0], hub.leaked()


def test_a_401_from_the_right_hub_is_still_final(tmp_path, old_port):
    """A revoked token must not queue for ever behind the new question."""
    hub = old_port(identity=MINE, health=MINE)
    profile = _profile(tmp_path, hub.url)
    outcome = operations.submit(profile, _op("3"))
    assert outcome["state"] == "refused" and outcome["status"] == 401, outcome


def test_every_kind_of_request_questions_a_401(tmp_path):
    """Reads, coded reads, uploads, downloads, the composer and the approval routes."""
    from collab.client import approval, composer
    sent = tmp_path / "f.txt"
    sent.write_text("x")
    asks = {
        "/snapshot": lambda c: c.snapshot(),
        "/replay": lambda c: c.replay_page(),
        "/goals/": lambda c: c.goal("g_1"),
        "/files ": lambda c: c.upload_file(sent),
        "/content": lambda c: c.download_file("f_1", tmp_path / "in"),
        "/messages": lambda c: composer._post(c, "/ext/collab/v1/messages", {"text": "x"}),
        "/approval/keys": lambda c: approval.ApprovalClient(c).keys(),
    }
    for path, ask in asks.items():
        hub = Taken(path.encode())
        try:
            with H.HubClient(hub.url, TOKEN, session=MINE) as client:
                with pytest.raises((H.WrongSession, composer._Refused, approval.ApprovalRefused)) as caught:
                    ask(client)
                assert ("another session" in str(caught.value)
                        or getattr(caught.value, "code", "") == "wrong_session"), (path, caught.value)
                with pytest.raises(H.WrongSession):         # and the proof is gone
                    client.snapshot()
        finally:
            hub.close()
        assert len(hub.leaked()) == 1, (path, hub.leaked())


def test_a_client_held_while_a_person_decides_asks_again(tmp_path, old_port, monkeypatch):
    """Strong approval keeps one client from its first read to the person's decision: minutes.
    The proof made at the start is not carried to the end."""
    import types
    hub = old_port(identity=MINE, health=MINE)
    clock = {"now": 100.0}
    monkeypatch.setitem(__import__("sys").modules, "time", types.SimpleNamespace(
        **{**vars(time), "monotonic": lambda: clock["now"]}))
    with H.HubClient(hub.url, TOKEN, session=MINE) as client:
        client.check_host()
        hub.identity = OTHER
        clock["now"] += H.VERIFIED_SECONDS
        with pytest.raises(H.WrongSession):
            client.snapshot()
    assert hub.leaked() == [], hub.leaked()


# --- any refusal, not a 401 alone (review R7C-4) ----------------------------------------------

class TakenByAProgram(StandIn):
    """This session's hub until the first `after` request; from then on some other program,
    which answers EVERYTHING with `how` – the session questions too."""

    def __init__(self, after, how):
        self.after, self.how, self.taken = after, how, False
        super().__init__(identity=MINE, health=MINE)

    def _one(self, conn):
        first = conn.recv(65536, socket.MSG_PEEK).split(b"\r\n")[0]
        self.taken = self.taken or self.after in first
        if not self.taken:
            return super()._one(conn)
        with conn:
            conn.settimeout(5)
            self.raw.append(self.whole(conn))
            status, body = self.how
            conn.sendall(b"HTTP/1.1 %d X\r\nContent-Type: application/json\r\nContent-Length: %d\r\n"
                         b"Connection: close\r\n\r\n" % (status, len(body)) + body)


PROGRAMS = {"404": (404, b'{"detail":"Not Found"}'), "403": (403, b'{"detail":"Forbidden"}'), "405": (405, b'{"detail":"Method Not Allowed"}'),
            "410": (410, b'{"detail":"Gone"}'), "302": (302, b"{}"),
            "a coded refusal": (409, b'{"detail":{"code":"unknown_goal","detail":"no"}}')}


@pytest.mark.parametrize("how", PROGRAMS.values(), ids=PROGRAMS.keys())
def test_a_refusal_by_whatever_took_the_port_settles_nothing(tmp_path, how):
    """Only a 401 was questioned: a program that says anything else settled the op as refused,
    or expired, and the person's request was lost."""
    hub = TakenByAProgram(b"/ops", how)
    try:
        profile = _profile(tmp_path, hub.url)
        outcome = operations.submit(profile, _op("4"))
        row = operations.Outbox(profile.dir).get(_op("4")["op_id"])
    finally:
        hub.close()
    assert outcome["state"] == "queued" and "did not say which session" in outcome["detail"], outcome
    assert row["state"] == "queued" and not int(row.get("attempts") or 0), row
    assert len(hub.leaked()) == 1, hub.leaked()             # the one already on its way


def test_a_404_by_another_sessions_hub_settles_nothing(tmp_path):
    class Moved(Taken):
        def _one(self, conn):
            first = conn.recv(65536, socket.MSG_PEEK).split(b"\r\n")[0]
            if self.after not in first:
                return super()._one(conn)
            self.identity = self.health = OTHER
            with conn:
                self.raw.append(self.whole(conn))
                conn.sendall(b"HTTP/1.1 404 X\r\nContent-Length: 22\r\nConnection: close\r\n\r\n"
                             b'{"detail":"Not Found"}')
    hub = Moved(b"/ops")
    try:
        profile = _profile(tmp_path, hub.url)
        outcome = operations.submit(profile, _op("6"))
    finally:
        hub.close()
    assert outcome["state"] == "queued" and "another session" in outcome["detail"], outcome


def test_a_404_by_an_older_hub_is_final_and_by_a_program_that_replaced_it_is_not(tmp_path):
    """An older hub has no `/identity` and names its session in `/health`; a program that says 404 to everything names none."""
    for replaced, state in ((False, "refused"), (True, "queued")):
        class Older(TakenByAProgram):
            def _one(self, conn):
                first = conn.recv(65536, socket.MSG_PEEK).split(b"\r\n")[0]
                if not replaced and self.after in first:
                    with conn:
                        self.raw.append(self.whole(conn))
                        conn.sendall(b"HTTP/1.1 404 X\r\nContent-Length: 2\r\nConnection: close\r\n\r\n{}")
                    return None
                return super()._one(conn)
        hub = Older(b"/ops", (404, b'{"detail":"Not Found"}'))
        hub.identity, hub.health = None, MINE
        try:
            profile = _profile(tmp_path / state, hub.url)
            assert operations.submit(profile, _op("8"))["state"] == state
        finally:
            hub.close()


@pytest.mark.parametrize("how, words", [((403, b'{"detail":"no"}'), "refused"),
                                        ((410, b'{"detail":{"code":"expired","detail":"late"}}'), "expired")])
def test_a_refusal_by_this_sessions_own_hub_is_final(tmp_path, old_port, how, words):
    class Refusing(StandIn):
        def _one(self, conn):
            first = conn.recv(65536, socket.MSG_PEEK).split(b"\r\n")[0]
            if b"/ops" not in first:
                return super()._one(conn)
            with conn:
                self.raw.append(self.whole(conn))
                conn.sendall(b"HTTP/1.1 %d X\r\nContent-Length: %d\r\nConnection: close\r\n\r\n"
                             % (how[0], len(how[1])) + how[1])
    hub = Refusing(identity=MINE, health=MINE)
    try:
        assert operations.submit(_profile(tmp_path, hub.url), _op("7"))["state"] == words
    finally:
        hub.close()


@pytest.mark.parametrize("how", [(404, b'{"detail":"Not Found"}'), (404, b"<html>"), (200, b"<html>"), (200, b"[]"),
                                 (200, b'{"x":"' + b"y" * 300_000 + b'"}')],
                         ids=["a 404", "an HTML 404", "not JSON", "a list", "too large"])
def test_a_record_is_not_given_up_on_the_word_of_whatever_took_the_port(tmp_path, how):
    """Goal delivery gives up for good on a refusal, an unreadable answer and one too large."""
    hub = TakenByAProgram(b"/goals/", how)
    try:
        with H.HubClient(hub.url, TOKEN, session=MINE) as client:
            with pytest.raises(H.WrongSession):
                client.goal("g_1")
    finally:
        hub.close()
