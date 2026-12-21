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
unauthenticated GET per client object. Measured here (WSL2, 2026-12-20), median
of 20 fresh clients each reading the snapshot once, three runs: 7.2–8.2 ms
without the check, 8.7–8.9 ms with it – 0.5 to 1.7 ms added a command. The last
test bounds the difference at 25 ms, for a loaded machine.
"""
from __future__ import annotations

import json
import socket
import statistics
import threading
import time
from pathlib import Path

import pytest

from collab.compatibility import advertisement
from collab.config import SessionProfile
from collab.client import hub_client as H
from collab.client import light_http, operations

TOKEN = "tok-L8-" + "z" * 24
MINE, OTHER = "s_mine0001", "s_other002"


class StandIn:
    """A raw HTTP server on loopback that records every request's bytes."""

    def __init__(self, *, identity=OTHER, health=OTHER):
        self.identity, self.health = identity, health
        self.raw: list[bytes] = []
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(16)
        self.url = f"http://127.0.0.1:{self.sock.getsockname()[1]}"
        self.alive = True
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        while self.alive:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._one, args=(conn,), daemon=True).start()

    def _one(self, conn):
        with conn:
            conn.settimeout(5)
            data = b""
            while b"\r\n\r\n" not in data:
                chunk = conn.recv(65536)
                if not chunk:
                    return
                data += chunk
            head, _, rest = data.partition(b"\r\n\r\n")
            length = 0
            for line in head.split(b"\r\n"):
                if line.lower().startswith(b"content-length:"):
                    length = int(line.split(b":")[1])
            while len(rest) < length:
                rest += conn.recv(65536)
            self.raw.append(head + b"\r\n\r\n" + rest)
            path = head.split(b" ")[1].split(b"?")[0].decode()
            status, body = 401, {"detail": "invalid or revoked token"}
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
        self.sock.close()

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


def test_an_older_hub_that_names_no_session_keeps_working(tmp_path, old_port):
    """No /identity and a /health without a session id: proceed as before the check
    existed. The bearer goes (an older hub must keep working) – this is the documented case."""
    hub = old_port(identity=None, health=None)
    profile = _profile(tmp_path, hub.url)
    with H.HubClient(profile.url, profile.token, session=profile.session_id) as client:
        with pytest.raises(H.HubError) as caught:
            client.snapshot()
    assert not isinstance(caught.value, H.WrongSession)
    assert hub.leaked(), "an older hub's check refused a request it should have let through"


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
    hub = old_port(identity=MINE, health=MINE)
    with H.HubClient(hub.url, TOKEN, session=MINE) as client:
        for _ in range(3):
            with pytest.raises(H.HubError):
                client.snapshot()
    assert sum(b"/identity" in r for r in hub.raw) == 1
    assert sum(b"/compatibility" in r for r in hub.raw) == 1


def test_the_right_session_costs_one_small_read(live_server):
    """Against the suite's real hub: the right session passes, and the added wall time per
    command is bounded (measured 0.5–1.7 ms; bound 25 ms, for a loaded machine)."""
    import httpx
    r = httpx.post(f"{live_server['base']}/ext/collab/v1/join", timeout=10, json={
        "protocol_major": 2, "version": "2.0.0", "invite": live_server["invite"], "name": "lee",
        "hello": {}})
    token = r.json()["token"]
    session = httpx.get(f"{live_server['base']}/ext/collab/v1/identity", timeout=5).json()["session_id"]

    def once(expected):
        began = time.perf_counter()
        with H.HubClient(live_server["base"], token, session=expected) as client:
            client.snapshot()
        return time.perf_counter() - began
    for _ in range(3):
        once(""), once(session)
    plain = statistics.median(once("") for _ in range(20))
    checked = statistics.median(once(session) for _ in range(20))
    print(f"\nL8 cost: plain {plain * 1000:.2f} ms, checked {checked * 1000:.2f} ms")
    assert checked - plain < 0.025, f"the check added {(checked - plain) * 1000:.1f} ms"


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
    asyncio.run(run(old_port(identity=None, health=None).url))     # an older hub: proceeds
    assert hub.leaked() == [] and ours.leaked() == []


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
    assert any(b"/identity" in r for r in hub.raw), "the stand-in was never asked who it is"
    assert all("nothing was sent" in line and OTHER not in line for line in said), said


def test_an_approval_window_asks_again_after_the_wait_for_a_person(tmp_path, old_port, monkeypatch):
    """The window stays open for minutes. A port that changed hands since it opened is caught
    before the next operation's bearer; within one operation the question is asked once."""
    import asyncio
    from types import SimpleNamespace
    from collab.client import passkey_adapter
    hub = old_port(identity=MINE, health=MINE)
    clock = {"now": 100.0}
    monkeypatch.setattr(passkey_adapter, "time", SimpleNamespace(
        monotonic=lambda: clock["now"], time=time.time))

    async def run():
        transport = _approval(tmp_path, hub.url)
        try:
            for _ in range(2):                              # one operation: two requests, one check
                with pytest.raises(passkey_adapter.HubRefused):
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
