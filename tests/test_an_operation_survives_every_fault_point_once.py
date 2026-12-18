"""S2.10 client half, end to end with a hub that fails where it can.

The four fault points of the plan: the hub fails BEFORE it commits; it commits
and fails before it fans the event out; the answer is lost DURING the
acknowledgement; and the client RECONNECTS after the hub recorded ops it never
heard about. In every one the op is recorded once, handed to the station once,
and its id never changes. Then the resource side: a hub that floods the feed,
and a hub that accepts and never answers, measured.
"""
from __future__ import annotations

import resource
import socket
import threading
import time

import pytest

from collab import orchestration_schema as schema
from collab.client import operations, station_forward
from collab.client.hub_client import HubClient, HubError
from collab.config import SessionProfile
from collab.protocol import KIND_OP, Envelope, now_iso


@pytest.fixture
def profile(tmp_path, monkeypatch):
    monkeypatch.setattr(station_forward, "FOLLOW_EVERY", 0.01)
    p = SessionProfile(session_id="s_fault", url="http://127.0.0.1:1", name="alice",
                       host_name="alice", token="t", home=str(tmp_path / "home"),
                       participant_id="p_alice")
    p.save(make_current=False)
    return p


class Station:
    """Claims an op_id once, as the station's journal does."""

    def __init__(self):
        self.claimed, self.asked = [], []

    def execute(self, op, *, issuer_id, session_policy=None, hub_seq=None):
        self.asked.append(op["op_id"])
        if op["op_id"] not in self.claimed:
            self.claimed.append(op["op_id"])
        return {"op_id": op["op_id"], "state": "joined", "participant_id": "p_b", "slot": "builder"}

    def status(self, op_id=""):
        return {"op_id": op_id, "state": "joined", "participant_id": "p_b", "slot": "builder"}


@pytest.fixture
def station(monkeypatch):
    fake = Station()
    monkeypatch.setattr("collab.client.station_ipc.StationClient.connect",
                        classmethod(lambda cls, sid: fake))
    monkeypatch.setattr(station_forward, "_report", lambda *a, **k: None)
    monkeypatch.setattr(station_forward, "session_policy", lambda profile: {"legacy": True})
    return fake


class Hub:
    """A ledger by op_id with one fault to play, and the committed feed of it.

    `fault`: None; "before_commit" (refuse to answer, nothing recorded);
    "after_commit" (record, then lose the answer — a 5xx after the commit);
    "during_ack" (record, then a truncated answer); each played once.
    `fanned_out` is what the live feed delivered; an op committed under the
    after_commit fault is never fanned out, only the feed has it.
    """

    def __init__(self, fault=None):
        self.fault, self.ledger, self.order, self.fanned_out, self.posts = fault, {}, [], [], 0

    def submit_op(self, op):
        self.posts += 1
        fault, self.fault = self.fault, None
        if fault == "before_commit":
            raise HubError("cannot reach the hub")
        replayed = op["op_id"] in self.ledger
        if not replayed:
            self.ledger[op["op_id"]] = (len(self.order) + 1, op)
            self.order.append(op["op_id"])
            if fault != "after_commit":
                self.fanned_out.append(op["op_id"])
        if fault == "after_commit":
            raise HubError("the hub failed while answering an operation (502)")
        if fault == "during_ack":
            raise HubError("the hub's operation answer is not JSON (200)")
        seq = self.ledger[op["op_id"]][0]
        return {"operation": {"op_id": op["op_id"], "seq": seq}, "replayed": replayed}

    def ops_feed(self, after=0, *, limit=100):
        items = []
        for op_id in self.order:
            seq, op = self.ledger[op_id]
            if seq > after:
                env = Envelope(kind=KIND_OP, sender="alice", sender_id="p_alice", seq=seq,
                               ts=now_iso(), body={"op": op, "issuer": "p_alice"})
                items.append({"event": env.to_dict(), "outcome": {"result": "ok"}})
        top = len(self.order)
        return {"operations": items[:limit], "cursor": max(after, top), "committed_seq": top}


def _op():
    return {"op_id": schema.new_op_id(), "kind": "launch.request", "session": "s_fault", "v": 1,
            "body": {"slot": "builder"}}


def _deliver(profile, hub):
    station_forward.catch_up_from_feed(profile, hub)
    deadline = time.monotonic() + 5
    while station_forward._following and time.monotonic() < deadline:
        time.sleep(0.02)


@pytest.mark.parametrize("fault", ["before_commit", "after_commit", "during_ack"])
def test_each_fault_point_records_once_and_runs_once(profile, station, fault):
    hub, box, op = Hub(fault), operations.Outbox(profile.dir), _op()
    box.enqueue(op)
    first = operations.send(box, op["op_id"], hub)            # the command's attempt
    assert first["state"] == "queued" and first["reason"] == "no_answer"
    again = operations.send(box, op["op_id"], hub)            # the daemon's resend
    assert again["state"] == "recorded"
    assert again["replayed"] is (fault != "before_commit"), "a resend after a commit is a replay"
    assert list(hub.ledger) == [op["op_id"]] and hub.posts == 2, "one op_id, recorded once"
    if fault == "after_commit":
        assert hub.fanned_out == [], "the live feed never carried it: only the committed feed has it"
    _deliver(profile, hub)
    _deliver(profile, hub)                                    # a second pass: the cursor holds
    assert station.claimed == [op["op_id"]] and station.asked == [op["op_id"]]


def test_after_a_reconnect_the_feed_resumes_from_the_cursor_and_hands_each_op_over_once(profile, station):
    hub, box = Hub(), operations.Outbox(profile.dir)
    early, late = _op(), _op()
    for op in (early,):
        box.enqueue(op)
        operations.send(box, op["op_id"], hub)
    _deliver(profile, hub)
    assert station.asked == [early["op_id"]] and station_forward.cursor(profile) == 1
    # Disconnected: the hub recorded another of ours (sent by the command),
    # and nothing was fanned out to this daemon. On `ready`, the feed pass:
    box.enqueue(late)
    operations.send(box, late["op_id"], hub)
    _deliver(profile, hub)
    _deliver(profile, hub)
    assert station.asked == [early["op_id"], late["op_id"]]
    assert station_forward.cursor(profile) == 2


# -- resource: a flooding feed and a silent hub ------------------------------------

def _serve(behaviour):
    """A one-connection-at-a-time TCP server on loopback; returns (url, stop)."""
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    sock.listen(8)
    stop = threading.Event()

    def run():
        sock.settimeout(0.2)
        while not stop.is_set():
            try:
                conn, _ = sock.accept()
            except OSError:
                continue
            threading.Thread(target=behaviour, args=(conn, stop), daemon=True).start()
        sock.close()

    threading.Thread(target=run, daemon=True).start()
    return f"http://127.0.0.1:{sock.getsockname()[1]}", stop


def _compatible(conn) -> bool:
    """Answer the client's unauthenticated compatibility probe as a hub does;
    True when that was the request, so the test's fault applies only to the
    request it is about."""
    import json as _json
    from collab.compatibility import advertisement
    request = conn.recv(65536)
    if b"/compatibility" not in request.split(b"\r\n", 1)[0]:
        return False
    body = _json.dumps(advertisement()).encode()
    conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nConnection: close\r\n"
                 + f"Content-Length: {len(body)}\r\n\r\n".encode() + body)
    return True


def _flood(conn, stop):
    with conn:
        if _compatible(conn):
            return
        conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
                     b"Transfer-Encoding: chunked\r\n\r\n")
        chunk = b"[" + b"9," * 32767
        line = f"{len(chunk):x}\r\n".encode() + chunk + b"\r\n"
        try:
            while not stop.is_set():
                conn.sendall(line)
        except OSError:
            pass


def _silent(conn, stop):
    with conn:
        if _compatible(conn):
            return
        stop.wait(60)


def _measure(call):
    def cpu():
        used = resource.getrusage(resource.RUSAGE_SELF)
        return used.ru_utime + used.ru_stime
    rss, spent, began = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss, cpu(), time.monotonic()
    with pytest.raises(HubError) as caught:
        call()
    return (time.monotonic() - began, cpu() - spent,
            (resource.getrusage(resource.RUSAGE_SELF).ru_maxrss - rss) / 1024, caught.value)


def test_a_feed_that_floods_is_cut_at_its_page_limit(profile):
    """Measured at load 11: cut at the 2 MiB page limit in 0.02 s wall and
    0.02 s CPU, the process's peak memory up 2.8–3.2 MiB."""
    url, stop = _serve(_flood)
    try:
        with HubClient(url, "t") as hub:
            elapsed, spent, grew, error = _measure(lambda: hub.ops_feed(after=0))
    finally:
        stop.set()
    assert "KiB response limit" in str(error)
    assert elapsed < 5 and spent < 1.0 and grew < 64, (elapsed, spent, grew)


def test_a_hub_that_never_answers_costs_a_bounded_wait_and_almost_no_cpu(profile):
    """Measured at load 11: the feed read gives up at httpx's 5 s read
    timeout (5.01 s) and the op POST at the same (5.03 s), each for 0.005 s of
    CPU — no spin while it waits. The outbox keeps the op queued."""
    url, stop = _serve(_silent)
    box = operations.Outbox(profile.dir)
    op = _op()
    box.enqueue(op)
    try:
        with HubClient(url, "t") as hub:
            elapsed, spent, _, _ = _measure(lambda: hub.ops_feed(after=0))
            began, cpu_before = time.monotonic(), sum(resource.getrusage(resource.RUSAGE_SELF)[:2])
            outcome = operations.send(box, op["op_id"], hub)
            post_elapsed = time.monotonic() - began
            post_cpu = sum(resource.getrusage(resource.RUSAGE_SELF)[:2]) - cpu_before
    finally:
        stop.set()
    assert 4 < elapsed < 16 and spent < 0.5, (elapsed, spent)
    assert outcome["state"] == "queued" and box.get(op["op_id"])["attempts"] == 1
    assert post_elapsed < 16 and post_cpu < 0.5, (post_elapsed, post_cpu)
