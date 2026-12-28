"""The standby's address, told ahead of time, and granting nothing by itself (H6.4).

A real hub, the real waiting process and the members' real route choice, over
loopback. What takes the session over does not exist yet: a stand-in that can
prove a chain of grants plays it. No tunnel is started here.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import socket
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from collab import cli, routes, standby_cli, standby_main, succession
from collab.client import host_term, standby
from collab.client.exclusive import decode
from collab.client.hub_client import HubClient, SessionUnproven
from collab.config import SessionProfile
from test_a_former_host_is_sent_nothing import Host
from test_a_standby_is_enrolled_by_a_gesture_and_everybody_is_told import World, _refused
from test_a_standby_is_kept_from_the_command_line import _parser
from test_approval_store import signer  # noqa: F401


def _profile(world, name, tmp_path):
    p = SessionProfile(session_id="s_test", url=world.base, name=name, host_name="alice", token=world.tokens[name],
                       home=str(tmp_path / name), participant_id=world.ids[name])
    p.save(make_current=False)
    return p


@pytest.fixture()
def world(live_server, signer, tmp_path, monkeypatch):  # noqa: F811
    w = World(live_server, signer, tmp_path)
    w.app.state.public_url = lambda: w.base             # the fixture says https://hub.example
    w.bob, w.cal = _profile(w, "bob", tmp_path), _profile(w, "cal", tmp_path)
    w.profile, w.keys = w.bob, standby.Keys(w.bob.dir / "standby")
    monkeypatch.setattr(cli, "_client", lambda p: HubClient(p.url, p.token, session=p.session_id, state_dir=p.dir))
    w.here = w.bob.dir / "standby"
    yield w
    assert standby_main.stop(w.here)


def _run(profile, *argv):
    args = _parser().parse_args(["standby", *argv])
    return args.func(args, profile)


def _port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _serve(world):
    port = _port()
    assert _run(world.bob, "serve", "--url", f"http://127.0.0.1:{port}", "--port", str(port)) == 0
    return f"http://127.0.0.1:{port}"


def _snapshot(world, profile):
    """What a member's daemon does with a snapshot's routes."""
    said = world.ok(profile.name, "GET", "/snapshot")["routes"]
    routes.remember(profile, said, original_url=profile.url)
    return said


def _select(profile):
    return asyncio.run(routes.select(profile))


def test_a_route_is_told_to_members_and_withdrawn_with_the_standby(world, capsys):
    world.enrol()
    url = _serve(world)
    assert "members have been told of it" in capsys.readouterr().out
    said = _snapshot(world, world.cal)
    assert said["standby_url"] == url and time.time() < said["standby_until"] <= time.time() + 86400
    assert routes.load(world.cal)["standby_url"] == url
    assert _run(world.cal, "status") == 0 and url in capsys.readouterr().out
    process = decode(standby_main.running(world.here)["stamp"])
    assert process.alive()

    assert _run(world.bob, "remove") == 0
    assert not process.alive(), "nothing to hold an address for"
    assert "standby_url" not in _snapshot(world, world.cal) and "standby_url" not in routes.load(world.cal)


def test_when_the_host_removes_it_the_standby_stops_serving_by_itself(world):
    world.enrol()
    _serve(world)
    process = decode(standby_main.running(world.here)["stamp"])
    world.ok("alice", "POST", "/replica/remove")
    assert "standby_url" not in _snapshot(world, world.cal)
    assert standby.keep_up(world.bob) is None
    assert not process.alive()


def test_a_reachable_route_alone_grants_nothing(world):
    """It answers, and is the right machine – and has not been handed the session."""
    world.enrol()
    url = _serve(world)
    _snapshot(world, world.cal)
    with HubClient(world.base, world.cal.token, session="s_test", state_dir=world.cal.dir) as hub:
        hub.snapshot()                                  # cal knows the host's key
    assert host_term.known(world.cal.dir) == 1
    gone = routes.load(world.cal) | {"local_url": "", "public_url": "", "original_user_url": f"http://127.0.0.1:{_port()}"}
    (world.cal.dir / "routes.json").write_text(json.dumps(gone))
    assert routes.load(world.cal)["standby_url"] == url and _select(world.cal) == ""
    # Nor is it taken for an older hub by a client that has its address already.
    for known in (True, False):
        where = world.cal.dir if known else None
        with HubClient(url, world.cal.token, session="s_test", state_dir=where) as hub:
            with pytest.raises(SessionUnproven):
                hub.snapshot()
    for path in ("/identity", "/health", "/snapshot", "/events", "/replica", "/standby", "/standby?nonce=x"):
        r = httpx.get(f"{url}/ext/collab/v1{path}", timeout=5)
        assert r.status_code == 503 and "session_id" not in r.text, path
    assert httpx.post(f"{url}/ext/collab/v1/join", json={}, timeout=5).status_code == 503


@pytest.fixture()
def successor(world):
    """What answers at the standby's address once the session was handed to it."""
    world.enrol()
    old = succession.host_key(Path(world.store.path).parent)
    new = world.keys.signing()
    grant = {"v": 1, "session": "s_test", "term": 2, "key": new[1], "at": 1}
    link = {"grant": grant, "signature": succession.sign(old[0], "grant", grant)}
    made = []

    def make(links=(link,), key=new):
        host = Host(term=2, key=key, knows=(world.cal.token,), links=links)
        host.identity_body["session_id"] = "s_test"
        made.append(host)
        (world.cal.dir / "routes.json").write_text(json.dumps({
            "session_id": "s_test", "original_user_url": f"http://127.0.0.1:{_port()}",
            "standby_url": host.url, "standby_until": int(time.time()) + 60}))
        return host
    yield make
    for h in made:
        h.close()


def test_the_host_the_old_one_named_is_found_at_the_route_and_no_other(world, successor):
    host_term.remember(world.cal.dir, succession.Term(1, succession.host_key(Path(world.store.path).parent)[1]))
    host = successor()
    assert _select(world.cal) == host.url
    assert host.leaked() == [], "asked and proved before a token leaves"
    for lie in ({"links": ()}, {"key": succession.new_signing_key()}):
        liar = successor(**lie)
        assert _select(world.cal) == "" and liar.raw and liar.leaked() == []
    # A command that got there first has already kept the new term.
    host = successor()
    host_term.remember(world.cal.dir, succession.Term(2, world.keys.signing()[1]))
    assert _select(world.cal) == host.url


def test_an_expired_route_is_not_tried_and_neither_is_one_nobody_can_check(world, successor):
    host = successor()
    assert _select(world.cal) == "" and host.raw == [], "no host's key kept: nothing to check it by"
    host_term.remember(world.cal.dir, succession.Term(1, succession.host_key(Path(world.store.path).parent)[1]))
    path = world.cal.dir / "routes.json"
    kept = json.loads(path.read_text())
    for until in (int(time.time()) - 1, "tomorrow", None, 2 ** 60):
        path.write_text(json.dumps(kept | {"standby_until": until}))
        assert _select(world.cal) == "" and host.raw == [], until
    path.write_text(json.dumps(kept | {"standby_url": "http://192.0.2.7:9"}))
    assert _select(world.cal) == "", "a token over plain HTTP to another machine"


def test_the_host_forgets_a_route_when_it_ends(world):
    world.enrol()
    _serve(world)
    enrolment = world.app.state.replica_enrolment
    until = enrolment.route(time.time())["until"]
    assert enrolment.route(until - 1) and enrolment.route(until + 1) is None


def _publish(world, who="bob", url=None, until=None, key=None, session="s_test"):
    url, until = url or world.url, until if until is not None else int(time.time()) + 600
    return world.ask(who, "POST", "/replica/route", standby_main.signed_route(
        key or world.keys.signing()[0], session, url, until))


def test_the_host_publishes_only_an_address_it_reached_and_the_standby_signed(world, monkeypatch):
    from collab.server import replica_routes
    monkeypatch.setattr(replica_routes, "ROUTES_PER_MINUTE", 100)
    world.enrol()
    world.url = _serve(world)
    world.ok("alice", "POST", "/replica/remove")
    world.offer()
    world.ok("alice", "POST", "/replica/enrol", world.approved())
    route = lambda: world.app.state.replica_enrolment.route(time.time())        # noqa: E731
    assert route() is None, "a new enrolment starts without one"
    for who in ("alice", "cal"):
        _refused(_publish(world, who), 403, "not_the_standby")
    _refused(_publish(world, key=succession.new_signing_key()[0]), 403, "bad_signature")
    _refused(_publish(world, session="s_other"), 403, "bad_signature")
    now = int(time.time())
    for until in (now - 1, now + 2 * 86400):
        _refused(_publish(world, until=until), 400, "bad_route")


@pytest.mark.parametrize("url", ["http://192.0.2.7:9", "ftp://127.0.0.1/", "http://127.0.0.1:9/?x=1", "https://a b", ""])
def test_an_address_no_token_may_go_to_is_not_even_asked(world, url, monkeypatch):
    world.enrol()
    monkeypatch.setattr(standby_main, "ask", lambda *a: pytest.fail("asked"))
    _refused(world.ask("bob", "POST", "/replica/route", {"url": url, "until": int(time.time()) + 60}), 400, "bad_route")
    world.app.state.public_url = lambda: "https://hub.example"
    _refused(_publish(world, url="http://127.0.0.1:9"), 400, "bad_route")


def test_an_address_that_leads_elsewhere_is_not_published(world):
    world.enrol()
    other = succession.new_signing_key()
    held = threading.Event()

    def answer(kind):
        server = socket.create_server(("127.0.0.1", 0))

        def run():
            # MORE THAN ONE CONNECTION: an address is asked for its version, and then whether it is the standby.
            for _ in range(2):
                conn, _ = server.accept()
                with conn:
                    head = conn.recv(65536).split(b"\r\n")[0]
                    nonce = succession.nonce_in(head.split(b" ")[1].partition(b"?")[2])
                    doc = {"session": "s_test", "nonce": nonce}
                    body = json.dumps({"signature": succession.sign(other[0], "standby", doc)}).encode()
                    if kind == "redirect":
                        conn.sendall(b"HTTP/1.1 302 X\r\nLocation: http://127.0.0.1:1/\r\nContent-Length: 0\r\n\r\n")
                    elif kind == "flood":
                        try:
                            conn.sendall(b"HTTP/1.1 200 OK\r\n\r\n" + b"x" * 50_000_000)
                        except OSError:
                            pass
                    elif kind == "silent":
                        held.wait(20)
                    else:
                        conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\n\r\n" % len(body) + body)
        threading.Thread(target=run, daemon=True).start()
        return f"http://127.0.0.1:{server.getsockname()[1]}"
    for kind, why in (("another key", "another machine"), ("redirect", "does not answer as a standby"),
                      ("flood", "cannot be reached"), ("silent", "cannot be reached")):
        began = time.monotonic()
        refused = _publish(world, url=answer(kind))
        _refused(refused, 409, "route_not_reached")
        assert why in refused.json()["detail"]["detail"], (kind, refused.text)
        assert time.monotonic() - began < 8
    held.set()
    assert world.app.state.replica_enrolment.route(time.time()) is None


def test_the_command_says_when_the_address_is_not_reached_and_what_next(world, capsys):
    assert _run(world.bob, "serve", "--url", world.base) == 1
    assert "not the session's standby" in capsys.readouterr().err
    world.enrol()
    assert _run(world.bob, "serve", "--stop") == 1
    assert "collab standby serve" in capsys.readouterr().err
    # The hub's own address: it answers, and not as this standby.
    assert _run(world.bob, "serve", "--url", world.base, "--json") == 1
    said = json.loads(capsys.readouterr().out)
    assert said["code"] == "route_not_reached" and "goes on trying" in said["detail"]
    assert _run(world.bob, "serve", "--stop") == 0
    assert not standby_main.running(world.here)


def test_a_session_purged_from_this_machine_ends_its_waiting_process(tmp_path, monkeypatch):
    monkeypatch.setenv("COLLAB_HOME", str(tmp_path))
    ended = []
    publisher = standby_main.Publisher("s_gone", tmp_path, "http://127.0.0.1:9", None, ended.append)
    assert publisher.publish() and len(ended) == 1


def test_silent_strangers_do_not_shut_the_host_out(world):
    """R9-5. Thirty-two of them held every place for as long as they stayed, and a handoff could not begin."""
    world.enrol()
    url = _serve(world)
    port, key = int(url.rsplit(":", 1)[1]), world.keys.signing()[1]
    crowd = [socket.create_connection(("127.0.0.1", port), timeout=20) for _ in range(standby_main.MAX_CONNECTIONS * 2)]
    try:
        for _ in range(3):
            began = time.monotonic()
            assert standby_main.ask(url, "s_test", key) == ""
            assert time.monotonic() - began < 2
        began = time.monotonic()
        assert all(c.recv(1) == b"" for c in crowd), "and none of them is kept"
        assert time.monotonic() - began < standby_main.EXCHANGE + 3
    finally:
        [c.close() for c in crowd]


def test_the_door_answers_without_a_delayed_acknowledgement(monkeypatch):
    """As the hub's own socket must (test_the_hub_answers_without_a_delayed_acknowledgement.py)."""
    key, seen, real = succession.new_signing_key(), [], standby_main.Door._exchange

    async def exchange(self, reader, writer):
        seen.append(writer.get_extra_info("socket").getsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY))
        await real(self, reader, writer)
    monkeypatch.setattr(standby_main.Door, "_exchange", exchange)
    listener = standby_main._listen("127.0.0.1", 0)
    door = standby_main.Door("s_test", key)
    serving = threading.Thread(target=door.run, args=(listener,))
    serving.start()
    try:
        assert standby_main.ask(f"http://127.0.0.1:{listener.getsockname()[1]}", "s_test", key[1]) == ""
    finally:
        door.close()
        serving.join(10)
    assert seen == [1, 1] and not serving.is_alive(), "its version, and whether it is the standby"


def test_a_burst_of_strangers_is_held_to_the_number_that_is_written(world):
    """R9c-2: everybody accepted in one turn ended the same oldest connection, and 439 were open after 1,500."""
    world.enrol()
    url = _serve(world)
    port, pid = int(url.rsplit(":", 1)[1]), decode(standby_main.running(world.here)["stamp"]).pid
    crowd = []

    def sockets():
        found = 0
        for f in Path(f"/proc/{pid}/fd").iterdir():
            with contextlib.suppress(FileNotFoundError):        # closed since it was listed
                found += "socket" in os.readlink(f)
        return found
    try:
        most = 0
        for n in range(900):
            c = socket.socket()
            c.setblocking(False)
            c.connect_ex(("127.0.0.1", port))
            crowd.append(c)
            if n % 100 == 99:
                most = max(most, sockets())
        time.sleep(0.5)
        left = sockets()
        print(f"\n900 at once: at most {most} sockets seen, {left} after half a second")
        # WHILE THEY COME, the number and what is on its way in or out: asyncio takes
        # `ACCEPTED` + 1 a turn, and one is several turns old before it is counted here
        # and closed. HOW MANY THAT IS, is the machine's speed: 170 to 199 here, 232 and 250 on
        # GitHub's. So only that it is far from all of them, which it is without any limit; the
        # fault this is about stood after they had come, and that is held to the number below.
        assert most <= 450
        assert left <= standby_main.MAX_CONNECTIONS + 10, "and once they have come, the number"
        assert standby_main.ask(url, "s_test", world.keys.signing()[1]) == ""
    finally:
        [c.close() for c in crowd]


def test_a_strangers_connections_cost_the_waiting_process_little(world):
    """It is a public address with nobody behind it yet."""
    world.enrol()
    url = _serve(world)
    pid = decode(standby_main.running(world.here)["stamp"]).pid
    port = int(url.rsplit(":", 1)[1])

    def used():
        fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
        rss = int(Path(f"/proc/{pid}/statm").read_text().split()[1]) * os.sysconf("SC_PAGE_SIZE")
        return (int(fields[11]) + int(fields[12])) / os.sysconf("SC_CLK_TCK"), rss / 2 ** 20
    if not Path("/proc/self/statm").exists():
        pytest.skip("no /proc to measure by")
    cpu, rss = used()
    time.sleep(2)
    idle = used()[0] - cpu
    conns = []
    for _ in range(200):                                # a head that never ends, from each
        c = socket.create_connection(("127.0.0.1", port), timeout=5)
        c.setblocking(False)
        conns.append(c)
    for _ in range(40):
        for c in conns:
            try:
                c.send(b"GET / HTTP/1.1\r\nX: " + b"y" * 4096)
            except OSError:
                pass
    time.sleep(1)
    busy, grown = used()
    [c.close() for c in conns]
    print(f"\nidle {idle / 2:.3f} CPU s/s at {rss:.0f} MiB; 200 endless heads: {busy - cpu:.2f} s CPU, +{grown - rss:.0f} MiB")
    assert idle < 0.1 and busy - cpu < 5 and grown - rss < 32
    assert standby_main.ask(url, "s_test", world.keys.signing()[1]) == "", "and it still answers"
