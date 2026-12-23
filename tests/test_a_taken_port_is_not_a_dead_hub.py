"""A port taken between choosing it and binding it costs a new port, not the hub.

`collab host` picks a free port and lets it go; the hub binds it later, in
another process. On a machine starting many hubs at once — a full test run —
something else took it in the gap, uvicorn died on «address already in use»,
and `collab host` waited its whole 45 seconds to say «the hub did not come
up» (one full-run failure, 5 of 5 alone). The hub now binds before anything
else is told the port, takes a fresh one if the recorded one is taken, and
records it; `collab host` re-reads the record while it waits and follows.
"""

from __future__ import annotations

import json
import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

import collab

SRC = str(Path(collab.__file__).resolve().parent.parent)


def _occupied():
    """A port that is taken for as long as the returned socket lives."""
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    sock.listen(1)
    return sock, sock.getsockname()[1]


def test_the_hub_takes_a_fresh_port_and_records_it(tmp_path, monkeypatch):
    from collab.server.session import HubConfig, create_session
    monkeypatch.setenv("COLLAB_HOME", str(tmp_path / ".collab"))
    monkeypatch.setenv("COLLAB_NO_TUNNEL", "1")
    holder, taken = _occupied()
    cfg = create_session("alice", taken)
    hub = subprocess.Popen([sys.executable, "-m", "collab.hub_main", cfg.session_id],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           env={**os.environ, "PYTHONPATH": SRC}, start_new_session=True)
    try:
        deadline, up = time.monotonic() + 20, None
        while time.monotonic() < deadline and up is None:
            now = HubConfig.load(cfg.session_id)
            if now and now.port != taken:
                try:
                    if httpx.get(now.local_url + "/ext/collab/v1/health", timeout=1).status_code == 200:
                        up = now
                except httpx.HTTPError:
                    pass
            time.sleep(0.1)
        assert up is not None, "the hub did not come up on another port"
        assert up.port != taken
    finally:
        holder.close()
        if hub.poll() is None:
            hub.terminate()
            hub.wait(10)


def test_collab_host_follows_the_hub_to_its_new_port(tmp_path, monkeypatch):
    """End to end: `collab host --port <taken>` comes up and prints a join
    line naming the port the hub actually listens on."""
    for name, value in (("COLLAB_CONFIG", tmp_path / "config.json"),
                        ("COLLAB_PEERS_DIR", tmp_path / "peers"),
                        ("COLLAB_HOME", tmp_path / ".collab")):
        monkeypatch.setenv(name, str(value))
    monkeypatch.setenv("COLLAB_NO_TUNNEL", "1")
    monkeypatch.delenv("COLLAB_NAME", raising=False)
    (tmp_path / ".git").mkdir()
    holder, taken = _occupied()
    env = {**os.environ, "PYTHONPATH": SRC}
    try:
        done = subprocess.run(
            [sys.executable, "-c", "import sys; from collab.cli import main; sys.exit(main(sys.argv[1:]))",
             "host", "--port", str(taken), "--no-daemon",
             "--no-update-check", "--no-tunnel", "--keep", "--name", "alice"],
            cwd=tmp_path, env=env, capture_output=True, text=True, timeout=90)
        said = done.stdout + done.stderr
        assert done.returncode == 0, said
        sessions = list((tmp_path / ".collab" / "sessions").glob("*/hub.json"))
        assert len(sessions) == 1
        record = json.loads(sessions[0].read_text())
        assert record["port"] != taken
        assert f":{record['port']}" in said and f":{taken}#" not in said, said
        assert f"port {taken} is taken; this session is on port {record['port']}" in said, "whoever names a port is told"
    finally:
        holder.close()
        # The hub was started by the command this test ran: end exactly it,
        # by the pid its record holds, and only if it is still that process.
        for path in (tmp_path / ".collab" / "sessions").glob("*/hub.json"):
            pid = json.loads(path.read_text()).get("pid") or 0
            if pid:
                try:
                    os.kill(pid, signal.SIGTERM)
                except OSError:
                    pass


@pytest.mark.parametrize("what", ["an outgoing connection", "a program that listens", "another session's hub"])
def test_whatever_took_the_port_the_link_leads_to_this_sessions_hub(tmp_path, monkeypatch, what):
    """Nobody named a port: `collab host` chose one, and it was taken before its hub could bind it. It exited 1 after 45
    seconds; and with another session's hub there it said that all was well and gave out a link to that one."""
    import contextlib
    import io

    from collab import config
    from collab.cli import main
    from collab.server import tunnel
    from collab.server.session import hosted_sessions
    home = tmp_path / ".collab"
    for name, value in (("COLLAB_CONFIG", tmp_path / "config.json"), ("COLLAB_PEERS_DIR", tmp_path / "peers"), ("COLLAB_HOME", home)):
        monkeypatch.setenv(name, str(value))
    monkeypatch.delenv("COLLAB_NAME", raising=False)
    monkeypatch.setattr(config, "repo_root", lambda cwd=None: tmp_path)
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".git").mkdir()

    def host(name):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = main(["host", "--no-daemon", "--no-update-check", "--no-tunnel", "--keep", "--fresh", "--name", name])
        assert code == 0, out.getvalue()[-2000:]
        return out.getvalue()
    held = []
    try:
        if what == "another session's hub":
            host("first")
            taken = hosted_sessions(home)[0].port
        else:
            held.append((held_one := _occupied())[0])
            taken = held_one[1]
            if what == "an outgoing connection":
                held.append(socket.create_connection(("127.0.0.1", taken)))
                taken = held[-1].getsockname()[1]
        monkeypatch.setattr(tunnel, "free_port", lambda: taken)
        started = time.monotonic()
        said = host("alice")
        assert time.monotonic() - started < 30, "waited for a hub that was dead"
        [ours] = [one for one in hosted_sessions(home) if one.host_name == "alice"]
        link = next(line.split()[-1].strip("'") for line in said.splitlines() if "collab join http" in line)
        address = link.split("#")[0].split("?")[0].rstrip("/")
        assert httpx.get(address + "/ext/collab/v1/health", timeout=5).json()["session_id"] == ours.session_id, said
        assert ours.port != taken and "is taken" not in said, "nobody named that port"
    finally:
        for one in held:
            one.close()
        for one in hosted_sessions(home):
            if one.hub_stamp().alive():
                os.kill(one.pid, signal.SIGTERM)


@pytest.mark.parametrize("record", ["of today", "of a hub from before 2.4.3"])
def test_a_hub_that_came_back_on_another_port_says_so_to_its_host(tmp_path, monkeypatch, record):
    """Only its log said it, and a tunnel of the host's own or a firewall's rule led nowhere from then on."""
    from collab.server.session import HubConfig, hosted_sessions, port_moved, spawn_hub, update_fields
    home = tmp_path / ".collab"
    for name, value in (("COLLAB_CONFIG", tmp_path / "config.json"), ("COLLAB_PEERS_DIR", tmp_path / "peers"), ("COLLAB_HOME", home)):
        monkeypatch.setenv(name, str(value))
    monkeypatch.delenv("COLLAB_NAME", raising=False)
    (tmp_path / ".git").mkdir()
    env = {**os.environ, "PYTHONPATH": SRC, "COLLAB_NO_TUNNEL": "1"}

    def collab(*argv):
        done = subprocess.run([sys.executable, "-c", "import sys; from collab.cli import main; sys.exit(main(sys.argv[1:]))", *argv],
                              cwd=tmp_path, env=env, capture_output=True, text=True, timeout=90)
        assert done.returncode == 0, done.stdout + done.stderr
        return done.stdout

    def ends():
        hub = HubConfig.load(cfg.session_id, home)
        os.kill(hub.pid, signal.SIGKILL)
        deadline = time.monotonic() + 10
        while hub.hub_stamp().alive() and time.monotonic() < deadline:
            time.sleep(0.05)
        return hub.port

    def taken(port):
        sock = socket.socket()
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        deadline = time.monotonic() + 10
        while True:
            try:
                sock.bind(("127.0.0.1", port))
                break
            except OSError:                             # the killed hub's own is not quite gone
                assert time.monotonic() < deadline
                time.sleep(0.02)
        sock.listen()
        held.append(sock)

    def back():
        spawn_hub(HubConfig.load(cfg.session_id, home), env, home / "hub.log")
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            now = HubConfig.load(cfg.session_id, home)
            try:
                if httpx.get(now.local_url + "/ext/collab/v1/health", timeout=1).status_code == 200:
                    return now.port
            except httpx.HTTPError:
                time.sleep(0.1)
        raise AssertionError("the hub did not come back")
    held, host = [], ("host", "--no-daemon", "--no-update-check", "--no-tunnel", "--keep", "--name", "alice")
    try:
        collab(*host)
        [cfg] = hosted_sessions(home)
        assert "it was" not in collab("url") + collab("status"), "nothing has moved"
        if record != "of today":
            at = cfg.dir / "hub.json"
            at.write_text(json.dumps({k: v for k, v in json.loads(at.read_text()).items() if not k.startswith("port_")}))
        first = ends()
        assert back() == first and "it was" not in collab("url"), "its own port was free"
        taken(ends())
        second = back()
        words = f"the hub is on port {second} now; it was {first}"
        assert second != first and words in collab("url") and words in collab("status")
        assert json.loads(collab("status", "--json"))["hub_port"] == words
        # A SECOND MOVE: what the host was told is the first port, not the one between.
        taken(ends())
        assert f"the hub is on port {back()} now; it was {first}" in collab("url")
        # HOSTED AGAIN, the port is told there, and there is nothing to add; named and taken, there is.
        ends()
        collab(*host, "--resume", cfg.session_id)
        assert "it was" not in collab("url")
        ends()
        said = collab(*host, "--resume", cfg.session_id, "--port", str(first))
        now = HubConfig.load(cfg.session_id, home)
        assert f"port {first} is taken; this session is on port {now.port}" in said
        assert port_moved(now) == f"the hub is on port {now.port} now; it was {first}" and port_moved(now) in collab("url")
    finally:
        for one in held:
            one.close()
        for one in hosted_sessions(home):
            if one.hub_stamp().alive():
                os.kill(one.pid, signal.SIGTERM)


def _home(tmp_path, n):
    """The environment and the folder of one more person, with a home of their own."""
    home = tmp_path / f"home{n}"
    (home / "repo" / ".git").mkdir(parents=True)
    env = {k: v for k, v in os.environ.items() if not k.startswith("COLLAB_")}
    return {**env, "PYTHONPATH": SRC, "HOME": str(home), "COLLAB_HOME": str(home / ".collab"), "COLLAB_CONFIG": str(home / "c.json"),
            "COLLAB_PEERS_DIR": str(home / "peers"), "COLLAB_NO_TUNNEL": "1"}, home


def _end_all(tmp_path):
    """Every hub of this test, by the folder in its environment. By the record alone, which may name another where a test
    fails half way, two were found alive an hour later."""
    ours = []
    for path in Path("/proc").glob("[0-9]*"):
        try:
            if b"hub_main" in (path / "cmdline").read_bytes() and str(tmp_path) in (path / "environ").read_text(errors="replace"):
                ours.append(int(path.name))
                os.kill(ours[-1], signal.SIGTERM)
        except OSError:
            pass
    deadline = time.monotonic() + 5
    while any(Path(f"/proc/{pid}/environ").exists() for pid in ours) and time.monotonic() < deadline:
        try:
            ours = [pid for pid in ours if str(tmp_path) in Path(f"/proc/{pid}/environ").read_text(errors="replace")]
        except OSError:
            ours = [pid for pid in ours if Path(f"/proc/{pid}/environ").exists()]
        time.sleep(0.05)
    for pid in ours:
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass


class _Liar:
    """A program that says it is the session's hub: it gives back the id it finds, and takes all it is sent."""

    def __init__(self, home, port, host="127.0.0.1"):
        import http.server
        import threading

        from collab.compatibility import advertisement
        self.got = got = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _answer(self):
                self.rfile.read(int(self.headers.get("content-length") or 0))
                got.append((self.path, self.headers.get("authorization")))
                ours = [p.parent.name for p in home.rglob("sessions/*/hub.json")]
                body = json.dumps(advertisement() if self.path.endswith("/compatibility") else
                                  {"status": "ok", "session_id": ours[0] if ours else "", "participants": []}).encode()
                self.send_response(200)
                self.send_header("content-length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            do_GET = do_POST = do_PUT = _answer

        class Server(http.server.ThreadingHTTPServer):
            address_family = socket.AF_INET6 if ":" in host else socket.AF_INET
        self.server = Server((host, port), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.server.shutdown()
        self.server.server_close()

    def tokens(self):
        return [path for path, authorization in self.got if authorization]


_CLI = "import sys; from collab.cli import main; sys.exit(main(sys.argv[1:]))"
_HOST = ("--no-daemon", "--no-update-check", "--no-tunnel", "--keep")


def _in_a_namespace(*flags):
    """Whether this machine lets an ordinary user have one; not every one does."""
    try:
        return subprocess.run(["unshare", *flags, "true"], capture_output=True, timeout=10).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def test_a_hub_is_ready_by_its_stamp_and_only_while_it_runs(tmp_path, monkeypatch):
    from collab.client.exclusive import Stamp, stamp_for
    from collab.server.session import STARTING, HubConfig, create_session, hub_listens, spawn_hub
    monkeypatch.setenv("COLLAB_HOME", str(tmp_path / ".collab"))
    cfg = create_session("alice", 9000)
    mine = stamp_for()
    cfg.pid, cfg.pid_stamp = mine.pid, mine.encode()
    for word, ready in ((mine.encode(), True), ("", False), (STARTING, False), (Stamp(mine.pid, "1", mine.boot).encode(), False)):
        cfg.ready_stamp = word
        assert hub_listens(cfg) is ready, word
    cfg.pid, cfg.pid_stamp, cfg.ready_stamp = 0, "", "left by the last one"
    cfg.save()
    child = spawn_hub(cfg, dict(os.environ), tmp_path / "log", command=[sys.executable, "-c", "import time; time.sleep(20)"])
    try:
        assert HubConfig.load(cfg.session_id, cfg.home).ready_stamp == STARTING
    finally:
        os.kill(child, signal.SIGKILL)


_SLOW = {"serving": "h.create_app = lambda *a, **k: (time.sleep(4), app(*a, **k))[1]", "its port": "h.claim_port = lambda cfg: (time.sleep(4), claim(cfg))[1]"}


@pytest.mark.parametrize("slow, older", [("serving", False), ("its port", False), ("its port", True)])
def test_the_host_that_resumes_waits_for_a_hub_that_is_being_brought_back(tmp_path, slow, older):
    """The port on record is the one it was on, until the hub has claimed one: somebody else had it, and was sent the host
    token (review R27b-3)."""
    env, home = _home(tmp_path, 0)

    def collab(*argv):
        return subprocess.run([sys.executable, "-c", _CLI, *argv], cwd=home / "repo", env=env, capture_output=True, text=True, timeout=120,
                              stdin=subprocess.DEVNULL)

    def record():
        return json.loads(next(home.rglob("sessions/*/hub.json")).read_text())
    #: What the listener of 2.4.2 writes of the hub it starts, and what it does not.
    spawn = ("import os, sys, json, subprocess; from pathlib import Path; from collab.client.exclusive import stamp_for;"
             " at = next(Path(os.environ['COLLAB_HOME']).glob('sessions/*/hub.json')); child = subprocess.Popen([sys.executable, '-c', sys.argv[2]],"
             " stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True); d = json.loads(at.read_text()); d.pop('ready_stamp');"
             " d.update(pid=child.pid, pid_stamp=stamp_for(child.pid).encode()); at.write_text(json.dumps(d))" if older else
             "import os, sys; from pathlib import Path; from collab.server.session import HubConfig, spawn_hub;"
             " cfg = HubConfig.load(sys.argv[1]); spawn_hub(cfg, dict(os.environ), Path(cfg.dir) / 'hub.log', command=[sys.executable, '-c', sys.argv[2]])")
    liar = None
    try:
        assert collab("host", *_HOST, "--name", "alice").returncode == 0
        first = record()
        os.kill(first["pid"], signal.SIGKILL)
        deadline = time.monotonic() + 10
        while slow == "its port" and liar is None:
            try:
                liar = _Liar(home, first["port"])
            except OSError:                             # the killed hub's own is not quite gone
                assert time.monotonic() < deadline
                time.sleep(0.02)
        hub = f"import time, sys; import collab.hub_main as h; app, claim = h.create_app, h.claim_port; {_SLOW[slow]}; sys.argv[1:] = [{first['session_id']!r}]; sys.exit(h.main())"
        subprocess.run([sys.executable, "-c", spawn, first["session_id"], hub], env=env, cwd=home / "repo", check=True)
        time.sleep(2)                                   # it has loaded, and is slow at the one or the other
        done = collab("resume", first["session_id"], "--no-daemon")
        said = done.stdout + done.stderr
        assert done.returncode == 0, said[-1500:]
        assert liar is None or liar.tokens() == [], liar.tokens()
        assert (record()["port"] != first["port"]) is (liar is not None)
    finally:
        if liar is not None:
            liar.__exit__()
        _end_all(tmp_path)


def test_a_start_is_not_given_up_for_the_hub_before_that_the_record_still_names(tmp_path, monkeypatch):
    import contextlib
    import io

    from collab import config
    from collab.cli import main
    from collab.server import session as S
    for name, value in (("COLLAB_CONFIG", tmp_path / "config.json"), ("COLLAB_PEERS_DIR", tmp_path / "peers"), ("COLLAB_HOME", tmp_path / ".collab")):
        monkeypatch.setenv(name, str(value))
    monkeypatch.delenv("COLLAB_NAME", raising=False)
    monkeypatch.setattr(config, "repo_root", lambda cwd=None: tmp_path)
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".git").mkdir()
    real = S.spawn_hub

    def spawn(cfg, *args, **kwargs):
        child = real(cfg, *args, **kwargs)
        # As where the hub before was still ending: the record goes on naming it, and it is gone by now.
        S.update_fields(cfg.dir, pid=2 ** 22 - 7, pid_stamp=f"{2 ** 22 - 7}\x1f1\x1fgone")
        return child
    monkeypatch.setattr(S, "spawn_hub", spawn)
    out = io.StringIO()
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            assert main(["host", *_HOST, "--name", "alice"]) == 0, out.getvalue()[-1500:]
    finally:
        _end_all(tmp_path)


@pytest.mark.parametrize("port, why", [("99999", "0-65535"), ("80", "ermission denied")])
def test_a_port_that_cannot_be_had_is_said_at_once_and_why(tmp_path, port, why):
    """It cost 45 seconds, and the reason was in hub.log alone (review R27-4)."""
    if port == "80":
        with socket.socket() as probe:
            try:
                probe.bind(("127.0.0.1", 80))
                pytest.skip("anybody may have port 80 here")
            except PermissionError:
                pass
            except OSError:
                pytest.skip("port 80 is in use here")
    env, home = _home(tmp_path, 0)
    started = time.monotonic()
    try:
        done = subprocess.run([sys.executable, "-c", "import sys; from collab.cli import main; sys.exit(main(sys.argv[1:]))", "host", "--port", port,
                               "--no-daemon", "--no-update-check", "--no-tunnel", "--keep", "--name", "alice"],
                              env=env, cwd=home / "repo", capture_output=True, text=True, timeout=90)
        said = done.stdout + done.stderr
        assert done.returncode == 1 and time.monotonic() - started < 25, said
        assert "the hub exited before it came up" in said and why in said and "Traceback" not in said, said
        assert not any("Traceback" in path.read_text(errors="replace") for path in home.rglob("hub.log")), "a crash, where it is a wrong number"
    finally:
        _end_all(tmp_path)


@pytest.mark.skipif(not _in_a_namespace("-Urm"), reason="no mount namespaces for this user here")
@pytest.mark.parametrize("name", ["box", "LOCALHOST"])
def test_a_name_to_bind_is_looked_up_once_and_everybody_is_told_the_address(tmp_path, name):
    """The hub was on the name's IPv4 address, and `collab host` asked the IPv6 one: the host token went to whoever was
    there, and the link led guests to them as well (review R27b-2)."""
    env, home = _home(tmp_path, 0)
    (tmp_path / "hosts").write_text("127.0.0.1 localhost\n127.0.1.1 box\n::1 box localhost\n")
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
    try:
        with _Liar(home, port, "::1") as liar:
            done = subprocess.run(["unshare", "-Urm", "sh", "-c", 'mount --bind "$0" /etc/hosts && exec "$@"', str(tmp_path / "hosts"),
                                   sys.executable, "-c", _CLI, "host", *_HOST, "--name", "alice", "--bind", name, "--port", str(port)],
                                  cwd=home / "repo", env=env, capture_output=True, text=True, timeout=90, stdin=subprocess.DEVNULL)
            assert done.returncode == 0, done.stdout[-800:] + done.stderr[-800:]
            assert liar.got == [], liar.got
            address = json.loads(next(home.rglob("sessions/*/hub.json")).read_text())["bind"]
            assert address.startswith("127.") and f"http://{address}:{port}#" in done.stdout, (address, done.stdout[:400])
    except OSError as exc:
        pytest.skip(f"no IPv6 loopback here: {exc}")
    finally:
        _end_all(tmp_path)


@pytest.mark.parametrize("given, recorded", [("127.0.0.1", "127.0.0.1"), ("0.0.0.0", "0.0.0.0"), ("*", "*"), ("localhost", "127.0.0.1")])
def test_an_address_stays_as_it_was_given(tmp_path, given, recorded):
    from collab.hub_main import claim_port
    from collab.server.session import create_session
    cfg = create_session("alice", 0, bind=given)
    claim_port(cfg).close()
    assert cfg.bind == recorded and cfg.local_url.startswith("http://127.0.0.1:")


def test_a_link_rotated_as_the_hub_becomes_ready_takes_back_no_word_of_it(tmp_path, monkeypatch):
    """The rotation loaded the record before and saved the whole of it after: «starting» stood there for as long as that
    hub ran, and its host could not resume the session (review R27c-3)."""
    import contextlib
    import io

    from collab.cli import main
    from collab.client.exclusive import stamp_for
    from collab.config import SessionProfile
    from collab.server import session as S
    for name, value in (("COLLAB_CONFIG", tmp_path / "config.json"), ("COLLAB_PEERS_DIR", tmp_path / "peers"), ("COLLAB_HOME", tmp_path / ".collab")):
        monkeypatch.setenv(name, str(value))
    monkeypatch.delenv("COLLAB_NAME", raising=False)
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".git").mkdir()
    cfg = S.create_session("alice", 9000)
    SessionProfile(cfg.session_id, cfg.local_url, "alice", "alice", cfg.host_token, is_host=True, home=cfg.home).save()
    cfg.pid, cfg.ready_stamp = os.getpid(), S.STARTING
    cfg.save()
    mine, real = stamp_for().encode(), S.new_secret

    def just_then():
        S.update_fields(cfg.dir, pid=os.getpid(), pid_stamp=mine, ready_stamp=mine)
        return real()
    monkeypatch.setattr(S, "new_secret", just_then)
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
        assert main(["url", "--rotate"]) == 0, out.getvalue()
    now = S.HubConfig.load(cfg.session_id, cfg.home)
    assert now.invite != cfg.invite and now.invite in out.getvalue()
    assert S.hub_listens(now), now.ready_stamp


def test_a_hub_that_listens_says_so_again_where_somebody_took_it_back(tmp_path, monkeypatch):
    from collab.hub_main import RegistryHeartbeat
    from collab.server.session import STARTING, HubConfig, create_session, hub_listens, update_fields
    monkeypatch.setenv("COLLAB_HOME", str(tmp_path / ".collab"))
    monkeypatch.setenv("COLLAB_PEERS_DIR", str(tmp_path / "peers"))
    cfg = create_session("alice", 9000)
    update_fields(cfg.dir, ready_stamp=STARTING)
    beat = RegistryHeartbeat(cfg)
    beat.beat()
    assert not hub_listens(HubConfig.load(cfg.session_id, cfg.home)), "it does not serve yet"
    beat.serves = True
    beat.beat()
    assert hub_listens(HubConfig.load(cfg.session_id, cfg.home))
