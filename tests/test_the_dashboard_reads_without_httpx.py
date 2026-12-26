"""The dashboard's background reads stay light and bounded (client/light_http.py).

The faults:
- the idle dashboard importing httpx for its polls: 9.9 MB, plus 4.7 MB for a
  client with the CA bundle – it took the idle 8-participant dashboard from
  33 MiB to 46–52 MiB, past the plan's 45 MiB (bisected to the intake poll,
  4447ace1). With the standard library it measured 35.3–35.8 MiB (2026-12-20);
- a hub that sends more than the bound, dribbles past the deadline, redirects
  elsewhere, or answers with something that is not JSON, being believed or
  holding a thread for ever;
- a refusal whose status is lost (404 is how an older hub says «no such route»).
- a bound that stops at the body (review R6-10): http.client reads the status
  line, the headers and an error's body itself, each under the per-read timeout
  alone. A byte every few seconds there held the poll's thread 25.0 s against a
  15 s deadline (HubClient: 15.1 s), and 98 header lines of 64 KiB took a bare
  process from 28 to 78 MiB with a 4 KiB cap on the body. Under one clock and
  a capped head (WSL2, 2026-12-21): 15.0 s, and 28 to 30 MiB.
"""
from __future__ import annotations

import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from collab.client import light_http as L
from stand_in import hang_up

SRC = Path(__file__).resolve().parents[1] / "src"


def test_the_viewer_and_its_reader_do_not_import_httpx():
    code = ("import sys; from collab.client import tui, dashboard, light_http; "
            "from collab.client.panels import since, needs_you, health; "
            "print('httpx' in sys.modules)")
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60,
                          env={"PYTHONPATH": str(SRC), "PATH": "/usr/bin:/bin"})
    assert done.stdout.strip() == "False", done.stdout + done.stderr


def _serve(answer: bytes, *, dribble: float = 0.0):
    """A one-shot raw HTTP server on loopback: returns its URL."""
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(1)

    def run():
        conn, _ = server.accept()
        conn.recv(65536)
        if dribble:
            for byte in answer:
                conn.sendall(bytes([byte]))
                time.sleep(dribble)
        else:
            conn.sendall(answer)
        conn.close()
        server.close()
    threading.Thread(target=run, daemon=True).start()
    return f"http://127.0.0.1:{server.getsockname()[1]}"


def _profile(url):
    # No token: these one-shot servers test the transport's bounds, so the session
    # check that precedes a bearer (L8, tested in its own file) is not asked for.
    return SimpleNamespace(url=url, token="", dir=Path("/nonexistent"))


def test_an_answer_over_the_bound_is_refused():
    body = b"[" + b"1," * 50000 + b"1]"
    url = _serve(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: "
                 + str(len(body)).encode() + b"\r\n\r\n" + body)
    with pytest.raises(L.LightError, match="KiB"):
        L.get_json(_profile(url), "/x", maximum=1024)


def test_a_dribbling_answer_is_cut_at_the_deadline():
    body = b'{"a": "' + b"x" * 400 + b'"}'
    url = _serve(b"HTTP/1.1 200 OK\r\nContent-Length: " + str(len(body)).encode() + b"\r\n\r\n" + body,
                 dribble=0.01)
    began = time.monotonic()
    with pytest.raises(L.LightError):
        L.get_json(_profile(url), "/x", maximum=1 << 20, deadline=0.5, timeout=0.5)
    assert time.monotonic() - began < 3


def test_a_redirect_is_not_followed_and_a_refusal_keeps_its_status():
    url = _serve(b"HTTP/1.1 302 Found\r\nLocation: http://127.0.0.1:9/elsewhere\r\nContent-Length: 0\r\n\r\n")
    with pytest.raises(L.LightError) as caught:
        L.get_json(_profile(url), "/x", maximum=1024)
    assert caught.value.status == 302
    url = _serve(b"HTTP/1.1 404 Not Found\r\nContent-Length: 9\r\n\r\nnot found")
    with pytest.raises(L.LightError) as caught:
        L.get_json(_profile(url), "/x", maximum=1024)
    assert caught.value.status == 404


def test_not_json_and_too_deep_are_errors_not_crashes():
    for body in (b"<html>", b"[" * 200000):
        url = _serve(b"HTTP/1.1 200 OK\r\nContent-Length: " + str(len(body)).encode() + b"\r\n\r\n" + body)
        with pytest.raises(L.LightError, match="not JSON"):
            L.get_json(_profile(url), "/x", maximum=1 << 20)


def test_an_unreachable_hub_is_a_light_error():
    with pytest.raises(L.LightError, match="no answer"):
        L.get_json(_profile("http://127.0.0.1:9"), "/x", maximum=1024, timeout=1)


# --- one clock and one count under everything http.client reads (review R6-10) ----------------

HEAD = b"HTTP/1.1 200 OK\r\n"
#: What the peer sends at once, then the byte it repeats every 50 ms, for ever.
DRIPS = {
    "the status line": (b"HTTP/1.1 ", b"2"),
    "a header": (HEAD + b"X-A: ", b"a"),
    "an interim answer": (b"HTTP/1.1 100 Continue\r\nX-A: ", b"a"),
    "a body": (HEAD + b"Content-Length: 90000\r\n\r\n", b"a"),
    "an error's body": (b"HTTP/1.1 503 X\r\nContent-Length: 90000\r\n\r\n", b"a"),
    "a chunk's size": (HEAD + b"Transfer-Encoding: chunked\r\n\r\n", b"0"),
    "nothing at all": (b"", b""),
}


def _peer(first: bytes, again: bytes, *, every: float = 0.05, tls=None):
    """Sends `first`, then `again` every `every` seconds until the client leaves. Returns the
    URL and the list its last connection's fate is written to."""
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(4)
    fate: list[str] = []

    def one(conn):
        until = time.monotonic() + 20
        try:
            if tls is not None:
                conn = tls.wrap_socket(conn, server_side=True)
            conn.recv(65536)
            conn.sendall(first)
            while time.monotonic() < until:
                if again:
                    conn.sendall(again)
                elif conn.recv(1) == b"":
                    break
                if every:
                    time.sleep(every)
        except OSError:
            pass
        fate.append("the client left" if time.monotonic() < until else "")
        conn.close()

    def run():
        while True:
            try:
                conn, _ = server.accept()
            except OSError:
                return
            threading.Thread(target=one, args=(conn,), daemon=True).start()
    threading.Thread(target=run, daemon=True).start()
    port = server.getsockname()[1]
    return f"{'https' if tls else 'http'}://127.0.0.1:{port}", fate, server


@pytest.mark.parametrize("where", DRIPS)
def test_one_clock_covers_every_byte_of_the_answer(where):
    """Deadline 0.6 s against a peer that would go on for 20: measured 0.60 s in every place,
    0.005-0.016 s of CPU over three runs. Before, only «a body» was cut in time."""
    url, fate, server = _peer(*DRIPS[where])
    before, began = time.thread_time(), time.monotonic()
    try:
        with pytest.raises(L.LightError) as caught:
            L.get_json(_profile(url), "/x", maximum=1 << 20, timeout=5, deadline=0.6)
        took, cpu = time.monotonic() - began, time.thread_time() - before
        assert 0.5 < took < 3, f"{where}: {took:.2f} s"
        assert cpu < 0.3, f"{where}: {cpu:.2f} s of CPU"
        # An error's status came before the drip and is kept: a 404 is an answer.
        assert caught.value.status == (503 if where == "an error's body" else 0), caught.value
        until = time.monotonic() + 5
        while not any(fate) and time.monotonic() < until:
            time.sleep(0.02)
        assert any(fate), "the connection was left open behind the error"
    finally:
        hang_up(server)


def test_the_same_clock_runs_under_tls(tmp_path, monkeypatch):
    from collab import routes
    from test_routes_keep_their_authority import read_certificate, server_context
    tls = server_context(tmp_path / "tls", "127.0.0.1")
    context = routes.tls_context(read_certificate(tmp_path / "tls"))
    monkeypatch.setattr(routes, "options", lambda profile: {"verify": context})
    whole, _, first = _peer(HEAD + b"Content-Length: 9\r\n\r\n" + b'{"a": 12}', b"", tls=tls)
    drip, _, second = _peer(HEAD + b"X-A: ", b"a", tls=tls)
    try:
        assert L.get_json(_profile(whole), "/x", maximum=1024) == {"a": 12}
        began = time.monotonic()
        with pytest.raises(L.LightError, match="deadline"):
            L.get_json(_profile(drip), "/x", maximum=1024, timeout=5, deadline=0.6)
        assert time.monotonic() - began < 3
    finally:
        hang_up(first), hang_up(second)


def test_the_question_and_the_read_share_one_deadline():
    """Four requests with 15 s each could hold the poll's thread for a minute."""
    asked = []

    def slow(profile, path, *, deadline, **kw):
        asked.append(deadline)
        time.sleep(0.1)
        from collab.compatibility import advertisement
        return advertisement() if path.endswith("compatibility") else {"session_id": "s_1"}
    profile = SimpleNamespace(url="http://h", token="t", session_id="s_1", dir=None)
    real, L._get = L._get, slow
    try:
        L.get_json(profile, "/x", maximum=1024, deadline=2.0)
    finally:
        L._get = real
    assert len(asked) == 3 and asked[0] <= 2.0, asked
    assert asked[0] - asked[1] >= 0.09 and asked[1] - asked[2] >= 0.09, asked


FLOOD = """
import json, sys, time
from types import SimpleNamespace
from collab.client import light_http as L
def peak():
    return next(int(r.split()[1]) for r in open('/proc/self/status') if r.startswith('VmHWM')) / 1024
real = L._Clocked.readinto
alone = int(sys.argv[2])
def readinto(self, buffer):                        # what came first by itself, and then all there is, waiting
    if not alone:
        return real(self, buffer)
    if self.taken < alone:
        return real(self, memoryview(buffer)[:alone - self.taken])
    time.sleep(0.2)
    return real(self, buffer)
L._Clocked.readinto = readinto
before, cpu, began = peak(), time.process_time(), time.monotonic()
try:
    said = L.get_json(SimpleNamespace(url=sys.argv[1], token='', dir=None), '/x', maximum=4096)
except L.LightError as exc:
    said = str(exc)
print(json.dumps([str(said), peak() - before, time.process_time() - cpu, time.monotonic() - began]))
"""


@pytest.mark.skipif(not Path("/proc/self/status").exists(), reason="no /proc to read a peak from")
@pytest.mark.parametrize("first, again, words", [
    (HEAD, b"X-A: " + b"h" * 65000 + b"\r\n", ("headers are over",)),
    (HEAD + b"X-A: ", b"h" * 65536, ("headers are over",)),
    (HEAD + b"Transfer-Encoding: chunked\r\n\r\n", b"1;" + b"e" * 60000 + b"\r\n1\r\n", ("on the wire",)),
    # EITHER BOUND. One read takes up to 64 KiB, and the wire's is that, the head included: where the
    # head came alone and that much was waiting behind it, it is passed before the body is counted.
    (HEAD + b"\r\n", b"x" * 65536, ("over 4 KiB", "on the wire")),
], ids=["header lines", "one header", "chunk extensions", "body"])
@pytest.mark.parametrize("alone", [False, True], ids=["as it comes", "the head alone, then all of it"])
def test_a_flood_anywhere_is_refused_small_and_at_once(first, again, words, alone):
    """In a process of its own, so the peak is this read's. Measured (WSL2, 2026-12-21):
    2.3-2.4 MiB added, 0.006-0.007 s of CPU; 98 such header lines added 50 MiB before."""
    url, _, server = _peer(first, again, every=0)
    try:
        done = subprocess.run([sys.executable, "-c", FLOOD, url, str(len(first) if alone else 0)], capture_output=True, text=True, timeout=60,
                              env={"PYTHONPATH": str(SRC), "PATH": "/usr/bin:/bin"})
    finally:
        hang_up(server)
    assert done.returncode == 0, done.stderr
    import json
    said, added, cpu, took = json.loads(done.stdout)
    print(f"\n{said}{', the head alone' if alone else ''}: +{added:.1f} MiB, {cpu:.3f} s CPU, {took:.2f} s")
    assert any(one in said for one in words), said
    assert added < 12 and cpu < 1 and took < 10, (added, cpu, took)


def test_a_head_and_chunks_an_honest_proxy_sends_are_read():
    """The caps must not refuse a real answer: 6 KiB of headers and one byte a chunk."""
    body = b'{"rows": [' + b"1," * 300 + b"1]}"
    chunks = b"".join(b"1\r\n" + bytes([b]) + b"\r\n" for b in body) + b"0\r\n\r\n"
    head = HEAD + b"".join(b"X-%d: " % i + b"v" * 200 + b"\r\n" for i in range(30))
    url = _serve(head + b"Transfer-Encoding: chunked\r\n\r\n" + chunks)
    assert len(L.get_json(_profile(url), "/x", maximum=len(body))["rows"]) == 301


POLLS = """
import sys, threading
from types import SimpleNamespace
from collab.client import light_http as L
rss = lambda: next(int(r.split()[1]) for r in open('/proc/self/status') if r.startswith('VmRSS')) / 1024
import ssl
made, real = [], ssl.SSLContext.__new__
ssl.SSLContext.__new__ = lambda cls, *a, **k: made.append(cls) or real(cls, *a, **k)
hub = SimpleNamespace(url=sys.argv[1], token='', dir=None)
def poll():
    thread = threading.Thread(target=L.get_json, args=(hub, '/x'), kwargs={'maximum': 4096})
    thread.start(); thread.join()
for _ in range(10): poll()
before = rss()
for _ in range(200): poll()
print(rss() - before, len(made))
"""


@pytest.mark.skipif(not Path("/proc/self/status").exists(), reason="no /proc to read a size from")
def test_polling_a_plain_hub_builds_no_tls_context_and_does_not_grow_the_viewer():
    """`urllib`'s `build_opener` adds an HTTPS handler whatever the address, and with it a TLS
    context holding the system's CA bundle, in a reference cycle: 20-25 MiB more after a
    hundred polls of an `http://` hub, until a full collection. The idle viewer went past the
    plan's 45 MiB on that alone. Measured after (2026-12-21): 0.1-0.4 MiB in 200 polls."""
    server = socket.create_server(("127.0.0.1", 0))

    def serve():
        while True:
            try:
                conn, _ = server.accept()
            except OSError:
                return
            with conn:
                conn.recv(65536)
                conn.sendall(HEAD + b"Content-Length: 2\r\n\r\n{}")
    threading.Thread(target=serve, daemon=True).start()
    try:
        done = subprocess.run([sys.executable, "-c", POLLS, f"http://127.0.0.1:{server.getsockname()[1]}"],
                              capture_output=True, text=True, timeout=60,
                              env={"PYTHONPATH": str(SRC), "PATH": "/usr/bin:/bin"})
    finally:
        hang_up(server)
    assert done.returncode == 0, done.stderr
    grew, contexts = done.stdout.split()
    print(f"\n200 polls: {float(grew):+.2f} MiB, {contexts} TLS contexts")
    assert int(contexts) == 0 and float(grew) < 4, done.stdout
