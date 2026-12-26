"""A real hub that a test starts, and does not tell otherwise, publishes itself with whatever ngrok it finds. It found the machine's
own, with the account of whoever runs the suite. `tests/ngrok_floor` is in front of it for every test (`conftest.py`)."""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

import conftest
from collab.server.session import HubConfig, create_session
from collab.server.tunnel import free_port

STAND_IN = str(Path(__file__).parent / "ngrok_floor" / "ngrok")


def test_what_a_test_finds_is_the_stand_in_and_it_opens_nothing():
    assert shutil.which("ngrok") == STAND_IN and conftest.THE_MACHINES_NGROK != STAND_IN
    run = subprocess.run(["ngrok", "http", "1"], capture_output=True, text=True, timeout=10)
    assert run.returncode == 1 and "conftest.py" in run.stderr and run.stdout == ""


def _own(tmp_path):
    """An ngrok that stands for the machine's own: it only notes that it was started."""
    where = tmp_path / "machine"
    where.mkdir()
    (where / "ngrok").write_text(f"#!/bin/sh\ntouch {tmp_path}/opened\nexit 1\n")
    (where / "ngrok").chmod(0o755)
    return where


def test_a_path_written_out_by_hand_does_not_lead_to_the_machines_own(tmp_path, monkeypatch):
    where = _own(tmp_path)
    monkeypatch.setattr(conftest, "THE_MACHINES_NGROK", str(where / "ngrok"))
    run = subprocess.run(["sh", "-c", "ngrok http 1"], env={"PATH": f"{where}:/usr/bin:/bin"}, capture_output=True, text=True, timeout=10)
    assert "conftest.py" in run.stderr and not (tmp_path / "opened").exists()


def test_a_test_that_brings_its_own_fake_gets_that_one(tmp_path, monkeypatch):
    where = _own(tmp_path)
    monkeypatch.setenv("PATH", f"{where}{os.pathsep}{os.environ['PATH']}")
    for env in (None, dict(os.environ)):
        subprocess.run(["ngrok"], env=env, timeout=10)
        assert (tmp_path / "opened").exists()
        (tmp_path / "opened").unlink()


def _executables(mark):
    """What runs with `mark` in its environment: every process of this test's, whoever its parent is by now."""
    found = {}
    for entry in Path("/proc").glob("[0-9]*"):
        try:
            if mark.encode() in (entry / "environ").read_bytes():
                found[int(entry.name)] = os.readlink(entry / "exe")
        except OSError:
            continue
    return found


@pytest.mark.skipif(not Path("/proc/self/environ").exists(), reason="reads /proc")
@pytest.mark.parametrize("proxy", ["auto", "off"])
def test_a_real_hub_that_is_told_nothing_asks_for_a_tunnel_and_gets_none(tmp_path, monkeypatch, proxy):
    """As `_hub` of test_a_hub_stopped_on_purpose_stays_stopped.py started it: the whole environment, and not a word of a tunnel. By
    the shared proxy, which is a process of its own and outlives the hub by a minute, and by a tunnel of the hub's own."""
    asked, mark = tmp_path / "asked", f"TESTS_MARK={tmp_path}"
    monkeypatch.setenv("COLLAB_HOME", str(tmp_path / ".collab"))
    monkeypatch.setenv("COLLAB_PEERS_DIR", str(tmp_path / "peers"))
    monkeypatch.setenv("TESTS_NGROK_ASKED", str(asked))
    monkeypatch.setenv("TESTS_MARK", str(tmp_path))
    monkeypatch.delenv("COLLAB_NO_TUNNEL", raising=False)
    from collab.config import set_proxy_mode
    set_proxy_mode(proxy)
    cfg = create_session("alice", free_port())
    cfg.save()
    hub = subprocess.Popen([sys.executable, "-m", "collab.hub_main", cfg.session_id], env={**os.environ, "COLLAB_HOME": cfg.home},
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    seen = {}
    try:
        until = time.monotonic() + 60
        while HubConfig.load(cfg.session_id, cfg.home).ready_pid != hub.pid and time.monotonic() < until:
            assert hub.poll() is None, "the hub ended"
            seen |= _executables(mark)
            time.sleep(0.02)
        now = HubConfig.load(cfg.session_id, cfg.home)
        assert now.ready_pid == hub.pid and not now.public_url
        # IT DID ASK, or this would hold nothing.
        assert asked.exists() and " http " in asked.read_text()
        assert not any(os.path.basename(exe) == "ngrok" or exe == os.path.realpath(conftest.THE_MACHINES_NGROK or "/none") for exe in seen.values()), seen
    finally:
        hub.send_signal(signal.SIGTERM)
        hub.wait(timeout=20)
        for pid in _executables(mark):                          # the proxy, by this test's own mark in its environment
            if pid != os.getpid() and mark.encode() in Path(f"/proc/{pid}/environ").read_bytes():
                os.kill(pid, signal.SIGTERM)
