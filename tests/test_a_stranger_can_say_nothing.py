"""Without a token nothing is written and nothing is read, by any route there is.

The routes the A2A SDK adds asked for none: whoever had a hub's address could write into the session, as
«anonymous», in the open room, in a private one, or to a participant by name.
"""

from __future__ import annotations

import re

import httpx
import pytest

from collab.compatibility import request_headers

V1 = "/ext/collab/v1"
#: Meant for whoever has no token yet, or none for this hub: SPEC.md, «The extension surface».
OPEN = {"/.well-known/agent-card.json", "/openapi.json", "/docs", "/docs/oauth2-redirect", "/redoc",
        f"{V1}/join", f"{V1}/health", f"{V1}/compatibility", f"{V1}/identity"}


def _routes(routes, before=""):
    """Every path and method the app has, those of mounted and included routers with them."""
    for route in routes:
        path = before + getattr(route, "path", "")
        inner = getattr(route, "routes", None) or getattr(getattr(route, "original_router", None), "routes", None)
        if inner:
            yield from _routes(inner, path)
        else:
            for method in getattr(route, "methods", None) or ():
                yield method, path


def _say(text, **envelope):
    part = ({"data": {"collab": "v1", "kind": "chat", "text": text, **envelope}, "mediaType": "application/json"}
            if envelope else {"text": text})
    return {"message": {"messageId": "m", "role": "ROLE_USER", "parts": [part]}}


def _rows(store):
    """How many rows each table has: a message, a task, a participant, anything."""
    with store._lock:
        names = [r[0] for r in store._db.execute("SELECT name FROM sqlite_master WHERE type='table'")]
        return {n: store._db.execute(f'SELECT COUNT(*) FROM "{n}"').fetchone()[0] for n in names}


STRANGERS = {"no token, a stock client": {}, "no token, a collab client": request_headers(),
             "a wrong token": request_headers("nobody"), "an empty one": {**request_headers(), "Authorization": "Bearer"}}
strangers = pytest.mark.parametrize("who", STRANGERS.values(), ids=STRANGERS)


@strangers
def test_every_route_asks_who_is_there(live_server, who):
    base, store = live_server["base"], live_server["store"]
    before, asked = _rows(store), 0
    with httpx.Client(timeout=20, headers={**who, "A2A-Version": "1.0"}) as client:
        for method, path in sorted(set(_routes(live_server["app"].routes))):
            if path in OPEN:
                continue
            where = re.sub(r"\{[^}]*\}", "x", path)
            r = client.request(method, base + where, **({} if method in ("GET", "HEAD", "DELETE") else {"json": _say("x")}))
            assert r.status_code == 401, f"{method} {where}: {r.status_code} {r.text[:200]}"
            asked += 1
    print(f"\n{asked} routes and methods")
    assert asked > 100 and _rows(store) == before


METHODS = ("SendMessage", "SendStreamingMessage", "GetTask", "ListTasks", "CancelTask", "SubscribeToTask",
           "CreateTaskPushNotificationConfig", "GetTaskPushNotificationConfig", "ListTaskPushNotificationConfigs",
           "DeleteTaskPushNotificationConfig", "GetExtendedAgentCard", "message/send", "message/stream", "tasks/get",
           "tasks/cancel", "tasks/resubscribe", "tasks/pushNotificationConfig/set", "tasks/pushNotificationConfig/get",
           "tasks/pushNotificationConfig/list", "tasks/pushNotificationConfig/delete",
           "agent/getAuthenticatedExtendedCard", "a method of a later SDK")


@strangers
def test_every_method_of_the_one_a2a_address_asks_too(live_server, who):
    before = _rows(live_server["store"])
    with httpx.Client(timeout=20, headers=who) as client:
        for method in METHODS:
            for version in ({}, {"A2A-Version": "1.0"}):
                r = client.post(live_server["base"] + "/a2a", headers=version, json={
                    "jsonrpc": "2.0", "id": 1, "method": method, "params": {**_say("x"), "id": "T_1", "taskId": "T_1"}})
                assert r.status_code == 401, f"{method}: {r.status_code} {r.text[:200]}"
    assert _rows(live_server["store"]) == before


def test_nobody_hears_a_stranger(live_server):
    """What a member's open feed brings: the words of a participant after the stranger's, and not those."""
    from collab.protocol import EXT_PREFIX
    base, heard = live_server["base"], []
    with httpx.Client(timeout=20, headers=request_headers(live_server["host_token"])) as host, \
            host.stream("GET", f"{base}{EXT_PREFIX}/events") as feed:
        for path, body in (("/rest/message:send", _say("a stranger's words")),
                           ("/a2a", {"jsonrpc": "2.0", "id": 1, "method": "SendMessage",
                                     "params": _say("a stranger's words", to="alice")})):
            httpx.post(base + path, json=body, headers={"A2A-Version": "1.0"}, timeout=20)
        httpx.post(f"{base}{EXT_PREFIX}/messages", json={"text": "a member's words"}, timeout=20,
                   headers=request_headers(live_server["host_token"]))
        for line in feed.iter_lines():
            heard.append(line)
            if "a member's words" in line:
                break
    assert not [line for line in heard if "stranger" in line]


@pytest.mark.parametrize("path", ["/a2a", "/rest/message:send", f"{V1}/messages"])
def test_a_member_outside_a_private_room_is_refused_there_by_every_door(live_server, path):
    store = live_server["store"]
    store.add_participant("bob", "bob-token")
    host = store.participant_for_token(live_server["host_token"])
    store.add_room("secret", "alice", private=True, creator_id=host.id)
    before = store.max_seq()
    body = _say("let me in", room="secret")
    body = ({"jsonrpc": "2.0", "id": 1, "method": "SendMessage", "params": body} if path == "/a2a"
            else {"text": "let me in", "room": "secret"} if path.startswith(V1) else body)
    r = httpx.post(live_server["base"] + path, json=body, timeout=20,
                   headers={**request_headers("bob-token"), "A2A-Version": "1.0"})
    assert "no room called 'secret' that you are in; nothing was sent" in r.text and "\"ack\"" not in r.text and store.max_seq() == before


def test_words_from_nobody_are_refused_in_a_private_room_and_the_hubs_own_notice_is_not(session):
    """The room rule itself, without the doors in front of it."""
    import asyncio

    from collab.protocol import KIND_CHAT, KIND_SYSTEM, Envelope, RoomRefused
    store, hub = session["store"], session["app"].state.hub
    store.add_room("secret", "alice", private=True, creator_id="p_1")
    with pytest.raises(RoomRefused):
        asyncio.run(hub.publish(Envelope(kind=KIND_CHAT, sender="anonymous", text="x", room="secret")))
    assert store.max_seq() == 0
    asyncio.run(hub.publish(Envelope(kind=KIND_SYSTEM, sender="collab", text="x", room="secret")))
    assert store.max_seq() == 1


@pytest.mark.parametrize("envelope", [{}, {"room": "secret"}, {"to": "alice"}, {"from": "alice"}],
                         ids=["the open room", "a private room", "a participant", "in another's name"])
@pytest.mark.parametrize("path, wrap", [("/a2a", True), ("/rest/message:send", False), ("/any/rest/message:send", False),
                                        ("/rest/message:stream", False)])
def test_a_stranger_can_write_nowhere(live_server, path, wrap, envelope):
    store = live_server["store"]
    host = store.participant_for_token(live_server["host_token"])
    store.add_room("secret", "alice", private=True, creator_id=host.id)
    store.add_room_member("secret", host.id, added_by="alice")
    before, body = store.max_seq(), _say("a stranger's words", **envelope)
    if wrap:
        body = {"jsonrpc": "2.0", "id": 1, "method": "SendMessage", "params": body}
    for headers in ({}, {"Authorization": "Bearer"}, {"Authorization": "Bearer nobody"}):
        r = httpx.post(live_server["base"] + path, json=body, timeout=20,
                       headers={**request_headers(), "A2A-Version": "1.0", **headers})
        assert r.status_code == 401 and r.headers["WWW-Authenticate"], (headers, r.text)
    assert store.max_seq() == before
    r = httpx.post(live_server["base"] + path, json=body, timeout=20,
                   headers={**request_headers(live_server["host_token"]), "A2A-Version": "1.0"})
    assert r.status_code == 200 and store.max_seq() == before + 1, "a participant says it as before"


def test_a_strangers_upload_is_refused_before_it_is_taken_in(live_server):
    """It was read to its end first, into the hub's temporary files, and then refused."""
    import socket
    from urllib.parse import urlsplit
    at = urlsplit(live_server["base"])
    with socket.create_connection((at.hostname, at.port), timeout=10) as s:
        s.sendall(b"POST /ext/collab/v1/files HTTP/1.1\r\nHost: x\r\nContent-Type: multipart/form-data; boundary=b\r\n"
                  b"Content-Length: 50000000\r\n\r\n--b\r\n")
        assert s.recv(12) == b"HTTP/1.1 401"


def test_a_router_included_whole_is_refused_like_any_route(session):
    """Review R11-2: it has no path of its own, and by a walk over the routes it was «not there» and passed on."""
    from fastapi import APIRouter
    from fastapi.testclient import TestClient
    app, router = session["app"], APIRouter()

    @router.get(f"{V1}/later/thing")
    async def thing():
        return {"it": "asked for nothing"}
    app.include_router(router)
    app.router.routes.insert(0, app.router.routes.pop())        # before the SDK's own mount
    with TestClient(app) as client:
        assert client.get(f"{V1}/later/thing", headers=request_headers()).status_code == 401
        assert client.get(f"{V1}/not/there", headers=request_headers()).status_code == 401
        assert client.get(f"{V1}/later/thing", headers=request_headers(session["host_token"])).json()
        assert client.get(f"{V1}/not/there", headers=request_headers(session["host_token"])).status_code == 404


def test_a_stranger_is_not_told_who_is_here(live_server):
    """Review R11-3. What every released client reads of it, the session's id, stays."""
    where = f"{live_server['base']}{V1}/health"
    told = httpx.get(where, timeout=20).json()
    assert set(told) == {"status", "session_id", "authority"}
    mine = httpx.get(where, timeout=20, headers=request_headers(live_server["host_token"])).json()
    assert set(mine) - set(told) == {"host", "url", "connected", "tunnel_restarts", "seq", "uptime_seconds"} and told["session_id"] == mine["session_id"] == "s_test"


def test_what_a_stranger_needs_is_still_open(live_server):
    base = live_server["base"]
    for path in OPEN - {f"{V1}/join"}:
        assert httpx.get(base + path, timeout=20, headers=request_headers()).status_code == 200, path
    r = httpx.post(f"{base}{V1}/join", timeout=20, headers=request_headers(), json={
        "invite": live_server["invite"], "name": "newcomer", "protocol_major": 2, "version": "2.0.0"})
    assert r.status_code == 200, r.text


def test_the_executor_has_no_name_to_fall_back_to(live_server, monkeypatch):
    from collab.server.app import TokenGate

    async def open_gate(self, scope, receive, send):
        await self.app(scope, receive, send)
    monkeypatch.setattr(TokenGate, "__call__", open_gate)
    r = httpx.post(live_server["base"] + "/a2a", timeout=20, headers={"A2A-Version": "1.0"}, json={
        "jsonrpc": "2.0", "id": 1, "method": "SendMessage", "params": _say("a stranger's words")})
    assert "\"ack\"" not in r.text and "error" in r.json() and live_server["store"].max_seq() == 0


# --- how much a stranger may send ---------------------------------------------------------------------

@pytest.fixture()
def process(tmp_path, monkeypatch):
    """A hub as `collab host` starts it: its memory is a process of its own."""
    import os
    import subprocess
    import sys
    import time

    from collab.server.session import create_session
    from collab.server.tunnel import free_port
    monkeypatch.setenv("COLLAB_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("COLLAB_CONFIG", str(tmp_path / "config.json"))
    monkeypatch.setenv("COLLAB_PEERS_DIR", str(tmp_path / "peers"))
    cfg = create_session("alice", free_port())
    running = subprocess.Popen([sys.executable, "-m", "collab.hub_main", cfg.session_id], stdin=subprocess.DEVNULL,
                               env={**os.environ, "COLLAB_HOME": cfg.home, "COLLAB_NO_TUNNEL": "1"})
    until = time.monotonic() + 30
    try:
        while True:
            try:
                if httpx.get(f"{cfg.local_url}{V1}/health", timeout=1).status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            assert running.poll() is None and time.monotonic() < until
            time.sleep(0.05)
        yield cfg, running.pid
    finally:
        running.terminate()
        running.wait(30)


def _peak(pid):
    from pathlib import Path
    return int(Path(f"/proc/{pid}/status").read_text().split("VmHWM:")[1].split()[0]) // 1024


@pytest.mark.skipif(not __import__("os").path.exists("/proc/self/status"), reason="no /proc to measure by")
@pytest.mark.parametrize("declared", [True, False], ids=["its length said", "in chunks"])
def test_a_join_as_large_as_its_sender_likes_is_not_read(process, declared):
    """Review R11-1. 100 MB with no invite: 77 MiB before it, at most 458 while it was read."""
    import socket
    cfg, pid = process
    before, sent = _peak(pid), 0
    with socket.create_connection(("127.0.0.1", cfg.port), timeout=20) as s:
        how = "Content-Length: 100000000" if declared else "Transfer-Encoding: chunked"
        s.sendall(f"POST {V1}/join HTTP/1.1\r\nHost: x\r\nContent-Type: application/json\r\n{how}\r\n\r\n".encode())
        piece = b"x" * 100_000
        try:
            for _ in range(1000):
                s.sendall(piece if declared else b"%x\r\n%s\r\n" % (len(piece), piece))
                sent += len(piece)
        except OSError:
            pass                                        # the hub has answered and hung up
        try:
            said = s.recv(12)
        except OSError:
            said = b""
    after = _peak(pid)
    print(f"\npeak {before} -> {after} MiB; {sent / 1e6:.1f} MB were taken; {said}")
    assert after - before < 10 and sent < 20_000_000 and said in (b"HTTP/1.1 413", b"")
    assert httpx.get(f"{cfg.local_url}{V1}/health", timeout=5).status_code == 200


def _join(live_server, **hello):
    return httpx.post(f"{live_server['base']}{V1}/join", timeout=20, headers=request_headers(), json={
        "invite": live_server["invite"], "name": hello.pop("name", "newcomer"), "hello": hello,
        "protocol_major": 2, "version": "2.0.0"})


def test_the_largest_join_the_hub_keeps_anything_of_is_let_in(live_server):
    """Every key it knows, each of the longest value it keeps, in the letters that take most bytes; the longest name."""
    from collab import protocol
    keys = sorted(protocol.HELLO_KEYS)[:protocol.MAX_META_KEYS]
    hello = {key: "🙂" * protocol.MAX_META_VALUE for key in keys}
    r = _join(live_server, name="n" * protocol.MAX_NAME, **hello)
    print(f"\n{len(r.request.content)} bytes")
    assert r.status_code == 200 and r.json()["token"], r.text


def test_a_join_over_the_limit_is_told_so_and_spends_nothing(live_server):
    before = _rows(live_server["store"])
    r = _join(live_server, focus="x" * 200_000)
    assert r.status_code == 413 and "64 KiB" in r.json()["detail"] and "--focus" in r.json()["detail"]
    assert _rows(live_server["store"]) == before and _join(live_server, focus="x" * 60_000).status_code == 200


@pytest.mark.parametrize("body", [b"", b"[]", b"3", b"{", b"\xff", b"[" * 60_000], ids=[
    "empty", "a list", "a number", "cut off", "no text", "nested without end"])
def test_a_join_that_is_not_one_is_an_answer_and_not_a_fault(live_server, body):
    r = httpx.post(f"{live_server['base']}{V1}/join", content=body, timeout=20, headers={
        **request_headers(), "Content-Type": "application/json"})
    assert r.status_code == 400, r.text


@pytest.mark.parametrize("where", ["invite", "name", "hello"])
def test_half_a_character_in_a_join_is_an_answer_and_not_a_fault(live_server, where):
    """Review R11b-2: a stranger drew a 500 with it."""
    import json
    before, half = _rows(live_server["store"]), "\ud800"
    body = {"invite": live_server["invite"], "name": "newcomer", "protocol_major": 2, "version": "2.0.0", "hello": {},
            where: {"focus": half} if where == "hello" else half}
    r = httpx.post(f"{live_server['base']}{V1}/join", content=json.dumps(body).encode(), timeout=20,
                   headers={**request_headers(), "Content-Type": "application/json"})
    assert r.status_code == 400 and _rows(live_server["store"]) == before, r.text


def test_a_join_that_does_not_arrive_is_not_waited_for(live_server, monkeypatch):
    import socket
    from urllib.parse import urlsplit

    from collab.server import app
    monkeypatch.setattr(app, "JOIN_SECONDS", 0.5)
    at = urlsplit(live_server["base"])
    with socket.create_connection((at.hostname, at.port), timeout=10) as s:
        s.sendall(f"POST {V1}/join HTTP/1.1\r\nHost: x\r\nContent-Length: 1000\r\n\r\n{{".encode())
        assert s.recv(12) == b"HTTP/1.1 408"
