"""A listener that ended without a word leaves «live» in its status file, and for ten seconds that word is fresh.

The next one takes the lock and writes its pid before it writes a status of its own. In that moment there is a process and
there is «live», of two different listeners, and whoever waited for the new one was told by the old one's word that it was
listening. It was open for a hundredth of a second or so, and one run of the suite fell into it. HERE IT IS HELD OPEN, for
as long as the test likes: nothing in this file depends on being quick."""
from __future__ import annotations

import contextlib
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from collab.client import onboard
from test_a_saved_token_is_not_sent_to_another_sessions_hub_on_the_old_port import CLI, Person

#: Run by every python that a person's commands start; it does something in a listener alone, and there it waits between
#: the pid and the first status until the file HELD names is there. The suite has a `sitecustomize` of its own, which goes
#: first on every PYTHONPATH that does not name its folder (`conftest.py`); so this one names it last, and runs it.
FLOOR = Path(__file__).parent / "crash_floor"
HOLD = f"""
import os, sys
exec(open({str(FLOOR / "sitecustomize.py")!r}).read())
""" + """
if "collab.daemon_main" in sys.orig_argv and os.environ.get("HELD"):
    import asyncio
    from collab import httpx_alone
    from collab.client import bridge
    was = bridge.Bridge.start
    async def start(self):
        for _ in range(1200):
            if os.path.exists(os.environ["HELD"]):
                break
            await asyncio.sleep(0.05)
        return await was(self)
    bridge.Bridge.start = start
"""


def _pid(folder):
    """The number in there, once there is one."""
    until = time.monotonic() + 10
    while True:
        with contextlib.suppress(FileNotFoundError, IndexError):
            return int((folder / "daemon.pid").read_text().split()[0])
        assert time.monotonic() < until, "no listener has written its number"
        time.sleep(0.01)


@pytest.fixture
def ended(tmp_path):
    """cal is in alice's session, and its listener was killed a moment ago."""
    alice, cal = Person(tmp_path, "alice"), Person(tmp_path, "cal")
    (tmp_path / "hold").mkdir()
    (tmp_path / "hold" / "sitecustomize.py").write_text(HOLD)
    go = tmp_path / "go"
    try:
        assert alice("host", "--no-daemon", "--no-update-check", "--no-tunnel", "--keep", "--name", "alice").returncode == 0
        hub = alice.record("hub.json")
        join = ["join", f"http://127.0.0.1:{hub['port']}/#{hub['invite']}", "--name", "cal", "--no-update-check"]
        assert cal(*join).returncode == 0
        folder = next(cal.home.rglob("sessions/*/profile.json")).parent
        held = _pid(folder)
        assert str(tmp_path).encode() in open(f"/proc/{held}/environ", "rb").read()
        os.kill(held, signal.SIGKILL)
        cal.env.update(HELD=str(go), PYTHONPATH=os.pathsep.join([str(tmp_path / "hold"), cal.env["PYTHONPATH"], str(FLOOR)]))
        yield cal, folder, held, join, go
    finally:
        go.touch()
        cal("daemon", "stop")
        alice("kill")


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="reads /proc")
@pytest.mark.parametrize("said", ["live", "unauthorized"])
@pytest.mark.parametrize("by", ["join", "daemon start"])
def test_nobody_is_told_that_it_listens_before_it_does(ended, by, said):
    """«live»: the command came back at once and named a listener that had heard nothing yet, and would have if that one
    had never come up. «unauthorized», from one whose token was retired: the command failed for a listener that was well."""
    cal, folder, before, join, go = ended
    status = folder / "status.json"
    status.write_text(json.dumps({**json.loads(status.read_text()), "state": said, "heartbeat": time.time()}))
    command = subprocess.Popen([sys.executable, "-c", CLI, *(join if by == "join" else by.split())], cwd=cal.repo, env=cal.env,
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, text=True)
    try:
        end = time.monotonic() + 30
        while _pid(folder) == before and command.poll() is None and time.monotonic() < end:
            time.sleep(0.02)
        time.sleep(1.5)                                 # it asks five times a second
        assert command.poll() is not None or _pid(folder) != before, "no new listener came up: this shows nothing"
        assert command.poll() is None, "it came back while the new listener had said nothing:\n" + command.stdout.read()[-800:]
        go.touch()
        out, _ = command.communicate(timeout=60)
        assert command.returncode == 0 and "rejected our token" not in out and "did not report live" not in out, out[-800:]
        assert _pid(folder) != before and json.loads(status.read_text())["state"] == "live"
    finally:
        go.touch()
        command.kill()
        command.wait()


def test_the_word_of_a_listener_that_runs_is_left_alone(profile, monkeypatch):
    """Two commands may both have found none and both start one: the second must not write over what the first's says."""
    status = profile.dir / "status.json"
    status.write_text(json.dumps({"state": "live", "heartbeat": time.time(), "unread": 3}))
    monkeypatch.setattr(onboard, "is_running", lambda p: 4242)
    onboard._retire_status(profile)
    assert json.loads(status.read_text())["state"] == "live"

    monkeypatch.setattr(onboard, "is_running", lambda p: None)
    onboard._retire_status(profile)
    said = json.loads(status.read_text())
    assert said["state"] == "starting" and said["unread"] == 3, "the figures stay: they are as old as they were"


def test_a_folder_that_cannot_be_written_does_not_stop_the_start(profile, monkeypatch):
    """The listener says itself what it cannot do, in its log; a traceback in front of the person said less."""
    (profile.dir / "status.json").write_text(json.dumps({"state": "live", "heartbeat": time.time()}))
    monkeypatch.setattr(onboard, "is_running", lambda p: None)

    def full(path):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr("collab.atomic.scratch", full)
    onboard._retire_status(profile)
