"""An operation repeated is one operation; a launch is never replayed blindly.

L1.4, the plan's 4.2. Two halves, and the tests follow them:

* THE HUB records. `POST /ext/collab/v1/ops` keys an operation by its `op_id`
  and the authenticated issuer and compares a canonical digest: the same request
  sent again returns what was recorded the first time, the same id with other
  content is refused, and a new id is a new request even with the same words. M1
  is local only, so a launch or wake aimed at another machine is refused, and an
  older client — one whose hello did not say `orchestration` — is never sent an
  operation by any route.
* THE EXECUTING DAEMON journals (`client.dispatch_journal`). It reserves before
  it acts, exactly one consumer wins a claim, and work a crash interrupted is
  held `uncertain` across restarts — never retried by itself.

Crashes are real: a child process reserves and then `os._exit`s, before or
after its effect, and a fresh journal is opened afterwards as a restarted
daemon would.
"""

from __future__ import annotations

from this_version import OUR_HEADERS

import asyncio
import json
import os
import resource
import socket
import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path

import pytest

import collab
from collab import orchestration_schema as schema
from collab.client.dispatch_journal import (AlreadyClaimed, BadMove, DigestMismatch,
                                            DispatchJournal, JournalFull)
from stand_in import hang_up
from collab.client.hub_client import HubClient, HubError, OpRefused
from collab.protocol import (ALL_KINDS, CLIENT_KINDS, KIND_OP, ORCHESTRATION_VERSION,
                             Envelope)

SRC = str(Path(collab.__file__).resolve().parent.parent)
OPS = "/ext/collab/v1/ops"


def _headers(token: str) -> dict[str, str]:
    return {"Collab-Protocol-Major": "2", "Collab-Version": "2.0.0",
            "Authorization": f"Bearer {token}"}


def _join(client, session, name: str, *, orchestration: bool = True,
          machine: str = "m_00000000000000aa") -> dict:
    hello = {"focus": "x"}
    if orchestration:
        hello["orchestration"] = ORCHESTRATION_VERSION
    r = client.post("/ext/collab/v1/join", json={
        "protocol_major": 2, "version": "2.0.0", "invite": session["invite"],
        "name": name, "hello": hello})
    assert r.status_code == 200, r.text
    joined = r.json()
    if machine:
        # Through the real route: `machine_id` reaches meta from /stats.
        r = client.post("/ext/collab/v1/stats", headers=_headers(joined["token"]),
                        json={"machine_id": machine})
        assert r.status_code == 200, r.text
    return joined


def _wake(target_id: str, *, op_id: str | None = None, brief: str = "look at PR 4") -> dict:
    return {"op_id": op_id or schema.new_op_id(), "kind": "wake.request",
            "session": "s_test", "target": {"participant": target_id},
            "body": {"reason": "review", "brief": brief}}


def _status(of: str, state: str = "joined") -> dict:
    return {"op_id": schema.new_op_id(), "kind": "wake.status", "session": "s_test",
            "body": {"of": of, "state": state}}


@pytest.fixture()
def pair(client, session):
    """Two participants on ONE machine, both reading operations."""
    a = _join(client, session, "bob")
    b = _join(client, session, "carol")
    return a, b


def _post(client, token: str, op) -> "object":
    return client.post(OPS, headers=_headers(token), json=op)


def _code(response) -> str:
    return response.json()["detail"]["code"]


# --- retries ---------------------------------------------------------------

def test_a_retry_returns_the_original_and_records_nothing_new(client, session, pair):
    """A lost answer is retried with the same op_id; the hub must say what it
    recorded the first time — same status, same seq — and write no second
    event, or a wake becomes two wakes."""
    a, b = pair
    op = _wake(b["id"])
    first = _post(client, a["token"], op)
    before = session["store"].max_seq()
    again = _post(client, a["token"], op)
    assert first.status_code == again.status_code == 200
    assert again.json()["operation"] == first.json()["operation"]
    assert again.json()["replayed"] is True and first.json()["replayed"] is False
    assert session["store"].max_seq() == before, "the retry wrote a second event"
    assert session["store"].count_kind(KIND_OP) == 1


def test_a_retry_with_a_recomputed_lifetime_is_still_a_retry(client, session, pair):
    """`ttl_seconds` is outside the digest: a client that sends the time left
    on a retry is repeating itself, not asking again."""
    a, b = pair
    op = _wake(b["id"])
    first = _post(client, a["token"], {**op, "ttl_seconds": 300})
    again = _post(client, a["token"], {**op, "ttl_seconds": 120})
    assert again.status_code == 200 and again.json()["replayed"] is True
    assert again.json()["operation"] == first.json()["operation"]


def test_the_same_op_id_with_changed_content_is_refused(client, session, pair):
    a, b = pair
    op = _wake(b["id"])
    assert _post(client, a["token"], op).status_code == 200
    changed = _post(client, a["token"], {**op, "body": {"reason": "review",
                                                        "brief": "something else"}})
    assert changed.status_code == 409 and _code(changed) == "op_id_reused"
    assert session["store"].count_kind(KIND_OP) == 1


def test_another_participant_cannot_take_an_op_id_off_the_feed(client, session, pair):
    """An op_id is visible to everyone who reads operations. Replaying it from
    another identity must be refused — and refused with the same words as a
    changed payload, so it learns nothing about the original."""
    a, b = pair
    op = _wake(b["id"])
    assert _post(client, a["token"], op).status_code == 200
    stolen = _post(client, b["token"], {**op, "target": {"participant": a["id"]}})
    assert stolen.status_code == 409 and _code(stolen) == "op_id_reused"
    same = _post(client, b["token"], op)
    assert same.status_code == 409 and _code(same) == "op_id_reused"


def test_a_second_deliberate_request_is_a_second_operation(client, session, pair):
    """The same words under a new op_id are a new request: the difference
    between «try again» and «do it again» is the id, never the text."""
    a, b = pair
    one = _post(client, a["token"], _wake(b["id"]))
    two = _post(client, a["token"], _wake(b["id"]))
    assert one.status_code == two.status_code == 200
    assert one.json()["operation"]["seq"] != two.json()["operation"]["seq"]
    assert session["store"].count_kind(KIND_OP) == 2


def test_the_issuer_is_the_authenticated_participant_never_a_field(client, session, pair):
    a, b = pair
    forged = _post(client, a["token"], {**_wake(b["id"]), "issuer": b["id"]})
    assert forged.status_code == 400 and _code(forged) == "unknown_field"
    real = _post(client, a["token"], _wake(b["id"]))
    assert real.json()["operation"]["issuer"] == a["id"]


# --- what this build accepts ------------------------------------------------

def test_an_unknown_kind_is_refused(client, pair):
    a, b = pair
    r = _post(client, a["token"], {**_wake(b["id"]), "kind": "shell.run"})
    assert r.status_code == 400 and _code(r) == "unknown_kind"


def test_a_kind_this_build_does_not_execute_is_refused(client, pair):
    a, _ = pair
    op = {"op_id": schema.new_op_id(), "kind": "task.cancel", "session": "s_test",
          "expected_revision": 1, "body": {"task_id": "T_1"}}
    assert schema.validate(op)  # a real kind, just not enabled
    r = _post(client, a["token"], op)
    assert r.status_code == 400 and _code(r) == "kind_not_enabled"


def test_an_operation_for_another_session_is_refused(client, pair):
    a, b = pair
    r = _post(client, a["token"], {**_wake(b["id"]), "session": "s_other"})
    assert r.status_code == 400 and _code(r) == "wrong_session"


def test_a_wake_aimed_at_another_machine_is_refused(client, session, pair):
    """M1 is local only."""
    a, _ = pair
    far = _join(client, session, "dave", machine="m_00000000000000cc")
    r = _post(client, a["token"], _wake(far["id"]))
    assert r.status_code == 403 and _code(r) == "remote_not_enabled"
    assert session["store"].count_kind(KIND_OP) == 0


def test_a_target_that_reported_no_machine_is_refused_as_remote(client, session, pair):
    """Nothing says it is here, so it is not treated as here."""
    a, _ = pair
    unknown = _join(client, session, "erin", machine="")
    r = _post(client, a["token"], _wake(unknown["id"]))
    assert r.status_code == 403 and _code(r) == "remote_not_enabled"


def test_a_launch_naming_a_machine_that_is_not_the_requesters_is_refused(client, pair):
    a, _ = pair
    op = {"op_id": schema.new_op_id(), "kind": "launch.request", "session": "s_test",
          "target": {"machine": "m_00000000000000cc"},
          "body": {"agent_kind": "codex", "brief": "review"}}
    r = _post(client, a["token"], op)
    # S2.6: a remote launch is routed to that machine's station — and with no
    # participant there opened to remote launches, there is nobody to route to.
    assert r.status_code == 409 and _code(r) == "no_executor"
    local = {**op, "op_id": schema.new_op_id(), "target": {"machine": "m_00000000000000aa"}}
    assert _post(client, a["token"], local).status_code == 200


def test_a_status_is_accepted_only_from_the_machine_that_owns_the_request(
        client, session, pair):
    a, b = pair
    request = _post(client, a["token"], _wake(b["id"])).json()["operation"]
    far = _join(client, session, "dave", machine="m_00000000000000cc")
    refused = _post(client, far["token"], _status(request["op_id"]))
    assert refused.status_code == 403 and _code(refused) == "not_owner"
    accepted = _post(client, b["token"], _status(request["op_id"]))
    assert accepted.status_code == 200, accepted.text
    unknown = _post(client, b["token"], _status(schema.new_op_id()))
    assert unknown.status_code == 404 and _code(unknown) == "unknown_operation"


def test_a_third_participant_on_the_same_machine_cannot_report_for_somebody_elses_request(
        client, session, pair):
    """The status id is derivable from the request on the feed; the machine is self-reported.

    Checked by machine alone, a bystander recorded «joined» for a launch that
    was not theirs, and the issuer's real report — same derived id, other
    content — was then refused as a reused id: the forged outcome stood.
    """
    a, b = pair
    bystander = _join(client, session, "mallory", machine="m_00000000000000aa")     # claims the same machine
    wake = _post(client, a["token"], _wake(b["id"])).json()["operation"]
    forged = _post(client, bystander["token"], _status(wake["op_id"]))
    assert forged.status_code == 403 and _code(forged) == "not_owner"
    launch = {"op_id": schema.new_op_id(), "kind": "launch.request", "session": "s_test",
              "target": {"machine": "m_00000000000000aa"}, "body": {"agent_kind": "codex", "brief": "review"}}
    assert _post(client, a["token"], launch).status_code == 200
    report = {"op_id": schema.new_op_id(), "kind": "launch.status", "session": "s_test",
              "body": {"of": launch["op_id"], "state": "joined"}}
    for stranger in (bystander, b):          # a launch names nobody: only its issuer speaks for it
        refused = _post(client, stranger["token"], {**report, "op_id": schema.new_op_id()})
        assert refused.status_code == 403 and _code(refused) == "not_owner", refused.text
    assert _post(client, a["token"], report).status_code == 200
    # The party a wake names may still report on it, and so may its issuer.
    assert _post(client, b["token"], _status(wake["op_id"])).status_code == 200
    assert _post(client, a["token"], _status(wake["op_id"], "started")).status_code == 200


def test_after_expiry_only_a_failure_can_still_be_reported(client, session, pair, monkeypatch):
    """Work that began after the agreement lapsed is work nobody agreed to; a
    daemon reporting that it timed out is reporting on exactly that."""
    a, b = pair
    request = _post(client, a["token"], {**_wake(b["id"]), "ttl_seconds": 1}).json()["operation"]
    from collab.server import operations
    real = time.time
    monkeypatch.setattr(operations.time, "time", lambda: real() + 5)
    late = _post(client, b["token"], _status(request["op_id"], "started"))
    assert late.status_code == 409 and _code(late) == "expired"
    failed = _post(client, b["token"], {**_status(request["op_id"], "failed"),
                                        "body": {"of": request["op_id"], "state": "failed",
                                                 "class": "timeout"}})
    assert failed.status_code == 200, failed.text


# --- bounds on the route ----------------------------------------------------

def test_a_body_over_the_cap_is_refused_before_it_is_parsed(client, pair):
    from collab.server.operations import MAX_OPS_BODY
    a, b = pair
    big = json.dumps({**_wake(b["id"]), "pad": "x" * MAX_OPS_BODY})
    r = client.post(OPS, headers={**_headers(a["token"]), "Content-Type": "application/json"},
                    content=big)
    assert r.status_code == 413 and _code(r) == "too_large"


def _cpu() -> float:
    used = resource.getrusage(resource.RUSAGE_SELF)
    return used.ru_utime + used.ru_stime


def test_a_chunked_flood_is_cut_at_the_cap_on_a_real_server(live_server):
    """No Content-Length, sixty-four MiB offered: the route stops reading at
    `MAX_OPS_BODY`. Measured on a real uvicorn (TestClient buffers the body
    before the app sees it, which would measure the client): 413 in well under
    a second, a few MiB at most, and a fraction of a CPU-second. Measured
    three times on WSL2: 0.10 s, 1.1 MiB, 0.12 CPU-s."""
    import httpx
    session = live_server
    with httpx.Client(base_url=session["base"]) as http:
        r = http.post("/ext/collab/v1/join", json={
            "protocol_major": 2, "version": "2.0.0", "invite": session["invite"],
            "name": "flood", "hello": {"orchestration": 1}})
        token = r.json()["token"]
        sent = {"n": 0}

        def flood():
            chunk = b"x" * 65536
            for _ in range(1024):              # 64 MiB, lazily
                sent["n"] += len(chunk)
                yield chunk

        before_rss, before_cpu, began = (resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
                                         _cpu(), time.monotonic())
        r = http.post(OPS, headers={**_headers(token), "Content-Type": "application/json"},
                      content=flood(), timeout=30)
        status = r.status_code
        took, spent = time.monotonic() - began, _cpu() - before_cpu
        grew = (resource.getrusage(resource.RUSAGE_SELF).ru_maxrss - before_rss) / 1024
    print(f"flood: {sent['n'] >> 20} MiB offered, {took:.2f}s, {grew:.1f} MiB, {spent:.2f} CPU-s")
    assert status == 413
    # The CLIENT may well send all of it: uvicorn drains an unread request
    # body after the response so the connection can be reused, discarding it
    # as it goes. What is bounded is what the ROUTE holds — the figures below.
    assert took < 10, f"{took:.1f}s to refuse a flood"
    assert grew < 64, f"held {grew:.0f} MiB of a body capped at 32 KiB"
    assert spent < 3, f"{spent:.1f}s of CPU"


def test_a_silent_body_is_cut_at_its_deadline(live_server, monkeypatch):
    """Headers, a Content-Length, and then nothing. The route gives up at
    `BODY_SECONDS` rather than holding a worker for as long as the peer likes,
    and waiting costs almost no CPU. Measured: 0.50 s, 0.003 CPU-s."""
    from collab.server import operations
    monkeypatch.setattr(operations, "BODY_SECONDS", 0.5)
    import httpx
    from urllib.parse import urlsplit
    session = live_server
    with httpx.Client(base_url=session["base"]) as http:
        token = http.post("/ext/collab/v1/join", json={
            "protocol_major": 2, "version": "2.0.0", "invite": session["invite"],
            "name": "silent", "hello": {}}).json()["token"]
    where = urlsplit(session["base"])
    before, began = _cpu(), time.monotonic()
    with socket.create_connection((where.hostname, where.port), timeout=10) as raw:
        raw.sendall((f"POST {OPS} HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer {token}\r\n"
                     + "".join(f"{name}: {value}\r\n" for name, value in OUR_HEADERS.items()) +
                     "Content-Type: application/json\r\nContent-Length: 1000\r\n\r\n{").encode())
        answer = raw.recv(4096).decode(errors="replace")
    took, spent = time.monotonic() - began, _cpu() - before
    print(f"silent body: {took:.2f}s, {spent:.3f} CPU-s")
    assert " 408 " in answer.splitlines()[0], answer[:200]
    assert took < 5, f"{took:.1f}s for a 0.5 s deadline"
    assert spent < 1, f"{spent:.2f}s of CPU spent waiting"


# --- the feed ----------------------------------------------------------------

def test_op_is_a_kind_on_the_wire_that_no_client_may_send():
    assert KIND_OP in ALL_KINDS and KIND_OP not in CLIENT_KINDS
    assert ORCHESTRATION_VERSION == schema.OP_VERSION


def test_a_client_cannot_post_an_op_event_as_a_message(client, pair):
    """The ops route is the only door. Sending an `op` envelope as a message
    must be refused, or a peer could forge a recorded operation."""
    a, _ = pair
    r = client.post("/ext/collab/v1/messages", headers=_headers(a["token"]),
                    json={"kind": KIND_OP, "text": "x", "body": {"op": {}}})
    assert r.status_code >= 400


def test_an_older_peer_reads_no_operation_by_any_route(client, session, pair):
    """History, replay and the join snapshot — every route that hands events
    out — leave operations out for a participant whose hello did not say
    `orchestration`, and include them for one that did."""
    a, b = pair
    old = _join(client, session, "olde", orchestration=False)
    _post(client, a["token"], _wake(b["id"]))
    for token, sees in ((old["token"], False), (b["token"], True)):
        hist = client.get("/ext/collab/v1/history", headers=_headers(token)).json()["events"]
        rep = client.get("/ext/collab/v1/replay?after=0", headers=_headers(token)).json()["events"]
        for events in (hist, rep):
            assert any(e["kind"] == KIND_OP for e in events) is sees
    again = client.post("/ext/collab/v1/join", json={
        "protocol_major": 2, "version": "2.0.0", "invite": session["invite"],
        "name": "olde2", "hello": {}}).json()
    shown = client.get("/ext/collab/v1/snapshot", headers=_headers(again["token"])).json()
    assert not any(e["kind"] == KIND_OP for e in shown["recent"])


def test_a_peer_that_rejoins_on_an_older_build_stops_receiving_operations(
        client, session, pair):
    """Meta merges skip empty values, so a hello without the marker must WRITE
    0 rather than leave the 1 its newer self stored."""
    from collab.protocol import supports_orchestration
    a, _ = pair
    store = session["store"]
    assert supports_orchestration(store.participant_by_id(a["id"]).meta)
    r = client.post("/ext/collab/v1/join", json={
        "protocol_major": 2, "version": "2.0.0", "invite": session["invite"],
        "name": "bob", "hello": {}, "resume_token": a["token"]})
    assert r.status_code == 200, r.text
    assert not supports_orchestration(store.participant_by_id(a["id"]).meta)


def test_live_delivery_skips_a_peer_that_does_not_read_operations(tmp_path):
    """The live half, which the store's filter does not cover: a subscribed
    older client's queue receives nothing when an operation is committed."""
    from collab.server.hub import Hub
    from collab.server.store import Store

    store = Store(tmp_path / "hub.db")
    newer = store.add_participant("new", "t1", meta={"orchestration": 1})
    older = store.add_participant("old", "t2", meta={})
    hub = Hub(store, session_id="s_test", host_name="new")

    async def run():
        sub_new, sub_old = await hub.subscribe(newer.id), await hub.subscribe(older.id)
        op = _wake(newer.id)
        env = Envelope(kind=KIND_OP, sender="new", sender_id=newer.id, room="general",
                       body={"op": schema.validate(op), "issuer": newer.id})
        await hub.publish_operation(env, op=schema.validate(op), issuer_id=newer.id,
                                    digest=schema.digest(op), expires_at=time.time() + 60,
                                    check=lambda db: "m_00000000000000aa")
        return sub_new.queue.qsize(), sub_old.queue.qsize()

    try:
        assert asyncio.run(run()) == (1, 0)
    finally:
        store.close()


def test_an_operation_renders_as_a_record_never_as_the_brief():
    """The brief is the requester's words; an agent reading the transcript
    must not see it as an instruction somebody typed into the room."""
    op = schema.validate(_wake("p_friday", brief="rm -rf the repo"))
    line = Envelope(kind=KIND_OP, sender="bob", body={"op": op}).render_line()
    assert "wake.request" in line and "p_friday" in line
    assert "rm -rf" not in line


# --- the client --------------------------------------------------------------

def test_submit_op_returns_the_outcome_and_raises_a_refusal_with_its_code(live_server):
    import httpx
    session = live_server
    with httpx.Client(base_url=session["base"]) as http:
        def join(name, machine):
            t = http.post("/ext/collab/v1/join", json={
                "protocol_major": 2, "version": "2.0.0", "invite": session["invite"],
                "name": name, "hello": {"orchestration": 1}}).json()
            http.post("/ext/collab/v1/stats", headers=_headers(t["token"]),
                      json={"machine_id": machine})
            return t
        a, b = join("bob", "m_00000000000000aa"), join("carol", "m_00000000000000aa")
    with HubClient(session["base"], a["token"]) as hub:
        op = _wake(b["id"])
        first = hub.submit_op(op)
        assert first["operation"]["op_id"] == op["op_id"] and first["replayed"] is False
        assert hub.submit_op(op)["replayed"] is True
        with pytest.raises(OpRefused) as refused:
            hub.submit_op({**op, "body": {"reason": "review", "brief": "other"}})
        assert refused.value.code == "op_id_reused" and refused.value.status == 409


class _FakeHub(threading.Thread):
    """A socket that answers an operation by flooding, or by saying nothing."""

    def __init__(self, mode: str, answer: bytes = b"") -> None:
        super().__init__(daemon=True)
        self.mode = mode
        self.answer = answer
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(4)
        self.port = self.sock.getsockname()[1]
        self.done = threading.Event()

    def run(self) -> None:
        try:
            conn, _ = self.sock.accept()
        except OSError:
            return
        with conn:
            conn.recv(65536)
            if self.mode == "answer":
                conn.sendall(self.answer)
            elif self.mode == "flood":
                conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
                             b"Transfer-Encoding: chunked\r\n\r\n")
                chunk = b"10000\r\n" + b"x" * 65536 + b"\r\n"
                try:
                    while not self.done.is_set():
                        conn.sendall(chunk)
                except OSError:
                    pass
            else:
                self.done.wait(30)

    def stop(self) -> None:
        self.done.set()
        hang_up(self.sock)


@pytest.mark.parametrize("mode", ["flood", "silent"])
def test_submit_op_is_bounded_against_a_flooding_and_a_silent_hub(mode):
    """Three bounds, measured. A flood is refused at `MAX_OP_RESPONSE` (64 KiB)
    almost at once; silence is refused by httpx's 5 s read timeout, inside the
    15 s exchange deadline. Neither holds memory or burns CPU: measured here at
    well under a CPU-second and a few MiB for both. Measured three times: the
    flood refused in 0.01 s holding 0.2 MiB, the silence in 5.01 s at 0.00
    CPU-s."""
    fake = _FakeHub(mode)
    fake.start()
    client = HubClient(f"http://127.0.0.1:{fake.port}", "token")
    client._verified_url = client.base_url           # no compatibility probe
    before_rss, before_cpu, began = (resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
                                     _cpu(), time.monotonic())
    try:
        with pytest.raises(HubError) as raised:
            client.submit_op(_wake("p_x"))
    finally:
        fake.stop()
        client.close()
    took, spent = time.monotonic() - began, _cpu() - before_cpu
    grew = (resource.getrusage(resource.RUSAGE_SELF).ru_maxrss - before_rss) / 1024
    print(f"{mode}: {took:.2f}s, {grew:.1f} MiB, {spent:.2f} CPU-s")
    assert not isinstance(raised.value, OpRefused), "no answer is not a refusal"
    assert took < (3 if mode == "flood" else 12), f"{took:.1f}s"
    assert grew < 32, f"held {grew:.0f} MiB"
    assert spent < 1.5, f"{spent:.2f}s of CPU"


# --- the dispatch journal ----------------------------------------------------

_CHILD = textwrap.dedent("""
    import os, sys
    from collab.client.dispatch_journal import DispatchJournal
    root, op_id, where = sys.argv[1], sys.argv[2], sys.argv[3]
    journal = DispatchJournal(root)
    journal.reserve(op_id, "digest-1")
    if where == "before":
        os._exit(1)                        # died before touching anything
    open(os.path.join(root, "effect"), "a").write(op_id + "\\n")   # the launch
    journal.mark(op_id, "submitted")
    os._exit(1)                            # died before the receipt
""")


def _crash(root: Path, op_id: str, where: str) -> None:
    child = subprocess.run([sys.executable, "-c", _CHILD, str(root), op_id, where],
                           env={**os.environ, "PYTHONPATH": SRC}, timeout=60,
                           capture_output=True, text=True)
    assert child.returncode == 1, child.stderr


@pytest.mark.parametrize("where", ["before", "after"])
def test_a_crash_either_side_of_the_effect_is_held_uncertain_and_never_replayed(
        tmp_path, where):
    """The daemon cannot tell which side of its effect it died on, so neither
    side may be retried by itself — the effect file counts how often the
    «launch» ran, and it runs at most once whatever happens next."""
    op_id = schema.new_op_id()
    _crash(tmp_path, op_id, where)
    restarted = DispatchJournal(tmp_path)            # recovery runs on open
    assert [e.op_id for e in restarted.uncertain()] == [op_id]
    assert restarted.pending() == []
    with pytest.raises(AlreadyClaimed):
        restarted.reserve(op_id, "digest-1", attempt=2)
    again = DispatchJournal(tmp_path)                # and survives another restart
    assert again.get(op_id).state == "uncertain"
    effects = (tmp_path / "effect").read_text().split() if (tmp_path / "effect").exists() else []
    assert effects.count(op_id) == (0 if where == "before" else 1)
    # Only an explicit resolution moves it, and only «failed» makes a retry safe.
    again.resolve(op_id, "failed")
    assert again.reserve(op_id, "digest-1", attempt=2).state == "reserved"


def test_a_live_reservation_is_not_mistaken_for_a_crash(tmp_path):
    """Opening a second handle on the journal is not a restart: a claim held by
    a process that is still running stays reserved."""
    op_id = schema.new_op_id()
    DispatchJournal(tmp_path).reserve(op_id, "d")
    assert DispatchJournal(tmp_path).get(op_id).state == "reserved"


_CLAIM = textwrap.dedent("""
    import sys, time
    from collab.client.dispatch_journal import AlreadyClaimed, DispatchJournal
    root, op_id, go = sys.argv[1], sys.argv[2], float(sys.argv[3])
    journal = DispatchJournal(root, recover=False)
    while time.time() < go:
        pass
    try:
        journal.reserve(op_id, "d")
        print("won")
    except AlreadyClaimed:
        print("lost")
""")


def test_concurrent_claimers_leave_exactly_one_winner(tmp_path):
    op_id = schema.new_op_id()
    DispatchJournal(tmp_path).enqueue(op_id, "d")
    go = time.time() + 1.0
    children = [subprocess.Popen([sys.executable, "-c", _CLAIM, str(tmp_path), op_id, str(go)],
                                 stdout=subprocess.PIPE, text=True,
                                 env={**os.environ, "PYTHONPATH": SRC}) for _ in range(6)]
    said = [c.communicate(timeout=60)[0].strip() for c in children]
    assert sorted(said) == ["lost"] * 5 + ["won"], said


def test_a_journal_refuses_moves_the_state_machine_does_not_allow(tmp_path):
    journal = DispatchJournal(tmp_path)
    op_id = schema.new_op_id()
    journal.reserve(op_id, "d")
    with pytest.raises(DigestMismatch):
        journal.reserve(op_id, "other")
    with pytest.raises(BadMove):
        journal.mark(op_id, "acknowledged")          # never acknowledged unsent
    journal.mark(op_id, "submitted")
    journal.mark(op_id, "acknowledged", receipt={"pid": 4242})
    with pytest.raises(BadMove):
        journal.resolve(op_id, "failed")             # only uncertain resolves
    with pytest.raises(AlreadyClaimed):
        journal.reserve(op_id, "d", attempt=2)       # done is done


def test_a_full_journal_prunes_finished_work_and_never_forgets_live_work(tmp_path):
    journal = DispatchJournal(tmp_path, max_entries=3)
    done = schema.new_op_id()
    journal.reserve(done, "d")
    journal.mark(done, "failed", error_class="missing_cli")
    live = [schema.new_op_id() for _ in range(2)]
    for op_id in live:
        journal.reserve(op_id, "d")
    journal.reserve(schema.new_op_id(), "d")         # room made from the failed row
    assert journal.get(done) is None
    with pytest.raises(JournalFull):
        journal.reserve(schema.new_op_id(), "d")     # all three live: refuse
    assert all(journal.get(op_id).state == "reserved" for op_id in live)


def _answered(status: str, body: dict) -> bytes:
    data = json.dumps(body).encode()
    return (f"HTTP/1.1 {status}\r\nContent-Type: application/json\r\n"
            f"Content-Length: {len(data)}\r\nConnection: close\r\n\r\n").encode() + data


def _submit_to(answer: bytes):
    fake = _FakeHub("answer", answer)
    fake.start()
    client = HubClient(f"http://127.0.0.1:{fake.port}", "token")
    client._verified_url = client.base_url
    try:
        return client.submit_op(_wake("p_x"))
    finally:
        fake.stop()
        client.close()


def test_a_server_error_is_no_answer_so_the_same_op_id_is_sent_again():
    """A 5xx can come AFTER the commit. Read as a refusal, the caller would
    mint a new op_id for a request that may already be recorded — two
    launches. It must surface as «no answer», which means: send the same one."""
    with pytest.raises(HubError) as raised:
        _submit_to(_answered("502 Bad Gateway", {"detail": "upstream"}))
    assert not isinstance(raised.value, OpRefused)


def test_a_rejected_token_is_an_answer_not_a_reason_to_retry():
    with pytest.raises(OpRefused) as raised:
        _submit_to(_answered("401 Unauthorized", {"detail": "token revoked"}))
    assert raised.value.code == "unauthorized" and raised.value.status == 401


def test_a_recently_acknowledged_entry_is_never_pruned_to_make_room(tmp_path):
    """An acknowledged row is what refuses a second reserve of an op_id whose
    effect happened. Pruned while the operation could still be redelivered,
    the redelivery would be a fresh claim — a second launch."""
    journal = DispatchJournal(tmp_path, max_entries=2)
    done = schema.new_op_id()
    journal.reserve(done, "d")
    journal.mark(done, "submitted")
    journal.mark(done, "acknowledged")
    journal.reserve(schema.new_op_id(), "d")
    with pytest.raises(JournalFull):
        journal.reserve(schema.new_op_id(), "d")
    with pytest.raises(AlreadyClaimed):
        journal.reserve(done, "d", attempt=2)        # the redelivery is still refused
    import sqlite3
    con = sqlite3.connect(tmp_path / "dispatch.db")
    con.execute("UPDATE dispatch SET updated_at=updated_at-? WHERE op_id=?",
                (schema.TTL_MAX + 1, done))
    con.commit()
    con.close()
    journal.reserve(schema.new_op_id(), "d")         # old enough to forget now
    assert journal.get(done) is None


# --- follow-ups: rate, pruning, machine identity ------------------------------

def test_a_burst_past_the_request_budget_is_deferred_not_refused(client, session, pair):
    """Past `REQUESTS_PER_MINUTE` the hub answers 429 with a `retry_after` and
    records nothing. Statuses have their own, larger budget, so a daemon
    reporting on a full start is not starved by its own requests."""
    from collab.server.operations import REQUESTS_PER_MINUTE
    a, b = pair
    for _ in range(REQUESTS_PER_MINUTE):
        assert _post(client, a["token"], _wake(b["id"])).status_code == 200
    over = _post(client, a["token"], _wake(b["id"]))
    assert over.status_code == 429 and _code(over) == "rate_limited"
    wait = over.json()["detail"]["retry_after"]
    assert 0 < wait <= 60 and over.headers["retry-after"] == str(wait)
    assert session["store"].count_kind(KIND_OP) == REQUESTS_PER_MINUTE
    first = session["store"].history(limit=1)[0].body["op"]["op_id"]
    status = _post(client, b["token"], _status(first, "joined"))
    assert status.status_code == 200, "statuses are budgeted separately"


def test_submit_op_hands_back_a_429_as_send_the_same_op_later(live_server):
    """Not `OpRefused`: nothing was recorded, and the right next step is the
    same op_id again after the wait — which then lands."""
    import httpx
    from collab.client.hub_client import OpDeferred
    from collab.server.auth import RateLimiter
    session = live_server
    with httpx.Client(base_url=session["base"]) as http:
        tokens = []
        for name in ("bob", "carol"):
            t = http.post("/ext/collab/v1/join", json={
                "protocol_major": 2, "version": "2.0.0", "invite": session["invite"],
                "name": name, "hello": {"orchestration": 1,
                                        "machine_id": "m_00000000000000aa"}}).json()
            tokens.append(t)
    session["app"].state.operation_budgets["request"] = RateLimiter(limit=1, window=1)
    a, b = tokens
    with HubClient(session["base"], a["token"]) as hub:
        hub.submit_op(_wake(b["id"]))
        op = _wake(b["id"])
        with pytest.raises(OpDeferred) as deferred:
            hub.submit_op(op)
        assert isinstance(deferred.value, HubError) and not isinstance(deferred.value, OpRefused)
        assert 1 <= deferred.value.retry_after <= 2
        time.sleep(deferred.value.retry_after + 0.1)
        assert hub.submit_op(op)["replayed"] is False


def _age(store, op_id: str, seconds: float) -> None:
    store._db.execute("UPDATE operations SET expires_at=expires_at-?, created_at=created_at-?"
                      " WHERE op_id=?", (seconds, seconds, op_id))
    store._db.commit()


def test_a_retry_inside_the_window_is_answered_and_after_it_is_refused_expired(
        client, session, pair):
    """A row is kept until `expires_at + OPERATION_RETRY_WINDOW`; a retry then
    gets the recorded outcome. After it the row is pruned, and the retry is
    refused 410 expired — never recorded, and so never executed, again. The
    event stays in the log either way."""
    from collab.server.store import OPERATION_RETRY_WINDOW
    a, b = pair
    store = session["store"]
    op = _wake(b["id"])
    first = _post(client, a["token"], op).json()["operation"]
    _age(store, op["op_id"], 300 + OPERATION_RETRY_WINDOW - 60)   # expired, in window
    _post(client, a["token"], _wake(b["id"]))                     # a submission prunes
    inside = _post(client, a["token"], op)
    assert inside.status_code == 200 and inside.json()["operation"] == first
    _age(store, op["op_id"], 120)                                 # now past the window
    unswept = _post(client, a["token"], op)                       # before any prune ran
    assert unswept.status_code == 410 and _code(unswept) == "expired"
    _post(client, a["token"], _wake(b["id"]))
    assert store.operation(op["op_id"]) is None and store.operation_retired(op["op_id"])
    after = _post(client, a["token"], op)
    assert after.status_code == 410 and _code(after) == "expired"
    late_status = _post(client, b["token"], _status(op["op_id"], "failed"))
    assert late_status.status_code == 410
    seqs = [e.seq for e in store.history(limit=50) if e.kind == KIND_OP]
    assert first["seq"] in seqs, "the event left the log with its row"


def test_the_ledger_is_bounded_and_full_means_later_not_never(client, session, pair,
                                                              monkeypatch):
    from collab.server import store as store_mod
    a, b = pair
    monkeypatch.setattr(store_mod, "MAX_OPERATIONS", 2)
    assert _post(client, a["token"], _wake(b["id"])).status_code == 200
    assert _post(client, a["token"], _wake(b["id"])).status_code == 200
    full = _post(client, a["token"], _wake(b["id"]))
    assert full.status_code == 429 and _code(full) == "ledger_full"
    assert full.json()["detail"]["retry_after"] == 60


def test_a_launch_right_after_joining_needs_no_stats_post(client, session):
    """The machine id rides in the join hello `context.gather` builds, so the
    first thing a bare `collab` does — launch — is placed on this machine at
    once. Nothing posts /stats here."""
    from collab.client.context import gather
    hello = gather("starting the team")
    assert schema_machine(hello)
    r = client.post("/ext/collab/v1/join", json={
        "protocol_major": 2, "version": "2.0.0", "invite": session["invite"],
        "name": "fresh", "hello": hello})
    joined = r.json()
    op = {"op_id": schema.new_op_id(), "kind": "launch.request", "session": "s_test",
          "body": {"agent_kind": "codex", "brief": "review the open PRs"}}
    launched = _post(client, joined["token"], op)
    assert launched.status_code == 200, launched.text


def test_the_host_hello_carries_the_machine_too(session):
    """The host never passes through /join: its hello is merged by
    `Hub.merge_hello`. Same field, same result."""
    from collab.client.context import gather
    hub = session["app"].state.hub
    host = session["store"].participant_for_token(session["host_token"])
    hub.merge_hello(host.id, gather())
    assert schema_machine(session["store"].participant_by_id(host.id).meta)


def test_only_a_machine_id_of_the_minted_shape_is_kept_from_a_hello():
    """A hostname in that field is the identifying fact the random id exists
    not to send; it is dropped, not clipped."""
    from collab.protocol import bounded_meta
    assert bounded_meta({"machine_id": "m_0123456789abcdef"}) == {"machine_id": "m_0123456789abcdef"}
    for bad in ("DESKTOP-4F2K9", "m_XYZ", "m_0123456789abcdef0", 7):
        assert "machine_id" not in bounded_meta({"machine_id": bad})


def schema_machine(meta: dict) -> bool:
    from collab.protocol import MACHINE_ID
    return isinstance(meta.get("machine_id"), str) and bool(MACHINE_ID.match(meta["machine_id"]))


def test_a_client_that_reads_no_operations_cannot_submit_one(client, session, pair):
    """N2: its own events would be withheld from it — outcomes, conflicts,
    reports — so the ledger is closed to it too."""
    _, b = pair
    old = _join(client, session, "olde", orchestration=False)
    r = _post(client, old["token"], _wake(b["id"]))
    assert r.status_code == 403 and _code(r) == "orchestration_not_advertised"
    assert session["store"].count_kind(KIND_OP) == 0


def test_recent_counts_effects_that_began_in_the_window_and_nothing_else(tmp_path):
    """`recent(since)` is what a per-hour launch limit is measured by: each
    reservation in the window, including an uncertain one (it may have
    happened), never a failure (known not to have) or one from before."""
    import sqlite3
    journal = DispatchJournal(tmp_path)
    old, done, failed, unsure = (schema.new_op_id() for _ in range(4))
    for op_id in (old, done, failed, unsure):
        journal.reserve(op_id, "d")
    con = sqlite3.connect(tmp_path / "dispatch.db")
    con.execute("UPDATE dispatch SET reserved_at = reserved_at - 7200 WHERE op_id=?", (old,))
    con.commit()
    con.close()
    journal.mark(done, "submitted")
    journal.mark(done, "acknowledged")
    journal.mark(failed, "failed", error_class="missing_cli")
    journal.mark(unsure, "uncertain")
    window = time.time() - 3600
    assert sorted(e.op_id for e in journal.recent(window)) == sorted([done, unsure])
    assert all(e.reserved_at >= window for e in journal.recent(window))
    assert len(journal.recent(window, limit=1)) == 1


def test_a_recorded_operation_leaves_one_trace_carrying_its_hub_seq(
        client, session, pair, tmp_path, monkeypatch):
    """G7.2's hub half: the commit writes `op.recorded` with the seq its event
    got — the number the daemon's `op.submitted` carries as `hub_seq` — and a
    retry is `suppressed_duplicate` of it, never a second `op.recorded`."""
    from collab import diagnostics
    a, b = pair
    monkeypatch.setattr(diagnostics, "tracing_enabled", lambda: True)
    diagnostics._record_read = (False, -1e9)
    record_dir = tmp_path / "trace"
    op = _wake(b["id"])
    try:
        diagnostics.begin(record_dir, "hub")
        seq = _post(client, a["token"], op).json()["operation"]["seq"]
        _post(client, a["token"], op)                       # a retry
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            diagnostics.flush()
            records = list(diagnostics.records(record_dir))
            if any(r.get("event") == "suppressed_duplicate" for r in records):
                break
            time.sleep(0.05)
    finally:
        diagnostics.flush()
        diagnostics._root, diagnostics._proc = None, ""
    recorded = [r for r in records if r.get("event") == "op.recorded"]
    assert len(recorded) == 1 and recorded[0]["op"] == op["op_id"]
    assert recorded[0]["seq"] == seq and recorded[0]["kind"] == "wake.request"
    assert recorded[0]["proc"] == "hub" and recorded[0]["who"].startswith("pp_")
    dup = [r for r in records if r.get("event") == "suppressed_duplicate"]
    assert len(dup) == 1 and dup[0]["of"] == op["op_id"]
    assert a["id"] not in str(records) and "bob" not in str(records)


def test_tracing_off_costs_one_check(client, session, pair, monkeypatch):
    from collab import diagnostics
    a, b = pair
    asked = []
    monkeypatch.setattr(diagnostics, "tracing_enabled", lambda: asked.append(1) or False)
    monkeypatch.setattr(diagnostics, "pseudonym", lambda *x, **k: pytest.fail("built a record"))
    _post(client, a["token"], _wake(b["id"]))
    assert asked == [1]


def test_a_host_whose_hello_never_arrived_can_still_submit_and_read_operations(
        tmp_path, monkeypatch):
    """Review G-c: the host never passes through /join, and its marker came
    only from a best-effort hello sent after the hub was up. A failed send
    locked it out of /ops and its feed for the session's life. The host row
    is created with the marker and the machine id."""
    from collab.protocol import supports_orchestration
    from collab.server.session import create_session
    from collab.server.store import Store
    monkeypatch.setenv("COLLAB_HOME", str(tmp_path / ".collab"))
    cfg = create_session("alice", 9000)
    store = Store(cfg.db_path)
    try:
        host = store.participant_for_token(cfg.host_token)
        assert supports_orchestration(host.meta)
        assert host.meta.get("machine_id", "").startswith("m_")
        assert store._sees_operations(host.id)
    finally:
        store.close()


def test_a_hello_without_the_marker_does_not_switch_a_participant_off(client, session, pair):
    """Within one client's life its marker only rises: a hello built without
    `gather()` cannot cut it off from its own operations. A re-join through
    /join is how an older build lowers it — tested elsewhere."""
    from collab.protocol import supports_orchestration
    a, _ = pair
    hub = session["app"].state.hub
    hub.merge_hello(a["id"], {"focus": "a plain hello"})
    assert supports_orchestration(session["store"].participant_by_id(a["id"]).meta)
