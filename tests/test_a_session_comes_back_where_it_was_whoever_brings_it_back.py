"""A session whose hub has ended comes back on the port and the TLS port that it had, by whichever command.

Only `collab resume` handed the port on. A bare `collab` and `collab host` took one of chance: seen on 2026-12-27, twice of
two, 41266 -> 43950 -> 41992. The guest from elsewhere stayed «reconnecting» for good, and with the new link it was refused
its own name until the host kicked it. The TLS entrance moved every time, with `collab resume` too.
"""
from __future__ import annotations

import os
import re
import signal
import socket
import subprocess
import sys

import pytest

from test_a_hosts_listener_brings_its_hub_back import _hub_of, _live, _until
from test_a_saved_token_is_not_sent_to_another_sessions_hub_on_the_old_port import Person

#: What Enter at the plan of a bare `collab` does, up to the dashboard, which wants a terminal.
BARE = """
import sys
from collab import launch_cli as launch
launch.open_dashboard = lambda profile: 0
sys.exit(launch.run_bare(lambda: None, terminal="none", prompt=lambda text: "", out=print))
"""


def _back(ann, way, session):
    if way == "bare":
        return subprocess.run([sys.executable, "-c", BARE], cwd=ann.repo, env=ann.env, capture_output=True, text=True, timeout=90,
                              stdin=subprocess.DEVNULL)
    return ann(*{"host": ("host", "--no-update-check"), "resume": ("resume", session)}[way])


def _printed(done):
    """The port in the link that the host is told to share."""
    assert done.returncode == 0, done.stdout + done.stderr
    return int(re.search(r"collab join http://127\.0\.0\.1:(\d+)", done.stdout)[1])


@pytest.fixture
def two(tmp_path):
    """ann's session with a team, its hub ended on purpose, and bob in it, who finds nothing of hers on a disk of his."""
    ann, bob = Person(tmp_path, "ann"), Person(tmp_path, "bob")
    bob.env["COLLAB_PEERS_DIR"] = str(bob.home / "peers")
    try:
        team = ann("config", "team", '[{"slot": "codex-1", "agent": "codex", "launch": "on_demand"}]')
        assert team.returncode == 0, team.stdout + team.stderr
        done = ann("host", "--name", "ann", "--no-tunnel", "--keep", "--no-update-check")
        assert done.returncode == 0, done.stdout + done.stderr
        first = _until(lambda: (hub := _hub_of(ann)) and hub["secure_port"] and hub, "the hub, with its TLS entrance")
        done = bob("join", f"http://127.0.0.1:{first['port']}/#{first['invite']}", "--name", "bob", "--no-update-check")
        assert done.returncode == 0, done.stdout + done.stderr
        _until(lambda: _live(ann) and _live(bob), "both live")
        os.kill(first["pid"], signal.SIGTERM)
        _until(lambda: not os.path.exists(f"/proc/{first['pid']}") and not _live(bob), "the hub ended, and bob knows")
        yield ann, bob, first
    finally:
        for person in (bob, ann):
            person("daemon", "stop")                        # FIRST: a listener brings back the hub that is ended
        ann("kill", "--yes")
        for person in (bob, ann):
            person("daemon", "stop")


pytestmark = pytest.mark.skipif(not os.path.exists("/proc/self/cmdline"), reason="a process is known by /proc here")


@pytest.mark.parametrize("way", ["bare", "host", "resume"])
def test_the_guest_is_back_by_itself_on_the_ports_that_it_knows(two, way):
    ann, bob, first = two
    done = _back(ann, way, first["session_id"])
    assert _printed(done) == first["port"], done.stdout
    assert "is taken" not in done.stdout + done.stderr
    hub = _until(lambda: (now := _hub_of(ann)) and now["secure_port"] and now, "the hub is back")
    assert (hub["session_id"], hub["port"], hub["secure_port"]) == (first["session_id"], first["port"], first["secure_port"])
    _until(lambda: _live(bob), "bob is back, with no command of his")
    assert bob("send", "here again").returncode == 0


def test_ports_that_others_have_by_now_are_left_to_them_and_the_host_is_told(two):
    ann, _, first = two
    with socket.create_server(("127.0.0.1", first["port"])), socket.create_server(("127.0.0.1", first["secure_port"])):
        done = _back(ann, "bare", first["session_id"])
        port = _printed(done)
        assert port != first["port"]
        assert f"port {first['port']} is taken; this session is on port {port}" in done.stdout + done.stderr
        hub = _until(lambda: (now := _hub_of(ann)) and now["secure_port"] and now, "a TLS entrance on another port")
        assert hub["secure_port"] != first["secure_port"]
