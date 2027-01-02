"""A hub that comes back while its port is taken goes on another, and stays there. Where no listener followed it, a
command went to the old port: another session's hub there was given the saved token, the host's too, and the message
(review R27-3, and the same in every release since 2.0.0).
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
from whole_lines import written

SRC = str(Path(collab.__file__).resolve().parent.parent)
CLI = "import sys; from collab.cli import main; sys.exit(main(sys.argv[1:]))"
#: The other session's hub, as it is, with the authorization of every request, and each join, written down.
HUB = '''
import json, sys
import collab.hub_main as h
real = h.create_app
class Seen:
    def __init__(self, app): self.app = app
    async def __call__(self, scope, receive, send):
        if scope["type"] == "http":
            head = {k.decode(): v.decode() for k, v in scope["headers"]}
            with open(sys.argv[2], "a") as out: out.write(json.dumps([scope["path"], head.get("authorization", "")]) + "\\n")
        async def heard():
            message = await receive()
            if scope["path"].endswith("/join") and message.get("body"):
                with open(sys.argv[2] + ".joins", "a") as out: out.write(message["body"].decode())
            return message
        await self.app(scope, heard, send)
def made(*a, **k):
    app = real(*a, **k)
    app.add_middleware(Seen)
    return app
h.create_app = made
sys.exit(h.main())
'''


class Person:
    def __init__(self, root, name):
        self.name, self.home = name, root / name
        self.repo = self.home / "repo"
        (self.repo / ".git").mkdir(parents=True)
        self.env = {**{k: v for k, v in os.environ.items() if not k.startswith("COLLAB_")}, "PYTHONPATH": SRC, "HOME": str(self.home),
                    "COLLAB_HOME": str(self.home / ".collab"), "COLLAB_CONFIG": str(self.home / "c.json"),
                    "COLLAB_PEERS_DIR": str(root / "peers"), "COLLAB_NO_TUNNEL": "1", "COLLAB_NO_WORKER": "1"}

    def __call__(self, *argv):
        return subprocess.run([sys.executable, "-c", CLI, *argv], cwd=self.repo, env=self.env, capture_output=True, text=True, timeout=90,
                              stdin=subprocess.DEVNULL)

    def record(self, name):
        return json.loads(next(self.home.rglob(f"sessions/*/{name}")).read_text())


def _up(url, session):
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        try:
            if httpx.get(url + "/ext/collab/v1/health", timeout=1).json()["session_id"] == session:
                return
        except (httpx.HTTPError, ValueError):
            pass
        time.sleep(0.05)
    raise AssertionError(f"{session} does not answer at {url}")


@pytest.fixture
def moved(tmp_path):
    """alice's session with cal in it, no listener anywhere; its hub came back on another port, and olga's has the old one."""
    alice, cal, olga = (Person(tmp_path, n) for n in ("alice", "cal", "olga"))
    hubs, seen = [], tmp_path / "seen"
    try:
        said = alice("host", "--no-daemon", "--no-update-check", "--no-tunnel", "--keep", "--name", "alice")
        assert said.returncode == 0, said.stdout + said.stderr
        first = alice.record("hub.json")
        url = f"http://127.0.0.1:{first['port']}"
        joined = cal("join", f"{url}/#{first['invite']}", "--name", "cal", "--no-daemon", "--no-update-check")
        assert joined.returncode == 0, joined.stdout + joined.stderr
        os.kill(first["pid"], signal.SIGKILL)
        other = subprocess.run([sys.executable, "-c", f"from collab.server.session import create_session as c; print(c('olga', {first['port']}).session_id)"],
                               env=olga.env, cwd=olga.repo, capture_output=True, text=True, check=True).stdout.split()[-1]
        deadline = time.monotonic() + 10
        while True:                                     # the killed hub's port is its own for some milliseconds more
            with socket.socket() as probe:
                probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                try:
                    probe.bind(("127.0.0.1", first["port"]))
                    break
                except OSError:
                    assert time.monotonic() < deadline
            time.sleep(0.02)
        hubs.append(subprocess.Popen([sys.executable, "-c", HUB, other, str(seen)], env=olga.env, cwd=olga.repo, stdout=subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL))
        _up(url, other)
        hubs.append(subprocess.Popen([sys.executable, "-m", "collab.hub_main", first["session_id"]], env=alice.env, cwd=alice.repo,
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
        deadline = time.monotonic() + 20
        while alice.record("hub.json")["port"] == first["port"]:
            assert time.monotonic() < deadline
            time.sleep(0.05)
        _up(f"http://127.0.0.1:{alice.record('hub.json')['port']}", first["session_id"])
        seen.unlink(missing_ok=True)

        def heard():
            return [json.loads(line) for line in written(seen).splitlines()]
        yield {"alice": alice, "cal": cal, "session": first["session_id"], "heard": heard, "link": f"{url}/#{first['invite']}",
               "olga": olga, "url": url, "joins": tmp_path / "seen.joins"}
    finally:
        for hub in hubs:
            hub.terminate()
        for hub in hubs:
            hub.wait(20)
        for path in tmp_path.rglob("sessions/*/hub.json"):
            pid = json.loads(path.read_text()).get("pid") or 0
            try:
                if pid and str(tmp_path) in Path(f"/proc/{pid}/environ").read_text(errors="replace"):
                    os.kill(pid, signal.SIGTERM)
            except OSError:
                pass


@pytest.mark.parametrize("who", ["alice", "cal"], ids=["the host", "a guest"])
@pytest.mark.parametrize("what", [("send", "for alice's room alone"), ("task", "list")], ids=" ".join)
def test_a_command_asks_whose_hub_it_is_before_it_sends_the_token(moved, who, what):
    person = moved[who]
    token = person.record("profile.json")["token"]
    said = person(*what)
    words = said.stdout + said.stderr
    assert moved["heard"](), "asked nobody at the old port: this tries nothing"
    assert not any(authorization for _, authorization in moved["heard"]()), "the token went to the other session"
    assert token not in json.dumps(moved["heard"]())
    assert said.returncode != 0 and "answers for another session" in words and "`collab resume` with this session's id" in words, words
    # AND WHAT IT SAYS TO DO DOES IT.
    back = person("resume", moved["session"], "--no-daemon")            # not inside the assert: its message would resume again
    assert back.returncode == 0, back.stdout + back.stderr
    again = person(*what)
    assert again.returncode == 0, again.stdout + again.stderr
    assert not any(authorization for _, authorization in moved["heard"]())


def test_a_join_at_the_old_port_leaves_the_saved_token_here_and_goes_on_as_a_newcomers(moved):
    """By the other session's own link, under the name that is saved for the session that had the port before."""
    olgas = moved["olga"].record("hub.json")
    token = moved["cal"].record("profile.json")["token"]
    said = moved["cal"]("join", f"{moved['url']}/#{olgas['invite']}", "--name", "cal", "--no-daemon", "--no-update-check")
    assert said.returncode == 0, said.stdout + said.stderr
    sent = moved["joins"].read_text()
    assert '"name"' in sent and token not in sent
    saved = [json.loads(p.read_text()) for p in moved["cal"].home.rglob("sessions/*/profile.json")]
    assert {p["session_id"] for p in saved} == {moved["session"], olgas["session_id"]}
    assert next(p for p in saved if p["session_id"] == moved["session"])["token"] == token
    said = " ".join((said.stdout + said.stderr).split())
    assert f"This address was {moved['session']}'s when you joined there" in said and f"`collab daemon stop` and then `collab resume {moved['session']}`" in said, said[:1500]


def test_the_way_back_that_the_join_names_leads_back(moved):
    """«`collab resume ID` looks for that hub» was refused, word for word: the session just joined was still active (round 30)."""
    cal, olgas = moved["cal"], moved["olga"].record("hub.json")
    try:
        said = cal("join", f"{moved['url']}/#{olgas['invite']}", "--name", "cal", "--no-update-check")
        assert said.returncode == 0, said.stdout + said.stderr
        at_once = cal("resume", moved["session"], "--no-daemon")
        assert "still active" in at_once.stdout + at_once.stderr
        assert cal("daemon", "stop").returncode == 0
        back = cal("resume", moved["session"], "--no-daemon")
        assert back.returncode == 0, back.stdout + back.stderr
    finally:
        cal("daemon", "stop")


def test_a_listener_whose_hub_has_gone_sends_its_token_to_nobody_else(tmp_path):
    """It goes on for a moment after the hub has ended, on connections it opens as it needs them: whoever had the port by
    then was sent the host token with a `GET participants` and a `POST stats`, with `/health` asked on neither."""
    alice, olga = Person(tmp_path, "alice"), Person(tmp_path, "olga")
    seen, other, listener = tmp_path / "seen", None, None
    try:
        said = alice("host", "--no-update-check", "--no-tunnel", "--keep", "--name", "alice")
        assert said.returncode == 0, said.stdout + said.stderr
        first, folder = alice.record("hub.json"), next(alice.home.rglob("sessions/*/hub.json")).parent
        listener = int((folder / "daemon.pid").read_text().split()[0])
        assert str(tmp_path) in Path(f"/proc/{listener}/environ").read_text(errors="replace")
        time.sleep(2)
        os.kill(listener, signal.SIGSTOP)               # so that it does not see at once that its hub has gone
        os.kill(first["pid"], signal.SIGKILL)
        sid = subprocess.run([sys.executable, "-c", f"from collab.server.session import create_session as c; print(c('olga', {first['port']}).session_id)"],
                             env=olga.env, cwd=olga.repo, capture_output=True, text=True, check=True).stdout.split()[-1]
        other = subprocess.Popen([sys.executable, "-c", HUB, sid, str(seen)], env=olga.env, cwd=olga.repo, stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL)
        _up(f"http://127.0.0.1:{first['port']}", sid)
        time.sleep(2)
        os.kill(listener, signal.SIGCONT)
        deadline = time.monotonic() + 40
        while alice.record("hub.json")["port"] == first["port"] and time.monotonic() < deadline:
            time.sleep(0.2)
        time.sleep(4)
        heard = [json.loads(line) for line in written(seen).splitlines()]
        assert heard, "it asked nobody: this tries nothing"
        assert not any(authorization for _, authorization in heard), heard
        assert alice.record("hub.json")["port"] != first["port"] and alice("send", "here again").returncode == 0
    finally:
        if listener:
            try:
                os.kill(listener, signal.SIGCONT)
            except OSError:
                pass
        alice("daemon", "stop")
        alice("kill")
        if other is not None:
            other.terminate()
            other.wait(20)



@pytest.mark.parametrize("first", ["503", "silence", "nonsense"])
def test_a_member_whose_hub_is_away_for_a_moment_is_no_stranger_to_it_afterwards(tmp_path, first):
    """One bad answer to the question was taken for «passed on»: the join dropped the saved token, went on as anybody, and
    was refused, since that name belongs to somebody who is offline: itself (review R29-1). One it comes through, as in
    2.4.3: there are two questions, `/identity` and `/health`. Two end the join with everything as it was."""
    import http.client
    import http.server
    import threading
    alice, cal = Person(tmp_path, "alice"), Person(tmp_path, "cal")
    left = [0]

    class Front(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *a):
            pass

        def _pass(self):
            body = self.rfile.read(int(self.headers.get("content-length") or 0))
            if left[0] and ("/identity" in self.path or self.path.endswith("/health")):
                left[0] -= 1
                self.close_connection = True
                if first == "silence":
                    time.sleep(6)
                elif first == "503":
                    self.send_response(503)
                    self.send_header("content-length", "0")
                    # SAID, and not only done: whoever asks keeps a connection for the next question, and one that was put on this before the
                    # close had come reached nobody. A refusal was left over then («assert (1 == 0)», once, at a load of 17).
                    self.send_header("connection", "close")
                    self.end_headers()
                else:
                    self.wfile.write(b"no\\r\\n\\r\\n")
                return
            hub = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
            hub.request(self.command, self.path, body, {k: v for k, v in self.headers.items() if k.lower() != "host"})
            answer = hub.getresponse()
            said = answer.read()
            self.send_response(answer.status)
            self.send_header("content-type", answer.headers.get("content-type", "application/json"))
            self.send_header("content-length", str(len(said)))
            self.end_headers()
            self.wfile.write(said)
        do_GET = do_POST = do_PUT = _pass
    try:
        assert alice("host", "--no-daemon", "--no-update-check", "--no-tunnel", "--keep", "--name", "alice").returncode == 0
        record = alice.record("hub.json")
        port = record["port"]
        front = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Front)
        threading.Thread(target=front.serve_forever, daemon=True).start()
        again = "join", f"http://127.0.0.1:{front.server_port}/#{record['invite']}", "--name", "cal", "--no-daemon", "--no-update-check"
        cal.env["COLLAB_PEERS_DIR"] = str(tmp_path / "peers of cal")      # by that address, and not by the machine's registry
        done = cal(*again)
        assert done.returncode == 0, done.stdout + done.stderr
        member, folder = cal.record("profile.json"), next(cal.home.rglob("sessions/*/profile.json")).parent
        left[0] = 1
        done = cal(*again)
        assert done.returncode == 0 and left[0] == 0, done.stdout + done.stderr
        assert cal.record("profile.json")["participant_id"] == member["participant_id"]
        member = cal.record("profile.json")
        left[0] = 2
        done = cal(*again)
        said = " ".join((done.stdout + done.stderr).split())
        assert done.returncode != 0 and "did not say which session it answers for" in said and "belongs to a participant" not in said, said[:900]
        assert left[0] == 0 and cal.record("profile.json") == member and sorted(p.name for p in folder.parent.iterdir()) == [folder.name]
        done = cal(*again)
        assert done.returncode == 0 and cal.record("profile.json")["participant_id"] == member["participant_id"], done.stdout + done.stderr
        front.shutdown()
        front.server_close()
    finally:
        alice("kill")
