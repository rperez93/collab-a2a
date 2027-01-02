"""A member that was cut off in silence stood in the roster as online for 471 seconds, and nobody had noticed when the
measurement ended (through a real tunnel, 2026-12-27). Its feed goes to a program on the hub's own machine there, and that
one stays connected.

What the hub knows is when it last heard from somebody, and that is what it says: `not_heard_since`, beside `connected` and
`present`, which mean what they did. This file holds the hub's side: whom it judges, by which patience, and when not.
"""
from __future__ import annotations

import resource
import sys
import time

import httpx
import pytest

from collab import roster_clocks
from collab.compatibility import request_headers
from collab.protocol import EXT_PREFIX
from collab.server import last_heard as L


class Clock:
    def __init__(self):
        self.at = 1000.0

    def __call__(self):
        return self.at


@pytest.fixture
def heard():
    clock = Clock()
    made = L.LastHeard(clock=clock, wall=lambda: 5_000_000 + clock.at)
    made.clock = clock
    return made


def _on(heard, seconds, *, by="ann", every=3.0):
    """So much later, while the hub goes on hearing from `by`."""
    until = heard.clock.at + seconds
    while heard.clock.at < until:
        heard.clock.at = min(until, heard.clock.at + every)
        heard.heard(by)


def test_a_member_is_named_after_its_patience_and_no_more_once_it_is_heard(heard):
    heard.reads_every("bob", 3)
    heard.heard("bob")
    at = heard.clock.at
    _on(heard, L.LEAST)
    assert heard.not_since("bob") is None, "at the very edge it is still in its patience"
    _on(heard, 1)
    assert heard.not_since("bob") == 5_000_000 + at
    _on(heard, 300)
    assert heard.not_since("bob") == 5_000_000 + at, "a moment, and not a length: the roster is the same as before it"
    heard.heard("bob")
    assert heard.not_since("bob") is None


def test_one_at_the_very_edge_changes_once_in_each_of_its_silences(heard):
    """Heard every 61 seconds, it is in and out: once a minute at the most, whoever looks and however often."""
    heard.reads_every("bob", 3)
    changes, last = 0, None
    for _ in range(10):
        heard.heard("bob")
        for _ in range(61):
            _on(heard, 1, every=1)
            now = heard.not_since("bob") is not None
            changes, last = changes + (last is not None and now != last), now
    assert changes == 19, "in and out, ten times"


def test_one_that_reads_every_five_minutes_has_twenty(heard):
    """`participant_refresh_interval` may be set to 300: by a minute's patience it would be passed over nearly always."""
    heard.reads_every("bob", 300)
    heard.heard("bob")
    _on(heard, 1200)
    assert heard.not_since("bob") is None
    _on(heard, 1)
    assert heard.not_since("bob") is not None


def test_whoever_has_not_said_how_often_it_reads_is_not_judged(heard):
    """A client that reads no roster, and a collab of before: judged by their feed, as they were."""
    heard.heard("bob")
    _on(heard, 5000)
    assert heard.not_since("bob") is None
    assert heard.not_since("nobody") is None


def test_what_a_member_said_of_itself_ends_with_its_feed(heard):
    heard.reads_every("bob", 3)
    heard.heard("bob")
    heard.left("bob")
    heard.heard("bob")                                      # a command it types, with no listener
    _on(heard, 500)
    assert heard.not_since("bob") is None


@pytest.mark.parametrize("said, taken", [("3", 3), ("1", 1), ("300", 300), ("0", None), ("301", None), ("-3", None), ("3.5", None), ("", None),
                                         ("٣", None), ("9" * 5000, None), (None, None), (" 3", None)])
def test_a_rhythm_is_a_whole_number_within_the_settings_bounds(said, taken):
    """It comes from a member: one that says «a year» would never be missed, and that is not its to say."""
    assert L.rhythm(said) == taken


def test_a_hub_that_was_held_up_for_ninety_seconds_calls_nobody_silent(heard):
    """Its loop held, or its machine asleep. It heard nobody meanwhile, and everybody would have been gone at once."""
    for who in ("bob", "cal"):
        heard.reads_every(who, 3)
        heard.heard(who)
    heard.clock.at += 90
    assert heard.not_since("bob") is None, "asked before anything else was done: a rule on a timer of the hub's"
    heard.heard("cal")
    assert heard.not_since("bob") is None
    _on(heard, L.LEAST, by="cal")
    assert heard.not_since("bob") is None, "his whole patience again, from when the hub went on"
    _on(heard, 1, by="cal")
    assert heard.not_since("bob") is not None, "and no more than that"


def test_a_quiet_hub_that_writes_to_its_feeds_is_not_one_that_was_held_up(heard):
    """Members that read every five minutes leave long gaps between them: the hub's own line to each feed, every 15 s, says that
    it was there. Without it nobody was ever missed in such a session."""
    heard.reads_every("bob", 3)
    heard.heard("bob")
    for _ in range(6):
        heard.clock.at += 15
        heard.served()
    assert heard.not_since("bob") is not None


def test_the_bounds_stand_to_each_other_as_they_were_reasoned():
    from collab.client import daemon
    from collab.server import events
    assert L.STALLED >= 2 * events.KEEPALIVE_SECONDS
    assert L.LEAST > daemon.READ_TIMEOUT, "a listener that hears nothing comes back before it is missed"
    assert L.ROUNDS * L.SLOWEST == 1200


def test_what_it_costs(monkeypatch):
    """Measured here (2026-12-27, Python 3.13.18, a busy machine): 0.40 to 0.46 µs of processor for each request; 1,440 bytes
    for 8 members, 2,272 for 12, 35,552 for 200. The bounds are for a slower machine, not for a slower way."""
    for members in (8, 12, 200):
        made = L.LastHeard()
        names = [f"p_{n:012d}" for n in range(members)]
        for name in names:
            made.reads_every(name, 3)
            made.heard(name)
        size = sum(sys.getsizeof(t) + sys.getsizeof(t[0]) + sys.getsizeof(t[1]) for t in made._heard.values()) \
            + sys.getsizeof(made._heard) + sys.getsizeof(made._rounds)
        began = resource.getrusage(resource.RUSAGE_SELF).ru_utime
        for n in range(100_000):
            made.heard(names[n % members])
        each = (resource.getrusage(resource.RUSAGE_SELF).ru_utime - began) / 100_000
        print(f"{members} members: {size} bytes, {each * 1e6:.2f} µs for each request")
        assert size < 1000 * members and each < 20e-6


# --- over the wire ----------------------------------------------------------------------------

def _get(live, token, path="participants", **headers):
    return httpx.get(f"{live['base']}{EXT_PREFIX}/{path}", headers=request_headers(token, headers), timeout=10)


def _row(live, token, who, path="participants"):
    return next(p for p in _get(live, token, path).json()["participants"] if p["id"] == who)


@pytest.fixture
def two(live_server):
    """ann looks; bob has an open feed. The hub's clock is the test's."""
    store, hub = live_server["store"], live_server["app"].state.hub
    people = {name: store.add_participant(name, f"{name}-token") for name in ("ann", "bob")}
    clock = Clock()
    hub.last_heard = made = L.LastHeard(clock=clock)
    made.clock = clock
    with httpx.stream("GET", f"{live_server['base']}{EXT_PREFIX}/events", headers=request_headers("bob-token"), timeout=30) as feed:
        lines = feed.iter_lines()
        next(line for line in lines if "ready" in line)
        yield live_server, made, people["bob"].id


def _later(live, made, seconds):
    """The time goes on in steps, in each of which ann reads: a hub that is asked is not one that was held up."""
    for _ in range(seconds // 10):
        made.clock.at += 10
        assert _get(live, "ann-token").status_code == 200


def test_the_roster_says_since_when_beside_a_feed_that_is_open(two):
    live, made, bob = two
    assert _get(live, "bob-token", **{roster_clocks.EVERY: "3"}).status_code == 200
    _later(live, made, 60)
    assert "not_heard_since" not in _row(live, "ann-token", bob)
    _later(live, made, 10)
    row = _row(live, "ann-token", bob)
    assert abs(row["not_heard_since"] - time.time()) < 60 and type(row["not_heard_since"]) is int
    assert row["connected"] is True and row["present"] is True, "those mean what they did: nobody loses anything by this"
    assert _row(live, "ann-token", bob, "capabilities")["not_heard_since"] == row["not_heard_since"]

    # THE SAME ROSTER AS LONG AS IT LASTS, for whoever has it: a length in it would have every reader sent the whole each time.
    tag = _get(live, "ann-token").headers["etag"]
    _later(live, made, 100)
    assert _get(live, "ann-token", **{"If-None-Match": tag}).status_code == 304
    assert _get(live, "bob-token", **{roster_clocks.EVERY: "3"}).status_code == 200
    assert "not_heard_since" not in _row(live, "ann-token", bob)


@pytest.mark.parametrize("how", ["a message", "refused for its version", "a page that is not there", "an approval route"])
def test_any_request_with_the_members_token_is_hearing_from_it(two, how):
    """Not the reading of the roster alone, and not only what succeeds: whoever is refused has spoken."""
    live, made, bob = two
    _get(live, "bob-token", **{roster_clocks.EVERY: "3"})
    _later(live, made, 70)
    assert "not_heard_since" in _row(live, "ann-token", bob)
    base = f"{live['base']}{EXT_PREFIX}"
    if how == "a message":
        said = httpx.post(f"{base}/messages", headers=request_headers("bob-token"), json={"text": "here"})
    elif how == "refused for its version":
        said = httpx.get(f"{base}/participants", headers={"Authorization": "Bearer bob-token"})
        assert said.status_code >= 400
    elif how == "a page that is not there":
        said = httpx.get(f"{base}/nothing", headers=request_headers("bob-token"))
        assert said.status_code == 404
    else:
        said = httpx.get(f"{base}/requests/none", headers=request_headers("bob-token"))
    assert said.status_code != 500 and "not_heard_since" not in _row(live, "ann-token", bob)


def test_a_token_that_is_nobodys_is_hearing_from_nobody(two):
    live, made, bob = two
    before = dict(made._heard)
    assert httpx.get(f"{live['base']}{EXT_PREFIX}/participants", headers=request_headers("not-a-token")).status_code == 401
    assert made._heard == before


def test_a_collab_of_before_says_no_rhythm_and_reads_as_it_did(two):
    """2.5 reads the roster every three seconds too, without the word. It is not called silent for that."""
    live, made, bob = two
    _get(live, "bob-token")
    _later(live, made, 200)
    assert "not_heard_since" not in _row(live, "ann-token", bob)


def test_a_hub_that_was_started_again_calls_nobody_silent_for_its_own_absence(two):
    """It was away for ten minutes, and everybody's last word is older than that. It keeps none of it: whoever comes back has their
    whole patience, and one whose feed is there before their first read is not judged at all."""
    live, made, bob = two
    _get(live, "bob-token", **{roster_clocks.EVERY: "3"})
    _later(live, made, 70)
    assert "not_heard_since" in _row(live, "ann-token", bob), "or this shows nothing"
    made.clock.at += 600
    clock, hub = made.clock, live["app"].state.hub
    hub.last_heard = again = L.LastHeard(clock=clock)       # as `Hub.__init__` makes it: nothing is read from a disk
    again.clock = clock
    _later(live, again, 100)
    assert "not_heard_since" not in _row(live, "ann-token", bob)
    _get(live, "bob-token", **{roster_clocks.EVERY: "3"})
    _later(live, again, 60)
    assert "not_heard_since" not in _row(live, "ann-token", bob)
    _later(live, again, 10)
    assert "not_heard_since" in _row(live, "ann-token", bob)


def test_a_closed_feed_is_offline_and_nothing_else(live_server):
    store, hub = live_server["store"], live_server["app"].state.hub
    store.add_participant("ann", "ann-token")
    bob = store.add_participant("bob", "bob-token").id
    clock = Clock()
    hub.last_heard = made = L.LastHeard(clock=clock)
    made.clock = clock
    _get(live_server, "bob-token", **{roster_clocks.EVERY: "3"})
    _later(live_server, made, 100)
    row = _row(live_server, "ann-token", bob)
    assert row["connected"] is False and "not_heard_since" not in row


def test_a_line_to_a_feed_is_a_sign_of_the_hubs_work_and_a_closed_one_forgets_what_was_said(live_server, monkeypatch):
    """By the feed itself: in a session where everybody reads every five minutes, those lines are all that says the hub was there."""
    from collab.server import events
    monkeypatch.setattr(events, "KEEPALIVE_SECONDS", 0.05)
    store, hub = live_server["store"], live_server["app"].state.hub
    bob = store.add_participant("bob", "bob-token").id
    hub.last_heard = made = L.LastHeard()
    signs = []
    monkeypatch.setattr(made, "served", lambda real=made.served: signs.append(1) or real())
    with httpx.stream("GET", f"{live_server['base']}{EXT_PREFIX}/events", headers=request_headers("bob-token"), timeout=30) as feed:
        lines = feed.iter_lines()
        next(line for line in lines if "ready" in line)
        made.reads_every(bob, 3)
        before = len(signs)
        for _ in range(3):
            next(line for line in lines if "keepalive" in line)
        assert len(signs) - before >= 2, "nobody asked anything meanwhile"
    until = time.monotonic() + 10
    while hub.is_connected(bob) and time.monotonic() < until:
        time.sleep(0.02)
    assert not hub.is_connected(bob) and bob not in made._rounds and bob not in made._heard


async def test_a_listener_says_how_often_it_reads(tmp_path, monkeypatch):
    """By its person's setting, as it is at that moment: the hub's patience goes by it."""
    from types import SimpleNamespace

    from collab import runtime_settings
    from collab.client.daemon import Daemon
    seen = []

    def answer(request):
        seen.append(request.headers.get(roster_clocks.EVERY))
        return httpx.Response(503)
    listener = SimpleNamespace(profile=SimpleNamespace(url="http://hub", token="t", dir=tmp_path), snapshot={})
    monkeypatch.setattr("collab.routes.generation", lambda profile: (1, 1, 1))
    async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as client:
        await Daemon._fetch_snapshot(listener, client)
        runtime_settings.set_value("participant_refresh_interval", 300)
        await Daemon._fetch_snapshot(listener, client)
    assert seen == ["3", "300"] and [L.rhythm(one) for one in seen] == [3, 300]
