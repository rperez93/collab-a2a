"""Without a token nothing is written and nothing is read, by any route there is.

The routes the A2A SDK adds asked for none: whoever had a hub's address could write into the session, as
«anonymous», in a room or to a participant by name.
"""

from __future__ import annotations

import re

import httpx
import pytest

from collab.compatibility import request_headers

V1 = "/ext/collab/v1"
#: Meant for whoever has no token yet, or none for this hub: SPEC.md, «The extension surface».
OPEN = {"/.well-known/agent-card.json", "/openapi.json", "/docs", "/docs/oauth2-redirect", "/redoc",
        f"{V1}/join", f"{V1}/health", f"{V1}/compatibility"}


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
    assert asked >= 90 and _rows(store) == before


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


@pytest.mark.parametrize("envelope", [{}, {"to": "alice"}, {"from": "alice"}],
                         ids=["the open room", "a participant", "in another's name"])
@pytest.mark.parametrize("path, wrap", [("/a2a", True), ("/rest/message:send", False), ("/any/rest/message:send", False),
                                        ("/rest/message:stream", False)])
def test_a_stranger_can_write_nowhere(live_server, path, wrap, envelope):
    store = live_server["store"]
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


def test_a_path_this_hub_does_not_have_is_still_not_there(live_server):
    """Not «401»: a newer client asks an older hub without a token, and a 404 is what tells it so."""
    assert httpx.get(f"{live_server['base']}{V1}/something-newer", timeout=20, headers=request_headers()).status_code == 404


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
