"""A hub is started again at its address, a guest's listener is still trying to reach it, and the guest joins once more:
the join gives a new token, and the listener went on with the old one. Refused from then on, it kept the new one from
coming up («the daemon did not report live yet»), and the guest heard nothing until it stopped it by hand."""
from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from test_a_saved_token_is_not_sent_to_another_sessions_hub_on_the_old_port import Person


def _pid(person):
    return int((next(person.home.rglob("sessions/*/profile.json")).parent / "daemon.pid").read_text().split()[0])


@pytest.mark.parametrize("ours, locked", [(True, True), (False, False), (False, True)],
                         ids=["its own listener", "a process it cannot prove", "a stranger's, while a listener holds the lock"])
def test_the_listener_that_is_heard_is_the_new_ones(tmp_path, ours, locked):
    alice, cal = Person(tmp_path, "alice"), Person(tmp_path, "cal")
    held, somebody = 0, subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
    try:
        assert alice("host", "--no-daemon", "--no-update-check", "--no-tunnel", "--keep", "--name", "alice").returncode == 0
        first = alice.record("hub.json")
        link = f"http://127.0.0.1:{first['port']}/#{first['invite']}"
        assert cal("join", link, "--name", "cal", "--no-update-check").returncode == 0
        held, token = _pid(cal), cal.record("profile.json")["token"]
        assert str(tmp_path) in Path(f"/proc/{held}/environ").read_text(errors="replace")
        os.kill(held, signal.SIGSTOP)                   # as one that waits for its next try
        os.kill(first["pid"], signal.SIGKILL)
        time.sleep(1)
        assert alice("host", "--resume", first["session_id"], "--port", str(first["port"]), "--no-daemon", "--no-update-check", "--no-tunnel",
                     "--keep").returncode == 0
        again = alice.record("hub.json")
        assert again["port"] == first["port"], "another port: this tries nothing"
        folder = next(cal.home.rglob("sessions/*/profile.json")).parent
        if not ours:
            # It has ended without a word, and its number in a bare file is somebody else's by now.
            if locked:
                # THE LOCK IS TAKEN BEFORE THE NUMBER IS WRITTEN: until then the file names the listener before, with the
                # time it began, and that number is somebody else's by now. The lock proved whatever stood there.
                (folder / "daemon.pid").write_text(f"{somebody.pid}\n1\n")
            else:
                os.kill(held, signal.SIGKILL)
                time.sleep(0.5)
                (folder / "daemon.lock").unlink(missing_ok=True)
                (folder / "daemon.pid").write_text(f"{somebody.pid}\n")
        done = cal("join", f"http://127.0.0.1:{again['port']}/#{again['invite']}", "--name", "cal", "--no-update-check")
        said = done.stdout + done.stderr
        assert done.returncode == 0 and cal.record("profile.json")["token"] != token, said[-1500:]
        if not ours:
            assert somebody.poll() is None, "a process that nobody had identified was ended"
            return
        assert "did not report live" not in said, said[-1500:]
        assert _pid(cal) != held and json.loads((folder / "status.json").read_text())["state"] == "live"
    finally:
        if held and (ours or locked):
            try:
                os.kill(held, signal.SIGKILL)
            except OSError:
                pass
        if ours:                                        # else it would end whatever has the number in that file
            cal("daemon", "stop")
        somebody.kill()
        somebody.wait()
        alice("kill")


def test_a_join_that_could_not_be_saved_is_not_made(tmp_path):
    """The session's folder takes nothing new. The hub had answered and retired the token, the listener had been ended, and
    then came a traceback: the member had neither, and at the next join its name was somebody's who is offline (R30-2)."""
    alice, cal = Person(tmp_path, "alice"), Person(tmp_path, "cal")
    folder = None
    try:
        assert alice("host", "--no-daemon", "--no-update-check", "--no-tunnel", "--keep", "--name", "alice").returncode == 0
        first = alice.record("hub.json")
        args = "join", f"http://127.0.0.1:{first['port']}/#{first['invite']}", "--name", "cal", "--no-update-check"
        assert cal(*args).returncode == 0
        held, before = _pid(cal), cal.record("profile.json")
        folder = next(cal.home.rglob("sessions/*/profile.json")).parent
        os.kill(first["pid"], signal.SIGKILL)           # so that it is offline when the hub is back
        time.sleep(1)
        os.kill(held, signal.SIGSTOP)
        assert alice("host", "--resume", first["session_id"], "--port", str(first["port"]), "--no-daemon", "--no-update-check", "--no-tunnel",
                     "--keep").returncode == 0
        again = alice.record("hub.json")
        folder.chmod(0o500)
        done = cal("join", f"http://127.0.0.1:{again['port']}/#{again['invite']}", *args[2:])
        folder.chmod(0o700)
        said = done.stdout + done.stderr
        assert done.returncode != 0 and "nothing was joined" in said and "Traceback" not in said, said[-1500:]
        assert cal.record("profile.json")["token"] == before["token"] and _pid(cal) == held
        os.kill(held, 0)
        done = cal("join", f"http://127.0.0.1:{again['port']}/#{again['invite']}", *args[2:])
        assert done.returncode == 0 and cal.record("profile.json")["participant_id"] == before["participant_id"], done.stdout + done.stderr
    finally:
        if folder is not None:
            folder.chmod(0o700)
            cal("daemon", "stop")
        alice("kill")
