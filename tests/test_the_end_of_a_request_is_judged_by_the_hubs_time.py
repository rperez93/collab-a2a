"""A request from another person carries the hub's times, and its end is judged by the hub's time and never by the receiver's own clock.

Run between two machines, 2026-12-26: on a receiver 20 minutes ahead a request of fifteen minutes was over as it came. It was dropped, the person was shown nothing, the
one who had sent it went on reading `offered`, and all that was left was «remote offer intake refused (ValueError)» in a log."""
from __future__ import annotations

import asyncio
import json
import logging
import time
from email.utils import formatdate
from types import SimpleNamespace

import pytest

from collab import hub_time, remote_requests as requests
from collab.client import daemon as listener, daemon_figures, remote_approval
from collab.client.approval import Mismatch
from collab.config import SessionProfile

HUB = 1_800_000_000.0
ROUTE = {"session_id": "s_1", "sender_id": "p_ann", "recipient_id": "p_bob"}


@pytest.fixture
def bob(tmp_path, monkeypatch):
    """bob's machine: `wrong` is by how many seconds its date is ahead of the hub's."""
    profile = SessionProfile(session_id="s_1", url="http://127.0.0.1:1", name="bob", host_name="ann", token="t", home=str(tmp_path / "home"), participant_id="p_bob")
    profile.dir.mkdir(parents=True)
    clock = SimpleNamespace(wrong=0.0, passed=0.0)
    monkeypatch.setattr(time, "time", lambda: HUB + clock.wrong + clock.passed)
    monkeypatch.setattr(hub_time, "_since_boot", lambda: 5000.0 + clock.passed)
    clock.profile, clock.inbox = profile, requests.Inbox(profile.dir)
    clock.reads_the_roster = lambda: hub_time.note(profile.dir, {}, {"server_time": HUB + clock.passed})
    return clock


def _offer(ago=0.0, ttl=900):
    return requests.make_offer(**ROUTE, target="coding-session", kind="prompt", text="look at the reports", now=HUB - ago, ttl=ttl)


def _heard(bob, offer):
    """As the listener takes it off the feed."""
    from collab.protocol import Envelope
    from datetime import datetime, timezone
    env = Envelope(kind="chat", sender="ann", sender_id="p_ann", to="bob", to_id="p_bob", text=requests.wire_text(offer), seq=7,
                   ts=datetime.fromtimestamp(offer["created_at"], timezone.utc).isoformat())
    asyncio.run(listener.Daemon._receive_remote_offer(SimpleNamespace(profile=bob.profile), env))


@pytest.mark.parametrize("wrong", [20 * 60, -20 * 60, 0], ids=["ahead", "behind", "right"])
def test_a_receiver_whose_clock_is_wrong_keeps_a_request_for_as_long_as_it_lasts(bob, wrong):
    bob.wrong = wrong
    bob.reads_the_roster()
    offer = _offer()
    _heard(bob, offer)
    assert [row["id"] for row in bob.inbox.waiting()] == [offer["id"]]
    # EVERY LOOK AT IT used to end it: the listener's status asked with this machine's time, each beat.
    assert [row["state"] for row in daemon_figures.pending_for_you(bob.profile, None) if row["kind"].startswith("remote")] == ["pending"]
    shown, = bob.inbox.waiting()
    assert abs(shown["expires_at"] - time.time() - 900) <= 30, "in this machine's time, by which a panel holds it"
    bob.passed = 899
    assert bob.inbox.waiting() and not bob.inbox.over(offer)
    bob.passed = 901
    assert bob.inbox.waiting() == [] and bob.inbox.over(offer) and bob.inbox.list()[0]["state"] == "expired"


@pytest.mark.parametrize("wrong", [20 * 60, -20 * 60], ids=["ahead", "behind"])
def test_one_that_is_truly_over_is_dropped_and_the_log_names_both_times(bob, wrong, caplog):
    """It said «refused (ValueError)», and nobody could see from it that a clock was at fault."""
    bob.wrong = wrong
    bob.reads_the_roster()
    with caplog.at_level(logging.WARNING):
        _heard(bob, _offer(ago=1000))
    assert bob.inbox.list() == []
    at = lambda moment: time.strftime("%H:%M:%S", time.localtime(moment))  # noqa: E731
    line, = (record.getMessage() for record in caplog.records if "remote request" in record.getMessage())
    assert f"it ended at {time.strftime('%Y-%m-%d', time.localtime(HUB - 100))} {at(HUB - 100)}" in line and at(HUB) in line and at(HUB + wrong) in line
    assert "look at the reports" not in line and "p_ann" not in line


def test_with_no_hub_time_yet_it_is_kept_and_judged_once_there_is_one(bob):
    """Before the first roster, or from a listener that did not write it. Nobody takes their own clock instead: what is over the hub refuses at the approval."""
    bob.wrong = 3600
    late, good = _offer(ago=1000), _offer()
    for offer in (late, good):
        _heard(bob, offer)
    assert {row["id"] for row in bob.inbox.waiting()} == {late["id"], good["id"]}
    assert all(row["expires_at"] is None for row in bob.inbox.waiting()), "no panel hides it by its own clock"
    bob.reads_the_roster()
    assert [row["id"] for row in bob.inbox.waiting()] == [good["id"]]


def test_this_machines_date_may_be_put_right_in_between(bob):
    bob.wrong = 20 * 60
    bob.reads_the_roster()
    offer = _offer()
    _heard(bob, offer)
    bob.wrong = 0
    assert hub_time.now(bob.profile.dir) == HUB and bob.inbox.waiting()


def test_the_hubs_time_is_known_from_the_last_roster_until_this_machine_is_started_again(bob, monkeypatch):
    path = bob.profile.dir / hub_time.FILE
    assert hub_time.now(bob.profile.dir) is None and hub_time.now(None) is None
    bob.reads_the_roster()
    written = path.read_text()
    bob.passed = 60
    assert hub_time.now(bob.profile.dir) == HUB + 60
    bob.reads_the_roster()
    assert path.read_text() == written, "the same, and not written every nine seconds"
    hub_time.note(bob.profile.dir, {"date": formatdate(HUB + 61, usegmt=True)}, None)
    assert path.read_text() == written, "a whole second says no more"
    hub_time.note(bob.profile.dir, {"date": formatdate(HUB + 400, usegmt=True)}, None)
    assert hub_time.now(bob.profile.dir) == HUB + 400, "the hub's own clock was put right"
    for nothing in ({}, {"date": "x"}, {"date": None}):
        hub_time.note(bob.profile.dir, nothing, {"server_time": float("nan")})
    assert hub_time.now(bob.profile.dir) == HUB + 400
    monkeypatch.setattr(hub_time, "_boot", lambda: "another start")
    assert hub_time.now(bob.profile.dir) is None
    for damaged in ("", "[]", "{", json.dumps({"hub": "x", "since_boot": 1, "boot": "another start"}), json.dumps({"hub": HUB, "since_boot": 9e9, "boot": "another start"})):
        path.write_text(damaged)
        assert hub_time.now(bob.profile.dir) is None


def test_what_passes_is_counted_by_a_clock_that_nobody_sets(tmp_path, monkeypatch):
    """The real one: this machine's date is put forward by a year between two looks."""
    hub_time.note(tmp_path, {}, {"server_time": HUB})
    real = time.time()
    monkeypatch.setattr(time, "time", lambda: real + 365 * 86400)
    assert 0 <= hub_time.now(tmp_path) - HUB < 5


async def test_the_listener_writes_it_as_it_reads_the_roster(bob):
    answer = SimpleNamespace(status_code=200, headers={}, json=lambda: {"participants": [], "server_time": HUB})

    class Client:
        async def get(self, *args, **kwargs):
            return answer
    bob.wrong = 1200
    daemon = listener.Daemon(bob.profile)
    await daemon._fetch_snapshot(Client())
    assert hub_time.now(bob.profile.dir) == HUB


@pytest.mark.parametrize("wrong, says", [(1200, "1200 s ahead"), (-1200, "1200 s behind")])
def test_whoever_accepts_with_a_wrong_clock_reads_that_it_is_the_clock(bob, monkeypatch, wrong, says):
    """The approval window is this machine's own and goes by its date. «An invalid expiry» was all that one that is ahead said."""
    bob.wrong = wrong
    bob.reads_the_roster()
    from collab.consent_hello import b64url
    offer, digest = {**_offer(ttl=3600), "source_seq": 7}, "d"
    monkeypatch.setattr(remote_approval, "binding_digest", lambda *args: "b")
    monkeypatch.setattr(remote_approval, "delivery_sha256", lambda *args: "e")
    binding = {"target": "coding-session", "command": ["x"], "cwd": "/"}
    bare = {name: offer[name] for name in remote_approval.FIELDS}
    review = {"api_version": 1, "session_id": "s_1", "requester_id": "p_ann", "target_id": "p_bob", "operation": "remote-deliver", "source_seq": 7, "subject": "Remote prompt",
              "destination": "coding-session", "offer": bare, "offer_digest": requests.digest(bare), "binding": binding, "binding_digest": "b",
              "authority": remote_approval.AUTHORITY, "reply": remote_approval.reply_policy(bare), "delivery_sha256": "e", "source_hash": "0" * 64}
    raw = json.dumps(review).encode()
    import hashlib
    digest = hashlib.sha256(raw).hexdigest()
    prepared = {"digest": digest, "source_seq": 7, "request_id": "r_1", "expires_at": int(HUB + 600)}
    answer = {"canonical_review": b64url(raw), "review": review, "digest": digest, "request_id": "r_1", "required_strength": "strong", "state": "pending"}
    with pytest.raises(Mismatch, match=says):
        remote_approval.verify_review(answer, prepared, offer, binding, bob.profile)
