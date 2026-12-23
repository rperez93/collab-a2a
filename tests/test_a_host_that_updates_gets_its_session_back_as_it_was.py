"""«Start your hub again» is what a release tells a host. `collab kill` and `collab resume ID` bring a session back as it
was hosted: kept local if it was, on its address and its port, under its name (review R34-1 and R34-2)."""
from __future__ import annotations

import os
import signal
import socket
import time

import pytest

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
            assert alice("kill").returncode == 0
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
