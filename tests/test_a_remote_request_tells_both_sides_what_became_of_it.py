"""A remote request tells both sides what became of it (S2.7: findings A1–A10).

One machine, loopback, real HTTP routes, a real hub and – in the last case –
two real daemons on the feed. The human is a software key behind the window's
own calls; no native prompt opens, no coding agent runs, and nothing here says
how two machines behave. Each case is a finding that was REPRODUCED on the code
before it; none changes who may approve, or what an approval is.
"""

from __future__ import annotations

import json
import time
from types import SimpleNamespace

import httpx
import pytest

from collab import attention, cli, hub_time, remote_delivery, wake
from collab import remote_requests as remote_store
from collab.client import approval as strong
from collab.client.hub_client import HubClient
from collab.client.inbox import Inbox as Events
from collab.protocol import KIND_CHAT, Envelope
from collab.server.approval_store import Rejected
from test_approval_remote import _remote_delivery_on, binding, ready, source  # noqa: F401
from test_approval_store import hub, signer  # noqa: F401
from test_remote_strong_client import accept, remote  # noqa: F401
from test_strong_approval_client import no_real_prompt, world  # noqa: F401

H = {"Collab-Protocol-Major": "2", "Collab-Version": "2.0.0"}


def _told(store):
    """The outcomes the hub has for a requester, sent or about to be."""
    with store._lock:
        rows = [r[0] for r in store._db.execute(
            "SELECT payload FROM events WHERE kind='system' UNION ALL"
            " SELECT payload FROM approval_alarm_outbox")]
    found = {}
    for raw in map(json.loads, rows):
        if (raw.get("body") or {}).get("event") == "remote-outcome":
            found[raw["body"]["event_id"]] = raw["body"]["remote_outcome"]
    return list(found.values())


def _said(capsys):
    got = capsys.readouterr()
    return got.out + got.err


# --- A1: the answer to «approve» is lost --------------------------------------------

def test_a_lost_approval_is_reviewed_again_and_needs_a_new_gesture(remote, monkeypatch, capsys):
    real, lost = strong.ApprovalClient.approve, []

    def approve(self, *a, **kw):
        answer = real(self, *a, **kw)
        if not lost:
            lost.append(answer["receipt"])
            raise strong.Uncertain("the answer was lost")
        return answer
    monkeypatch.setattr(strong.ApprovalClient, "approve", approve)
    assert accept(remote) == 1
    # At once: the receipt may still be in use by the accept that made it.
    _said(capsys)
    assert accept(remote) == 1 and "approved a moment ago" in _said(capsys)
    first = remote.world.store._db.execute("SELECT id FROM approval_requests").fetchone()[0]
    _age_receipt(remote.world.store, 11)
    assert accept(remote) == 0
    assert len(remote.world.hello.windows) == 2, "the person was asked again"
    refused = httpx.post(f"{remote.world.base}/ext/collab/v1/approval/remote/{first}/consume",
                         headers={**H, "Authorization": "Bearer bob-token"}, json={"receipt": lost[0]})
    assert refused.status_code == 404, "the lost receipt is worth nothing"


def _age_receipt(store, seconds):
    with store._lock:
        store._db.execute("UPDATE approval_requests SET receipt_expires=receipt_expires-?", (seconds,))
        store._db.commit()


def test_a_receipt_in_use_is_not_voided_by_a_second_accept(hub, signer):
    adapter, env, offer, request, approved = ready(hub, signer)
    with pytest.raises(Rejected, match="remote_approval_in_use"):
        adapter.prepare("test-bob", source_seq=env.seq, binding=binding())
    used = adapter.consume("test-bob", request["request_id"], receipt=approved["receipt"])
    assert used["state"] == "consumed"


def test_an_approval_cut_off_while_it_was_spent_asks_nobody_again(remote, monkeypatch, capsys):
    """Seen across two hosts whose link was cut there: each further `accept` opened the window, took the person's approval and then
    said «request is not pending». Nothing was delivered, and the sender read `offered` for as long as the request lived."""
    real = strong.ApprovalClient._call

    def call(self, method, path, body=None):
        if path.endswith("/consume"):
            raise strong.Uncertain(f"{path}: ReadTimeout")
        return real(self, method, path, body)
    monkeypatch.setattr(strong.ApprovalClient, "_call", call)
    assert accept(remote) == 1 and len(remote.world.hello.windows) == 1
    monkeypatch.setattr(strong.ApprovalClient, "_call", real)
    _said(capsys)
    assert accept(remote) == 1 and "collab remote decline" in _said(capsys)
    assert len(remote.world.hello.windows) == 1, "nobody was asked for a yes that cannot count"
    inbox = remote_store.Inbox(remote.profile.dir)
    inbox.decline(remote.offer["id"])
    assert [row["state"] for row in inbox.list()] == ["declined"]
    with HubClient(remote.world.base, "bob-token") as hub:
        assert remote_delivery.flush(remote.profile, hub) == 1
    # THE HUB NEVER TOOK THAT APPROVAL, and answered the report of its failure with «unknown»: the sender heard nothing.
    assert [told["state"] for told in _told(remote.world.store)] == ["declined"]


def test_a_request_that_ended_by_itself_is_not_told_as_declined(remote, monkeypatch, capsys):
    """The binding changed while the approval was being spent, and the hub never took it. Nobody declined: the sender hears nothing of a no that
    was never said, and sees the request run out."""
    real = strong.ApprovalClient._call

    def call(self, method, path, body=None):
        if path.endswith("/consume"):
            raise strong.Uncertain(f"{path}: ReadTimeout")
        return real(self, method, path, body)
    monkeypatch.setattr(strong.ApprovalClient, "_call", call)
    assert accept(remote) == 1
    monkeypatch.setattr(strong.ApprovalClient, "_call", real)
    inbox = remote_store.Inbox(remote.profile.dir)
    inbox.invalidate("binding_changed")
    assert [row["state"] for row in inbox.list()] == ["failed"]
    with HubClient(remote.world.base, "bob-token") as hub:
        remote_delivery.flush(remote.profile, hub)
    assert _told(remote.world.store) == []


def test_declining_what_the_hub_had_already_taken_tells_the_sender_that_it_failed(remote, monkeypatch, capsys):
    """The same cut a moment later: the hub took the approval and its answer was lost. The sender was told `approved`, and is told
    now that nothing reached the agent. The receiver's machine cannot tell this from the case above, and need not."""
    real = strong.ApprovalClient._call

    def call(self, method, path, body=None):
        answer = real(self, method, path, body)
        if path.endswith("/consume"):
            raise strong.Uncertain(f"{path}: ReadTimeout")
        return answer
    monkeypatch.setattr(strong.ApprovalClient, "_call", call)
    assert accept(remote) == 1
    monkeypatch.setattr(strong.ApprovalClient, "_call", real)
    remote_store.Inbox(remote.profile.dir).decline(remote.offer["id"])
    with HubClient(remote.world.base, "bob-token") as hub:
        assert remote_delivery.flush(remote.profile, hub) == 1
    assert [told["state"] for told in _told(remote.world.store)] == ["approved", "failed"]


# --- A2: the host's own connection goal ---------------------------------------------

def test_the_host_reads_the_outcome_of_its_own_connection_goal(remote, monkeypatch, capsys, tmp_path):
    from collab.server.auth import new_secret
    w = remote.world
    assert httpx.put(w.base + "/ext/collab/v1/remote-goal", json={"text": "ship it"}, headers={
        **H, "Authorization": f"Bearer {w.host_token}"}).status_code == 200
    invite = new_secret()
    w.store.add_invite(invite, ttl_seconds=600)
    joined = httpx.post(w.base + "/ext/collab/v1/join", headers=H, json={
        "protocol_major": 2, "version": "2.0.0", "invite": invite, "name": "carol",
        "hello": {"remote_consent_version": 2}}).json()
    offer = joined["remote_goal"]
    host = SimpleNamespace(dir=tmp_path / "host", session_id="s_test", name="alice",
                           participant_id=joined["remote_goal_sender_id"])
    with w.store._lock:
        raw = w.store._db.execute("SELECT payload FROM events WHERE seq=?",
                                  (joined["remote_goal_source_seq"],)).fetchone()[0]
    echoed = Envelope.from_dict(json.loads(raw))
    # The host's daemon hears its own offer go out, which is all it ever sees of it.
    assert remote_store.receive_envelope(host, echoed) is False
    monkeypatch.setattr(cli, "_require_own_profile", lambda args: host)
    _said(capsys)
    assert cli.main(["remote", "result", offer["id"]]) == 1
    assert json.loads(_said(capsys))["state"] == "offered"
    # A prompt echoed back is not taken for one: the command that offers it records it.
    prompt = remote_store.make_offer(session_id="s_test", sender_id=host.participant_id,
                                     recipient_id="p_x", target="t", kind="prompt", text="x")
    remote_store.receive_envelope(host, Envelope(
        kind=KIND_CHAT, sender="alice", sender_id=host.participant_id, to_id="p_x", seq=9,
        text=remote_store.wire_text(prompt)))
    assert set(remote_store.Inbox(host.dir).sent_offers()) == {offer["id"]}


# --- A4: an offer arrives in silence --------------------------------------------------

@pytest.mark.parametrize("delivery", ["notice", "message"])
def test_the_agent_is_told_a_request_waits_and_nothing_of_what_it_says(remote, delivery):
    root = remote.profile.dir
    wake.write_config(root, wake.WakeConfig(command=["true"], delivery=delivery))
    waker = wake.Waker(root, "s_test")
    assert waker.note(remote.env, own_name="bob") is True
    spooled = waker.pending.read_text()
    prompt = waker.prompt(waker.take_for_main())
    for text in (spooled, prompt):
        assert remote.offer["id"] in text and "REMOTE_EXACT_PAYLOAD" not in text
    assert f"decision: {remote.offer['id']}" in prompt and "Do not accept it" in prompt
    assert "collab recv" not in prompt or delivery == "message"


def test_an_offer_that_is_not_held_is_not_announced(remote):
    root = remote.profile.dir
    wake.write_config(root, wake.WakeConfig(command=["true"]))
    waker = wake.Waker(root, "s_test")
    assert waker.note(remote.env, own_name="alice") is False, "our own, echoed"
    stranger = remote_store.make_offer(session_id="s_test", sender_id="p_x", recipient_id="p_y",
                                       target="t", kind="prompt", text="never held here")
    forged = Envelope(kind=KIND_CHAT, sender="mal", sender_id="p_x", to_id="p_y", seq=99,
                      text=remote_store.wire_text(stranger))
    assert waker.note(forged, own_name="bob") is False
    remote.inbox.decline(remote.offer["id"])
    assert waker.note(remote.env, own_name="bob") is False, "already settled"


def test_what_waits_can_be_shown_without_the_senders_words(remote):
    (row,) = remote.inbox.waiting()
    assert row["id"] == remote.offer["id"] and set(row) == {"id", "sender_id", "kind", "expires_at"}


# --- A5: decline and expiry --------------------------------------------------------------

@pytest.mark.parametrize("where", ["window", "command"])
def test_a_decline_reaches_the_requester_once(remote, where):
    if where == "window":
        remote.world.hello.choice = "decline"
        assert accept(remote) == 0
    else:
        assert cli.main(["remote", "decline", remote.offer["id"]]) == 0
    assert _told(remote.world.store) == [], "nothing until the outbox is sent"
    assert remote_delivery.flush(remote.profile, remote.world.bob_hub) == 1
    (outcome,) = _told(remote.world.store)
    assert outcome["state"] == "declined" and outcome["offer_id"] == remote.offer["id"]
    assert remote_delivery.flush(remote.profile, remote.world.bob_hub) == 0
    sender = SimpleNamespace(dir=remote.profile.dir / "sender", participant_id=remote.offer["sender_id"])
    remote_store.Inbox(sender.dir).remember_sent(remote.offer)
    event = Envelope(kind="system", sender="collab", to_id=sender.participant_id,
                     body={"event": "remote-outcome", "remote_outcome": outcome})
    assert remote_store.outcomes(sender, [event])[0]["state"] == "declined"


def test_a_declined_offer_cannot_be_approved_after_it(hub, signer):
    adapter, env, offer, request, approved = ready(hub, signer)
    adapter.report("test-bob", offer["id"], state="declined", key="d" * 24, source_seq=env.seq)
    adapter.report("test-bob", offer["id"], state="declined", key="d" * 24, source_seq=env.seq)
    with pytest.raises(Rejected):
        adapter.consume("test-bob", request["request_id"], receipt=approved["receipt"])
    with pytest.raises(Rejected, match="remote_declined"):
        adapter.prepare("test-bob", source_seq=env.seq, binding=binding())
    assert [o["state"] for o in _told(hub.store)] == ["declined"]


def test_only_the_receiver_declines_and_not_once_it_was_consumed(hub, signer):
    from collab.server.approval_remote import RemoteApprovals
    env, offer = source(hub)
    adapter = RemoteApprovals(hub.api)
    for token in ("test-alice", "test-carol"):
        with pytest.raises(Rejected, match="unknown_remote"):
            adapter.report(token, offer["id"], state="declined", key="d" * 24, source_seq=env.seq)
    other, _ = source(hub)
    with pytest.raises(Rejected, match="unknown_remote_approval"):
        adapter.report("test-bob", offer["id"], state="declined", key="d" * 24, source_seq=other.seq)
    adapter, env, offer, request, approved = ready(hub, signer)
    adapter.consume("test-bob", request["request_id"], receipt=approved["receipt"])
    with pytest.raises(Rejected, match="remote_already_consumed"):
        adapter.report("test-bob", offer["id"], state="declined", key="d" * 24, source_seq=env.seq)


def test_an_older_hub_that_takes_no_decline_does_not_block_the_reports_behind_it(remote, monkeypatch):
    remote.inbox.decline(remote.offer["id"])
    with remote.inbox._db() as db:
        db.execute("INSERT INTO outcomes(id,state,key,sent,updated) VALUES ('rq_later','delivered',?,0,?)",
                   ("k" * 24, time.time() + 1))
    sent = []

    def call(self, method, path, body=None):
        sent.append(body["state"])
        if body["state"] == "declined":
            raise strong.ApprovalRefused("invalid_field", 400)
        return {}
    monkeypatch.setattr(strong.ApprovalClient, "_call", call)
    assert remote_delivery.flush(remote.profile, object()) == 2 and sent == ["declined", "delivered"]


def test_the_requester_works_out_an_expiry_by_its_own_clock(tmp_path, monkeypatch):
    """It read `offered` for ever. And the offer's times are the hub's: a
    requester whose clock is an hour out must not call a new offer expired."""
    profile = SimpleNamespace(dir=tmp_path, participant_id="p_me")
    now = time.time()
    offer = remote_store.make_offer(session_id="s", sender_id="p_me", recipient_id="p_peer", target="t",
                                    kind="prompt", text="x", now=now - 3600)
    remote_store.Inbox(tmp_path).remember_sent(offer)
    assert remote_store.outcomes(profile, [])[0]["state"] == "offered"
    monkeypatch.setattr(remote_store.time, "time", lambda: now + 900 + 61)
    assert remote_store.outcomes(profile, [])[0]["state"] == "expired"


def test_a_sent_table_from_before_expiry_was_kept_still_reads(tmp_path):
    box = remote_store.Inbox(tmp_path)
    offer = remote_store.make_offer(session_id="s", sender_id="p_me", recipient_id="p", target="t",
                                    kind="prompt", text="x")
    box.remember_sent(offer)
    with box._db() as db:
        db.execute("ALTER TABLE sent DROP COLUMN expires")
    assert box.sent_offers()[offer["id"]]["expires"] is None


# --- A6, A7, A9: what the receiver is told ---------------------------------------------

def test_a_request_aimed_elsewhere_says_where_and_what_to_ask_for(remote, capsys):
    w = remote.world
    sender = w.store.participant_for_token(w.host_token)
    wrong = remote_store.make_offer(session_id="s_test", sender_id=sender.id, recipient_id=w.bob.id,
                                    target="a-guess", kind="prompt", text="x")
    env = w.store.append(Envelope(kind=KIND_CHAT, sender=sender.name, sender_id=sender.id, to="bob",
                                  to_id=w.bob.id, room=None, text=remote_store.wire_text(wrong)))
    remote_store.receive_envelope(remote.profile, env)
    assert cli.main(["remote", "accept", wrong["id"]]) == 1
    said = _said(capsys)
    assert "a-guess" in said and "--target thread-remote" in said and w.hello.windows == []


@pytest.mark.parametrize("usable_in, says", [(600, "approve after that"), (1000, "offer it again")])
def test_a_cooling_off_that_outlasts_the_request_says_so(remote, capsys, usable_in, says):
    w = remote.world
    with w.store._lock:
        w.store._db.execute("UPDATE approval_keys SET usable_at=?", (int(time.time()) + usable_in,))
        w.store._db.commit()
    assert accept(remote) == 1 and w.hello.windows == [], "the cooling-off itself still holds"
    assert says in _said(capsys)


def test_the_open_window_is_announced_before_the_command_waits_on_it(remote, capsys):
    real, before = remote.world.hello.open_window, []

    def window(request, fetch):
        before.append(_said(capsys))
        return real(request, fetch)
    remote.world.hello.open_window = window
    assert accept(remote) == 0
    assert "The approval window is open" in before[0]


# --- A8: clocks that disagree ------------------------------------------------------------

def test_an_offer_is_stamped_by_the_hub_and_judged_by_its_stamp(remote, monkeypatch, tmp_path):
    """The sender's clock 35 s fast, or the receiver's 35 s slow, dropped the
    offer for good, and only the receiver's log said so."""
    from collab.worker import Store as Worker
    w = remote.world
    with w.store.edit_meta(w.bob.id) as meta:
        meta["remote_consent_version"] = 2
    sender = w.store.participant_for_token(w.host_token)
    profile = SimpleNamespace(dir=tmp_path / "sender", session_id="s_test", participant_id=sender.id,
                              name="alice", working_path=str(tmp_path))
    monkeypatch.setattr(cli, "_require_own_profile", lambda args: profile)
    monkeypatch.setattr(cli, "_client", lambda profile: HubClient(w.base, w.host_token))
    monkeypatch.setattr(Worker, "status", lambda self: {"enabled": True})
    wires = []
    monkeypatch.setattr(Worker, "send", lambda self, text, **kw: wires.append(text) or 1)
    real = time.time
    monkeypatch.setattr(remote_store, "time", SimpleNamespace(time=lambda: real() + 300))
    assert cli.main(["remote", "offer", "--to", "bob", "--target", "thread-remote", "--text", "x"]) == 0
    monkeypatch.undo()
    offer = json.loads(wires[0][len(remote_store.OFFER_PREFIX):])
    assert abs(offer["created_at"] - time.time()) < 10
    env = w.store.append(Envelope(kind=KIND_CHAT, sender="alice", sender_id=sender.id, to="bob",
                                  to_id=w.bob.id, room=None, text=wires[0]))
    assert remote_store.receive_envelope(remote.profile, env, now=time.time() - 300) is True, \
        "a receiver five minutes slow holds it"


def test_an_offer_from_the_hubs_own_future_is_still_refused(remote):
    w = remote.world
    sender = w.store.participant_for_token(w.host_token)
    offer = remote_store.make_offer(session_id="s_test", sender_id=sender.id, recipient_id=w.bob.id,
                                    target="t", kind="prompt", text="x", now=time.time() + 35)
    env = w.store.append(Envelope(kind=KIND_CHAT, sender="alice", sender_id=sender.id, to="bob",
                                  to_id=w.bob.id, room=None, text=remote_store.wire_text(offer)))
    with pytest.raises(ValueError, match="from the future"):
        remote_store.receive_envelope(remote.profile, env)


def test_a_slow_clock_is_named_when_it_refuses_a_review(remote, capsys):
    remote.world.offset[0] = 121            # the hub, two minutes ahead of this machine
    # …and by all of it: that offset is of its approvals alone, and a hub has one clock, by which it stamps the roster too.
    hub_time.note(remote.profile.dir, {"server_time": time.time() + 121})
    assert accept(remote) == 1 and remote.world.hello.windows == []
    said = _said(capsys)
    assert any(f"clock is about {n} s behind" in said for n in (119, 120, 121)), said


# --- A10: two daemons over the feed ----------------------------------------------------------

def test_two_daemons_carry_a_request_its_delivery_and_its_answer(live_server, tmp_path, monkeypatch, caplog):
    """The whole trail through two real daemons and the hub's feed: arrival
    announced, approved, delivered, answered – and a second one declined. Two
    state roots in ONE process on one machine; the provider's adapter and the
    window are stand-ins."""
    import asyncio
    import shutil

    from collab.client.daemon import Daemon
    from collab.config import SessionProfile, set_remote_delivery
    from test_strong_approval_client import FakeHello
    set_remote_delivery(True)
    store, base = live_server["store"], live_server["base"]
    profiles = {}
    for name in ("ann", "cal"):
        # What a current client's join says of itself.
        person = store.add_participant(name, f"{name}-token", meta={"remote_consent_version": 2})
        profiles[name] = SessionProfile(session_id="s_test", url=base, name=name, host_name="alice",
                                        token=f"{name}-token", home=str(tmp_path / name),
                                        participant_id=person.id)
        profiles[name].save(make_current=False)
    ann, cal = profiles["ann"], profiles["cal"]
    command = [shutil.which("collab"), "wake", "deliver", "--to", "codex", "--target", "thread-remote"]
    wake.write_config(cal.dir, wake.WakeConfig(command=command))
    hello, offset = FakeHello(), [-601]
    live_server["app"].state.approvals.clock = lambda: int(time.time() + offset[0])
    monkeypatch.setattr(strong, "_hello", lambda: hello)
    delivered = []

    async def exchange(command, prompt, cwd, env, timeout, callback):
        delivered.append(prompt)
    monkeypatch.setattr(remote_delivery, "_exchange", exchange)
    # The turn itself is not under test: it would start the configured agent.
    monkeypatch.setattr(wake.Waker, "due", lambda self, *a, **k: (False, "held by the test"))

    daemons = []

    def until(ready, what, seconds=45):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if ready():
                return
            time.sleep(0.05)
        raise AssertionError(f"no {what} within {seconds} s; logs: {[r.getMessage() for r in caplog.records][-8:]}")

    def state(offer):
        rows = remote_store.outcomes(ann, Events(ann.dir).remote_outcome_events())
        return next(r for r in rows if r["request_id"] == offer["id"])

    def offer(text):
        made = remote_store.make_offer(session_id="s_test", sender_id=ann.participant_id,
                                       recipient_id=cal.participant_id, target="thread-remote",
                                       kind="prompt", text=text)
        remote_store.Inbox(ann.dir).remember_sent(made)
        with HubClient(base, "ann-token") as client:
            client._request("POST", "/ext/collab/v1/messages/by-id",
                            json={"to_id": cal.participant_id, "text": remote_store.wire_text(made)})
        until(lambda: made["id"] in {r["id"] for r in remote_store.Inbox(cal.dir).waiting()}, "arrival")
        return made
    def drive():
        until(lambda: len(daemons) == 2 and all(d.state == "live" for d in daemons), "feeds")
        with HubClient(base, "cal-token") as client:
            api, key = strong.ApprovalClient(client), strong.hello_key_name("s_test", cal.participant_id)
            begun = api.enrol_begin("hello")
            api.enrol_finish(begun["challenge_id"], hello.enrol(key, begun["challenge"]))
        offset[0] = 0
        inbox = remote_store.Inbox(cal.dir)
        monkeypatch.setattr(cli, "_require_own_profile", lambda args: cal)
        monkeypatch.setattr(cli, "_client", lambda profile: HubClient(base, "cal-token"))
        inbox.bind("thread-remote", command, remote_delivery.working_directory(cal))

        first = offer("EXACT WORDS")
        spool = wake.Waker(cal.dir, "s_test").pending
        until(lambda: spool.exists() and first["id"] in spool.read_text(), "announcement")
        assert "EXACT WORDS" not in spool.read_text()
        assert cli.main(["remote", "accept", first["id"]]) == 0
        until(lambda: state(first)["state"] == "delivered", "delivery outcome")
        assert len(delivered) == 1 and b"EXACT WORDS" in delivered[0]
        inbox.record_reply(first["id"], "all 12 pass")
        until(lambda: state(first)["state"] == "answered", "answer")
        assert state(first)["answer"] == "all 12 pass"
        assert state(first)["states"] == ["approved", "delivered", "answered"]

        second = offer("no thank you")
        assert cli.main(["remote", "decline", second["id"]]) == 0
        until(lambda: state(second)["state"] == "declined", "decline")
        assert len(delivered) == 1

    async def life():
        # On the main thread, as in the process: a daemon takes the signals.
        daemons.extend(Daemon(profile) for profile in (ann, cal))
        running = asyncio.gather(*(d.run() for d in daemons))
        try:
            await asyncio.to_thread(drive)
        finally:
            for daemon in daemons:
                daemon._stop.set()
            await asyncio.wait_for(running, 60)
    asyncio.run(life())
