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
