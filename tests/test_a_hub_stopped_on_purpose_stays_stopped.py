"""A hub stopped on purpose stays stopped; a hub that crashed is still revived.

The host's daemon revives a gone hub on every feed drop. A graceful stop left
`hub.json` exactly as a crash does, so a hub somebody stopped — `kill <pid>`,
`collab kill`, or the hub stopping itself because the agent that started it
had gone — was started again, and `collab host --resume` straight after met
«already has a running hub». The graceful exit now records why; the daemon
revives only when there is no such record; starting a hub clears it.
"""
from __future__ import annotations

import contextlib
import os
import signal
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

from collab.client import daemon as daemon_mod
from collab.client.exclusive import stamp_for
from collab.server import session as session_mod
from collab.server.session import HubConfig, create_session, stop_session


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    monkeypatch.setenv("COLLAB_HOME", str(tmp_path / ".collab"))
    monkeypatch.setenv("COLLAB_PEERS_DIR", str(tmp_path / "peers"))
    # NOBODY OUTSIDE IS TO REACH THESE HUBS, and nothing here is about a tunnel. Not said, each of them had asked for one.
    monkeypatch.setenv("COLLAB_NO_TUNNEL", "1")
    from collab.server.tunnel import free_port
    made = create_session("alice", free_port())
    made.save()
    return made


def _hub(cfg, script: str = ""):
    """A real hub process for `cfg`, optionally with `script` run before main."""
    program = ("import sys\nimport collab.hub_main as h\n" + script
               + f"\nsys.argv = ['hub_main', {cfg.session_id!r}]\nsys.exit(h.main())\n")
    child = subprocess.Popen([sys.executable, "-c", program],
                             env={**os.environ, "COLLAB_HOME": cfg.home},
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    # SERVING, not merely started: a SIGTERM that lands before uvicorn has
    # installed its handler ends the process by default, with no graceful exit
    # to record anything (`collab kill` writes the record itself first).
    import httpx
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        if child.poll() is not None:
            break
        try:
            if httpx.get(f"http://127.0.0.1:{cfg.port}/ext/collab/v1/health", timeout=1).status_code == 200:
                return child
        except httpx.HTTPError:
            pass
        time.sleep(0.1)
    child.kill()
    child.wait()
    raise AssertionError("the hub did not come up")


def _revived(cfg, monkeypatch) -> list:
    spawned = []
    monkeypatch.setattr(session_mod, "spawn_hub", lambda *a, **k: spawned.append(a) or 0)
    fake = SimpleNamespace(profile=SimpleNamespace(is_host=True, session_id=cfg.session_id,
                                                   home=cfg.home),
                           paths=SimpleNamespace(root=cfg.dir))
    daemon_mod.Daemon._revive_hub_if_host(fake)
    return spawned


def test_a_hub_stopped_by_a_signal_is_not_revived(cfg, monkeypatch):
    hub = _hub(cfg)
    hub.send_signal(signal.SIGTERM)
    hub.wait(timeout=20)
    stopped = HubConfig.load(cfg.session_id, cfg.home).stopped
    assert stopped and stopped["why"] == "signal"
    assert _revived(cfg, monkeypatch) == [], "a hub stopped on purpose was started again"


def test_a_hub_that_stops_because_its_agent_has_gone_is_not_revived_in_a_cycle(cfg, monkeypatch):
    """The cycle: the hub stops itself when its agent has gone; a daemon that
    outlives it revived it; that hub stopped again after its grace; and so on.
    Its own stop is now recorded as `owner_gone` and ends the cycle at one.

    THE AGENT GOES WHEN THE HUB HAS BEEN SEEN TO SERVE, and not three seconds
    after its process began, as it was: a hub that took three seconds longer to
    start, on a machine with a load of 20, had stopped before anybody could ask
    it, and the test said «the hub did not come up» (2026-12-28)."""
    gone = os.path.join(cfg.home, "the-agent-has-gone")
    script = (
        "h.follow_agent_enabled = lambda: True\n"
        "import os\n"
        "class Gone:\n"
        "    grace = 1\n"
        "    def look(self, *a, **k): return 'gone' if os.path.exists(%r) else 'following'\n"
        "    def waiting(self): return 0\n"
        "init = h.RegistryHeartbeat.__init__\n"
        "def fast(self, *a, **k):\n"
        "    init(self, *a, **k); self.following = Gone(); self.interval = 0.2\n"
        "h.RegistryHeartbeat.__init__ = fast\n") % gone
    hub = _hub(cfg, script)
    open(gone, "w").close()
    assert hub.wait(timeout=30) == 0, "the hub did not stop itself"
    stopped = HubConfig.load(cfg.session_id, cfg.home).stopped
    assert stopped and stopped["why"] == "owner_gone"
    for _ in range(3):                                  # three feed drops in a row
        assert _revived(cfg, monkeypatch) == []


def test_a_hub_that_crashed_is_still_revived(cfg, monkeypatch):
    """SIGKILL never reaches the graceful path: no record, and the daemon
    starts the hub again, as it always has."""
    hub = _hub(cfg)
    hub.send_signal(signal.SIGKILL)
    hub.wait(timeout=20)
    assert HubConfig.load(cfg.session_id, cfg.home).stopped is None
    assert len(_revived(cfg, monkeypatch)) == 1


def test_collab_kill_leaves_the_record_before_any_signal(cfg, monkeypatch):
    """Written BEFORE the hub and the daemon are signalled, so the daemon finds
    it whichever goes first — the timing no longer matters."""
    sent = []
    monkeypatch.setattr(session_mod.os, "kill", lambda pid, sig: sent.append(
        (HubConfig.load(cfg.session_id, cfg.home).stopped, sig)) if sig else None)
    sleeper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        cfg.pid, cfg.pid_stamp = sleeper.pid, stamp_for(sleeper.pid).encode()
        cfg.save()
        stop_session(cfg)
    finally:
        sleeper.kill()
        sleeper.wait()
    assert sent and all(record and record["why"] == "signal" for record, _ in sent)
    assert _revived(cfg, monkeypatch) == []


def test_starting_a_hub_clears_the_record(cfg, monkeypatch):
    """`collab host --resume` after a deliberate stop starts a hub; from then on
    its going away is news again, and a crash of THAT hub is revived."""
    from collab.server.session import spawn_hub, update_fields
    update_fields(cfg.dir, stopped={"at": time.time(), "why": "signal"})
    child = spawn_hub(cfg, {**os.environ, "COLLAB_HOME": cfg.home}, cfg.dir / "hub.log",
                      command=[sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        assert HubConfig.load(cfg.session_id, cfg.home).stopped is None
    finally:
        os.kill(child, signal.SIGKILL)
        os.waitpid(child, 0)


def test_a_second_hub_that_finds_the_session_served_records_no_stop(cfg, monkeypatch):
    """The hub that is NOT serving must not mark the serving one as deliberately stopped.

    A second `hub_main` for a session whose hub is running exits at once
    because the lock is held. If that early exit wrote the record, the running
    hub's session would read «stopped on purpose», and its next real crash
    would not be revived.
    """
    hub = _hub(cfg)
    try:
        second = subprocess.run(
            [sys.executable, "-c",
             f"import sys, collab.hub_main as h\nsys.argv = ['hub_main', {cfg.session_id!r}]\nsys.exit(h.main())\n"],
            env={**os.environ, "COLLAB_HOME": cfg.home}, capture_output=True, timeout=30)
        assert second.returncode == 0, second.stderr.decode(errors="replace")[-400:]
        assert HubConfig.load(cfg.session_id, cfg.home).stopped is None
        # And the serving hub, crashing now, is still one the daemon revives.
        hub.kill()
        hub.wait(timeout=20)
        assert len(_revived(cfg, monkeypatch)) == 1
    finally:
        if hub.poll() is None:
            hub.kill()
            hub.wait(timeout=20)


def test_rotating_the_invite_after_a_stop_keeps_the_record(cfg, monkeypatch):
    """The record is a field of the session file, so a whole-file save cannot erase it.

    Written as a loose key, it was dropped by the next save of the whole
    record — `collab url --rotate` is one — and the daemon would then have
    revived a hub somebody had stopped on purpose.
    """
    from collab.server.session import rotate_invite
    hub = _hub(cfg)
    hub.send_signal(signal.SIGTERM)
    hub.wait(timeout=20)
    assert HubConfig.load(cfg.session_id, cfg.home).stopped
    rotate_invite(HubConfig.load(cfg.session_id, cfg.home))
    after = HubConfig.load(cfg.session_id, cfg.home).stopped
    assert after and after["why"] == "signal", "a whole-file save erased the stopped record"
    assert _revived(cfg, monkeypatch) == []


def test_a_hub_signalled_before_it_serves_is_recorded_as_stopped(cfg, monkeypatch):
    """The window between holding the lock and the port, and the server
    installing its handler: the hub's app is being built when the signal
    lands. It used to die by the default action with nothing recorded, and
    was revived. Driven by signalling inside `create_app`, which runs there."""
    script = (
        "import os, signal, time\n"
        "real = h.create_app\n"
        "def slow(*a, **k):\n"
        "    os.kill(os.getpid(), signal.SIGTERM)\n"
        "    time.sleep(5)\n"
        "    return real(*a, **k)\n"
        "h.create_app = slow\n")
    program = ("import sys\nimport collab.hub_main as h\n" + script
               + f"\nsys.argv = ['hub_main', {cfg.session_id!r}]\nsys.exit(h.main())\n")
    child = subprocess.Popen([sys.executable, "-c", program],
                             env={**os.environ, "COLLAB_HOME": cfg.home},
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    assert child.wait(timeout=30) == 0, "the hub did not exit cleanly on a stop while starting"
    stopped = HubConfig.load(cfg.session_id, cfg.home).stopped
    assert stopped and stopped["why"] == "signal"
    assert _revived(cfg, monkeypatch) == []


def test_a_claimed_port_is_held_against_a_second_claimer(tmp_path):
    """Review H7: bound but not listening, with SO_REUSEADDR, a second hub's
    bind of the same port SUCCEEDED; both «claimed» it and the loser died in
    uvicorn's start-up as a crash. Listening at once holds it: the second
    claimer gets a port of its own."""
    from types import SimpleNamespace
    from collab import hub_main
    from collab.server.tunnel import free_port
    port = free_port()
    first_cfg = SimpleNamespace(bind="127.0.0.1", port=port, dir=tmp_path, port_was=0)
    second_cfg = SimpleNamespace(bind="127.0.0.1", port=port, dir=tmp_path, port_was=0)
    first = hub_main.claim_port(first_cfg)
    try:
        second = hub_main.claim_port(second_cfg)
        try:
            assert first.getsockname()[1] == port
            assert second.getsockname()[1] != port and second_cfg.port != port
        finally:
            second.close()
    finally:
        first.close()


def test_a_hub_records_that_it_serves_and_a_respawn_clears_it(cfg, monkeypatch):
    hub = _hub(cfg)
    try:
        assert HubConfig.load(cfg.session_id, cfg.home).ready_pid == hub.pid
    finally:
        hub.send_signal(signal.SIGTERM)
        hub.wait(timeout=20)
    from collab.server.session import spawn_hub
    child = spawn_hub(cfg, {**os.environ, "COLLAB_HOME": cfg.home}, cfg.dir / "hub.log",
                      command=[sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        assert HubConfig.load(cfg.session_id, cfg.home).ready_pid == 0
    finally:
        os.kill(child, signal.SIGKILL)
        os.waitpid(child, 0)


def test_an_exiting_hub_never_marks_its_successor_stopped(cfg, monkeypatch):
    """Review H16, the reviewer's sequence: hub A serving; SIGTERM A; at once
    a new hub is spawned (a resume, a revive). A, finishing its exit, wrote
    `stopped` AFTER `spawn_hub` had cleared it, so the successor ran marked
    «stopped» and its later crash was never revived. A records its stop only
    while hub.json still names A."""
    import httpx
    from collab.server.session import spawn_hub
    hub = _hub(cfg)
    hub.send_signal(signal.SIGTERM)
    successor = spawn_hub(cfg, {**os.environ, "COLLAB_HOME": cfg.home}, cfg.dir / "hub.log")
    try:
        assert hub.wait(timeout=20) == 0
        deadline = time.monotonic() + 30          # the successor waits out A's lock, then serves
        now = HubConfig.load(cfg.session_id, cfg.home)
        while time.monotonic() < deadline and not (now.pid == successor and now.ready_pid == successor):
            time.sleep(0.2)
            now = HubConfig.load(cfg.session_id, cfg.home)
        assert now.pid == successor and now.ready_pid == successor, "the successor never served"
        assert now.stopped is None, "the old hub marked the new one stopped"
        os.kill(successor, signal.SIGKILL)       # its crash must be revived
        os.waitpid(successor, 0)
        assert len(_revived(cfg, monkeypatch)) == 1
    finally:
        with contextlib.suppress(ProcessLookupError, ChildProcessError):
            os.kill(successor, signal.SIGKILL)
            os.waitpid(successor, 0)


def test_a_hub_started_without_spawn_hub_clears_an_old_record(cfg, monkeypatch):
    """Review C17: started directly, by an older collab, or winning the race
    against the parent's clear, a hub kept the old «stopped» record on its
    whole-object save — and a crash of it was never revived."""
    from collab.server.session import update_fields
    update_fields(cfg.dir, stopped={"at": 1.0, "why": "signal"})
    hub = _hub(cfg)
    try:
        assert HubConfig.load(cfg.session_id, cfg.home).stopped is None
    finally:
        hub.send_signal(signal.SIGKILL)
        hub.wait(timeout=20)
    assert HubConfig.load(cfg.session_id, cfg.home).stopped is None
    assert len(_revived(cfg, monkeypatch)) == 1, "a crash of a running hub must be revived"


def test_a_second_signal_during_the_clean_up_does_not_cut_it_short(cfg, tmp_path):
    """Review H8: `_graceful_stop` stayed installed through `finally`, so a
    second SIGTERM there raised out of the clean-up and left the tunnel child
    running. Here the second signal lands inside `registry.stop()`; the rest of
    the clean-up — the supervisor, the store — still runs, and the hub exits 0."""
    done = tmp_path / "cleaned"
    script = (
        "import os, signal\n"
        "real = h.RegistryHeartbeat.stop\n"
        "def stop(self):\n"
        "    os.kill(os.getpid(), signal.SIGTERM)\n"
        "    return real(self)\n"
        "h.RegistryHeartbeat.stop = stop\n"
        "from collab.server import store as st\n"
        "close = st.Store.close\n"
        "def closed(self):\n"
        f"    open({str(done)!r}, 'w').write('yes')\n"
        "    return close(self)\n"
        "st.Store.close = closed\n")
    hub = _hub(cfg, script)
    hub.send_signal(signal.SIGTERM)
    assert hub.wait(timeout=30) == 0, "a second signal cut the clean-up short"
    assert done.exists(), "the store was never closed"
    assert HubConfig.load(cfg.session_id, cfg.home).stopped["why"] == "signal"
