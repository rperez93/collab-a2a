"""The link between two machines goes, or a certificate is not accepted, and what the person was told was about versions: «Collab 2.0.0
or newer stable 2.x is required on both sides — upgrade/restart the host». Seen between hosts that share no file
(benchmarks/hosts), both of 2.5.0."""
from __future__ import annotations

import asyncio
import contextlib
import json
import os
import socket
import ssl
import threading
import urllib.error
from http.server import BaseHTTPRequestHandler, HTTPServer
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest

from collab import routes
from collab.client import light_http, unreached
from collab.client.exclusive import Stamp, stamp_for
from collab.client.hub_client import HubClient, HubError
from collab.config import SessionProfile
from collab.server.local_tls import server_context
from collab.server.session import HubConfig
from test_a_planned_handoff_loses_nothing import no_real_prompt, world  # noqa: F401  (fixtures)


def _by_a_command(address, session="s_test"):
    with HubClient(address, "tok", session=session, timeout=0.5) as hub, pytest.raises(HubError) as end:
        hub.tasks()
    return str(end.value)


def _by_a_light_read(address):
    """The status line and the panels: no httpx, and exceptions of urllib's."""
    with pytest.raises(light_http.LightError) as end:
        light_http.check(SimpleNamespace(url=address, session_id="s_test", token="tok", dir=None), timeout=0.5, deadline=2)
    return str(end.value)


@contextlib.contextmanager
def _nobody(tmp_path):
    with socket.create_server(("127.0.0.1", 0)) as held:
        address = f"http://127.0.0.1:{held.getsockname()[1]}"
    yield address


@contextlib.contextmanager
def _silence(tmp_path):
    with socket.create_server(("127.0.0.1", 0)) as listening:      # the system takes the connection, and nobody ever reads it
        yield f"http://127.0.0.1:{listening.getsockname()[1]}"


@contextlib.contextmanager
def _a_certificate_of_its_own(tmp_path):
    context = server_context(tmp_path / "cert", "127.0.0.1")
    if context is None:
        pytest.skip("openssl certificate generation unavailable")
    with socket.create_server(("127.0.0.1", 0)) as listening:
        def serve():
            while True:
                try:
                    connection, _ = listening.accept()
                except OSError:
                    return
                with connection, contextlib.suppress(OSError, ssl.SSLError):
                    context.wrap_socket(connection, server_side=True).close()
        threading.Thread(target=serve, daemon=True).start()
        try:
            yield f"https://127.0.0.1:{listening.getsockname()[1]}"
        finally:
            listening.shutdown(socket.SHUT_RDWR)                    # ends the wait in `accept`


@pytest.mark.parametrize("ask", [_by_a_command, _by_a_light_read])
@pytest.mark.parametrize("host, why", [(_nobody, "nothing listens there"), (_silence, "answer"),
                                       (_a_certificate_of_its_own, "its certificate is not one that this machine accepts")])
def test_each_way_of_not_reaching_a_host_is_said_as_what_it_is(tmp_path, ask, host, why):
    with host(tmp_path) as address:
        said = ask(address)
    # A command that is held to its session asks for that first, and has a word of its own for silence: «no answer within 5 seconds».
    assert why in said and address in said and (said.endswith("This request was not sent") or "nothing was sent to it" in said)
    assert "compatibility" not in said and "upgrade" not in said and "2.0.0" not in said


@pytest.mark.parametrize("ask", [lambda address: _by_a_command(address, session=""), _by_a_light_read], ids=["a command", "a light read"])
def test_what_answers_and_is_no_hub_is_still_spoken_of_by_its_version(ask):
    """The other half: what answered and could not say what it is may well be too old, and that is said as before."""
    with HTTPServer(("127.0.0.1", 0), BaseHTTPRequestHandler) as other:       # it knows no GET, and says so
        threading.Thread(target=other.serve_forever, daemon=True).start()
        try:
            assert "cannot establish host compatibility" in ask(f"http://127.0.0.1:{other.server_port}")
        finally:
            other.shutdown()


def test_a_name_that_nobody_knows_is_said_too_and_what_cannot_be_told_is_left_alone():
    """No look-up here: a machine whose resolver answers every name with an address of its own would fail this for no fault of ours."""
    assert "cannot find that name" in unreached.said("http://gone.example", socket.gaierror(-2, "unknown"))
    assert unreached.said("http://a.example", ValueError("not JSON")) == "" == unreached.said("http://a.example", None)


@pytest.mark.parametrize("wraps", [lambda exc: exc, lambda exc: urllib.error.URLError(exc), lambda exc: _from(exc)], ids=["itself", "as urllib has it", "as httpx has it"])
@pytest.mark.parametrize("ended_by, why", [
    (ssl.SSLError(1, "wrong version number"), "no secure connection came about there"), (ConnectionResetError(104, "reset"), "was lost"),
    (OSError(113, "No route to host"), "could not be made or was lost"), (asyncio.TimeoutError(), "did not answer in time")])
def test_the_rarer_ways_are_said_as_well(wraps, ended_by, why):
    """asyncio's timeout is a class of its own on Python 3.10, and nothing was said of the host there."""
    assert why in unreached.said("https://a.example", wraps(ended_by))


def _from(exc):
    wrapped = RuntimeError("what the library says")
    wrapped.__cause__ = exc
    return wrapped


def test_a_host_that_had_begun_to_answer_is_not_called_silent(tmp_path):
    """Half an answer is somebody: the light read ran out of time after bytes had come, and no word of being out of reach is said of it."""
    with socket.create_server(("127.0.0.1", 0)) as listening:
        def half():
            with contextlib.suppress(OSError):
                connection, _ = listening.accept()
                with connection:
                    connection.recv(65536)
                    connection.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: 500\r\n\r\n{")
                    connection.recv(65536)
        threading.Thread(target=half, daemon=True).start()
        said = _by_a_light_read(f"http://127.0.0.1:{listening.getsockname()[1]}")
    assert "cannot reach" not in said and "cannot establish host compatibility" in said


@pytest.mark.parametrize("runs", [True, False], ids=["its hub runs", "a hub that has ended"])
def test_a_hosts_own_listener_finds_the_hub_that_was_started_again_elsewhere(live_server, tmp_path, runs):
    """`collab host --resume --bind ADDRESS` takes another port, and the host's listener asked only those of before: «reconnecting» for
    minutes, beside a hub that answered. The registry names no hub for it, as for every one that is not on loopback. Nor is a number
    enough: what is recorded of a hub that has ended leads nowhere."""
    now = urlsplit(live_server["base"])
    profile = SessionProfile(session_id="s_test", url="http://127.0.0.1:1", name="alice", host_name="alice", token="t", home=str(tmp_path), is_host=True)
    profile.save(make_current=False)
    routes.remember(profile, {"session_id": "s_test", "public_url": "http://127.0.0.1:1"}, original_url="http://127.0.0.1:1")
    cfg = HubConfig(session_id="s_test", host_name="alice", port=now.port, bind=now.hostname, invite="i", host_token="t", home=str(tmp_path))
    mine = stamp_for(os.getpid())
    cfg.pid, cfg.pid_stamp = mine.pid, mine.encode() if runs else Stamp(pid=mine.pid, started="1", boot=mine.boot).encode()
    cfg.save()
    assert routes.for_resume(profile) == (live_server["base"] if runs else "")
    # NOR WHILE IT STARTS: the port on record is then anybody's to take, and the token would go there.
    cfg.ready_stamp = "starting"
    cfg.save()
    assert routes.for_resume(profile) == ""
    cfg.ready_stamp = cfg.pid_stamp
    cfg.save()
    assert routes.for_resume(profile) == (live_server["base"] if runs else "")
    profile.is_host = False                             # a member with such a file beside it is no host, and asks as before
    assert routes.for_resume(profile) == ""


def _serves(world, capsys, url):
    capsys.readouterr()
    assert world.run("bob", "standby", "serve", "--url", url, "--json") == 1
    return json.loads(capsys.readouterr().out)


def test_a_standby_whose_own_address_says_nothing_is_sent_to_that_address(world, tmp_path, capsys):  # noqa: F811
    """THE REAL COMMAND AND ITS PROCESS. The host is up and looks at the address for five seconds. The standby gave up a moment before it, and
    said that nobody had looked at this machine's address yet."""
    world.standby(serve=False)
    with _silence(tmp_path) as address:
        said = _serves(world, capsys, address)
    assert said["code"] == "route_not_reached" and "leads to this machine's port" in said["detail"], said
    assert "asked from the host, it cannot be reached" in said["detail"], "the host's own word for it"


def test_a_standby_whose_host_is_away_is_sent_to_the_host(world, tmp_path, capsys):  # noqa: F811
    """And the other end, through the same process: the profile that it reads names an address where nobody is."""
    world.standby(serve=False)
    with _nobody(tmp_path) as address:
        SessionProfile(**{**vars(world.bob), "url": address}).save(make_current=False)
        said = _serves(world, capsys, world.old)
    assert said["code"] == "host_not_reached" and "collab status" in said["detail"], said
    assert "leads to this machine's port" not in said["detail"]


def test_the_process_at_a_standbys_address_says_which_end_failed(tmp_path, monkeypatch):
    """What the command above goes by, from a real refusal: a host that is not there, and its reason kept whole."""
    from collab import standby_main
    from collab.client import hub_client, standby
    with _nobody(tmp_path) as address:
        profile = SessionProfile(session_id="s_test", url=address, name="bob", host_name="alice", token="t", home=str(tmp_path))
        monkeypatch.setattr(SessionProfile, "load", classmethod(lambda cls, session: profile))
        monkeypatch.setattr(standby, "Keys", lambda directory: SimpleNamespace(signing=lambda: ("",)))
        monkeypatch.setattr(standby_main, "signed_route", lambda *said: {})          # what it signs is not this test's
        publisher = standby_main.Publisher("s_test", tmp_path, "https://bob.example", None, lambda why: None)
        why = publisher.publish()
        assert publisher.host_away and why.endswith("This request was not sent")
        # A HOST THAT ANSWERS BADLY has the request, and may have looked. Nor does the word of the time before stand on.
        monkeypatch.setattr(hub_client.HubClient, "standby", lambda self, step, body: (_ for _ in ()).throw(HubError("the hub failed while answering (500)")))
        assert "500" in publisher.publish() and not publisher.host_away
        # NOR DOES IT STAND ON once the host refuses in words of its own.
        publisher.host_away = True
        monkeypatch.setattr(hub_client.HubClient, "standby", lambda self, step, body: (_ for _ in ()).throw(
            hub_client.OpRefused(409, "route_not_reached", "it cannot be reached")))
        assert publisher.publish() == "it cannot be reached" and not publisher.host_away
