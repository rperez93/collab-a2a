"""One loopback proxy, one tunnel, every session on the machine behind a path.

The fault it removes: each hub ran its own ngrok, a free account has one
endpoint, and the second session on a machine went local-only with
ERR_NGROK_334 (2026-11-13). These tests drive real processes — a hub, the
proxy, a client — because the property that matters is on the wire: that a
client handed `https://<domain>/s/<id>#CODE` reaches that session's hub and
nothing else.
"""

from __future__ import annotations

import contextlib
import json
import os
import resource
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from collab import peers, proxy

SRC = str(Path(__file__).resolve().parents[1] / "src")


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@pytest.fixture
def registry(tmp_path, monkeypatch):
    monkeypatch.setenv("COLLAB_PEERS_DIR", str(tmp_path / "peers"))
    global _HOME
    _HOME = tmp_path / "home"
    return tmp_path / "peers"


#: Where `_session` writes each test's hub records; set by `registry`.
_HOME: Path = Path("/nonexistent")


def _session(session_id: str, *, no_tunnel: bool = False, tunnel: str = "proxy") -> str:
    """The session's own record on this machine, which the proxy reads to see
    whether its host kept it local (R11d-2): no record, no route."""
    import json

    where = _HOME / "sessions" / session_id
    where.mkdir(parents=True, exist_ok=True)
    (where / "hub.json").write_text(json.dumps({
        "session_id": session_id, "host_name": "h", "port": 1, "bind": "127.0.0.1",
        "invite": "i", "host_token": "t", "no_tunnel": no_tunnel, "tunnel": tunnel}))
    return str(_HOME)


def _announce(session_id: str, local_url: str, *, role: str = "host",
              pid: int | None = None) -> None:
    peers.announce(session_id=session_id, name="h", role=role, url=local_url,
                   repo="/r", home=_session(session_id), local_url=local_url,
                   pid=pid or os.getpid())


# ── routing rules, no network ────────────────────────────────────────────────

def test_a_routed_path_names_its_session_and_keeps_the_rest():
    assert proxy.split_target("/s/s_abc/ext/collab/v1/events", "") == (
        "s_abc", "/ext/collab/v1/events")
    assert proxy.split_target("/s/s_abc", "") == ("s_abc", "/")


def test_a_bare_path_goes_to_the_primary_and_to_nobody_without_one():
    """Every link handed out before the proxy is a bare-domain link."""
    assert proxy.split_target("/a2a", "s_old") == ("s_old", "/a2a")
    assert proxy.split_target("/a2a", "") is None
    assert proxy.split_target("/s/", "s_old") is None


def test_only_live_loopback_host_records_are_routes(registry):
    """A guest's record names a hub elsewhere, and a non-loopback address in a
    file would make the proxy a relay to wherever the file said."""
    _announce("s_host", "http://127.0.0.1:41000")
    _announce("s_guest", "http://127.0.0.1:41001", role="guest")
    _announce("s_lan", "http://192.168.1.50:41002")

    assert proxy.Routes(ttl=0).table() == {"s_host": "http://127.0.0.1:41000"}


def test_a_host_without_a_tunnel_is_routed_by_its_shared_loopback_url(registry):
    """2.1.2 with no tunnel leaves `local_url` empty: its `url` IS the loopback
    address. Found live — the session was a 404 behind the proxy."""
    peers.announce(session_id="s_old", name="h", role="host",
                   url="http://127.0.0.1:40920", repo="/r", home=_session("s_old"),
                   pid=os.getpid())
    peers.announce(session_id="s_pub", name="h", role="host",
                   url="https://x.ngrok.app", repo="/r", home=_session("s_pub"),
                   pid=os.getpid())
    assert proxy.Routes(ttl=0).table() == {"s_old": "http://127.0.0.1:40920"}


def test_hop_by_hop_headers_never_cross(registry):
    out = proxy.forward_headers({"Connection": "keep-alive", "Host": "x",
                                 "Authorization": "Bearer t", "TE": "trailers"},
                                "1.2.3.4", "https")
    assert "Authorization" in out, "the hub must still see the bearer token"
    assert not {"Connection", "Host", "TE"} & set(out)
    assert out["x-forwarded-for"] == "1.2.3.4"


# ── the wire: a real upstream, the real proxy app, a real client ─────────────

UPSTREAM = r'''
import sys, asyncio, gzip
from starlette.applications import Starlette
from starlette.responses import StreamingResponse, Response, JSONResponse
from starlette.routing import Route
import uvicorn

async def events(request):
    async def gen():
        for i in range(3):
            yield f"data: {i}\n\n".encode()
            await asyncio.sleep(0.3)
    return StreamingResponse(gen(), media_type="text/event-stream")

async def echo(request):
    body = await request.body()
    return JSONResponse({"path": request.url.path, "raw": request.scope["raw_path"].decode(),
                         "query": request.scope["query_string"].decode(),
                         "len": len(body), "auth": request.headers.get("authorization", ""),
                         "fwd": request.headers.get("x-forwarded-for", "")})

async def zipped(request):
    data = gzip.compress(b"x" * 10000)
    return Response(data, headers={"content-encoding": "gzip"})

async def forever(request):
    async def gen():
        while True:
            yield b"data: tick\n\n"
            await asyncio.sleep(0.5)
    return StreamingResponse(gen(), media_type="text/event-stream")

app = Starlette(routes=[Route("/ext/events", events), Route("/ext/forever", forever),
                        Route("/zipped", zipped),
                        Route("/{p:path}", echo, methods=["GET", "POST"])])
uvicorn.run(app, host="127.0.0.1", port=int(sys.argv[1]), log_level="warning")
'''


def _wait_port(port: int, deadline: float = 10.0) -> None:
    end = time.time() + deadline
    while time.time() < end:
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", port)) == 0:
                return
        time.sleep(0.05)
    raise AssertionError(f"nothing listening on {port}")


@pytest.fixture
def upstream(tmp_path):
    port = _free_port()
    script = tmp_path / "upstream.py"
    script.write_text(UPSTREAM)
    proc = subprocess.Popen([sys.executable, str(script), str(port)])
    try:
        _wait_port(port)
        yield f"http://127.0.0.1:{port}"
    finally:
        proc.terminate()
        proc.wait(timeout=5)


@pytest.fixture
def proxied(registry, upstream, tmp_path):
    """The proxy process itself, with no tunnel, routing to `upstream`."""
    _announce("s_one", upstream)
    port = _free_port()
    env = {**os.environ, "PYTHONPATH": SRC, "COLLAB_PEERS_DIR": str(registry),
           "COLLAB_CONFIG": str(tmp_path / "cfg.json")}
    proc = subprocess.Popen([sys.executable, "-m", "collab.proxy_main", "--no-tunnel",
                             "--port", str(port), "--idle-exit", "3"], env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    try:
        _wait_port(port)
        yield f"http://127.0.0.1:{port}", proc
    finally:
        if proc.poll() is None:
            proc.terminate()
            proc.wait(timeout=10)


def test_a_request_reaches_its_session_with_path_query_body_and_token(proxied):
    base, _ = proxied
    r = httpx.post(f"{base}/s/s_one/a2a?x=1", content=b"y" * 5000,
                   headers={"Authorization": "Bearer tok"})
    assert r.status_code == 200
    assert r.json() == {"path": "/a2a", "raw": "/a2a", "query": "x=1", "len": 5000,
                        "auth": "Bearer tok", "fwd": "127.0.0.1"}


def test_an_unknown_session_is_a_404_not_a_guess(proxied):
    base, _ = proxied
    assert httpx.get(f"{base}/s/s_nobody/a2a").status_code == 404
    assert httpx.get(f"{base}/a2a").status_code == 404, "no primary: bare paths go nowhere"


def test_the_event_stream_arrives_event_by_event_not_at_the_end(proxied):
    """Buffering would hold every event until the stream closed — a feed that
    delivers nothing while the session is alive."""
    base, _ = proxied
    arrivals = []
    started = time.monotonic()
    with httpx.stream("GET", f"{base}/s/s_one/ext/events", timeout=10) as r:
        for line in r.iter_lines():
            if line.startswith("data:"):
                arrivals.append(time.monotonic() - started)
    assert len(arrivals) == 3
    assert arrivals[0] < 0.25, f"first event held back: {arrivals}"
    assert arrivals[2] - arrivals[0] > 0.45, f"events bunched: {arrivals}"


def test_a_compressed_body_passes_through_undecoded(proxied):
    base, _ = proxied
    r = httpx.get(f"{base}/s/s_one/zipped")
    assert r.headers["content-encoding"] == "gzip"
    assert r.content == b"x" * 10000


def test_a_second_proxy_defers_to_the_first(proxied, registry, tmp_path):
    env = {**os.environ, "PYTHONPATH": SRC, "COLLAB_PEERS_DIR": str(registry),
           "COLLAB_CONFIG": str(tmp_path / "cfg.json")}
    out = subprocess.run([sys.executable, "-m", "collab.proxy_main", "--no-tunnel"],
                         env=env, capture_output=True, text=True, timeout=20)
    assert out.returncode == 0
    assert "already running" in out.stdout


def test_the_proxy_leaves_once_no_session_is_behind_it(proxied, registry):
    """A proxy with nothing to serve must not keep holding the account's one
    ngrok endpoint."""
    _, proc = proxied
    peers.withdraw("s_one", pid=os.getpid())
    assert proc.wait(timeout=15) == 0
    assert proxy.ProxyState.load().pid == 0, "a dead proxy's pid must not be left behind"


def test_a_one_mebibyte_upload_costs_the_proxy_little_memory(proxied):
    """Measured, per CLAUDE.md: bodies are streamed, so the proxy's resident
    size must not grow by the size of what passes through it."""
    base, proc = proxied

    def rss_kb(pid: int) -> int:
        for line in Path(f"/proc/{pid}/status").read_text().splitlines():
            if line.startswith("VmRSS:"):
                return int(line.split()[1])
        return 0

    if not Path(f"/proc/{proc.pid}/status").exists():
        pytest.skip("no /proc here")
    httpx.post(f"{base}/s/s_one/a2a", content=b"z" * 1024)        # warm
    before = rss_kb(proc.pid)
    for _ in range(8):
        r = httpx.post(f"{base}/s/s_one/a2a", content=b"z" * (1 << 20))
        assert r.json()["len"] == 1 << 20
    grown = rss_kb(proc.pid) - before
    assert grown < 6 * 1024, f"proxy RSS grew {grown} KB over 8 MiB of uploads"


# ── review of #111 ───────────────────────────────────────────────────────────

def test_the_proxy_state_survives_a_pruning_read_of_the_registry(registry):
    """It lived beside the records as `proxy.json`, which `discover(prune=True)`
    deletes once it is older than STALE_AFTER — 90 s after start."""
    assert proxy.claim_primary("s_abc") == "s_abc"
    state = proxy.ProxyState(pid=1)
    state.save()
    old = time.time() - 600
    os.utime(proxy.state_path(), (old, old))
    peers.discover()
    assert proxy.ProxyState.load().primary == "s_abc"


def test_a_stale_or_foreign_host_record_is_never_a_route(registry, tmp_path):
    """A dead hub's port may be reused by anything; a record from another
    machine names a port on that machine, not this one."""
    import json as jsonlib

    dead = subprocess.Popen([sys.executable, "-c", "pass"])
    dead.wait()
    _announce("s_dead", "http://127.0.0.1:41010", pid=dead.pid)
    _announce("s_far", "http://127.0.0.1:41011")
    far = next(registry.glob("s_far-*.json"))
    data = jsonlib.loads(far.read_text())
    data["machine_id"] = "m_somewhere_else"
    far.write_text(jsonlib.dumps(data))

    assert proxy.Routes(ttl=0).table() == {}


@pytest.mark.parametrize("raw", ["/s/s_one/../../etc/passwd", "/s/s_one/./a2a"])
def test_dot_segments_are_refused_not_resolved(proxied, raw):
    """`/s/<id>/../../etc/passwd` reached the hub as `/etc/passwd`."""
    base, _ = proxied
    with socket.create_connection(("127.0.0.1", int(base.rsplit(":", 1)[1]))) as s:
        s.sendall(f"GET {raw} HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n".encode())
        head = s.recv(200).decode("latin-1")
    assert " 400 " in head.splitlines()[0]


def test_the_hub_receives_the_path_exactly_as_it_was_sent(proxied):
    """Decoded, `%3F` became a query and `%2F` a separator."""
    base, _ = proxied
    r = httpx.get(f"{base}/s/s_one/ext/x%3Fy=1%2Fz?q=2")
    assert r.json()["raw"] == "/ext/x%3Fy=1%2Fz"
    assert r.json()["query"] == "q=2"


def test_many_open_feeds_do_not_starve_an_ordinary_request(proxied):
    """httpx's shared default of 100 connections: 105 open SSE feeds across
    all sessions made every further request wait 10 s and fail 502."""
    base, _ = proxied
    held = []
    try:
        for _ in range(110):
            s = socket.create_connection(("127.0.0.1", int(base.rsplit(":", 1)[1])))
            # A feed that NEVER ends: one that closed after a second let the
            # request simply wait its turn, and the test passed with httpx's
            # default pool of 100 restored.
            s.sendall(b"GET /s/s_one/ext/forever HTTP/1.1\r\nHost: x\r\n\r\n")
            held.append(s)
        time.sleep(0.5)
        started = time.monotonic()
        r = httpx.get(f"{base}/s/s_one/a2a", timeout=8)
        assert r.status_code == 200
        assert time.monotonic() - started < 3
    finally:
        for s in held:
            s.close()


def test_an_orphaned_ngrok_is_stopped_by_its_stamp_and_only_then(registry):
    """A SIGKILLed proxy leaves its ngrok holding the account's endpoint and
    forwarding the domain to a port anything may take next."""
    from collab import proxy_main
    from collab.client import exclusive

    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"],
                             start_new_session=True)
    try:
        state = proxy.ProxyState(ngrok_pid=child.pid,
                                 ngrok_stamp=exclusive.stamp_for(child.pid).encode())
        # a stamp for another process with the same number must not be obeyed
        forged = proxy.ProxyState(ngrok_pid=child.pid, ngrok_stamp=exclusive.Stamp(
            pid=child.pid, started="1", boot="other-boot").encode())
        assert proxy_main._stop_orphaned_ngrok(forged) is False
        assert child.poll() is None
        assert proxy_main._stop_orphaned_ngrok(state) is True
        assert child.wait(timeout=5) is not None
    finally:
        if child.poll() is None:
            child.kill()


def test_a_clean_exit_leaves_no_pids_behind(proxied, registry):
    _, proc = proxied
    peers.withdraw("s_one", pid=os.getpid())
    assert proc.wait(timeout=15) == 0
    left = proxy.ProxyState.load()
    assert (left.pid, left.ngrok_pid, left.stamp, left.ngrok_stamp) == (0, 0, "", "")


# ── in-process proxy, for the timing of a stalled body ───────────────────────

@pytest.fixture
def inproc(registry, upstream, monkeypatch):
    """The proxy app in this process, so BODY_IDLE and BODY_GRACE can be set
    to fractions of a second instead of half a minute."""
    import threading

    import uvicorn

    monkeypatch.setattr(proxy, "BODY_IDLE", 1.0)
    monkeypatch.setattr(proxy, "BODY_GRACE", 1.0)
    monkeypatch.setattr(proxy, "BODY_MIN_RATE", 1000.0)
    _announce("s_one", upstream)
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(proxy.build_app(proxy.Routes(ttl=0)),
                                           host="127.0.0.1", port=port,
                                           log_level="warning", lifespan="on"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    _wait_port(port)
    try:
        yield port
    finally:
        server.should_exit = True
        thread.join(timeout=5)


def _post_head(port: int, length: int) -> socket.socket:
    s = socket.create_connection(("127.0.0.1", port))
    s.sendall(f"POST /s/s_one/a2a HTTP/1.1\r\nHost: x\r\nContent-Length: {length}"
              "\r\nConnection: close\r\n\r\n".encode())
    return s


def test_a_body_that_stops_arriving_is_cut_with_408(inproc):
    s = _post_head(inproc, 1000)
    s.sendall(b"x" * 10)
    s.settimeout(5)
    answer = b""
    with contextlib.suppress(OSError):
        while chunk := s.recv(400):
            answer += chunk
    assert b" 408 " in answer and b"no request body for" in answer


def test_a_body_dripping_below_the_minimum_rate_is_cut_with_408(inproc):
    """One byte just inside BODY_IDLE reset the idle timer for ever."""
    s = _post_head(inproc, 1000)
    s.settimeout(0.05)
    started = time.monotonic()
    head = b""
    while time.monotonic() - started < 6 and not head:
        s.sendall(b"x")
        try:
            head = s.recv(200)
        except socket.timeout:
            time.sleep(0.3)
    s.settimeout(2)
    with contextlib.suppress(OSError):
        while chunk := s.recv(400):
            head += chunk
    assert b" 408 " in head and b"B/s" in head


def test_a_stamped_process_that_is_not_a_group_leader_is_left_alone(registry):
    """The recorded ngrok was started in its own session; anything else with
    that stamp is not ours to signal as a group."""
    from collab import proxy_main
    from collab.client import exclusive

    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        state = proxy.ProxyState(ngrok_pid=child.pid,
                                 ngrok_stamp=exclusive.stamp_for(child.pid).encode())
        assert proxy_main._stop_orphaned_ngrok(state) is False
        assert child.poll() is None
    finally:
        child.kill()
        child.wait()


def _fake_ngrok(tmp_path) -> Path:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    exe = bin_dir / "ngrok"
    exe.write_text('#!/bin/sh\necho \'t=1 lvl=info msg="started tunnel" url=https://fake.ngrok.app\'\n'
                   "exec sleep 300\n")
    exe.chmod(0o755)
    return bin_dir


def test_the_proxy_stops_an_orphan_at_start_and_clears_its_own_on_exit(registry, upstream, tmp_path):
    """End to end through `collab.proxy_main`: a stamped orphan from a proxy
    that died hard is ended at start; the ngrok this proxy starts is recorded
    while it runs and is gone, with its record, after a clean exit."""
    from collab.client import exclusive

    orphan = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"],
                              start_new_session=True)
    proxy.ProxyState(ngrok_pid=orphan.pid,
                     ngrok_stamp=exclusive.stamp_for(orphan.pid).encode()).save()
    _announce("s_one", upstream)
    port = _free_port()
    env = {**os.environ, "PYTHONPATH": SRC, "COLLAB_PEERS_DIR": str(registry),
           "COLLAB_CONFIG": str(tmp_path / "cfg.json"),
           "PATH": f"{_fake_ngrok(tmp_path)}:{os.environ['PATH']}"}
    proc = subprocess.Popen([sys.executable, "-m", "collab.proxy_main", "--port", str(port),
                             "--idle-exit", "2"], env=env,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    try:
        _wait_port(port, deadline=30)
        assert orphan.wait(timeout=10) is not None, "the orphan was not stopped"
        running = proxy.ProxyState.load()
        assert running.ngrok_pid > 0 and running.ngrok_stamp
        ngrok = exclusive.decode(running.ngrok_stamp)
        peers.withdraw("s_one", pid=os.getpid())
        assert proc.wait(timeout=30) == 0
        left = proxy.ProxyState.load()
        assert (left.ngrok_pid, left.ngrok_stamp) == (0, "")
        assert not ngrok.alive(), "the proxy left its own ngrok running"
    finally:
        for p in (orphan, proc):
            if p.poll() is None:
                p.kill()
        # A failed assertion SIGKILLs the proxy, which orphans its fake ngrok
        # (own session, `sleep 300`) — seen once while writing this test. End
        # it by its recorded stamp, the way the next proxy would.
        from collab import proxy_main
        proxy_main._stop_orphaned_ngrok(proxy.ProxyState.load())


class _FakeResource:
    """`resource`, with a system that refuses anything above `refuse_above`."""
    RLIMIT_NOFILE = 7
    RLIM_INFINITY = -1

    def __init__(self, soft, hard, refuse_above):
        self.limits = (soft, hard)
        self.refuse_above = refuse_above

    def getrlimit(self, which):
        return self.limits

    def setrlimit(self, which, value):
        if value[0] > self.refuse_above:
            raise ValueError("not permitted")
        self.limits = value


def test_the_descriptor_limit_is_raised_as_far_as_the_system_allows():
    """macOS: infinite hard limit, refusal above kern.maxfilesperproc. One
    attempt at 65,536 failed and left the door at 64 connections."""
    from collab import proxy_main

    fake = _FakeResource(256, -1, refuse_above=24576)
    door, available = proxy_main.descriptor_budget(fake)
    assert available == 24576
    assert door == 24576 // 2 - 64


def test_a_huge_descriptor_limit_still_caps_the_door():
    """At 1,048,576 the derived door was 524,224: memory, not a 503, was the
    ceiling."""
    from collab import proxy_main

    door, _ = proxy_main.descriptor_budget(_FakeResource(1024, 1 << 20, refuse_above=1 << 20))
    assert door == proxy_main.MAX_DOOR


def test_a_low_hard_limit_leaves_a_small_door_and_says_so():
    from collab import proxy_main

    door, available = proxy_main.descriptor_budget(_FakeResource(1024, 1024, refuse_above=1024))
    assert available == 1024 < proxy_main.DESCRIPTOR_FLOOR
    assert door == 1024 // 2 - 64


def test_a_repeated_error_is_logged_once_per_window_with_a_count():
    """Under descriptor exhaustion the accept loop logged one line 129,086
    times in ten seconds."""
    import logging

    from collab import proxy_main

    keep = proxy_main._OnceEvery(seconds=60)
    record = lambda: logging.LogRecord("asyncio", logging.ERROR, "", 0,  # noqa: E731
                                       "socket.accept() out of system resource", None, None)
    passed = [keep.filter(record()) for _ in range(1000)]
    assert passed.count(True) == 1
    keep._last.clear()
    again = record()
    assert keep.filter(again) and "(and 999 more like it)" in again.msg
    # The accept loop's own callback, whose second line names another object each time; and another error is another line.
    lines = [logging.LogRecord("asyncio", logging.ERROR, "", 0, f"Exception in callback _start_serving()\nhandle: <Handle at {n}>", None,
                               (kind, kind(), None)) for n in range(50) for kind in (ValueError, OSError)]
    assert [keep.filter(one) for one in lines].count(True) == 2


def test_no_408_before_the_body_has_actually_stalled(inproc, monkeypatch):
    """Nine slow uploads got 408 two seconds in during a flood; a body still
    arriving within BODY_IDLE, and above the minimum rate, is never cut."""
    monkeypatch.setattr(proxy, "BODY_MIN_RATE", 0.1)
    s = _post_head(inproc, 4)
    s.settimeout(0.2)
    for _ in range(3):
        time.sleep(0.5)                 # each gap inside BODY_IDLE = 1.0 s
        s.sendall(b"x")
        try:
            assert b" 408 " not in s.recv(200)
        except socket.timeout:
            pass
    s.sendall(b"x")
    s.settimeout(5)
    assert b" 200 " in s.recv(200)


def test_main_wires_the_door_the_log_filter_and_the_low_limit_warning(registry, tmp_path,
                                                                      monkeypatch, caplog):
    """Three pieces of start-up wiring whose parts are tested on their own:
    the door must be the computed one, the accept-loop filter must sit on the
    loggers that flood, and the floor warning must be said — and recorded for
    `collab host` to repeat."""
    import logging

    import uvicorn

    from collab import proxy_main

    monkeypatch.setenv("COLLAB_CONFIG", str(tmp_path / "cfg.json"))
    monkeypatch.setattr(proxy_main, "descriptor_budget", lambda: (448, 1024))
    seen = {}
    real_config = uvicorn.Config

    def config(*args, **kwargs):
        seen.update(kwargs)
        return real_config(*args, **kwargs)

    monkeypatch.setattr(uvicorn, "Config", config)
    with caplog.at_level(logging.WARNING, logger="collab.proxy"):
        assert proxy_main.main(["--no-tunnel", "--port", str(_free_port()),
                                "--idle-exit", "1"]) == 0

    assert seen["limit_concurrency"] == 448 + 448 // 8
    assert any(isinstance(f, proxy_main._OnceEvery)
               for f in logging.getLogger("asyncio").filters)
    assert "only 1024 file descriptors" in caplog.text
    assert proxy.ProxyState.load().descriptors == 1024



# ── R11d-2: a session its host kept local has no public path ─────────────────

def test_a_session_kept_local_is_not_a_route(registry):
    """`--no-tunnel` means no public path, and the proxy is one. Read from the
    session's own record on this machine, never from the registry entry; a
    record that cannot be read routes nothing (fail closed)."""
    _announce("s_public", "http://127.0.0.1:41020")
    peers.announce(session_id="s_local", name="h", role="host",
                   url="http://127.0.0.1:41021", repo="/r",
                   home=_session("s_local", no_tunnel=True), pid=os.getpid())
    peers.announce(session_id="s_unread", name="h", role="host",
                   url="http://127.0.0.1:41022", repo="/r",
                   home=str(registry.parent / "nowhere"), pid=os.getpid())
    # Written by hand: `announce` takes no such id, and used to put this record outside the registry, where
    # nothing here read it.
    with pytest.raises(ValueError):
        peers.announce(session_id="../escape", name="h", role="host",
                       url="http://127.0.0.1:41023", repo="/r", home=_session("s_public"), pid=os.getpid())
    record = json.loads(peers._record_path("s_public").read_text())
    (peers.peers_dir() / "escape-1.json").write_text(json.dumps({**record, "session_id": "../escape", "url": "http://127.0.0.1:41023"}))
    assert proxy.Routes(ttl=0).table() == {"s_public": "http://127.0.0.1:41020"}


def test_a_released_primary_is_not_restored_by_the_running_proxys_save(registry):
    """The proxy saves the state it loaded at start. A primary released since
    (`collab kill --purge`) must stay released, or the purged session's slot
    comes back on the proxy's next tunnel change."""
    assert proxy.claim_primary("s_gone") == "s_gone"
    running = proxy.ProxyState.load()
    assert running.primary == "s_gone"
    assert proxy.release_primary("s_other") is False
    assert proxy.release_primary("s_gone") is True
    running.public_url = "https://moved.test"
    running.save()
    assert proxy.ProxyState.load().primary == ""


def test_only_a_session_that_attached_itself_is_a_route(registry):
    """A host record that never joined the proxy — an older collab's
    `--no-tunnel` session (no `no_tunnel` key), an own-ngrok session, one whose
    tunnel failed — gets no public path at `/s/<id>` (adversarial review of
    #163: an older local-only session answered 200 a second after the proxy
    started)."""
    _announce("s_attached", "http://127.0.0.1:41030")
    for sid, port, tunnel in (("s_old_local", 41031, "none"),
                              ("s_own", 41032, "ngrok"),
                              ("s_failed", 41033, "")):
        peers.announce(session_id=sid, name="h", role="host",
                       url=f"http://127.0.0.1:{port}", repo="/r",
                       home=_session(sid, tunnel=tunnel), pid=os.getpid())
    assert proxy.Routes(ttl=0).table() == {"s_attached": "http://127.0.0.1:41030"}


def test_an_unknown_session_path_never_falls_through_to_the_primary():
    """`/s/<anything>` names a session or nothing; it is never the primary's,
    whatever the id looks like (mutant P11 in the #163 review)."""
    for path in ("/s/unknown/a2a", "/s/x/ext/collab/v1/health", "/s/s_nope"):
        target = proxy.split_target(path, "s_primary")
        assert target is None or target[0] != "s_primary", path
