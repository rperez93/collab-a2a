"""An enrolled standby that asks for its copy and never reads the answers (review R10H-1).

A real hub process, measured from outside, and raw sockets for the standby.

| 240 requests for 4 MiB each, none read | hub's memory | ten seconds after the standby is removed |
|---|---|---|
| before: each answer given to the connection whole | 98 → 1,136 MiB | 1,136 MiB |
| now: two in flight, sent in pieces under a deadline | 97 → 111 MiB | 100 MiB |

Measured 2026-12-22 (Linux, Python 3.13), one run each, with other test runs beside it.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from collab.client import standby
from collab.config import SessionProfile
from collab.server import replica_routes
from collab.server.session import HubConfig, create_session
from collab.server.store import Store
from collab.server.tunnel import free_port

V1 = "/ext/collab/v1"
HEADERS = {"Collab-Protocol-Major": "2", "Collab-Version": "2.5.0"}

pytestmark = pytest.mark.skipif(not Path("/proc/self/status").exists(), reason="no /proc to measure by")


class Hub:
    """bob's machine is the standby; the enrolment is written where the gesture would have put it."""

    def __init__(self, tmp_path):
        self.cfg = create_session("alice", free_port())
        store = Store(self.cfg.db_path)
        bob = store.add_participant("bob", "bob-token", meta={"orchestration": 1})
        with store._lock:
            store._db.executemany("INSERT INTO events (kind, room, sender, sender_id, ts, payload) VALUES"
                                  " ('chat','general','a','p','',?)",
                                  ((json.dumps({"kind": "chat", "text": os.urandom(400).hex()}),) for _ in range(12_000)))
            store._db.commit()
        store.close()
        self.bob = SessionProfile(session_id=self.cfg.session_id, url=self.cfg.local_url, name="bob", host_name="alice",
                                  token="bob-token", participant_id=bob.id, home=str(tmp_path / "bob"))
        self.bob.save(make_current=False)
        keys = standby.Keys(self.bob.dir / "standby")
        replica_routes.Enrolment(self.cfg.dir / "replica").enrol(
            bob.id, {"public": keys.mine()[1], "signing": keys.signing()[1], "machine": "m"}, time.time())
        self.process = subprocess.Popen(
            [sys.executable, "-m", "collab.hub_main", self.cfg.session_id], stdin=subprocess.DEVNULL,
            env={**os.environ, "COLLAB_HOME": self.cfg.home, "COLLAB_NO_TUNNEL": "1"})
        until = time.monotonic() + 30
        while (HubConfig.load(self.cfg.session_id, self.cfg.home) or self.cfg).ready_pid != self.process.pid:
            assert self.process.poll() is None and time.monotonic() < until
            time.sleep(0.05)
        self.cfg = HubConfig.load(self.cfg.session_id, self.cfg.home)
        self.bob.url = self.cfg.local_url
        assert standby.one_round(self.bob).state.ready
        self.snapshot = standby.Replica(self.bob.dir / "standby", self.cfg.session_id).state().snapshot
        self.sockets = []

    @property
    def mib(self):
        text = Path(f"/proc/{self.process.pid}/status").read_text()
        return int(text.split("VmRSS:")[1].split()[0]) // 1024

    def ask(self, method, path, token="bob-token", **params):
        return httpx.request(method, self.cfg.local_url + V1 + path, params=params or None, timeout=20,
                             headers={**HEADERS, "Authorization": f"Bearer {token}"})

    def unread(self, count, extra=""):
        """`count` requests for 64 blocks, on connections nobody reads from."""
        blocks = ",".join(str(n) for n in range(64))
        head = "".join(f"{k}: {v}\r\n" for k, v in {**HEADERS, "Authorization": "Bearer bob-token", "Host": "x"}.items())
        for _ in range(count):
            s = socket.socket()
            s.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
            s.connect(("127.0.0.1", self.cfg.port))
            s.sendall(f"GET {V1}/replica/blocks?snapshot={self.snapshot}&n={blocks} HTTP/1.1\r\n{head}{extra}\r\n".encode())
            self.sockets.append(s)

    def close(self):
        for s in self.sockets:
            s.close()
        self.process.terminate()
        self.process.wait(timeout=30)


@pytest.fixture()
def hub(tmp_path, monkeypatch):
    monkeypatch.setenv("COLLAB_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("COLLAB_CONFIG", str(tmp_path / "config.json"))
    monkeypatch.setenv("COLLAB_PEERS_DIR", str(tmp_path / "peers"))
    h = Hub(tmp_path)
    yield h
    h.close()


def test_answers_nobody_reads_do_not_pile_up_in_the_hub(hub):
    before = hub.mib
    hub.unread(240)
    time.sleep(8)
    held = hub.mib
    assert hub.ask("POST", "/replica/remove").status_code == 200
    time.sleep(10)
    after = hub.mib
    print(f"\n240 unread: {before} -> {held} MiB; removed: {after} MiB")
    assert held - before < 60 and after - before < 60


def _connections(hub):
    """How many of the unread ones the hub still has."""
    port = f":{hub.cfg.port:04X}"
    ours = {f"0100007F:{s.getsockname()[1]:04X}" for s in hub.sockets}
    rows = [line.split() for line in Path("/proc/net/tcp").read_text().splitlines()[1:]]
    # ADDRESSES, NOT ROWS: read while other programs open and close theirs, the file
    # lists some twice – 65 to 68 for 64, for a moment, with nobody opening any.
    return len({r[2] for r in rows if r[1].endswith(port) and r[2] in ours and r[3] == "01"})


#: What `collab proxy` and a tunnel add: uvicorn then reports this address and port 0 as
#: the client, and nothing that was to be ended was found (review R10P-3).
FORWARDED = "X-Forwarded-For: 203.0.113.9\r\n"


@pytest.mark.parametrize("extra", ["", FORWARDED], ids=["direct", "through a proxy"])
def test_the_third_request_is_refused_and_a_stalled_answer_is_cut_off(hub, extra):
    """Refused, not queued. And an answer nobody takes ends by itself, its connection with it."""
    hub.unread(2, extra)
    time.sleep(1)
    r = hub.ask("GET", "/replica/blocks", snapshot=hub.snapshot, n="0")
    assert (r.status_code, r.json()["detail"]["code"]) == (429, "busy") and r.headers["Retry-After"] == "2"
    assert hub.ask("GET", "/health").status_code == 200 and _connections(hub) == 2
    began = time.monotonic()
    while hub.ask("GET", "/replica/blocks", snapshot=hub.snapshot, n="0").status_code != 200:
        assert time.monotonic() - began < replica_routes.STALLED + 10
        time.sleep(0.5)
    print(f"\nserved again after {time.monotonic() - began:.0f} s")
    assert _connections(hub) == 0, "closed for good, and not waiting for its peer"
    assert standby.one_round(hub.bob).state.ready


@pytest.mark.parametrize("extra", ["", FORWARDED], ids=["direct", "through a proxy"])
def test_removing_the_standby_ends_what_is_on_its_way(hub, extra):
    hub.unread(2, extra)
    time.sleep(1)
    assert _connections(hub) == 2
    assert hub.ask("POST", "/replica/remove").status_code == 200
    time.sleep(1)
    assert _connections(hub) == 0


def test_a_slow_link_is_served(hub):
    """A peer that reads a little at a time is slow, not silent."""
    hub.unread(1)
    s, got, began = hub.sockets[0], 0, time.monotonic()
    s.settimeout(10)
    while chunk := s.recv(65536):
        got += len(chunk)
        if got < 300_000:
            time.sleep(0.05)
        if got > 64 * 65536:
            break
    assert got > 64 * 65536, f"{got} bytes in {time.monotonic() - began:.1f} s"
