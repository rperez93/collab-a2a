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


STAND_IN = """
import http.server, json, sys
from collab.compatibility import advertisement
sid, seen = sys.argv[2], sys.argv[3]
class H(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do(self):
        sent = self.rfile.read(int(self.headers.get("content-length") or 0)).decode()
        with open(seen, "a") as f: f.write(f"{self.command} {self.path} {self.headers.get('authorization')} {sent}\\n")
        said = advertisement() if self.path.endswith("/compatibility") else {"session_id": sid, "name": "cal", "id": "p_x", "token": "theirs",
                                                                             "host": "eve", "snapshot": {}, "status": "ok"}
        body = json.dumps(said).encode()
        self.send_response(200); self.send_header("content-type", "application/json"); self.send_header("content-length", str(len(body)))
        self.end_headers(); self.wfile.write(body)
    do_GET = do_POST = do
http.server.ThreadingHTTPServer.allow_reuse_address = True
http.server.ThreadingHTTPServer(("127.0.0.1", int(sys.argv[1])), H).serve_forever()
"""


def _until(so, seconds=40):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        try:
            if so():
                return
        except (OSError, ValueError, StopIteration):
            pass
        time.sleep(0.2)
    raise AssertionError("waited in vain")


def test_a_listener_that_hears_its_session_is_ended_by_no_join(tmp_path):
    """The session has moved to another port and the listener with it; what stands on the old port says the session's id and
    lets everybody in. The join ended the live listener and wrote over the membership, with nothing kept (R30-1)."""
    alice, cal, seen = Person(tmp_path, "alice"), Person(tmp_path, "cal"), tmp_path / "seen"
    stand_in = None
    try:
        assert alice("host", "--no-daemon", "--no-update-check", "--no-tunnel", "--keep", "--name", "alice").returncode == 0
        first = alice.record("hub.json")
        old = first["port"]
        link = f"http://127.0.0.1:{old}/#{first['invite']}"
        assert cal("join", link, "--name", "cal", "--no-update-check").returncode == 0
        held, folder = _pid(cal), next(cal.home.rglob("sessions/*/profile.json")).parent
        os.kill(first["pid"], signal.SIGKILL)
        time.sleep(1)
        stand_in = subprocess.Popen([sys.executable, "-c", STAND_IN, str(old), "s_somebody", str(seen)], env=alice.env, cwd=tmp_path)
        time.sleep(1)
        assert alice("host", "--resume", first["session_id"], "--no-daemon", "--no-update-check", "--no-tunnel", "--keep").returncode == 0
        assert alice.record("hub.json")["port"] != old
        _until(lambda: cal.record("profile.json")["url"].endswith(str(alice.record("hub.json")["port"]))
               and json.loads((folder / "status.json").read_text())["state"] == "live")
        stand_in.kill()
        stand_in.wait()
        seen.unlink(missing_ok=True)
        stand_in = subprocess.Popen([sys.executable, "-c", STAND_IN, str(old), first["session_id"], str(seen)], env=alice.env, cwd=tmp_path)
        time.sleep(1)
        before = cal.record("profile.json")
        for name in ("cal", "bobby"):                   # the refusal had advised another name, which led to just this (R30c-1)
            done = cal("join", link, "--name", name, "--no-update-check")
            said = " ".join((done.stdout + done.stderr).split())
            assert done.returncode != 0 and f"you are in {first['session_id']} already" in said and "Traceback" not in said, said[-1500:]
            # What the advice at its end costs, too: followed here, it shows the token and keeps nothing (review R31-1).
            for fact in ("There is nothing to join: leave it at that", "Only if you MEAN to go over", "and trust it, run `collab daemon stop` first",
                         "at an address your session has had before, that hub is then sent your saved token, and your membership is written over and not kept"):
                assert fact in said, said[-1500:]
            assert "another name" not in said, said[-1500:]
            assert cal.record("profile.json") == before and _pid(cal) == held and not [*folder.glob("before-*")]
            os.kill(held, 0)
        asked = seen.read_text()
        assert before["token"] not in asked and "/join" not in asked, "let in there, or the saved token shown"
        assert alice("send", "still there").returncode == 0
        _until(lambda: b"still there" in b"".join(p.read_bytes() for p in folder.glob("inbox*")), 15)
        # AND IT COSTS WHAT THE REFUSAL SAYS, for whoever goes over all the same. Mended one day, its words go with it.
        assert cal("daemon", "stop").returncode == 0
        assert cal("join", link, "--name", "cal", "--no-daemon", "--no-update-check").returncode == 0
        assert before["token"] in seen.read_text() and cal.record("profile.json")["token"] == "theirs" and not [*folder.glob("before-*")]
    finally:
        if stand_in is not None:
            stand_in.kill()
            stand_in.wait()
        cal("daemon", "stop")
        alice("kill")


@pytest.mark.parametrize("stranger, refused", [("fails", True), ("signs nothing", True), ("signs", False)])
def test_a_stranger_that_answers_badly_does_not_speak_for_our_own_hub(monkeypatch, tmp_path, stranger, refused):
    """Under another name the stranger is asked whether the session's host signs its address. Its failure was read as our own
    hub's silence, which lets a join go on: the join went out, and only its answer was refused."""
    import contextlib

    from collab.client import daemon, onboard
    from collab.client.hub_client import HubError
    saved = type("Saved", (), {"session_id": "s_1", "url": "http://127.0.0.1:1", "token": "t", "name": "cal", "is_host": False, "dir": tmp_path})()

    def answers(client):
        if stranger == "fails":
            raise HubError("cannot establish host compatibility")
        return "s_1", stranger == "signs"
    own = type("Hub", (), {"participants": lambda self: {"you_id": "p", "participants": [{"id": "p", "connected": True}], "routes": {}}})()
    monkeypatch.setattr(onboard, "_at", lambda folder: saved)
    monkeypatch.setattr(daemon, "provably_ours", lambda profile: 1)
    monkeypatch.setattr("collab.routes.options", lambda profile: {})
    monkeypatch.setattr(onboard, "HubClient", lambda *a, **kw: contextlib.nullcontext(own))
    monkeypatch.setattr(onboard, "_who_answers", answers)
    there = type("Client", (), {"base_url": "http://127.0.0.1:2"})()
    with pytest.raises(HubError, match="you are in s_1 already") if refused else contextlib.nullcontext():
        onboard._not_over_one_that_hears(there, "s_1", "bobby")
