"""M5.5 at `collab resume` and `collab status`: what a person is told of the public address.

The public side is a socket on loopback that keeps what it is sent, byte for byte; the question to it is the hub's
own probe and its own watcher. No tunnel is started by anything here.
"""
from __future__ import annotations

import json
import socket
import threading
import time

import pytest

from collab.client import public_route
from collab.server.route_probe import Watcher, clock, probe

SESSION, SECRETS = "s_test", ("host-token", "INVITE-CODE", "Authorization", "Cookie")


class Public:
    """What answers at the public address."""

    def __init__(self, answer):
        self.answer, self.heard = answer, []
        self.socket = socket.create_server(("127.0.0.1", 0))
        self.url = f"http://127.0.0.1:{self.socket.getsockname()[1]}/s/x?invite=INVITE-CODE#INVITE-CODE"
        self.thread = threading.Thread(target=self.serve, daemon=True)
        self.thread.start()

    def serve(self):
        while True:
            try:
                peer, _ = self.socket.accept()
            except OSError:
                return
            with peer:
                self.heard.append(peer.recv(65536))
                if self.answer is None:
                    continue
                status, body = self.answer
                extra = "Location: https://elsewhere.example/\r\n" if status == 302 else ""
                peer.sendall(f"HTTP/1.1 {status} X\r\n{extra}Content-Length: {len(body)}\r\nConnection: close\r\n\r\n{body}".encode())

    def close(self):
        self.socket.shutdown(socket.SHUT_RDWR)      # `close` alone leaves the accept waiting
        self.socket.close()
        self.thread.join(5)


def _identity(session=SESSION):
    return 200, json.dumps({"session_id": session, "term": 1})


def _hub(public):
    """The host's snapshot, as a hub that asks its public address builds it."""
    watcher = Watcher()

    def fetch():
        if watcher.due(clock()):
            watcher.record(probe(public.url, SESSION, deadline=1.0), clock())
        return {"route_check": watcher.state()}
    return fetch


@pytest.fixture
def public():
    made = []

    def start(answer):
        made.append(Public(answer))
        return made[-1]
    yield start
    [p.close() for p in made]


@pytest.mark.parametrize("answer, ends, words", [
    (_identity(), "verified", "public address: verified from the host"),
    (_identity("s_other"), "wrong_session", "answers for ANOTHER SESSION"),
    (None, "unavailable", "nothing answered at the public address"),
    ((302, ""), "unavailable", "points somewhere else"),
    ((200, "<html>"), "unavailable", "is not a hub"),
    ((429, ""), "unavailable", "too many others are asking")],
    ids=["verified", "another session", "unreachable", "redirected", "a bad answer", "rate limited"])
def test_each_way_it_can_be_is_said_and_no_credential_leaves(public, answer, ends, words):
    side, said = public(answer), []
    assert public_route.follow(_hub(side), said.append, waits=0.8, says_every=0.2, asks_every=0.1) == ends
    assert said[0].startswith("public address: waiting for the hub") and words in said[-1]
    if ends == "unavailable":
        assert said[-1].startswith("Session resumed locally – remote access unavailable: ") and " · next try " in said[-1]
    assert side.heard and not [s for s in SECRETS for raw in side.heard if s.lower().encode() in raw.lower()]


def test_a_tunnel_that_comes_back_meanwhile_is_seen():
    said = []
    down = {"state": "unreachable", "detail": "the tunnel is not running", "next_in_s": 0.0}
    answers = [down] * 4 + [{"state": "verified", "age_s": 0.1}]
    assert public_route.follow(lambda: {"route_check": answers.pop(0)}, said.append, waits=5, says_every=0.05,
                               asks_every=0.1) == "verified"
    assert any(line == "  still waiting: nothing answered at the public address (the tunnel is not running)" for line in said)


def test_a_local_session_is_said_to_be_one_and_nothing_is_waited_for():
    said = []
    assert public_route.follow(lambda: pytest.fail("asked"), said.append, local_only=True) == "local"
    assert len(said) == 1 and "local only" in said[0]


@pytest.mark.parametrize("fetch", ["silent", "refuses", "nonsense"])
def test_a_hub_that_does_not_say_holds_nobody_past_the_time(fetch):
    gate = threading.Event()
    asks = {"silent": lambda: gate.wait(30), "refuses": lambda: 1 / 0, "nonsense": lambda: [1]}[fetch]
    said, began = [], time.monotonic()
    before, cpu = threading.active_count(), time.process_time()
    try:
        assert public_route.follow(asks, said.append, waits=0.6, says_every=0.2, asks_every=0.05) == "unavailable"
        assert time.monotonic() - began < 1.5 and "the hub did not say" in said[-1]
        assert threading.active_count() <= before + 1, "one question at a time"
        assert time.process_time() - cpu < 0.3
    finally:
        gate.set()


def test_ctrl_c_ends_the_waiting_and_nothing_else():
    said = []

    def say(line):
        said.append(line)
        if "still waiting" in line:
            raise KeyboardInterrupt
    assert public_route.follow(lambda: {"route_check": {"state": "unchecked"}}, say, waits=5, says_every=0.05) == "left"
    assert "the session is resumed" in said[-1]


def test_an_old_yes_is_not_a_yes():
    """A hub that was up all along may have asked before the lid was closed."""
    said = []
    old = {"route_check": {"state": "verified", "age_s": 4000.0, "next_in_s": 3}}
    assert public_route.follow(lambda: old, said.append, waits=0.2) == "unavailable"
    assert "was reached before this" in said[-1]


@pytest.mark.parametrize("check, line", [
    ({"state": "verified", "age_s": 4.0}, "public route: verified from the host 4 s ago"),
    ({"state": "unreachable", "detail": "refused", "age_s": 2.0, "failures": 3, "next_in_s": 9.0}, "public route: UNREACHABLE (3 tries, next in 9 s)"),
    (None, "")])
def test_the_status_line_is_healths(check, line):
    said = public_route.status_line({"route_check": check} if check else {}, now=0.0)
    assert said.startswith(line) and bool(said) is bool(line)


# -- after a real resume's records -----------------------------------------------------------

@pytest.fixture
def resumed(live_server, tmp_path):
    """The records a resume leaves, for a hub that is up; the hub's own watcher says how its address is."""
    from collab.config import SessionProfile
    from collab.server.session import HubConfig
    host = next(p for p in live_server["store"].participants() if p.is_host)
    profile = SessionProfile(session_id=SESSION, url=live_server["base"], name=host.name, host_name=host.name,
                             token=live_server["host_token"], home=str(tmp_path), is_host=True, participant_id=host.id)
    profile.save(make_current=False)

    def write(*, is_host=True, **fields):
        import dataclasses
        profile.is_host = is_host
        profile.save(make_current=False)
        known = {"session_id": SESSION, "home": str(tmp_path), "public_url": "https://x.example"}
        names = {f.name: f for f in dataclasses.fields(HubConfig)}
        for name, field in names.items():
            if name not in known and field.default is dataclasses.MISSING and field.default_factory is dataclasses.MISSING:
                known[name] = 0 if "int" in str(field.type) else ""
        HubConfig(**{**known, **fields}).save()
        return tmp_path
    write.watcher = live_server["app"].state.route_check
    return write


def _after(home, **limits):
    said = []
    return public_route.after_resume(SESSION, home, said.append, waits=1.5, asks_every=0.1, **limits), said


def test_the_hosts_hub_is_asked_with_its_own_token_and_its_verdict_is_said(resumed):
    from collab.server.route_probe import Verdict
    resumed.watcher.record(Verdict("verified", "", 0.1), clock())
    ends, said = _after(resumed())
    assert ends == "verified" and said[-1] == "public address: verified from the host"
    resumed.watcher.record(Verdict("unreachable", "refused", 0.1), clock())
    ends, said = _after(resumed())
    assert ends == "unavailable" and "nothing answered at the public address (refused) · next try " in said[-1]


@pytest.mark.parametrize("fields, ends, words", [
    ({"is_host": False}, "", None),
    ({"public_url": ""}, "local", "no public address"),
    ({"public_url": "", "no_tunnel": True, "tunnel_error": "old"}, "local", "no public address"),
    ({"public_url": "", "tunnel_error": "ERR_NGROK_334\x1b[2J: the endpoint is online"}, "unavailable", "ERR_NGROK_334")],
    ids=["a guest", "local", "kept local", "a tunnel that said no"])
def test_where_there_is_nothing_to_wait_for_nothing_is_waited_for(resumed, fields, ends, words):
    began = time.monotonic()
    got, said = _after(resumed(**fields))
    assert got == ends and time.monotonic() - began < 1 and len(said) == (words is not None)
    assert words is None or (words in said[0] and "\x1b" not in said[0])


def test_a_record_that_cannot_be_read_does_not_undo_the_resume(tmp_path, monkeypatch):
    from collab.server.session import HubConfig
    monkeypatch.setattr(HubConfig, "load", classmethod(lambda cls, *a: 1 / 0))
    ends, said = _after(tmp_path)
    assert ends == "" and "ZeroDivisionError" in said[0]


# -- a member whose only address died ----------------------------------------------------------

@pytest.mark.parametrize("failures, is_host, moved, says", [
    (8, False, "", "ask them for a fresh link"), (7, False, "", ""), (8, True, "", ""),
    (8, False, "http://127.0.0.1:9", "nothing to ask anyone")])
def test_a_member_whose_address_died_is_told_to_ask_for_a_fresh_link(failures, is_host, moved, says):
    from types import SimpleNamespace as S
    from collab.client.daemon import Daemon
    hint = Daemon._hint(S(state="reconnecting", failures=failures, profile=S(is_host=is_host), _hub_address=lambda: moved,
                          _away_since=None))
    assert says in hint and bool(hint) is bool(says)
