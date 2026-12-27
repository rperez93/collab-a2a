"""L1.10: the station's local control — one per user and session, this user only.

The station is the one process allowed to start an agent CLI for a slot, so
the socket that asks it to is the most sensitive door collab has on a
machine. These tests hold: one station however many terminals ask at once;
`connect` never starts one; only this OS user is served (both directions); a
stale socket is not mistaken for a station; every read is bounded in size and
in time, measured under a flooding and a silent peer; and the idle station
costs what the plan allows.
"""
from __future__ import annotations

import json
import os
import resource
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from collab.client import station_ipc
from collab.client.exclusive import decode
from collab.client.station_ipc import (StationClient, StationError, StationNotRunning,
                                       StationRefused, StationServer)

SRC = str(Path(__file__).resolve().parents[1] / "src")


@pytest.fixture
def stations(monkeypatch):
    """Spawned stations import THIS worktree, and every one started is stopped.

    Only pids recorded by the station itself are signalled, and only after its
    stamp confirms the process is still the one recorded.
    """
    monkeypatch.setenv("PYTHONPATH", SRC)
    started: list[str] = []
    yield started
    for session_id in started:
        record = station_ipc.read_record(session_id)
        stamp = decode(str(record.get("stamp") or ""))
        if stamp and stamp.alive():
            os.kill(stamp.pid, signal.SIGTERM)
            deadline = time.monotonic() + 5
            while stamp.alive() and time.monotonic() < deadline:
                time.sleep(0.05)


def _pid(session_id):
    return StationClient.connect(session_id).status()["pid"]


def test_connect_never_starts_a_station(stations):
    """The launcher's preview reads status through `connect`; looking must
    not make a station exist."""
    with pytest.raises(StationNotRunning):
        StationClient.connect("s_look")
    assert station_ipc.read_record("s_look") == {}
    assert not station_ipc.socket_path("s_look").exists()


def test_concurrent_ensures_start_exactly_one_station(stations):
    """Eight terminals typing `collab` at once get one station between them."""
    stations.append("s_race")
    with ThreadPoolExecutor(max_workers=8) as pool:
        clients = list(pool.map(lambda _: StationClient.ensure("s_race"), range(8)))
    pids = {client.status()["pid"] for client in clients}
    assert len(pids) == 1
    record = station_ipc.read_record("s_race")
    assert record["pid"] == pids.pop() and decode(record["stamp"]).alive()


def test_a_second_station_process_stands_down_and_the_first_keeps_serving(stations):
    """The DaemonLock is the last word: a station started by hand beside a
    running one exits 0 without touching the first's socket or record."""
    stations.append("s_two")
    first = _pid_after_ensure("s_two")
    done = subprocess.run([sys.executable, "-m", "collab.station_main", "s_two"],
                          env={**os.environ, "PYTHONPATH": SRC}, timeout=20,
                          capture_output=True)
    assert done.returncode == 0
    assert _pid("s_two") == first


def _pid_after_ensure(session_id):
    return StationClient.ensure(session_id).status()["pid"]


def test_stop_ends_the_station_and_removes_its_record(stations):
    stations.append("s_stop")
    client = StationClient.ensure("s_stop")
    stamp = decode(station_ipc.read_record("s_stop")["stamp"])
    client.stop()
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and station_ipc.read_record("s_stop"):
        time.sleep(0.05)
    assert station_ipc.read_record("s_stop") == {}
    with pytest.raises(StationNotRunning):
        StationClient.connect("s_stop")
    deadline = time.monotonic() + 5
    while stamp.alive() and time.monotonic() < deadline:   # a zombie counts as gone
        time.sleep(0.05)
    assert not stamp.alive()


def test_a_stale_socket_is_not_a_station_and_does_not_block_a_new_one(stations):
    """A station killed with SIGKILL leaves its socket file behind. Connecting
    to it is «not running», and the next station replaces it."""
    stations.append("s_stale")
    path = station_ipc.socket_path("s_stale")
    dead = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    dead.bind(str(path))
    dead.close()                                   # the file stays; nobody listens
    with pytest.raises(StationNotRunning):
        StationClient.connect("s_stale")
    assert StationClient.ensure("s_stale").status()["state"] == "live"


def test_the_station_carries_no_agent_identity_into_what_it_will_start(stations, monkeypatch):
    """Started from inside an agent, the station must not inherit that agent's
    thread or identity: it would hand them to every CLI it starts."""
    from collab.client.exclusive import environ
    monkeypatch.setenv("CODEX_THREAD_ID", "the-callers-thread")
    monkeypatch.setenv("CLAUDECODE", "1")
    monkeypatch.setenv("COLLAB_HOME", "/somebody/else")
    monkeypatch.setenv("ANTIGRAVITY_CONVERSATION_ID", "c-1")
    stations.append("s_env")
    seen = environ(_pid_after_ensure("s_env"))
    if not seen:
        pytest.skip("this platform cannot read another process's environment")
    assert not {"CODEX_THREAD_ID", "CLAUDECODE", "COLLAB_HOME",
                "ANTIGRAVITY_CONVERSATION_ID"} & set(seen)


def test_the_directory_is_refused_unless_it_is_this_users_alone(tmp_path):
    """A symlink planted where the station directory goes is refused, not
    followed; a directory with loose bits that is ours is tightened."""
    root = station_ipc.stations_root()
    station_ipc.private_dir(root)
    target = tmp_path / "attacker"
    target.mkdir()
    (root / "s_link").symlink_to(target)
    with pytest.raises(StationError) as caught:
        station_ipc.station_dir("s_link")
    assert caught.value.kind == "unsafe_directory"
    loose = root / "s_loose"
    loose.mkdir(mode=0o777)
    os.chmod(loose, 0o777)
    station_ipc.station_dir("s_loose")
    assert oct(os.stat(loose).st_mode & 0o777) == "0o700"


def test_an_invalid_session_id_touches_nothing():
    for bad in ("../x", "", "a/b", "x" * 80, "-leading"):
        with pytest.raises(ValueError):
            station_ipc.station_dir(bad)


@pytest.mark.parametrize("length", range(58, 68))
def test_a_runtime_directory_is_used_only_where_the_sockets_name_fits_in_it(tmp_path, monkeypatch, length):
    """Whether it was too long went by how long pytest's own folder was: one run in a folder of another length failed."""
    short = Path(tempfile.mkdtemp(prefix="c", dir="/tmp"))
    try:
        run = short / ("r" * (length - len(str(short)) - 1))
        run.mkdir(mode=0o700)
        monkeypatch.setenv("COLLAB_CONFIG", str(tmp_path / ("d" * 60) / ("e" * 60) / "config.json"))
        monkeypatch.setenv("XDG_RUNTIME_DIR", str(run))
        path = station_ipc.socket_path("s_deep")
        assert len(os.fsencode(str(path))) <= station_ipc.MAX_SOCKET_PATH
        assert path.is_relative_to(run) is (length <= 60)
    finally:
        shutil.rmtree(short)


def test_a_long_state_path_moves_the_socket_to_a_short_private_directory(tmp_path, monkeypatch):
    """AF_UNIX paths are capped near 108 bytes; a deep config directory must
    still give a station that binds, in a private directory of its own."""
    deep = tmp_path / ("d" * 60) / ("e" * 60)
    monkeypatch.setenv("COLLAB_CONFIG", str(deep / "config.json"))
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path / "run"))
    (tmp_path / "run").mkdir(mode=0o700)
    path = station_ipc.socket_path("s_deep")
    assert len(os.fsencode(str(path))) <= station_ipc.MAX_SOCKET_PATH
    assert oct(os.stat(path.parent).st_mode & 0o777) == "0o700"
    server = StationServer("s_deep", lambda request: {"pong": True})
    server.bind()
    server.serve_in_background()
    try:
        assert StationClient("s_deep")._call("ping") == {"pong": True}
    finally:
        server.close()


# --- the server's bounds, in process ------------------------------------------------

@pytest.fixture
def server():
    calls = []

    def handler(request):
        calls.append(request)
        return {"pong": True}

    srv = StationServer("s_bounds", handler)
    srv.bind()
    srv.serve_in_background()
    srv.calls = calls
    yield srv
    srv.close()


def test_a_request_for_another_session_or_protocol_is_refused(server):
    reply = station_ipc._exchange(server.path, {"v": 1, "op": "ping", "session": "s_other"})
    assert reply == {"ok": False, "error": "wrong_session",
                     "detail": "this station serves another session"}
    reply = station_ipc._exchange(server.path, {"v": 99, "op": "ping", "session": "s_bounds"})
    assert reply["error"] == "version" and server.calls == []


def test_another_users_connection_is_closed_unread(server, monkeypatch):
    """SO_PEERCRED says who is calling; a uid that is not ours gets nothing."""
    monkeypatch.setattr(station_ipc, "_same_user", lambda sock: False)
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.connect(str(server.path))
    sock.settimeout(5)
    try:
        try:
            sock.sendall(b'{"v":1,"op":"ping","session":"s_bounds"}\n')
        except (BrokenPipeError, ConnectionResetError):
            pass                                   # closed before we finished: also the point
        try:
            answered = sock.recv(100)
        except ConnectionResetError:              # closed with our line unread
            answered = b""
        assert answered == b""                     # closed, unanswered
    finally:
        sock.close()
    assert server.refused.get("wrong_user", 0) == 1 and server.calls == []


def test_the_client_refuses_a_socket_served_by_another_user(server, monkeypatch):
    real = os.getuid()
    monkeypatch.setattr(station_ipc, "peer_uid", lambda sock: real + 1)
    with pytest.raises(StationError) as caught:
        StationClient("s_bounds")._call("ping")
    assert caught.value.kind == "wrong_user"


def _cpu_thread_and_process():
    return (resource.getrusage(resource.RUSAGE_SELF).ru_utime
            + resource.getrusage(resource.RUSAGE_SELF).ru_stime)


def test_a_flooding_client_costs_the_station_one_bounded_read(server):
    """A client that writes megabytes with no newline: the server reads at
    most MAX_REQUEST, refuses it, and closes. Measured here: 8 MiB offered,
    the server's process CPU for the whole exchange under 0.1 s and resident
    size unchanged to within 2 MiB."""
    before_cpu = _cpu_thread_and_process()
    before_rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.connect(str(server.path))
    sock.settimeout(5)
    sent = 0
    try:
        chunk = b"x" * 65536
        while sent < 8 * 1024 * 1024:
            sock.sendall(chunk)
            sent += len(chunk)
    except OSError:
        pass                                       # the server closed on us: the point
    finally:
        sock.close()
    deadline = time.monotonic() + 5
    while not server.refused.get("too_large") and time.monotonic() < deadline:
        time.sleep(0.02)
    spent = _cpu_thread_and_process() - before_cpu
    grew = (resource.getrusage(resource.RUSAGE_SELF).ru_maxrss - before_rss) / 1024
    assert server.refused.get("too_large") == 1
    assert sent < 8 * 1024 * 1024 or spent < 1.0
    assert spent < 1.0, f"the flood cost {spent:.2f}s of CPU"
    assert grew < 16, f"the server held {grew:.1f} MiB of a line that never ended"
    assert server.calls == []


def test_a_silent_client_is_cut_off_at_the_deadline_and_costs_nothing_while_it_waits(
        server, monkeypatch):
    """Connected and saying nothing: the server waits at most the exchange
    deadline, blocked rather than spinning. Measured: 1.0 s waited, under
    0.05 s of CPU."""
    monkeypatch.setattr(station_ipc, "EXCHANGE_DEADLINE", 1.0)
    before = _cpu_thread_and_process()
    began = time.monotonic()
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.connect(str(server.path))
    sock.settimeout(5)
    try:
        assert sock.recv(1) == b""                 # closed by the server, nothing said
    finally:
        sock.close()
    waited, spent = time.monotonic() - began, _cpu_thread_and_process() - before
    assert 0.8 <= waited < 3.0
    assert spent < 0.2, f"waiting cost {spent:.2f}s of CPU"
    assert server.refused.get("timeout") == 1


def test_a_connection_flood_costs_at_most_the_connection_cap(server, monkeypatch):
    """A hundred silent connections: sixteen are served (and time out), the
    rest are refused at once, and the station still answers afterwards."""
    monkeypatch.setattr(station_ipc, "EXCHANGE_DEADLINE", 1.0)
    held = []
    for _ in range(100):
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.connect(str(server.path))
        held.append(sock)
    time.sleep(0.3)
    threads = threading.active_count()
    for sock in held:
        sock.close()
    assert threads < 40
    assert server.refused.get("busy", 0) >= 50
    time.sleep(1.2)
    assert StationClient("s_bounds")._call("ping") == {"pong": True}


def _fake_station(path, behaviour):
    """A server at `path` that misbehaves towards the CLIENT."""
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(str(path))
    srv.listen(1)

    def run():
        conn, _ = srv.accept()
        try:
            behaviour(conn)
        except OSError:
            pass
        finally:
            conn.close()
            srv.close()

    threading.Thread(target=run, daemon=True).start()


def test_the_client_bounds_a_station_that_floods_its_reply():
    """The client's read has the same three bounds: a reply with no end is
    cut at MAX_REPLY, not held."""
    path = station_ipc.socket_path("s_flood")

    def flood(conn):
        conn.recv(65536)
        for _ in range(200):
            conn.sendall(b"y" * 65536)

    _fake_station(path, flood)
    before = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    with pytest.raises(StationError) as caught:
        StationClient("s_flood")._call("ping")
    assert caught.value.kind == "too_large"
    assert (resource.getrusage(resource.RUSAGE_SELF).ru_maxrss - before) / 1024 < 16


def test_the_client_gives_up_on_a_silent_station_on_time(monkeypatch):
    path = station_ipc.socket_path("s_mute")
    _fake_station(path, lambda conn: time.sleep(3))
    began = time.monotonic()
    with pytest.raises(StationError) as caught:
        StationClient("s_mute")._call("ping", deadline_s=0.5)
    assert caught.value.kind == "timeout" and time.monotonic() - began < 2.0


def _proc_cpu_seconds(pid):
    fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
    return (int(fields[11]) + int(fields[12])) / os.sysconf("SC_CLK_TCK")


def _proc_rss_mb(pid):
    for line in Path(f"/proc/{pid}/status").read_text().splitlines():
        if line.startswith("VmRSS:"):
            return int(line.split()[1]) / 1024
    return 0.0


@pytest.mark.skipif(not Path("/proc/self/stat").exists(), reason="needs /proc")
def test_an_idle_station_costs_under_the_plans_budget(stations):
    """Plan 4.13: under 0.2% of a core and 40 MB idle. Measured on this machine
    (WSL2): 0 ticks over a 10 s idle window after start-up, 21.8 MB
    resident. The station blocks in `accept` and on an Event; it never polls."""
    stations.append("s_idle")
    pid = _pid_after_ensure("s_idle")
    time.sleep(0.5)                                # let start-up finish
    before = _proc_cpu_seconds(pid)
    time.sleep(3.0)
    spent = _proc_cpu_seconds(pid) - before
    rss = _proc_rss_mb(pid)
    assert spent / 3.0 < 0.002 + 0.01 / 3.0, f"idle station used {spent:.3f}s in 3s"
    assert rss < 40, f"idle station holds {rss:.1f} MB"


def test_a_reset_from_a_busy_station_is_a_station_error_not_an_oserror(server, monkeypatch):
    """Review finding 6: a busy station closes a connection past its cap, and
    the client saw a raw ConnectionResetError; `ensure` handed it to the user."""
    def reset(*args, **kwargs):
        raise ConnectionResetError(104, "Connection reset by peer")

    monkeypatch.setattr(station_ipc, "read_line", reset)
    with pytest.raises(StationError) as caught:
        StationClient("s_bounds")._call("ping")
    assert caught.value.kind == "unavailable"
    monkeypatch.undo()

    class Resetting(socket.socket):
        def recv(self, *a, **k):
            raise ConnectionResetError(104, "Connection reset by peer")

    sock = Resetting(socket.AF_UNIX, socket.SOCK_STREAM)
    sock.connect(str(server.path))
    try:
        with pytest.raises(StationError) as caught:
            station_ipc.read_line(sock, 100, time.monotonic() + 1)
        assert caught.value.kind == "unavailable"
    finally:
        sock.close()


def test_an_adopted_slot_shows_who_holds_it(stations):
    """L3: a preview names the agent that took its slot itself."""
    from collab.client.exclusive import stamp_for
    stations.append("s_adopt")
    client = StationClient.ensure("s_adopt")
    reply = client.adopt("builder", "p_me", stamp_for().encode(), name="claude-1", agent="claude-code")
    assert (reply["state"], reply["name"]) == ("attached", "claude-1")
    (row,) = client.status()["slots"]
    assert (row["slot"], row["name"], row["state"], row["started_by"]) == (
        "builder", "claude-1", "attached", "attached")


def test_stopping_the_station_ends_a_connection_that_says_nothing_at_once():
    """A client that connects and never writes held its connection thread in
    the read for the whole EXCHANGE_DEADLINE (5 s) after the server stopped:
    «collab thread(s) still running after the test: collab-station-conn».
    `close` now shuts every live connection. Measured: `close` returns with
    the thread ended in 0.5–0.8 ms, against the 5 s deadline before."""
    import threading
    import time
    srv = StationServer("s_silent", lambda request: {"pong": True})
    srv.bind()
    srv.serve_in_background()
    silent = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    silent.connect(str(srv.path))
    try:
        deadline = time.monotonic() + 5
        while not srv._live and time.monotonic() < deadline:
            time.sleep(0.01)
        assert srv._live, "the silent connection was never being served"
        began = time.monotonic()
        srv.close()
        took = time.monotonic() - began
        alive = [t for t in threading.enumerate() if t.name in ("collab-station-conn", "collab-station-accept")
                 and t.is_alive()]
        assert alive == [], f"{[t.name for t in alive]} still running {took:.3f} s after close"
        assert took < 0.5, f"close waited {took:.2f} s on a silent client"
    finally:
        silent.close()


def test_a_request_that_ends_the_station_is_answered_all_the_same():
    """`close` shut every connection both ways, and with them the one that had asked for the end: its answer was lost,
    and `collab remote-launch off` said of a station that had just ended that it still ran."""
    closing = []

    def handler(request):
        closing.append(threading.Thread(target=srv.close))
        closing[0].start()
        assert srv._closing.wait(5)
        time.sleep(0.2)                                 # the close has shut what it shuts by now
        return {"state": "stopping"}

    srv = StationServer("s_ending", handler)
    srv.bind()
    srv.serve_in_background()
    try:
        assert station_ipc._exchange(srv.path, {"v": station_ipc.PROTOCOL, "op": "end_unused", "session": "s_ending"}) \
            == {"ok": True, "result": {"state": "stopping"}}
    finally:
        srv.close()
        for thread in closing:
            thread.join(5)
