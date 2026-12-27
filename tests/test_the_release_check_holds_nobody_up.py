"""The look at GitHub at the start of `host` and `join` has three bounds, whoever answers there.

`httpx.get(…, timeout=4)` was four seconds for each read. A server that sent a byte a second held the command for
44 s, until the server stopped; one that sent 600 MiB was read whole, 1,238 MiB resident in 6.9 s (2026-12-27).
"""

from __future__ import annotations

import json
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from collab import update

RUN = """
import json, sys, time
from collab import update
import collab.client.light_http, collab.routes, urllib.request
# VmHWM and not ru_maxrss: that one starts at the peak of whoever forked this process, and hid 600 MiB.
peak = lambda: int(open("/proc/self/status").read().split("VmHWM:")[1].split()[0]) / 1024
before, cpu, began = peak(), time.process_time(), time.monotonic()
try:
    said = "answered " + json.dumps(update._read(sys.argv[1], deadline=2.0, **json.loads(sys.argv[2])))[:80]
except RuntimeError as exc:
    said = str(exc)
print(json.dumps({"said": said, "s": time.monotonic() - began, "cpu": time.process_time() - cpu,
                  "mib": peak() - before}))
"""

HEAD = b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"


@pytest.fixture()
def server():
    """Answers each connection with what `server.play(sock)` does."""
    listening = socket.create_server(("127.0.0.1", 0))
    listening.settimeout(0.2)
    over = threading.Event()

    def serve():
        while not over.is_set():
            try:
                sock, _ = listening.accept()
            except TimeoutError:
                continue
            with sock:
                sock.recv(65536)
                try:
                    made.play(sock)
                except OSError:
                    pass                                    # it hung up on us, which is the point
    thread = threading.Thread(target=serve, daemon=True)
    made = type("Server", (), {"over": over, "url": f"http://127.0.0.1:{listening.getsockname()[1]}/latest"})()
    thread.start()
    yield made
    over.set()
    thread.join(10)
    listening.close()


def _drip(over, data):
    def play(sock):
        for n in range(600):
            if over.wait(0.2):
                return
            sock.sendall(data[n % len(data):][:1])
    return play


def _flood(sock):
    sock.sendall(HEAD + b"Content-Length: 629145600\r\n\r\n")
    for _ in range(600):
        sock.sendall(b"[" * 2**20)


@pytest.mark.parametrize("peer", ["silent", "drips its head", "drips its body", "floods"])
def test_it_is_over_in_its_time_and_keeps_nothing(server, peer):
    """MEASURED at load 21 on 14 processors, with a deadline of 2 s: over in 2.01 s, 0.006 s of CPU, for the first three,
    and the flood is left after 0.006 s with 1 MiB more resident; with the size bound taken out it took 1,202 MiB and 0.96 s of
    CPU. The bounds leave room for a loaded machine and none for what was there before."""
    def body(sock):
        sock.sendall(HEAD + b"Content-Length: 9000\r\n\r\n")
        _drip(server.over, b" ")(sock)
    server.play = {"silent": lambda sock: server.over.wait(60), "drips its head": _drip(server.over, HEAD),
                   "drips its body": body, "floods": _flood}[peer]
    done = subprocess.run([sys.executable, "-c", RUN, server.url, "{}"], capture_output=True, text=True, timeout=60,
                          env={"PYTHONPATH": str(Path(update.__file__).parents[1]), "PATH": "/usr/bin:/bin"})
    assert done.returncode == 0, done.stderr
    cost = json.loads(done.stdout)
    print(f"\n{peer}: {cost}")
    assert not cost["said"].startswith("answered")
    assert cost["s"] < 4.0 and cost["cpu"] < 1.0 and cost["mib"] < 16


def test_an_answer_is_read_and_a_refusal_has_its_number(server):
    server.play = lambda sock: sock.sendall(HEAD + b'Content-Length: 21\r\n\r\n{"tag_name":"v9.9.9"}')
    assert update._read(server.url) == {"tag_name": "v9.9.9"}
    server.play = lambda sock: sock.sendall(b"HTTP/1.1 403 rate limited\r\nContent-Length: 0\r\n\r\n")
    with pytest.raises(RuntimeError, match="github returned 403"):
        update._read(server.url)


def test_a_name_server_that_says_nothing_is_not_waited_for(monkeypatch):
    """The one step that no socket's timeout covers."""
    go = threading.Event()
    monkeypatch.setattr(socket, "getaddrinfo", lambda *a, **k: go.wait(30) and [])
    began = time.monotonic()
    try:
        with pytest.raises(RuntimeError, match="deadline"):
            update._read("http://nobody.example/latest", deadline=0.5)
        assert time.monotonic() - began < 5
    finally:
        go.set()
