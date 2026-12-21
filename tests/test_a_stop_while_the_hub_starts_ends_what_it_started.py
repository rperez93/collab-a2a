"""F11: a stop that lands while the hub starts ends the tunnel it started.

From the moment the hub holds the lock and the port, a SIGTERM is recorded
as a stop (`_stopped_while_starting`) – but it then exited at once, and the
tunnel the supervisor had started, in a session of its own, ran on with
nobody to stop it: an ngrok agent holding the session's domain, found only by
the next start failing on «endpoint already online». Two windows: DURING
`supervisor.start()` (the child exists, the supervisor does not yet name it)
and AFTER it, before the serving `try` takes over.

Run as a real hub process. The supervisor is a stand-in whose child is a
sleeping python in its own session, exactly as `start_new_session=True`
starts ngrok; the test signals only the hub it started and reads the child's
fate from /proc.
"""
from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from collab.server.session import HubConfig, create_session


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    monkeypatch.setenv("COLLAB_HOME", str(tmp_path / ".collab"))
    monkeypatch.setenv("COLLAB_PEERS_DIR", str(tmp_path / "peers"))
    from collab.server.tunnel import free_port
    made = create_session("alice", free_port())
    made.save()
    return made


#: The stand-in supervisor. `when` decides where the hub is held for the
#: signal: inside `start()`, with the child not yet handed over, or after it,
#: in `save_at_start`, with the child named by `own_pid()`.
STAND_IN = """
import os, subprocess, sys, time
import collab.hub_main as h
import collab.proxy_host
collab.proxy_host.use_proxy = lambda *a, **k: False
CHILD, WHEN = {child!r}, {when!r}

class StandIn:
    shared = False
    public_url = ""
    last_error = ""

    def __init__(self, *a, **k):
        self.child = None

    def start(self):
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"],
                                 start_new_session=True)
        open(CHILD + ".tmp", "w").write(str(child.pid))
        os.replace(CHILD + ".tmp", CHILD)
        if WHEN == "during":
            time.sleep(60)
        self.child = child
        return ""

    def own_pid(self):
        return self.child.pid if self.child else 0

    def stop(self):
        if self.child and self.child.poll() is None:
            self.child.terminate()
            self.child.wait(5)

h.TunnelSupervisor = StandIn
if WHEN == "after":
    held = h.save_at_start
    def save_at_start(cfg):
        held(cfg)
        open(CHILD + ".held", "w").write("1")
        time.sleep(60)
    h.save_at_start = save_at_start
"""


def _gone(pid: int) -> bool:
    try:
        state = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
    except OSError:
        return True
    return state == "Z"


@pytest.mark.parametrize("when", ["during", "after"])
def test_a_signal_while_the_hub_starts_ends_the_tunnel_it_started(cfg, tmp_path, when):
    child_file = str(tmp_path / "child.pid")
    program = (STAND_IN.format(child=child_file, when=when)
               + f"\nsys.argv = ['hub_main', {cfg.session_id!r}]\nsys.exit(h.main())\n")
    env = {**os.environ, "COLLAB_HOME": cfg.home}
    env.pop("COLLAB_NO_TUNNEL", None)
    hub = subprocess.Popen([sys.executable, "-c", program], env=env,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    child = 0
    try:
        ready = Path(child_file + (".held" if when == "after" else ""))
        deadline = time.monotonic() + 20
        while not ready.exists():
            assert hub.poll() is None, "the stand-in hub exited before the window"
            assert time.monotonic() < deadline, "the hub never reached the window"
            time.sleep(0.05)
        child = int(Path(child_file).read_text())
        assert not _gone(child)
        hub.send_signal(signal.SIGTERM)
        assert hub.wait(timeout=20) == 0
        deadline = time.monotonic() + 10
        while not _gone(child) and time.monotonic() < deadline:
            time.sleep(0.05)
        assert _gone(child), f"the tunnel stand-in outlived a hub stopped {when} its start"
        record = HubConfig.load(cfg.session_id, cfg.home)
        assert record.stopped and record.stopped["why"] == "signal"
        assert record.tunnel_pid == child, "the child was never recorded"
    finally:
        if hub.poll() is None:
            hub.kill()
            hub.wait()
        if child and not _gone(child):
            # Only the pid this test's stand-in hub reported, still a sleeper.
            with open(f"/proc/{child}/cmdline", "rb") as f:
                if b"time.sleep(120)" in f.read():
                    os.kill(child, signal.SIGKILL)


#: Holds a REAL hub, attached to a REAL shared proxy, in the window after
#: `supervisor.start()` and before the serving `try`.
HELD_ON_THE_PROXY = """
import sys, time
import collab.hub_main as h
held = h.save_at_start
def save_at_start(cfg):
    held(cfg)
    open({held!r}, "w").write("1")
    time.sleep(60)
h.save_at_start = save_at_start
sys.argv = ['hub_main', {session!r}]
sys.exit(h.main())
"""


def _is_the_proxy(pid: int) -> bool:
    try:
        return b"collab.proxy_main" in Path(f"/proc/{pid}/cmdline").read_bytes()
    except OSError:
        return False


def test_a_stop_while_the_hub_starts_leaves_the_shared_proxy_to_the_other_sessions(
        cfg, tmp_path, monkeypatch):
    """Review round 6, R6-1 – a regression of the F11 fix itself.

    The shared proxy is started by whichever hub finds none running, with
    `start_new_session=True`: that hub's direct child, leading its own session
    – precisely what the start-window stop collected and ended. Every other
    session on the machine then lost its public route, and the proxy's pid was
    written into this session's record as «its» tunnel, for `collab kill` to
    end later. The existing cases force `use_proxy` off, so they never met the
    default mode. This one runs the real hub and the real `proxy_main`, with
    no ngrok to be found, and signals only the hub it started.
    """
    import shutil
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for tool in ("git", "openssl", "ps", "uname", "env"):
        if found := shutil.which(tool):
            (bin_dir / tool).symlink_to(found)
    env = {**os.environ, "COLLAB_HOME": cfg.home, "PATH": str(bin_dir),
           "COLLAB_PEERS_DIR": str(tmp_path / "peers"),
           "COLLAB_STATE_DIR": str(tmp_path / "state"),
           "COLLAB_CONFIG": str(tmp_path / "config.json"),
           "HOME": str(tmp_path), "XDG_CONFIG_HOME": str(tmp_path / "xdg")}
    for name in ("COLLAB_NO_TUNNEL", "NGROK_AUTHTOKEN"):
        env.pop(name, None)
    for name in ("COLLAB_STATE_DIR", "COLLAB_CONFIG", "HOME", "XDG_CONFIG_HOME"):
        monkeypatch.setenv(name, env[name])
    from collab import proxy
    from collab.proxy_host import SharedProxy, use_proxy
    assert use_proxy(cfg.tunnel_mode, ""), "the proxy is no longer the default: this case tests nothing"

    held = tmp_path / "held"
    program = HELD_ON_THE_PROXY.format(held=str(held), session=cfg.session_id)
    log = open(tmp_path / "hub.err", "w")
    hub = subprocess.Popen([sys.executable, "-c", program], env=env, stdout=log, stderr=log)
    proxy_pid = 0
    try:
        deadline = time.monotonic() + 40
        while not held.exists():
            assert hub.poll() is None, (tmp_path / "hub.err").read_text()[-2000:]
            assert time.monotonic() < deadline, "the hub never reached the window"
            time.sleep(0.05)
        state = proxy.ProxyState.load()
        proxy_pid = state.pid
        assert SharedProxy._alive(state), "the hub did not start a shared proxy"
        fields = Path(f"/proc/{proxy_pid}/stat").read_text().rsplit(")", 1)[1].split()
        # The shape the fault needs: this hub's child, leading its own session.
        assert int(fields[1]) == hub.pid and int(fields[3]) == proxy_pid

        hub.send_signal(signal.SIGTERM)
        assert hub.wait(timeout=20) == 0
        time.sleep(1.0)          # the proxy took under 0.1 s to die when it was signalled
        assert SharedProxy._alive(state), \
            "a hub stopped while starting ended the proxy every session on the machine shares"
        record = HubConfig.load(cfg.session_id, cfg.home)
        assert record.stopped and record.stopped["why"] == "signal"
        assert record.tunnel_pid != proxy_pid, \
            "the shared proxy was recorded as this session's own tunnel"
    finally:
        log.close()
        if hub.poll() is None:
            hub.kill()
            hub.wait()
        # Only the pid the proxy's own state file named, and only while it is
        # still that program.
        if proxy_pid and _is_the_proxy(proxy_pid):
            os.kill(proxy_pid, signal.SIGTERM)
            deadline = time.monotonic() + 5
            while _is_the_proxy(proxy_pid) and not _gone(proxy_pid) and time.monotonic() < deadline:
                time.sleep(0.05)


def test_a_machine_without_proc_still_ends_the_child_its_supervisor_names(cfg, monkeypatch):
    """R6-14: where /proc cannot be listed (macOS) the listing raised, the
    caller suppressed it, and everything after went with it – the child the
    supervisor NAMES was not signalled and `supervisor.stop()` never ran."""
    import collab.hub_main as h
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"],
                             start_new_session=True)
    stopped = []

    class Supervisor:
        shared = False

        def own_pid(self):
            return child.pid

        def stop(self):
            stopped.append(True)

    real = os.listdir

    def listdir(path="."):
        if str(path) == "/proc":
            raise FileNotFoundError(path)
        return real(path)

    monkeypatch.setattr(h.os, "listdir", listdir)
    monkeypatch.setitem(h._STARTING, "supervisor", Supervisor())
    try:
        h._end_what_was_started(cfg)
        # Reaped by the function itself (`os.waitpid`), so the handle held
        # here no longer learns the status; /proc says it is gone.
        assert _gone(child.pid)
        assert stopped == [True]
        assert cfg.tunnel_pid == child.pid
    finally:
        if child.poll() is None:
            child.kill()
            child.wait()
