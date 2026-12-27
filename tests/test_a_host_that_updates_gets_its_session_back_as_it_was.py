"""«Start your hub again» is what a release tells a host. `collab kill` and `collab resume ID` bring a session back as it
was hosted: kept local if it was, on its address and its port, under its name (review R34-1 and R34-2)."""
from __future__ import annotations

import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time

import pytest

from collab.client import exclusive
from test_a_saved_token_is_not_sent_to_another_sessions_hub_on_the_old_port import Person


@pytest.mark.parametrize("ends", ["killed by its host", "died"])
def test_collab_resume_keeps_what_the_session_was_hosted_with(tmp_path, ends):
    alice, bob = Person(tmp_path, "alice"), Person(tmp_path, "bob")
    alice.env.pop("COLLAB_NO_TUNNEL")                   # the record alone keeps it local
    bob.env["COLLAB_PEERS_DIR"] = str(tmp_path / "of another machine")
    try:
        done = alice("host", "--no-daemon", "--no-update-check", "--no-tunnel", "--keep", "--bind", "127.0.0.2", "--name", "alice")
        assert done.returncode == 0, done.stdout + done.stderr
        first = alice.record("hub.json")
        done = bob("join", f"http://127.0.0.2:{first['port']}/#{first['invite']}", "--name", "bob", "--no-update-check")
        assert done.returncode == 0, done.stdout + done.stderr
        if ends == "died":
            os.kill(first["pid"], signal.SIGKILL)
        else:
            ended = alice("kill")
            assert ended.returncode == 0 and f"`collab resume {first['session_id']}` brings it back" in " ".join(ended.stdout.split())
        done = alice("resume", first["session_id"], "--no-daemon")
        assert done.returncode == 0, done.stdout + done.stderr
        now = alice.record("hub.json")
        kept = ("session_id", "bind", "port", "no_tunnel", "host_name", "tunnel")
        assert {k: now[k] for k in kept} == {k: first[k] for k in kept} and now["no_tunnel"] is True and now["pid"] != first["pid"]
        assert now["invite"] != first["invite"], "the link is a new one"
        # AND A GUEST ON ANOTHER MACHINE, which has only the address it joined by, is back by itself.
        assert alice("send", "after the update").returncode == 0
        folder, until = next(bob.home.rglob("sessions/*/profile.json")).parent, time.monotonic() + 60
        while b"after the update" not in b"".join(p.read_bytes() for p in folder.glob("inbox*")):
            assert time.monotonic() < until, (folder / "daemon.log").read_text()[-1500:]
            time.sleep(0.2)
    finally:
        bob("daemon", "stop")
        alice("kill")


def test_where_its_port_is_taken_it_comes_up_on_another_and_says_so(tmp_path):
    """As since 2.4.3. Guests on other machines are then where R34-2 found them: the new link, and `collab kick`."""
    alice = Person(tmp_path, "alice")
    try:
        assert alice("host", "--no-daemon", "--no-update-check", "--no-tunnel", "--keep", "--name", "alice").returncode == 0
        first = alice.record("hub.json")
        assert alice("kill").returncode == 0
        until = time.monotonic() + 10
        while True:                                     # the killed hub's port is its own for a moment more
            try:
                other = socket.create_server(("127.0.0.1", first["port"]))
                break
            except OSError:
                assert time.monotonic() < until
                time.sleep(0.05)
        with other:
            done = alice("resume", first["session_id"], "--no-daemon")
            said, now = " ".join((done.stdout + done.stderr).split()), alice.record("hub.json")
            assert done.returncode == 0 and now["port"] != first["port"] and now["no_tunnel"] is True, said
            assert f"port {first['port']} is taken; this session is on port {now['port']}" in said
    finally:
        alice("kill")


def test_a_record_that_does_not_say_whether_it_was_local_is_asked_about_and_not_published(tmp_path):
    """One from before 2.2.0 has no such field, and the default for one that is not there reads as «published»: a session
    hosted `--no-tunnel` with 2.1.2 went on the internet by `collab resume` (review R35-1)."""
    alice = Person(tmp_path, "alice")
    alice.env.pop("COLLAB_NO_TUNNEL")                   # the record alone decides
    alice.env["PATH"] = str(tmp_path / "no ngrok here")  # and whatever it decides, nothing is published by this test
    try:
        assert alice("host", "--no-daemon", "--no-update-check", "--no-tunnel", "--keep", "--name", "alice").returncode == 0
        path = next(alice.home.rglob("sessions/*/hub.json"))
        session = path.parent.name

        def without():
            assert alice("kill").returncode == 0
            data, until = json.loads(path.read_text()), time.monotonic() + 20
            while exclusive.stamp_for(data["pid"]).started == exclusive.decode(data["pid_stamp"]).started:
                assert time.monotonic() < until         # it writes there as it ends
                time.sleep(0.05)
            data = json.loads(path.read_text())
            data.pop("no_tunnel", None)
            path.write_text(json.dumps(data))
            return path.read_bytes()

        before = without()
        done = alice("resume", session, "--no-daemon")
        said = " ".join((done.stdout + done.stderr).split())
        assert done.returncode == 1 and "does not say whether it was kept local" in said and "--no-tunnel" in said and "--tunnel" in said, said
        assert path.read_bytes() == before, "nothing was started and nothing written: asked again, it asks again"

        for flag, local in (("--no-tunnel", True), ("--tunnel", False)):
            done = alice("resume", session, "--no-daemon", flag)
            assert done.returncode == 0, done.stdout + done.stderr
            assert alice.record("hub.json")["no_tunnel"] is local
            assert alice("kill").returncode == 0        # and from now on it is on record
            done = alice("resume", session, "--no-daemon")
            assert done.returncode == 0 and alice.record("hub.json")["no_tunnel"] is local, done.stdout + done.stderr
            without()

        alice.env["COLLAB_NO_TUNNEL"] = "1"             # which says it as well as the flag
        done = alice("resume", session, "--no-daemon")
        assert done.returncode == 0 and alice.record("hub.json")["no_tunnel"] is True, done.stdout + done.stderr
        del alice.env["COLLAB_NO_TUNNEL"]
        assert alice("kill").returncode == 0
        done = alice("resume", session, "--no-daemon", "--tunnel")
        assert done.returncode == 0 and alice.record("hub.json")["no_tunnel"] is False, "one kept local is published when that is said"
    finally:
        alice("kill")


@pytest.mark.parametrize("flag, record", [("--no-tunnel", True), ("--tunnel", None)])
def test_a_start_that_fails_leaves_no_choice_on_record_that_nobody_made(tmp_path, monkeypatch, flag, record):
    """The host's start saves the whole record on its way and writes the choice last. Ended in between, a session that was to
    stay local had the default there, «published», as if somebody had said so, and the next `collab resume` asked nothing."""
    from collab import cli
    from collab.server.session import create_session
    monkeypatch.setenv("COLLAB_HOME", str(tmp_path / ".collab"))
    monkeypatch.setenv("COLLAB_CONFIG", str(tmp_path / "c.json"))
    monkeypatch.setenv("COLLAB_PEERS_DIR", str(tmp_path / "peers"))
    monkeypatch.delenv("COLLAB_NO_TUNNEL", raising=False)
    monkeypatch.chdir(tmp_path)
    cfg = create_session("alice", 9000)
    path = cfg.dir / "hub.json"
    path.write_text(json.dumps({k: v for k, v in json.loads(path.read_text()).items() if k != "no_tunnel"}))
    monkeypatch.setattr(cli, "cmd_host", lambda args: 1)
    assert cli.main(["resume", cfg.session_id, "--no-daemon", flag]) == 1
    assert json.loads(path.read_text()).get("no_tunnel") is record


@pytest.mark.parametrize("url, says", [("", "which had no public address"), ("https://a.example", "releasing its public address")])
def test_a_local_hub_that_is_moved_releases_no_public_address(tmp_path, monkeypatch, capsys, url, says):
    from collab import cli
    from collab.server.session import create_session
    monkeypatch.setenv("COLLAB_HOME", str(tmp_path / ".collab"))
    monkeypatch.setenv("COLLAB_CONFIG", str(tmp_path / "c.json"))
    monkeypatch.setenv("COLLAB_PEERS_DIR", str(tmp_path / "peers"))
    hub = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
    threading.Thread(target=hub.wait, daemon=True).start()
    try:
        cfg = create_session("alice", 9000)
        cfg.pid, cfg.pid_stamp, cfg.public_url, cfg.no_tunnel = hub.pid, exclusive.stamp_for(hub.pid).encode(), url, not url
        cfg.save()
        assert cli._release_own_tunnel_for_the_proxy(cfg, "proxy", False, False) is None
        said = capsys.readouterr().out
        assert says in said and ("releas" in said) == bool(url), said
    finally:
        hub.kill()


def test_where_its_address_is_no_longer_this_machines_it_says_so_and_names_the_way_out(tmp_path):
    """Hosted on the machine's address in a network, and that is another one the next day: the hub died with «cannot assign
    requested address», which named nothing to do. It is not brought up elsewhere by itself: that is the host's to say.
    192.0.2.7 is nobody's (documentation's range)."""
    alice = Person(tmp_path, "alice")
    try:
        assert alice("host", "--no-daemon", "--no-update-check", "--no-tunnel", "--keep", "--bind", "127.0.0.2", "--name", "alice").returncode == 0
        session = alice.record("hub.json")["session_id"]
        assert alice("kill").returncode == 0
        path = next(alice.home.rglob("sessions/*/hub.json"))
        until = time.monotonic() + 20
        while exclusive.decode(json.loads(path.read_text())["pid_stamp"]).alive():
            assert time.monotonic() < until             # it writes there as it ends
            time.sleep(0.05)
        path.write_text(json.dumps({**json.loads(path.read_text()), "bind": "192.0.2.7"}))
        before = path.read_bytes()
        done = alice("resume", session, "--no-daemon")
        said = " ".join((done.stdout + done.stderr).split())
        assert done.returncode == 1 and "192.0.2.7, which is not this machine's any more; nothing was started" in said, said
        assert f"`collab host --resume {session} --bind 127.0.0.1`" in said and path.read_bytes() == before
        done = alice("host", "--resume", session, "--no-daemon", "--no-update-check")
        assert done.returncode == 1 and path.read_bytes() == before, "nor by that command, unless told where"
        done = alice("host", "--resume", session, "--bind", "127.0.0.1", "--no-daemon", "--no-update-check")
        now = alice.record("hub.json")
        assert done.returncode == 0 and (now["bind"], now["no_tunnel"], now["session_id"]) == ("127.0.0.1", True, session), done.stdout + done.stderr
    finally:
        alice("kill")
