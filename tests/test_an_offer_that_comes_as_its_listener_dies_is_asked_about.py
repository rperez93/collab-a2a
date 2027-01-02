"""An offer of remote work is put into its store BEFORE its event is recorded in the inbox (`Daemon._stream_once`).

THE OTHER WAY ROUND IT WAS LOST: a listener that was killed between the two never got the event again, and nothing else reads an offer out of a message. Its person
was not asked, and for whoever had sent it the offer simply ran out. As shipped, and in 2.5 as well. THE OTHER FAULTS TO LOOK FOR: a person asked twice, or about
what they have declined; and a feed that stands still over an offer that cannot be stored.
"""
from __future__ import annotations

import signal
import sys
import time
from types import SimpleNamespace

import httpx
import pytest

from collab import remote_requests, wake
from collab.client import daemon as d
from collab.client.inbox import Inbox
from collab.compatibility import request_headers
from collab.protocol import Envelope
from test_a_request_that_comes_as_its_listener_dies_is_told import machine  # noqa: F401 – a fixture
from whole_daemon import World as Whole, until

#: As in the file it comes from: read by the listener's Python alone. Ended by SIGKILL around the record of the next offer's event, while ARMED is there.
KILLS = """
import importlib.machinery as m, os, runpy, signal
load = m.SourceFileLoader.exec_module
def dies(when, env):
    if when == WHEN and env.text.startswith("Collab remote offer") and os.path.exists(os.environ["ARMED"]):
        os.unlink(os.environ["ARMED"])
        os.kill(os.getpid(), signal.SIGKILL)
def exec_module(self, module):
    load(self, module)
    if module.__name__ == "collab.client.inbox":
        record = module.Inbox.record
        def records(box, env, **k):
            dies("before", env)
            done = record(box, env, **k)
            dies("behind", env)
            return done
        module.Inbox.record = records
m.SourceFileLoader.exec_module = exec_module
runpy.run_path(os.path.join(os.environ["FLOOR"], "sitecustomize.py"))
"""
linux = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="the point of the kill is set by a file that Python reads as it starts")


def _offers(world, text="the work", ttl=900):
    """By the hub's own route, as `collab remote offer` sends it; the offer's id."""
    hal = world.people["hal"].id
    with world.store.edit_meta(hal) as meta:
        meta["remote_consent_version"] = 2                  # as a join says it
    offer = remote_requests.make_offer(session_id="s_test", sender_id=world.people["ann"].id, recipient_id=hal, target=remote_requests.RECEIVER_TARGET,
                                       kind="prompt", text=text, ttl=ttl)
    answer = httpx.post(world.live["base"] + "/ext/collab/v1/remote-messages", headers=request_headers("ann-token"),
                        json={"to": "hal", "text": remote_requests.wire_text(offer), "body": {"collab_expected_recipient_id": hal}})
    assert answer.status_code < 300, answer.text
    return offer["id"]


def _row(profile, offer):
    store = remote_requests.Inbox(profile.dir)
    return next((row for row in store.list() if row["id"] == offer), None) if store.path.exists() else None


def _recorded(profile, offer):
    box = Inbox(profile.dir, readonly=True)
    try:
        return sum(offer in (env.text or "") for env in box.after(0, 500))
    finally:
        box.close()


def _killed(machine, when, **offer):  # noqa: F811
    (machine.hook / "sitecustomize.py").write_text(KILLS.replace("WHEN", repr(when)))
    machine.starts()
    machine.armed.write_text("")
    made = _offers(machine, **offer)
    assert machine.listener.wait(30) == -signal.SIGKILL
    return made


@linux
@pytest.mark.parametrize("when", ["before", "behind"])
def test_its_person_is_asked_at_the_next_start_and_once(machine, when):  # noqa: F811
    """THE LISTENER IS THE REAL ONE. Before the record the event comes again; behind it the offer has to be there already, and the start rings for it."""
    made = _killed(machine, when)
    assert _recorded(machine.hal, made) == (when == "behind") and machine.lines(made) == []
    for _ in range(3):
        machine.starts()
        until(lambda: machine.lines(made), "its person asked", 60)
        time.sleep(1.5)
        machine.ends()
    assert len(machine.lines(made)) == 1 and _row(machine.hal, made)["state"] == "pending" and _recorded(machine.hal, made) == 1


@linux
@pytest.mark.parametrize("meanwhile", ["declined", "over"])
def test_what_is_settled_before_it_comes_again_is_not_asked_about(machine, meanwhile):  # noqa: F811
    made = _killed(machine, "before", **({"ttl": 3} if meanwhile == "over" else {}))
    if meanwhile == "declined":
        remote_requests.Inbox(machine.hal.dir).decline(made)
    else:
        time.sleep(3.5)
    machine.starts()
    until(lambda: _recorded(machine.hal, made), "the event come again", 30)
    time.sleep(3)
    assert machine.lines(made) == []
    assert made not in [row["id"] for row in remote_requests.Inbox(machine.hal.dir).waiting()]
    assert meanwhile == "over" or _row(machine.hal, made)["state"] == "declined"


# --- a listener that lives ---------------------------------------------------------------------------

@pytest.fixture
def hal(live_server, tmp_path):
    """hal's listener in this process: `.runs(what happens meanwhile)`. Its bell is set to an hour, so that what waits for it can be read."""
    world = Whole.__new__(Whole)
    world.live, world.store, world.people = live_server, live_server["store"], {}
    world.store.set_policy("shared", set_by="test")
    world.member("ann", tmp_path / "ann")
    profile = world.member("hal", tmp_path / "hal")
    root = d.DaemonPaths(profile.dir).root
    root.mkdir(parents=True, exist_ok=True)
    wake.write_config(root, wake.WakeConfig(settle=3_600, command=["true"]))

    def rings(offer):
        pending = wake.Waker(root, "s_test").pending
        return sum(offer in line for line in pending.read_text().splitlines()) if pending.exists() else 0
    yield SimpleNamespace(world=world, profile=profile, rings=rings, runs=lambda meanwhile: world.run_all([profile], lambda all_: meanwhile(all_["hal"])))


def test_one_that_an_older_repair_recorded_first_is_kept_and_not_rung_for(hal, monkeypatch):
    """`collab recv --repair` of an older collab beside this listener: the inbox has the event already. Kept, so that `collab remote pending` shows it; asked only of
    an event that is new to the inbox, it was not. NO BELL: that stands with what is new."""
    read = d.Envelope.from_dict

    def reads(data):
        env = read(data)
        if env.text.startswith(remote_requests.OFFER_PREFIX):
            box = Inbox(hal.profile.dir)
            box.record(env, repaired=True)
            box.close()
        return env
    monkeypatch.setattr(d, "Envelope", SimpleNamespace(from_dict=reads))

    def meanwhile(_daemon):
        made = _offers(hal.world)
        until(lambda: _row(hal.profile, made), "the offer kept")
        time.sleep(0.5)
        assert hal.rings(made) == 0
    hal.runs(meanwhile)


def test_one_that_cannot_be_stored_holds_nothing_up(hal, monkeypatch):
    """What nobody expects there would keep the event from being recorded, and it would come again for ever, with nothing behind it."""
    receive, failed = remote_requests.receive_envelope, []

    def receives(profile, env, **more):
        if env.text.startswith(remote_requests.OFFER_PREFIX) and not failed:
            failed.append(1)
            raise RuntimeError("nobody thought of this")
        return receive(profile, env, **more)
    monkeypatch.setattr(remote_requests, "receive_envelope", receives)

    def meanwhile(_daemon):
        first, second = _offers(hal.world), _offers(hal.world, "more work")
        until(lambda: hal.rings(second), "the offer behind it")
        assert failed and _recorded(hal.profile, first) == 1 and _row(hal.profile, first) is None
    hal.runs(meanwhile)


def test_an_address_that_changes_while_the_store_is_busy_costs_no_bell(hal, monkeypatch):
    """The connection is made anew, and the wait for the store is ENDED: recorded before, the event did not come again, and with it went the bell and every note."""
    receive, busy = remote_requests.receive_envelope, []

    def receives(profile, env, **more):
        if env.text.startswith(remote_requests.OFFER_PREFIX) and not busy:
            busy.append(1)
            time.sleep(1.5)
        return receive(profile, env, **more)
    monkeypatch.setattr(remote_requests, "receive_envelope", receives)

    def meanwhile(daemon):
        made = _offers(hal.world)
        until(lambda: busy, "the store busy")
        daemon._route_changed._loop.call_soon_threadsafe(daemon._route_changed.set)      # from its own loop, as the listener does
        until(lambda: hal.rings(made), "its bell", 40)
        assert hal.rings(made) == 1 and _row(hal.profile, made)["state"] == "pending"
    hal.runs(meanwhile)


def test_ones_own_offer_that_comes_back_twice_is_one(profile):
    profile.participant_id = "p_me"
    offer = remote_requests.make_offer(session_id=profile.session_id, sender_id="p_me", recipient_id="p_other", target=remote_requests.RECEIVER_TARGET, kind="goal", text="x")
    from datetime import datetime, timezone
    env = Envelope(kind="chat", seq=3, sender="me", sender_id="p_me", to="other", to_id="p_other", text=remote_requests.wire_text(offer),
                   ts=datetime.now(timezone.utc).isoformat())
    for _ in range(2):
        assert remote_requests.receive_envelope(profile, env) is False
    assert list(remote_requests.Inbox(profile.dir).sent_offers()) == [offer["id"]]
