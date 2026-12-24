"""A real hub process for the tests that measure one from outside, and what they ask it with. Not a test file."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from collab.server.session import HubConfig, create_session, hub_listens
from collab.server.store import Store
from collab.server.tunnel import free_port

V1 = "/ext/collab/v1"
HEADERS = {"Collab-Protocol-Major": "2", "Collab-Version": "2.4.5"}

pytestmark = pytest.mark.skipif(not Path("/proc/self/status").exists(), reason="no /proc to measure by")

#: What `collab proxy` and a tunnel add: uvicorn then reports this address and port 0 as
#: the client, and nothing that was to be ended was found (review R10P-3).
FORWARDED = "X-Forwarded-For: 203.0.113.9\r\n"


class Hub:
    """With bob in it, and a log of 12,000 messages."""

    def __init__(self, tmp_path):
        self.cfg = create_session("alice", free_port())
        store = Store(self.cfg.db_path)
        store.add_participant("bob", "bob-token")
        with store._lock:
            store._db.executemany("INSERT INTO events (kind, room, sender, sender_id, ts, payload) VALUES"
                                  " ('chat','general','a','p','',?)",
                                  ((json.dumps({"kind": "chat", "text": os.urandom(400).hex()}),) for _ in range(12_000)))
            store._db.commit()
        store.close()
        self.sockets = []
        self.process = subprocess.Popen(
            [sys.executable, "-m", "collab.hub_main", self.cfg.session_id], stdin=subprocess.DEVNULL,
            env={**os.environ, "COLLAB_HOME": self.cfg.home, "COLLAB_NO_TUNNEL": "1"})
        until = time.monotonic() + 30
        while not hub_listens(HubConfig.load(self.cfg.session_id, self.cfg.home) or self.cfg):
            assert self.process.poll() is None and time.monotonic() < until
            time.sleep(0.05)
        self.cfg = HubConfig.load(self.cfg.session_id, self.cfg.home)

    @property
    def mib(self):
        text = Path(f"/proc/{self.process.pid}/status").read_text()
        return int(text.split("VmRSS:")[1].split()[0]) // 1024

    def ask(self, method, path, token="bob-token", **params):
        return httpx.request(method, self.cfg.local_url + V1 + path, params=params or None, timeout=20,
                             headers={**HEADERS, "Authorization": f"Bearer {token}"})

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


def _connections(hub):
    """How many of the unread ones the hub still has."""
    port = f":{hub.cfg.port:04X}"
    ours = {f"0100007F:{s.getsockname()[1]:04X}" for s in hub.sockets}
    rows = [line.split() for line in Path("/proc/net/tcp").read_text().splitlines()[1:]]
    # ADDRESSES, NOT ROWS: read while other programs open and close theirs, the file
    # lists some twice – 65 to 68 for 64, for a moment, with nobody opening any.
    return len({r[2] for r in rows if r[1].endswith(port) and r[2] in ours and r[3] == "01"})
