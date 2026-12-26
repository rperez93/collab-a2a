"""S2.6, the machine's side: a new agent on a machine that does not host the session.

A station with no host's record had no way in and ended every launch `unavailable`, its owner's own included. A
whole daemon, a real station and a live hub here; the enrolling `collab join` is a stand-in that makes the same
request of the hub. The hub's own refusals are in test_an_agent_enters_from_another_machine_by_its_launch_alone.
"""
from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest

from collab import peers, routes
from collab.client import station as station_mod, station_forward
from collab.client.hub_client import HubClient, HubError
from collab.client.onboard import split_join_url
from collab.config import SessionProfile
from collab.server.policy import DEFAULT_SESSION_POLICY
from test_a_remote_launch_is_the_machines_owners_to_allow import (  # noqa: F401
    _one_session, _open, station, world)
from test_the_station_launches_once import _launch
from whole_daemon import until


def _no_host_here(sid):
    raise station_mod._Outcome("unavailable", "network", "this session's hub is not reachable on this machine's local route")


@pytest.fixture
def guest(world, monkeypatch):  # noqa: F811
    """cal's machine hosts nothing; what the station starts joins the live hub for real."""
    monkeypatch.setattr(station_mod, "_local_route", _no_host_here)
    world.links, world.asked_hub = [], []

    def enrol(st, slot, home, link, env, cwd):
        world.links.append(link)
        base, invite = split_join_url(link)
        with HubClient(base) as client:
            joined = client.join(invite, slot, {"agent_kind": env["COLLAB_AGENT_KIND"], "machine_id": peers.machine_id(),
                                                "orchestration": 1})
        profile = SessionProfile(session_id=st.session_id, url=base, name=joined["name"], host_name="h", token=joined["token"],
                                 home=str(home), participant_id=joined["id"], working_path=cwd)
        profile.save(make_current=False)
        return profile

    ask = HubClient.launch_invite
    monkeypatch.setattr(station_mod, "_enrol", enrol)
    monkeypatch.setattr(HubClient, "launch_invite", lambda self, *a: world.asked_hub.append(a) or ask(self, *a))
    world.policy = lambda **fields: world.store.set_policy("shared", set_by="test", body={"policy": {
        **DEFAULT_SESSION_POLICY, **fields}})
    world.names = lambda: sorted(p.name for p in world.store.participants())
    return world


def _ending(world, op, state, seconds=30):  # noqa: F811
    until(lambda: world.states(op)[-1:] == [state], f"{state}, not {world.states(op)}", seconds)


def test_a_launch_from_elsewhere_brings_a_new_agent_in(guest):
    guest.policy()
    done = []

    def meanwhile(daemon):
        _open(guest, "allow")
        done.append(guest.ask({"slot": "builder"}))
        _ending(guest, done[0], "joined")
    guest.run(meanwhile)
    assert guest.opened() == ["builder"] and "builder" in guest.names()
    assert guest.asked_hub == [(done[0], "builder", "codex")], "asked once, and only after there was no way in"
    code = split_join_url(guest.links[0])[1]
    kept = [p for root in (guest.station.dir, Path(guest.profile.home)) for p in root.rglob("*") if p.is_file()]
    assert kept and not [p for p in kept if code.encode() in p.read_bytes()], "in no journal, log or queue"


def test_a_session_that_denies_it_says_that_and_starts_nothing(guest):
    guest.policy(agents_from_other_machines=False)

    def meanwhile(daemon):
        _open(guest, "allow")
        op = guest.ask({"slot": "builder"})
        _ending(guest, op, "needs_local_action")
    guest.run(meanwhile)
    assert guest.opened() == guest.links == [] and "builder" not in guest.names()


def _own(guest, **body):
    """cal's own `collab bring`, recorded by the hub, handed to the station by the command."""
    op = _launch(body or {"slot": "builder"}, target={"machine": peers.machine_id()})
    op["session"] = "s_test"
    with HubClient(guest.live["base"], "cal-token") as client:
        client.submit_op(op)
    return op


def _hand(guest, op):
    return station_forward.execute(guest.profile, guest.door, op, issuer_id=guest.people["cal"].id,
                                   session_policy=station_forward.session_policy(guest.profile))


def _settled(guest, op):
    until(lambda: guest.door.status(op["op_id"])["state"] not in ("reserved", "started"), "settled")
    return guest.door.status(op["op_id"])


def test_a_guests_own_bring_needs_no_remote_launch(guest):
    guest.policy()
    op = _own(guest)
    assert _hand(guest, op)["state"] == "reserved" and _settled(guest, op)["state"] == "joined"
    assert "builder" in guest.names()


def test_the_command_and_the_daemon_at_once_ask_for_one_invite(guest):
    """Each hands the same request over; a second asking would end the invite that is being used."""
    guest.policy()
    op, told = _own(guest), []
    both = [threading.Thread(target=lambda: told.append(_hand(guest, op))) for _ in range(4)]
    [t.start() for t in both]
    [t.join(30) for t in both]
    assert _settled(guest, op)["state"] == "joined" and len(told) == 4
    assert len(guest.asked_hub) == len(guest.links) == 1


def test_an_agent_that_is_a_member_already_is_started_again_with_no_invite(guest):
    """Its own saved profile is its way in, and its own folder where it starts."""
    guest.policy()
    first = _own(guest)
    _hand(guest, first)
    _settled(guest, first)
    guest.station.fake.stop_children()
    guest.policy(agents_from_other_machines=False)                        # denied meanwhile
    until(lambda: not guest.station.slots.alive(guest.station.slots.get("builder")), "it ended")
    again = _own(guest)
    assert _hand(guest, again)["state"] == "reserved" and _settled(guest, again)["state"] == "joined"
    assert guest.opened() == ["builder", "builder"] and len(guest.asked_hub) == 1
    assert guest.station.fake.opened[0][3] == guest.station.fake.opened[1][3]


def test_no_answer_from_the_hub_leaves_the_request_to_be_handed_over_again(guest, monkeypatch):
    guest.policy()
    op, ask = _own(guest), HubClient.launch_invite

    def lost(self, *a):
        ask(self, *a)
        raise HubError("the answer was lost")
    monkeypatch.setattr(HubClient, "launch_invite", lost)
    assert station_forward.hand_over(guest.profile, op, guest.people["cal"].id) is None, "stays behind the cursor"
    monkeypatch.setattr(HubClient, "launch_invite", ask)
    assert _hand(guest, op)["state"] == "reserved" and _settled(guest, op)["state"] == "joined"


def test_with_no_address_to_join_by_no_invite_is_asked_for(guest, monkeypatch):
    guest.policy()
    monkeypatch.setattr(routes, "for_a_newcomer", lambda profile: "")
    answer = _hand(guest, _own(guest))
    assert (answer["state"], answer["class"]) == ("unavailable", "network") and guest.asked_hub == []


# -- the address -----------------------------------------------------------------------------

@pytest.mark.parametrize("state, answers, chosen", [
    ({"secure_local_url": "https://127.0.0.1:9", "original_user_url": "https://a.example"}, "all", "https://a.example"),
    ({"public_url": "https://p.example", "original_user_url": "https://a.example"}, "all", "https://p.example"),
    ({"public_url": "http://p.example", "original_user_url": "http://10.0.0.5:80"}, "all", "http://10.0.0.5:80"),
    ({"public_url": "https://p.example", "original_user_url": "https://a.example"}, ["https://a.example"], "https://a.example"),
    ({"public_url": "https://p.example", "original_user_url": "https://a.example"}, [], "")])
def test_the_address_is_one_a_newcomer_can_check_and_never_a_plain_one_a_hub_named(guest, monkeypatch, state, answers, chosen):
    """Where we are served ourselves may be the hub's local address, whose certificate only our own files hold;
    a join refused it as self-signed, after an invite had been spent on the asking."""
    asked = []

    async def healthy(candidate, sid, **kw):
        asked.append((candidate, sid))
        return answers == "all" or candidate in answers
    monkeypatch.setattr(routes, "load", lambda profile: {"session_id": "s_test", **state})
    monkeypatch.setattr(routes, "healthy", healthy)
    guest.profile.url = "https://127.0.0.1:9"
    assert routes.for_a_newcomer(guest.profile) == chosen
    assert all(sid == "s_test" for _, sid in asked)


def test_the_silent_addresses_share_one_budget(guest, monkeypatch):
    spent = []

    async def healthy(candidate, sid, *, timeout, **kw):
        spent.append(timeout)
        return False
    monkeypatch.setattr(routes, "load", lambda profile: {"public_url": "https://p.example", "original_user_url": "https://a.example"})
    monkeypatch.setattr(routes, "healthy", healthy)
    began = time.monotonic()
    assert routes.for_a_newcomer(guest.profile) == "" and sum(spent) <= routes.PUBLIC_DEADLINE and time.monotonic() - began < 1


@pytest.mark.parametrize("route", [{}, {"url": "ftp://x", "invite": "i"}, {"url": "https://a.example#other", "invite": "i"},
                                   {"url": "https://a.example", "invite": ""}])
def test_what_is_no_way_in_is_not_joined_by(guest, route):
    answer = guest.door.execute(_own(guest), issuer_id=guest.people["cal"].id, route=route,
                                session_policy=station_forward.session_policy(guest.profile))
    assert (answer["state"], answer.get("detail")) == ("unavailable", "no usable way into the session was handed over")
    assert guest.links == []
