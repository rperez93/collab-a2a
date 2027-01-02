"""The daemon's half of H6.1: no token to a host the session has moved away from.

The clients behind the commands refuse a host that answers for the right session
under a lower term than the profile has been served under. The daemon has a
long-lived connection of its own, and three clients for its outbox, its feed
pass and its replies. Whole daemons here; what the former host received is
read as raw bytes.
"""
from __future__ import annotations

import asyncio
import re
import time

import pytest

from collab.client import daemon as d
from collab.client import bounded_answer, host_term, operations
from test_a_former_host_is_sent_nothing import Host, host, proven  # noqa: F401  (fixture)
from test_a_token_never_reaches_another_sessions_hub import _op, _profile
from whole_daemon import World, until


def _lives(profile, seconds):
    """A daemon that never reaches a feed, for `seconds`; the states it was in."""
    seen = set()

    async def life():
        daemon = d.Daemon(profile)
        running = asyncio.create_task(daemon.run())
        end = time.monotonic() + seconds
        while time.monotonic() < end and not running.done():
            seen.add(daemon.state)
            await asyncio.sleep(0.05)
        daemon._stop.set()
        await running

    asyncio.run(life())
    return seen


#: All that a question whose host this is has in it, beside its line.
OF_A_QUESTION = {b"host", b"accept", b"accept-encoding", b"connection", b"user-agent", b"collab-protocol-major", b"collab-version", b"collab-remote-consent"}


def _asked(former):
    """The questions that it was put, by name, each of them whole and with nothing else in it. AT MOST ONE CONNECTION IN WHICH NOTHING WAS SAID: a listener that is stopped
    between its connection and its question leaves one, and it has one such question at a time (GitHub, 2026-12-30: the stop at the end of a life met that moment). The
    stand-in writes those down on purpose: more of them would be somebody who comes to a former host to look."""
    said = [raw for raw in former.raw if raw]
    assert len(former.raw) - len(said) <= 1, f"{len(former.raw) - len(said)} connections in which nothing was said"
    for raw in said:
        head, whole, body = raw.partition(b"\r\n\r\n")
        line, *headers = head.split(b"\r\n")
        assert whole and body == b"" and line.startswith(b"GET "), raw
        assert {one.partition(b":")[0].lower() for one in headers} <= OF_A_QUESTION, raw
    assert former.leaked() == []
    return {re.split(rb"[ ?]", raw)[1].rsplit(b"/", 1)[-1] for raw in said}


def test_a_former_host_gets_no_token_and_the_outbox_keeps_its_operation(tmp_path, host, monkeypatch):
    monkeypatch.setattr(d, "OUTBOX_EVERY", 0.0)
    monkeypatch.setattr(d, "OP_FORWARD_EVERY", 0.0)
    former = host(term=2)                       # it would say 200 to everything
    profile = _profile(tmp_path, former.url)
    profile.participant_id = "p_aaaaaaaaaaaa"
    host_term.remember(profile.dir, proven(3))
    box = operations.Outbox(profile.dir)
    box.enqueue(_op("7"))
    assert "live" not in _lives(profile, 8)
    asked = _asked(former)
    assert asked and asked <= {b"compatibility", b"identity", b"health"}, asked
    row = box.get(_op("7")["op_id"])
    assert row["state"] == "queued" and not int(row.get("attempts") or 0), row
    assert host_term.known(profile.dir) == 3


@pytest.mark.parametrize("moment", ["as it connects", "as it has asked"])
def test_a_listener_that_is_stopped_there_has_told_a_former_host_nothing_more(tmp_path, host, monkeypatch, moment):
    """The two moments of a stop, made for certain. The most that such a host has then is one whole question; in `/identity` a random number and a digest of who asks."""
    former, running, at = host(term=2), [], []
    profile = _profile(tmp_path, former.url)
    host_term.remember(profile.dir, proven(3))
    kind, name = {"as it connects": (bounded_answer._AsyncBackend, "connect_tcp"), "as it has asked": (bounded_answer._AsyncStream, "write")}[moment]
    real, init = getattr(kind, name), d.Daemon.__init__

    def made(self, *args, **more):
        init(self, *args, **more)
        running.append(self)

    async def stopped_there(self, *args, **more):
        done = await real(self, *args, **more)
        if not at:
            at.append(b"" if moment == "as it connects" else args[0])         # what that connection has had
            running[0]._stop.set()
            try:
                await asyncio.sleep(30)                         # ended here, by the stop
            finally:
                if done is not None:
                    await done.aclose()
        return done
    monkeypatch.setattr(d.Daemon, "__init__", made)
    monkeypatch.setattr(kind, name, stopped_there)
    began = time.monotonic()
    assert "live" not in _lives(profile, 20)
    assert at and time.monotonic() - began < 15, "it was not stopped there"
    until(lambda: at[0] in former.raw, "what came in that connection, written down", 5)
    assert _asked(former) <= {b"compatibility", b"identity", b"health"} and former.raw.count(b"") == (moment == "as it connects")


def test_a_term_is_not_taken_from_a_host_that_refuses_the_token(tmp_path, host):
    """A remembered term is never lowered: two thousand million, once believed,
    would keep this participant out of its own session for good."""
    stranger = host(term=2_000_000_000, answer=(403, {"detail": "no"}))
    profile = _profile(tmp_path, stranger.url)
    _lives(profile, 4)
    assert any(b"/events" in r.split(b"\r\n")[0] for r in stranger.raw), "the feed was never asked for"
    assert host_term.known(profile.dir) == 0


@pytest.mark.parametrize("kind, kept", [("text/event-stream; charset=utf-8", 5),
                                        ("application/json", 0), ("", 0)])
def test_only_a_feed_opened_for_our_token_keeps_the_term(tmp_path, kind, kept):
    """A 200 that is not a feed is a host saying yes to anything."""
    from types import SimpleNamespace
    daemon = d.Daemon.__new__(d.Daemon)
    daemon.profile = _profile(tmp_path, "http://127.0.0.1:1")
    daemon._term_offered = proven(5)
    asyncio.run(daemon._remember_term(SimpleNamespace(headers={"content-type": kind})))
    assert host_term.known(daemon.profile.dir) == kept and daemon._term_offered is None


def test_the_real_hub_is_served_as_before_and_its_term_kept(live_server, tmp_path):
    world = World(live_server, tmp_path / "cal")

    def meanwhile(daemon):
        until(lambda: host_term.known(world.profile.dir) == 1, "the term kept", 5)
        goal = world.goal("one")
        until(lambda: world.noted(goal), "a goal noted")

    world.run(meanwhile)
    world.run(lambda daemon: None)              # and again, the term now known
    assert host_term.known(world.profile.dir) == 1


def test_a_host_that_only_claims_a_term_gets_no_bearer_from_a_daemon_that_remembers_none(tmp_path, host):
    """It answers for the session and says yes to everything. With nothing kept to
    hold it against, the daemon's check took its word and used the token."""
    claims = host(term=7, key=None)
    profile = _profile(tmp_path, claims.url)
    profile.participant_id = "p_aaaaaaaaaaaa"
    assert "live" not in _lives(profile, 5)
    assert claims.raw and claims.leaked() == []
    assert host_term.known(profile.dir) == 0


@pytest.mark.parametrize("term", [1, 7])
def test_the_daemons_own_check_proves_a_first_host_and_sends_it_no_token(live_server, tmp_path, monkeypatch, term):
    """The proof of a first contact is checked with the token, which this check
    did not have: the daemon could keep a term only when another client of the same
    profile had, and until then a former host was as good as the real one."""
    offered, remember = [], d.Daemon._remember_term

    async def note(self, response):
        offered.append(self._term_offered)
        await remember(self, response)

    monkeypatch.setattr(d.Daemon, "_remember_term", note)
    asked, check = [], d.check_host

    async def watched(client, *args, **kw):
        async def sent(request):
            asked.append((request.url.path, "authorization" in request.headers, str(request.url)))
        client.event_hooks["request"].append(sent)
        try:
            return await check(client, *args, **kw)
        finally:
            client.event_hooks["request"].remove(sent)

    monkeypatch.setattr(d, "check_host", watched)
    # Alone: another client of this profile, first to the hub, leaves its key here.
    keep = host_term.remember
    monkeypatch.setattr(host_term, "remember", lambda *a, **kw: None)
    with live_server["store"]._lock:
        live_server["store"]._db.execute("UPDATE authority SET term=?", (term,))
        live_server["store"]._db.commit()
        live_server["store"].term = term
    world = World(live_server, tmp_path / "cal")
    world.run(lambda daemon: None)
    assert offered[0] == term and offered[0].key, "the daemon's check learnt nothing"
    keep(world.profile.dir, offered[0])
    assert host_term.known(world.profile.dir) == term, "and what it learnt is fit to keep"
    assert {path.rsplit("/", 1)[-1] for path, _, _ in asked} == {"compatibility", "identity"}
    assert not any(bearer or world.profile.token in url for _, bearer, url in asked)


def test_the_refusal_names_the_file_and_the_address_the_term_came_from(
        live_server, tmp_path, host, caplog):
    """R8C-8: the daemon kept the term with no address, so whoever was refused
    read «from a host» – and its own refusal did not say where it was kept."""
    import logging
    world = World(live_server, tmp_path / "cal")
    with live_server["store"]._lock:
        live_server["store"]._db.execute("UPDATE authority SET term=5")
        live_server["store"]._db.commit()
        live_server["store"].term = 5
    world.run(lambda daemon: until(lambda: host_term.known(world.profile.dir) == 5, "the term kept", 5))
    assert live_server["base"] in host_term.said(world.profile.dir)
    # And of a former host, met by a profile that has only its address.
    former = host(term=2)
    profile = _profile(tmp_path / "ann", former.url)
    host_term.remember(profile.dir, proven(5), live_server["base"])
    with caplog.at_level(logging.WARNING, logger="collab"):
        _lives(profile, 4)
    said = " ".join(r.getMessage() for r in caplog.records if "feed dropped" in r.getMessage())
    assert host_term.FILE in said and live_server["base"] in said, said
