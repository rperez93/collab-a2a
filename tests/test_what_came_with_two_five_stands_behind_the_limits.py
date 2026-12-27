"""The counts of connections and requests were made on 2.4.4's hub. 2.5.0 added routes – operations, goals, requests for work,
remote targets, a standby's copy, a handoff – and two peers that stay for days: a standby and a listener. Each of the first has to be
counted, and neither of the second cut off."""
from __future__ import annotations

import contextlib
import re
import socket
import threading
import time

import httpx
import pytest

from collab.client import standby
from collab.server import paced
from collab.server.replica import ReplicaError
from test_a_member_that_reads_nothing_holds_little_of_the_hub import _ask_and_read_nothing
from test_a_standby_that_reads_nothing_holds_little_of_the_hub import HEADERS, V1, Hub, pytestmark  # noqa: F401
from test_connections_that_say_nothing_keep_nobody_out import small  # noqa: F401

#: Of each group that 2.5.0 added, so that a sweep of no routes shows nothing.
NEW = {f"{V1}/ops", f"{V1}/goals/{{goal_id}}", f"{V1}/intakes/{{intake_id}}", f"{V1}/remote-targets", f"{V1}/replica/blocks",
       f"{V1}/handoff/finish", f"{V1}/launches/{{op_id}}/invite", f"{V1}/capabilities", f"{V1}/remote-launch"}


def test_every_route_counts_the_requests_of_a_participant(live_server, monkeypatch):
    """A route that is mounted in front of the count, or beside it, is a place where one participant holds as many as it likes.
    With no place for anybody each has to answer that nothing was done – and none does its work first."""
    monkeypatch.setattr(paced, "OPEN", 0)
    monkeypatch.setattr(paced, "WAIT", 0.0)
    asked, let_by = set(), []
    with httpx.Client(base_url=live_server["base"], timeout=20,
                      headers={**HEADERS, "Authorization": f"Bearer {live_server['host_token']}"}) as client:
        for route in live_server["app"].routes:
            path = getattr(route, "path", "")
            for method in sorted(getattr(route, "methods", None) or {"GET", "POST"}):
                r = client.request(method, re.sub(r"{[^}]*}", "x", path) or "/", json={} if method in ("POST", "PUT", "PATCH") else None)
                asked.add(path)
                if r.status_code != 503 or method != "HEAD" and "nothing was done of this one" not in r.text:
                    let_by.append((method, path, r.status_code))
    assert not NEW - asked, f"not asked: {NEW - asked}"
    # Read as a stranger's by whoever asks, with a token or without: it is counted as nobody's.
    assert let_by == [("GET", "/.well-known/agent-card.json", 200)], let_by


def _feed(hub, heard):  # noqa: F811
    """bob's listener's feed, as it stays open for days."""
    with contextlib.suppress(httpx.HTTPError), httpx.stream(
            "GET", f"{hub.cfg.local_url}{V1}/events", timeout=60,
            headers={**HEADERS, "Authorization": "Bearer bob-token", "Last-Event-ID": "999999"}) as r:
        for line in r.iter_lines():
            heard.append(line)
            if "the last of them" in line:
                return
    heard.append("CUT")


def test_a_standbys_rounds_and_a_listeners_feed_outlive_a_flood_of_strangers(small):  # noqa: F811
    """A hub with 256 places, and strangers who come again as soon as they are let go. The round is the longest thing a 2.5.0
    member does with a hub, and the feed the quietest. A single request may fail in this and be sent again, as the notes say: each
    connection begins with a question that carries no token, and is a stranger's until then."""
    heard, stop, came, rounds, again = [], threading.Event(), [0], [], []

    def persist(what):
        for _ in range(8):
            try:
                return what()
            except (httpx.HTTPError, ReplicaError) as exc:
                again.append(repr(exc))
        raise AssertionError(again)

    def say(text):
        r = persist(lambda: httpx.post(f"{small.cfg.local_url}{V1}/messages", timeout=20, json={"text": text, "room": "general"},
                                       headers={**HEADERS, "Authorization": f"Bearer {small.cfg.host_token}"}))
        assert r.status_code == 200, r.text
    feed = threading.Thread(target=_feed, args=(small, heard), daemon=True)
    feed.start()

    def stranger():
        held = []
        while not stop.is_set():
            with contextlib.suppress(OSError):
                held.append(socket.create_connection(("127.0.0.1", small.cfg.port), timeout=5))
                came[0] += 1
            if len(held) > 1000:
                held.pop(0).close()
            stop.wait(0.004)
        for s in held:
            s.close()
    # ONE, some 200 a second. Four of them without a pause, 1,600 a second on 256 places, are the flood that does delay
    # everybody while it lasts: 8 of 8 tries of a round failed.
    flood = [threading.Thread(target=stranger, daemon=True)]
    [t.start() for t in flood]
    try:
        time.sleep(1)
        while len(rounds) < 6:
            say(f"round {len(rounds)}")
            began = time.monotonic()
            assert persist(lambda: standby.one_round(small.bob)).state.ready
            rounds.append(time.monotonic() - began)
            time.sleep(2)
        say("the last of them")
        feed.join(10)
    finally:
        stop.set()
        [t.join(10) for t in flood]
    print(f"\n{came[0]} strangers' connections; {len(rounds)} rounds, the longest {max(rounds):.2f} s, {len(again)} requests sent again; the feed heard {len(heard)} lines")
    assert came[0] > 1000 and len(rounds) == 6, "else this tries nothing"
    assert len(again) <= len(rounds), again
    assert not feed.is_alive() and "CUT" not in heard, heard[-3:]
    texts = " ".join(heard)
    assert all(f"round {n}" in texts for n in range(len(rounds))), "and nothing was missed"


@pytest.mark.parametrize("path", ["/events", "/history?limit=20"], ids=["feeds whose other end is gone", "answers nobody takes"])
def test_a_standby_whose_places_are_all_taken_still_has_its_round(small, path):  # noqa: F811
    """After a broken line, all of them its own: of the feeds the oldest makes room at once, of the answers one that hangs."""
    _ask_and_read_nothing(small, paced.OPEN, path=path)
    time.sleep(1)
    began = time.monotonic()
    assert standby.one_round(small.bob).state.ready
    print(f"\na round after {time.monotonic() - began:.1f} s")
