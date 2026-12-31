"""`collab recv --repair` asked for 200 events and read 8 MiB. The hub counted events and not bytes: 200 learnings at their limit are 14 MB, and the
page was refused each time it was asked for. `/history` is asked for 500, of which 32 MiB are read, and 500 of the largest messages are 56.

A hub ends its page by size. A client that is sent too large a page of `/replay` all the same asks for half of it."""

from __future__ import annotations

import json
import tracemalloc

import pytest

from collab.client import hub_client
from collab.client.hub_client import HubClient, TooLarge
from collab.client.inbox import Inbox
from collab.client.recovery import repair_inbox
from collab.compatibility import request_headers
from collab.config import SessionProfile
from collab.learnings import MARKER, MAX_BODY, MAX_DESCRIPTION, MAX_TITLE
from collab.protocol import KIND_CHAT, Envelope
from collab.server.store import PAGE_BYTES, Store

FACE = "\U0001F600"
LEARNING = {MARKER: {"slug": "one", "title": FACE * MAX_TITLE, "description": FACE * MAX_DESCRIPTION, "body": FACE * MAX_BODY, "tags": [], "type": "note"}}


def _said(store, many, words=""):
    """Seqs of so many learnings at their limit, by somebody else."""
    return [store.append(Envelope(kind=KIND_CHAT, sender="ann", sender_id="p_ann", room="general", text=f"{i} {words}", body=LEARNING)).seq
            for i in range(many)]


@pytest.fixture
def by_number(monkeypatch):
    """A hub that counts events alone, as every one did up to 2.5."""
    page = Store.since_page
    monkeypatch.setattr(Store, "since_page", lambda self, *a, **k: page(self, *a, **{**k, "max_bytes": 0}))


@pytest.fixture
def asked(monkeypatch):
    """(path, rows, whether it was too large) of each page that a client asked for."""
    out = []

    def seen(real, at):
        def one(self, *a, **k):
            path, rows = a[at], (k.get("params") or {}).get("limit")
            try:
                got = real(self, *a, **k)
            except TooLarge:
                out.append((path.rpartition("/")[2], rows, True))
                raise
            if rows:
                out.append((path.rpartition("/")[2], rows, False))
            return got
        return one
    monkeypatch.setattr(HubClient, "_request", seen(HubClient._request, 1))
    monkeypatch.setattr(HubClient, "_bounded_get", seen(HubClient._bounded_get, 0))
    return out


@pytest.fixture
def host(live_server, tmp_path):
    profile = SessionProfile(session_id="s", url=live_server["base"], name="alice", host_name="alice", token=live_server["host_token"],
                             home=str(tmp_path / "home"))
    with HubClient(live_server["base"], live_server["host_token"]) as hub:
        yield live_server["store"], hub, profile


def _repaired(host):
    store, hub, profile = host
    seqs = _said(store, 200)
    box = Inbox(profile.dir)
    box.record(store.append(Envelope(kind="system", text="what the listener has")))         # and the 200 are a hole before it
    box.close()
    result = repair_inbox(profile, hub)
    box = Inbox(profile.dir)
    have = [e.seq for e in box.after(0, 1000) if e.kind == KIND_CHAT]
    box.close()
    assert result["complete"] and [n for n in result["recovered_seqs"] if n in set(seqs)] == seqs == have


def test_a_member_that_was_away_gets_every_learning_once_and_in_order(host, asked):
    _repaired(host)
    assert asked and not any(large for _, _, large in asked), "the hub sent one that is refused"


def test_and_from_a_hub_that_ends_a_page_by_number_alone(host, by_number, asked):
    _repaired(host)
    assert [(rows, large) for _, rows, large in asked][:3] == [(200, True), (100, False), (100, False)], "and it keeps to the size that was read"


def test_the_feed_gives_them_all_too(live_server):
    """The listener's own way back: one event at a time, over pages that the hub reads by size as well."""
    import httpx
    seqs, got = _said(live_server["store"], 60), []
    with httpx.stream("GET", live_server["base"] + "/ext/collab/v1/events", timeout=20,
                      headers=request_headers(live_server["host_token"], {"Last-Event-ID": str(live_server["store"].max_seq() - 60)})) as feed:
        for line in feed.iter_lines():
            if line.startswith("id:"):
                got.append(int(line[3:]))
            if line == "event: ready":
                break
    assert got == seqs


def test_the_newest_five_hundred_are_read_whole(host, asked):
    store, hub, _ = host
    seqs = _said(store, 520, "w" * 7000)
    assert [e.seq for e in hub.history(limit=500)] == seqs[-500:]
    assert not any(large for _, _, large in asked)
    assert [e.seq for e in hub.history(limit=3)] == seqs[-3:]


def test_one_alone_is_served_whatever_its_size(client, host_headers, session):
    """Else nobody would come past it."""
    store = session["store"]
    big = store.append(Envelope(kind="system", text="x" * (PAGE_BYTES + 10))).seq
    after = store.append(Envelope(kind=KIND_CHAT, text="behind it")).seq
    page = client.get("/ext/collab/v1/replay", headers=host_headers, params={"after": big - 1}).json()
    assert [e["seq"] for e in page["events"]] == [big] and page["cursor"] == big and page["through"] == after
    newest = client.get("/ext/collab/v1/history", headers=host_headers).json()
    assert [e["seq"] for e in newest["events"]] == [after] and newest["before"] == after
    older = client.get("/ext/collab/v1/history", headers=host_headers, params={"before": after}).json()
    assert older["events"][-1]["seq"] == big
    full = client.get("/ext/collab/v1/history", headers=host_headers, params={"limit": 1}).json()
    assert [e["seq"] for e in full["events"]] == [after] and "before" not in full, "as many as were asked for: there is no page behind it"


def test_events_that_are_hidden_end_a_page_and_not_the_history(client, session):
    """They are held in the hub's memory as the others are. What is behind them is still found."""
    from test_hub import _join
    store = session["store"]
    bob = _join(client, session)["token"]
    mine = store.append(Envelope(kind=KIND_CHAT, sender="alice", room="general", text="for everybody")).seq
    for _ in range(60):
        store.append(Envelope(kind=KIND_CHAT, sender="alice", sender_id="p_a", to="cy", to_id="p_c", text="hidden", body=LEARNING))
    first = client.get("/ext/collab/v1/history", headers=request_headers(bob)).json()
    assert first["events"] == [] and first["before"] > mine
    hub = HubClient("http://hub", bob)
    hub._request = lambda method, path, *, maximum, params: client.get(path, headers=request_headers(bob), params=params).json()
    assert mine in [e.seq for e in hub.history(limit=50)]
    hub.close()


def test_a_page_takes_little_of_the_hubs_memory(session):
    """Fetched whole they were 129 MiB, for each who asked, and a history of a longer log 323."""
    store = session["store"]
    seqs = _said(store, 500)
    for ask in (lambda: store.since_page(0, limit=500)[0], lambda: store.history_page(limit=500)[0]):
        tracemalloc.start()
        assert 1 <= len(ask()) < len(seqs)
        peak = tracemalloc.get_traced_memory()[1]
        tracemalloc.stop()
        assert peak < 24 * 1024 * 1024, f"{peak:,}"


@pytest.mark.parametrize("says, times", [(lambda n: 7, 2), (lambda n: 10 ** 9 + n, 2), (lambda n: "no", 1), (lambda n: -1, 1), (lambda n: True, 1)],
                         ids=["the same", "further on", "words", "less than none", "yes"])
def test_a_hub_that_names_no_way_back_is_asked_no_further(says, times):
    """It names where the next page begins, and is not believed that there is one."""
    hub, n = HubClient("http://hub", "token"), []

    def one(method, path, *, maximum, params):
        n.append(params)
        assert len(n) < 5
        return {"events": [Envelope(kind=KIND_CHAT, text="one", seq=7).to_dict()], "before": says(len(n))}
    hub._request = one
    assert hub.history(limit=50) and len(n) == times
    hub.close()


def test_nor_one_that_always_names_an_older_page_with_nothing_in_it(monkeypatch):
    """Each is a step further back, and there is no number of them."""
    hub, now = HubClient("http://hub", "token"), [0.0]
    monkeypatch.setattr(hub_client.time, "monotonic", lambda: now[0])

    def one(method, path, *, maximum, params):
        now[0] += 10
        assert now[0] < 1000
        return {"events": [], "before": 10 ** 6 - int(now[0])}
    hub._request = one
    with pytest.raises(TooLarge, match="the history did not end within 120 seconds"):
        hub.history(limit=50)
    assert now[0] == 130
    hub.close()


def test_a_hub_that_floods_is_not_asked_for_ever(monkeypatch):
    """Down to one event, and within one time for all of them."""
    hub, now, rows = HubClient("http://hub", "token"), [0.0], []
    monkeypatch.setattr(hub_client.time, "monotonic", lambda: now[0])

    def flood(path, *, params, maximum, label):
        rows.append(params["limit"])
        now[0] += took
        raise TooLarge("too large")
    hub._bounded_get = flood
    took = 0.0
    with pytest.raises(TooLarge):
        hub.replay_page()
    assert rows == [200, 100, 50, 25, 12, 6, 3, 1]
    took, hub._rows = 8.0, 0
    rows.clear()
    with pytest.raises(TooLarge):
        hub.replay_page()
    assert rows == [200, 100]
    hub.close()


def test_the_largest_message_is_what_the_size_was_set_against():
    """If one grows past it, a page is one message, and what is read of it has to be looked at again."""
    one = Envelope(kind=KIND_CHAT, text=FACE * 8000, body=LEARNING, seq=1).to_dict()
    assert len(json.dumps(one)) * 10 < PAGE_BYTES
