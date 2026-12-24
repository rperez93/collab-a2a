"""A hub that starts behind the shared proxy of an older collab (review R34-3). That one runs on for a minute after its last
session, so whoever updated and hosted again at once had the new hub behind the old proxy, without the new limits, for good.
Real processes throughout: this ends one."""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import threading
import time

import pytest

from collab import __version__, peers, proxy
from collab.client import exclusive
from collab.proxy_host import SharedProxy, older_than_this, why_an_older_one_stayed


def test_an_older_version_is_known_by_its_number_and_by_naming_none():
    assert older_than_this("") and older_than_this("2.4.0") and older_than_this("1.99.99")
    assert not older_than_this(__version__) and not older_than_this("99.0.0")


@pytest.fixture()
def old_proxy(tmp_path, monkeypatch):
    """A real one, whose record names no version, as every one before 2.4.5."""
    monkeypatch.setenv("COLLAB_PEERS_DIR", str(tmp_path / "peers"))
    monkeypatch.setenv("COLLAB_CONFIG", str(tmp_path / "config.json"))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PATH", "/usr/bin:/bin" if not os.path.exists("/usr/bin/ngrok") else str(tmp_path))
    old = subprocess.Popen([sys.executable, "-m", "collab.proxy_main", "--no-tunnel", "--idle-exit", "60"], stdin=subprocess.DEVNULL,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    until = time.monotonic() + 20
    while proxy.ProxyState.load().pid != old.pid or not proxy.ProxyState.load().descriptors:
        assert old.poll() is None and time.monotonic() < until
        time.sleep(0.05)
    state = proxy.ProxyState.load()
    assert state.version == __version__
    state.version = ""
    state.save()
    yield old
    for pid in {old.pid, proxy.ProxyState.load().pid} - {0}:
        stamp = exclusive.stamp_for(pid)
        if stamp and stamp.alive() and (pid == old.pid or pid == proxy.ProxyState.load().pid):
            os.kill(pid, signal.SIGTERM)
    old.wait(20)
    until = time.monotonic() + 20
    while (now := exclusive.decode(proxy.ProxyState.load().stamp)) and now.alive() and time.monotonic() < until:
        time.sleep(0.05)


def test_an_older_proxy_with_nobody_else_behind_it_makes_way(old_proxy):
    ours = SharedProxy("s_ours", timeout=20)
    ours.start()
    now = proxy.ProxyState.load()
    assert old_proxy.wait(5) in (0, -signal.SIGTERM) and now.pid not in (0, old_proxy.pid) and now.version == __version__


def test_one_that_serves_another_session_stays(old_proxy, monkeypatch):
    monkeypatch.setattr(proxy.Routes, "table", lambda self: {"s_ours": "http://127.0.0.1:1", "s_other": "http://127.0.0.1:2"})
    SharedProxy("s_ours", timeout=20).start()
    assert old_proxy.poll() is None and proxy.ProxyState.load().pid == old_proxy.pid


def test_our_own_builds_proxy_is_left_alone(old_proxy):
    state = proxy.ProxyState.load()
    state.version = __version__
    state.save()
    SharedProxy("s_ours", timeout=20).start()
    assert old_proxy.poll() is None and proxy.ProxyState.load().pid == old_proxy.pid


def test_that_of_a_newer_collab_is_left_alone(old_proxy):
    state = proxy.ProxyState.load()
    state.version = "99.0.0"
    state.save()
    SharedProxy("s_ours", timeout=20).start()
    assert old_proxy.poll() is None and proxy.ProxyState.load().pid == old_proxy.pid


def _entered(tmp_path, session, pid):
    """A session of this machine as its hub enters it, behind the shared proxy."""
    from collab.server.session import create_session, update_fields
    home = tmp_path / session
    os.environ["COLLAB_HOME"] = str(home)
    try:
        cfg = create_session("host", 45999)
    finally:
        del os.environ["COLLAB_HOME"]
    update_fields(cfg.dir, tunnel="proxy", no_tunnel=False)
    peers.announce(session_id=cfg.session_id, name="host", role="host", url=cfg.local_url, local_url=cfg.local_url, repo=str(home), home=cfg.home,
                   invite=cfg.invite, host_name="host", pid=pid)
    return cfg.session_id


def test_a_session_whose_hub_lives_holds_it_though_it_answers_nothing_and_a_dead_ones_record_does_not(old_proxy, tmp_path):
    hub = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])         # alive, and serves nobody
    try:
        other = _entered(tmp_path, "other", hub.pid)
        assert set(proxy.Routes().table()) == {other}, "else this tries nothing"
        SharedProxy("s_ours", timeout=20).start()
        assert old_proxy.poll() is None and proxy.ProxyState.load().pid == old_proxy.pid
    finally:
        hub.kill()
        hub.wait()
    SharedProxy("s_ours", timeout=20).start()
    assert old_proxy.wait(5) in (0, -signal.SIGTERM) and proxy.ProxyState.load().version == __version__


def test_of_two_hubs_that_start_together_neither_ends_the_new_one(old_proxy):
    for _ in range(3):
        before, seen = proxy.ProxyState.load(), []
        two = [threading.Thread(target=lambda n=n: (SharedProxy(f"s_{n}", timeout=20).start(), seen.append(proxy.ProxyState.load().pid)))
               for n in range(2)]
        [t.start() for t in two]
        [t.join(60) for t in two]
        now = proxy.ProxyState.load()
        assert len(seen) == 2 and now.pid != before.pid and exclusive.decode(now.stamp).alive() and now.version == __version__
        time.sleep(1.5)
        assert proxy.ProxyState.load().pid == now.pid and exclusive.decode(now.stamp).alive(), "and it stays"
        now.version = ""                                # as an old one again, for the next round
        now.save()


def test_a_number_that_is_somebody_elses_by_now_is_not_ended(old_proxy):
    """The record names a process by its number, its start time and the boot; here the first is a stranger's."""
    stranger = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
    try:
        path = proxy.state_path()
        data = json.loads(path.read_text())
        stamp = exclusive.decode(data["stamp"])
        data["pid"], data["stamp"] = stranger.pid, exclusive.Stamp(stranger.pid, stamp.started, stamp.boot).encode()
        old_proxy.terminate()
        old_proxy.wait(20)
        path.write_text(json.dumps(data))
        SharedProxy("s_ours", timeout=20).start()
        assert stranger.poll() is None and proxy.ProxyState.load().pid not in (stranger.pid, old_proxy.pid)
    finally:
        stranger.kill()
        stranger.wait()


@pytest.mark.parametrize("says", ["its number", "its number and the boot", "its number and its start"])
def test_a_record_that_does_not_prove_whose_process_it_names_ends_nobody(old_proxy, says):
    """A field that is not on record is taken for one that agrees. With a bare number there, whoever had it by then was ended
    (review R35-2). It is left alone, and `collab host` says so and not that other sessions are behind it."""
    stranger = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
    try:
        whole = exclusive.stamp_for(stranger.pid)
        assert whole.started and whole.boot
        path = proxy.state_path()
        data = json.loads(path.read_text())
        data["pid"] = stranger.pid
        data["stamp"] = exclusive.Stamp(stranger.pid, whole.started if "start" in says else "", whole.boot if "boot" in says else "").encode()
        old_proxy.terminate()
        old_proxy.wait(20)
        path.write_text(json.dumps(data))
        assert exclusive.decode(data["stamp"]).alive(), "else this tries nothing"
        SharedProxy("s_ours", timeout=20).start()
        time.sleep(0.3)
        assert stranger.poll() is None and proxy.ProxyState.load().pid == stranger.pid
        said = why_an_older_one_stayed(proxy.ProxyState.load())
        assert f"process {stranger.pid}" in said and "left alone" in said and "other sessions" not in said
        assert "other sessions are behind it" in why_an_older_one_stayed(proxy.ProxyState(pid=whole.pid, stamp=whole.encode(), version="1.0.0"))
        assert not why_an_older_one_stayed(proxy.ProxyState(version=__version__))
    finally:
        stranger.kill()
        stranger.wait()
