"""The daemon of a session's standby asks for its copy to be kept up, every minute (H6.2).

`standby.keep_up` decides whether a round is due and has its own cases; here is
who calls it: only where a key was ever offered, never on the pool a stop waits
for, and with a lasting fault said once and not every minute.
"""
from __future__ import annotations

import logging
import subprocess
import sys
import threading
import time

import pytest

from collab.client import daemon as d
from whole_daemon import World, until


@pytest.fixture
def world(live_server, tmp_path, monkeypatch):
    monkeypatch.setattr(d, "STATUS_HEARTBEAT", 0.2)
    monkeypatch.setattr(d.Daemon, "STANDBY_EVERY", 0.3)
    return World(live_server, tmp_path / "cal")


def _offered(world):
    directory = world.profile.dir / "standby"
    directory.mkdir()
    (directory / "key.json").write_text("{}")


def test_a_daemon_that_is_no_standby_never_loads_what_one_needs(tmp_path):
    """Measured: it would be 2.1 MiB, of the six a daemon has to spare."""
    code = ("import sys\nfrom pathlib import Path\nfrom types import SimpleNamespace\n"
            "from collab.client.daemon import Daemon\n"
            "dm = Daemon.__new__(Daemon)\ndm.profile = SimpleNamespace(dir=sys.argv[1])\n"
            "dm._beat_standby()\nprint('collab.client.standby' in sys.modules, hasattr(dm, '_refresh_tasks'))\n"
            "rss = lambda: int(open('/proc/self/status').read().split('VmRSS:')[1].split()[0]) / 1024\n"
            "before = rss()\nimport collab.client.standby\nprint(rss() - before)")
    out = subprocess.run([sys.executable, "-c", code, str(tmp_path)], capture_output=True, text=True,
                         check=True, timeout=60).stdout.split()
    print(f"\nthe import: {float(out[2]):.1f} MiB")
    assert out[:2] == ["False", "False"]


def test_a_standbys_daemon_asks_and_one_that_is_none_does_not(world, monkeypatch):
    from collab.client import standby
    asked = []
    monkeypatch.setattr(standby, "keep_up_apart", lambda profile: asked.append(profile.dir))

    def meanwhile(daemon):
        time.sleep(1.5)
        assert asked == []
        _offered(world)
        until(lambda: len(asked) >= 3, "asked, and again", 10)

    world.run(meanwhile)
    assert set(asked) == {world.profile.dir}


def test_a_round_under_way_does_not_hold_up_a_stop_nor_start_a_second(world, monkeypatch):
    from collab.client import standby
    begun, go = [], threading.Event()
    monkeypatch.setattr(standby, "keep_up_apart", lambda profile: begun.append(1) or go.wait(30))
    stopped = []

    def meanwhile(daemon):
        _offered(world)
        until(lambda: begun, "a round", 10)
        time.sleep(1.5)
        stopped.append(time.monotonic())

    def ended():
        stopped.append(time.monotonic())
        go.set()

    try:
        world.run(meanwhile, ended=ended)
        assert stopped[1] - stopped[0] < 5 and begun == [1]
    finally:
        go.set()


def test_a_lasting_fault_is_said_once_and_its_end(world, monkeypatch, caplog):
    from collab.client import standby
    from collab.server.replica import ReplicaError
    calls, well = [], []

    def keep_up(profile):
        calls.append(1)
        if not well:
            raise ReplicaError("unreachable", "no answer")

    monkeypatch.setattr(standby, "keep_up_apart", keep_up)

    def meanwhile(daemon):
        _offered(world)
        until(lambda: len(calls) >= 4, "several rounds", 10)
        well.append(1)
        until(lambda: not daemon._standby_fault, "kept up again", 10)

    with caplog.at_level(logging.INFO, logger="collab"):
        world.run(meanwhile)
    said = [r.getMessage() for r in caplog.records if "copy of the session" in r.getMessage()]
    assert len(said) == 2 and "(unreachable)" in said[0] and "again" in said[1], said
