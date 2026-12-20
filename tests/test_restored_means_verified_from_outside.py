"""«Restored» means verified from outside: the route probe, the hub half (M5.5).

HUB HALF ONLY: restore on resume, `url-changed` verified before adoption and
the standby fallback are the daemon lane's and are NOT built or covered here;
this file holds the probe they will call and the hub's own route check.

A live tunnel process is not a working route, so the hub asks its own public
address which session answers — with no credentials, no redirects, and three
bounds. These tests run the probe against the REAL app on loopback and
against local fakes of a public side (no tunnel, no network), and hold:

* `/identity` answers `{session_id, term}` to anybody, discloses nothing the
  public agent card does not, and is rate-bounded per address like /join;
* the probe sends no bearer, no cookie, no query and no fragment, and never
  follows a redirect;
* each verdict: verified; wrong session at address; unreachable (a closed
  port, a 404, a silent server); bad answer (a flood, not JSON);
* the watcher's cadence: a minute while the route holds, 5 s doubling to 5
  min while it does not.

COST OF ONE PROBE (X0.6's route-check half), measured 2026-12-19 on this
machine, client and in-process fake together, three runs:
  healthy (the real app)  0.0055–0.019 s wall, 0.005–0.019 s CPU (the
                          first run cold);
  flooding fake           0.0055–0.0063 s wall and CPU, stopped at 4 KiB;
  silent fake             5.000 s wall (the deadline), 0.013 s CPU.
At the watcher's cadence — one probe a minute while healthy — that is about
0.4 s of CPU an hour (1.1 s if every probe were cold). A route that stays
down is probed at most 17 times in its first hour (after 5, 10, 20, 40, 80,
160 s, then every 300 s; the watcher wakes every 15 s, so each wait rounds
up to that): about 85 s spent waiting on a silent address, 0.2 s of CPU.
"""

from __future__ import annotations

import resource
import socket
import threading
import time

import httpx
import pytest

from collab.server import route_probe
from collab.server.route_probe import Verdict, Watcher, probe, target


def _serve(handler):
    """A local stand-in for the public side: `handler(conn, request)`."""
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(8)
    stop = threading.Event()
    seen: list[bytes] = []

    def loop():
        server.settimeout(0.2)
        while not stop.is_set():
            try:
                conn, _ = server.accept()
            except OSError:
                continue
            def one(conn=conn):
                try:
                    request = conn.recv(65536)
                    seen.append(request)
                    handler(conn, request, stop)
                except OSError:
                    pass
                finally:
                    conn.close()
            threading.Thread(target=one, daemon=True).start()
    threading.Thread(target=loop, daemon=True).start()
    return f"http://127.0.0.1:{server.getsockname()[1]}", seen, lambda: (stop.set(), server.close())


def _answer(body: bytes, status: str = "200 OK", extra: bytes = b""):
    def handler(conn, request, stop):
        conn.sendall(b"HTTP/1.1 " + status.encode() + b"\r\ncontent-type: application/json\r\n"
                     + extra + b"content-length: " + str(len(body)).encode()
                     + b"\r\nconnection: close\r\n\r\n" + body)
    return handler


def _silent(conn, request, stop):
    stop.wait(30)


def _flood(conn, request, stop):
    conn.sendall(b"HTTP/1.1 200 OK\r\ncontent-type: application/json\r\n\r\n")
    while not stop.is_set():
        conn.sendall(b"x" * 65536)


def _cost(fn):
    before = resource.getrusage(resource.RUSAGE_SELF)
    began = time.monotonic()
    result = fn()
    after = resource.getrusage(resource.RUSAGE_SELF)
    cpu = (after.ru_utime + after.ru_stime) - (before.ru_utime + before.ru_stime)
    return result, time.monotonic() - began, cpu


# --- /identity -----------------------------------------------------------------

def test_identity_says_only_what_the_public_card_already_does(live_server):
    base = live_server["base"]
    said = httpx.get(base + "/ext/collab/v1/identity")
    assert said.status_code == 200
    assert said.json() == {"session_id": "s_test", "term": 1}
    card = httpx.get(base + "/.well-known/agent-card.json").text
    assert "s_test" in card, "the session id is already public in the card"


def test_identity_is_rate_bounded_per_address(live_server):
    base = live_server["base"]
    codes = [httpx.get(base + "/ext/collab/v1/identity").status_code for _ in range(61)]
    assert codes[:60] == [200] * 60 and codes[60] == 429


# --- what the probe sends -------------------------------------------------------

def test_the_target_drops_credentials_query_and_fragment():
    assert target("https://user:secret@x.example/base/?invite=k#inv_abc") == \
        "https://x.example/base/ext/collab/v1/identity"
    assert target("ftp://x.example") is None and target("not a url") is None


def test_the_probe_sends_no_credentials_and_follows_no_redirect():
    elsewhere, hit, close_elsewhere = _serve(_answer(b'{"session_id":"s_test","term":1}'))
    base, seen, close = _serve(_answer(b"", "302 Found",
                                       b"location: " + elsewhere.encode() + b"/\r\n"))
    try:
        verdict = probe(base + "/?invite=secret#inv_x", "s_test")
    finally:
        close()
        close_elsewhere()
    assert verdict.state == route_probe.REDIRECTED and not hit, "never followed"
    request = seen[0].lower()
    assert request.startswith(b"get /ext/collab/v1/identity http/1.1")
    assert b"authorization" not in request and b"cookie" not in request
    assert b"secret" not in request and b"inv_x" not in request


# --- the verdicts ----------------------------------------------------------------

def test_the_real_hub_is_verified_and_another_session_is_refused(live_server):
    (verdict, wall, cpu) = _cost(lambda: probe(live_server["base"], "s_test"))
    assert verdict == Verdict("verified", "public path verified from host", verdict.wall)
    assert wall < 1 and cpu < 0.5, (wall, cpu)
    assert probe(live_server["base"], "s_other").state == route_probe.WRONG_SESSION


def test_a_closed_port_and_a_404_are_unreachable():
    probe_socket = socket.socket()
    probe_socket.bind(("127.0.0.1", 0))
    port = probe_socket.getsockname()[1]
    probe_socket.close()
    assert probe(f"http://127.0.0.1:{port}", "s_test").state == route_probe.UNREACHABLE
    base, _, close = _serve(_answer(b"{}", "404 Not Found"))
    try:
        assert probe(base, "s_test") .detail == "answered 404"
    finally:
        close()


def test_a_silent_address_costs_the_deadline_and_nothing_else():
    base, _, close = _serve(_silent)
    threads = threading.active_count()
    try:
        verdict, wall, cpu = _cost(lambda: probe(base, "s_test"))
    finally:
        close()
    assert verdict.state == route_probe.UNREACHABLE and "no answer within 5 s" in verdict.detail
    assert 4.9 < wall < 5.5 and cpu < 0.2, (wall, cpu)
    deadline = time.monotonic() + 6
    while threading.active_count() > threads and time.monotonic() < deadline:
        time.sleep(0.1)
    assert threading.active_count() <= threads, "the probe's reader did not end"


def test_a_flooding_address_stops_at_4_kib():
    base, _, close = _serve(_flood)
    try:
        verdict, wall, cpu = _cost(lambda: probe(base, "s_test"))
    finally:
        close()
    assert verdict.state == route_probe.BAD_ANSWER and "4096 bytes" in verdict.detail
    assert wall < 1 and cpu < 0.5, (wall, cpu)


def test_an_answer_that_is_not_an_identity_is_a_bad_answer():
    for body in (b"<html>tunnel offline</html>", b'{"status":"ok"}'):
        base, _, close = _serve(_answer(body))
        try:
            assert probe(base, "s_test").state == route_probe.BAD_ANSWER
        finally:
            close()


# --- the watcher's cadence --------------------------------------------------------

def test_the_watcher_probes_a_minute_apart_and_backs_off_to_five_minutes():
    w = Watcher()
    assert w.due(0) and w.state() == {"state": "unchecked"}
    down = Verdict(route_probe.UNREACHABLE, "no answer within 5 s", 5.0)
    waits = []
    for n in range(9):
        w.record(down, 1000.0)
        waits.append(w.next_at - 1000.0)
    assert waits == [5, 10, 20, 40, 80, 160, 300, 300, 300]
    w.record(Verdict(route_probe.VERIFIED, "ok", 0.01), 2000.0)
    assert w.next_at == 2060.0 and w.failures == 0 and w.state()["state"] == "verified"


@pytest.mark.parametrize("url", ["", "javascript:alert(1)", "http://"])
def test_a_url_that_is_not_an_address_is_a_bad_answer_without_a_request(url):
    assert probe(url, "s_test").state == route_probe.BAD_ANSWER



def test_the_served_state_is_ages_never_the_hubs_clock():
    """`at`/`next_at` are monotonic seconds on the hub's machine; a client can
    subtract nothing from them. The snapshot carries ages instead."""
    w = Watcher()
    w.record(Verdict(route_probe.VERIFIED, "ok", 0.01), 1000.0)
    shown = w.state(now=1012.5)
    assert shown["age_s"] == 12.5 and shown["next_in_s"] == 47.5
    assert "at" not in shown and "next_at" not in shown
    assert w.state(now=5000.0)["next_in_s"] == 0.0, "never negative"
