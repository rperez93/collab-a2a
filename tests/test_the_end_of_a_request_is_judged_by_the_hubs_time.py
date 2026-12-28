"""A request from another person carries the hub's times, and its end is judged by the hub's time and never by the receiver's own clock.

Run between two machines, 2026-12-26: on a receiver 20 minutes ahead a request of fifteen minutes was over as it came. It was dropped, the person was shown nothing, the
one who had sent it went on reading `offered`, and all that was left was «remote offer intake refused (ValueError)» in a log."""
from __future__ import annotations

import asyncio
import json
import logging
import sys
import time
from types import SimpleNamespace

import pytest

from collab import hub_time, remote_delivery, remote_requests as requests, wake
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
    clock.reads_the_roster = lambda: hub_time.note(profile.dir, {"server_time": HUB + clock.passed})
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
    bob.reads_the_roster()
    assert bob.inbox.waiting() and bob.inbox.over(offer) is False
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


def test_where_this_machines_date_is_set_in_between_the_next_roster_is_waited_for(bob):
    """The two clocks here then disagree on how long it has been, as after a sleep that one of them did not count. Which of them is right nobody can tell: nothing ends, and nothing runs."""
    bob.wrong = 20 * 60
    bob.reads_the_roster()
    offer = _offer()
    _heard(bob, offer)
    bob.wrong = 0
    assert hub_time.now(bob.profile.dir) is None and bob.inbox.over(offer) is None and [row["id"] for row in bob.inbox.waiting()] == [offer["id"]]
    bob.reads_the_roster()
    assert hub_time.now(bob.profile.dir) == HUB and bob.inbox.over(offer) is False


def test_the_hubs_time_is_known_for_five_minutes_and_not_into_another_start_of_the_machine(bob, monkeypatch):
    path = bob.profile.dir / hub_time.FILE
    assert hub_time.now(bob.profile.dir) is None and hub_time.now(None) is None and not hub_time.fresh(bob.profile.dir)
    bob.reads_the_roster()
    written = path.read_text()
    bob.passed = 50
    bob.reads_the_roster()
    assert path.read_text() == written and hub_time.now(bob.profile.dir) == HUB + 50, "the same, and not written every nine seconds"
    bob.passed = 61
    assert hub_time.now(bob.profile.dir) == HUB + 61 and not hub_time.fresh(bob.profile.dir)
    bob.reads_the_roster()
    assert path.read_text() != written and hub_time.fresh(bob.profile.dir)
    hub_time.note(bob.profile.dir, {"server_time": HUB + 400})
    assert hub_time.now(bob.profile.dir) == HUB + 400, "the hub's own clock was put right"
    bob.passed = 61 + 301
    assert hub_time.now(bob.profile.dir) is None, "nobody has read a roster for five minutes"
    bob.reads_the_roster()
    for boots in ("another start", ""):
        monkeypatch.setattr(hub_time, "_boot", lambda: boots)
        assert hub_time.now(bob.profile.dir) is None


def test_a_machine_that_names_no_start_of_its_own_is_held_by_its_two_clocks(bob, monkeypatch):
    """Two hours and a restart later the counter had begun again, and the hub's time was two hours short."""
    monkeypatch.setattr(hub_time, "_boot", lambda: "")
    bob.reads_the_roster()
    assert hub_time.now(bob.profile.dir) == HUB
    monkeypatch.setattr(hub_time, "_since_boot", lambda: 5100.0)
    bob.passed = 7200
    assert hub_time.now(bob.profile.dir) is None


@pytest.mark.parametrize("told", [float("nan"), float("inf"), 10**400, 1e300, 0, -1, True, "5", None])
def test_what_is_no_time_changes_nothing_and_raises_nothing(bob, told):
    bob.reads_the_roster()
    hub_time.note(bob.profile.dir, {"server_time": told})
    hub_time.note(bob.profile.dir, None)
    assert hub_time.now(bob.profile.dir) == HUB


@pytest.mark.parametrize("damaged", ["", "[]", "{", '{"hub": "x", "since_boot": 1, "date": 1, "boot": ""}', '{"hub": 1' + "0" * 400 + ', "since_boot": 1, "date": 1, "boot": ""}',
                                     '{"hub": 1800000000, "since_boot": 9e9, "date": 1, "boot": ""}', " " * 2000 + "{}"])
def test_a_damaged_file_says_nothing(bob, damaged):
    (bob.profile.dir / hub_time.FILE).write_text(damaged)
    assert hub_time.now(bob.profile.dir) is None


def test_more_than_a_reading_is_none(bob):
    """Whoever writes into that folder does not have a listener read it to its end."""
    bob.reads_the_roster()
    path = bob.profile.dir / hub_time.FILE
    path.write_text(path.read_text() + " " * 2000)
    assert hub_time.now(bob.profile.dir) == HUB, "the control: what follows the reading is not read"
    path.write_text(" " * 2000 + path.read_text())
    assert hub_time.now(bob.profile.dir) is None


def test_what_passes_is_counted_by_a_clock_that_nobody_sets(tmp_path, monkeypatch):
    """The real one, with this machine's date put forward by 100 seconds between two looks. Counted by the date the hub's time went with it."""
    hub_time.note(tmp_path, {"server_time": HUB})
    assert 0 <= hub_time.now(tmp_path) - HUB < 5
    real = time.time()
    monkeypatch.setattr(time, "time", lambda: real + 100)
    assert hub_time.now(tmp_path) is None


def test_a_folder_that_cannot_be_written_stops_no_roster(bob):
    """It raised out of the listener's read, which then kept neither the snapshot nor who it is itself."""
    import os
    if os.geteuid() == 0:
        pytest.skip("root writes everywhere")
    bob.profile.dir.chmod(0o500)
    try:
        bob.reads_the_roster()
    finally:
        bob.profile.dir.chmod(0o700)
    assert hub_time.now(bob.profile.dir) is None


def test_the_listener_writes_it_as_it_reads_the_roster(bob):
    import httpx
    asked = []

    def hub(request):
        """Behind the shared proxy: «unchanged» wherever it may say so, with the two `Date` headers that such an answer has there, read as one."""
        asked.append("If-None-Match" in request.headers)
        if asked[-1]:
            return httpx.Response(304, headers=[("date", "Fri, 15 Jan 2027 08:00:01 GMT"), ("date", "Fri, 15 Jan 2027 08:00:00 GMT")])
        return httpx.Response(200, headers={"etag": "E"}, json={"participants": [], "server_time": HUB + bob.passed})

    async def read():
        async with httpx.AsyncClient(transport=httpx.MockTransport(hub)) as client:
            await daemon._fetch_snapshot(client)
    daemon = listener.Daemon(bob.profile)
    offer = _offer()
    _heard(bob, offer)
    # The date here is put right by four seconds before the third: a roster that is unchanged is carried on by that date, for how long somebody has not been heard from, and is no reading.
    for second, bob.wrong in ((0, 1200), (1, 1200), (2, 1204), (70, 1204), (71, 1204)):
        bob.passed = second
        asyncio.run(read())
        assert not daemon._snapshot_error and hub_time.now(bob.profile.dir) == HUB + second and bob.inbox.over(offer) is False
    assert asked == [False, True, True, False, True], "and asked for whole again after a minute: «unchanged» carries no time"


@pytest.mark.parametrize("wrong, left, says", [(1200, 600, "1200 s ahead of"), (-1200, 600, "1200 s behind"), (-1200, 120, "1200 s behind"), (-840, 60, "840 s behind"), (1200, 120, "1200 s ahead of"),
                                               (0, 600, None), (45, 600, None), (115, 600, None), (116, 600, "116 s ahead of"), (300, 600, "300 s ahead of"),
                                               (-30, 600, None), (-31, 600, "31 s behind"), (-45, 600, "45 s behind"), (-45, 300, "45 s behind")])
def test_whoever_accepts_with_a_wrong_clock_reads_by_how_much(bob, monkeypatch, wrong, left, says):
    """The approval window is this machine's own and goes by its date. «An invalid expiry» was all that one that is ahead said, and «about 720 s behind» what one read whose clock was 1200 s
    behind: it was worked out from a review that was taken to have its whole ten minutes left. A review with less than that left passed on a machine 45 s behind, and every one at 300 s ahead: the
    window opened, the person approved, and only then the hub's challenge was refused, for 30 s behind and 115 s ahead are its bounds."""
    bob.wrong = wrong
    bob.reads_the_roster()
    from collab.consent_hello import b64url
    offer, digest = {**_offer(ago=600 - left, ttl=600 if left < 600 else 3600), "source_seq": 7}, "d"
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
    prepared = {"digest": digest, "source_seq": 7, "request_id": "r_1", "expires_at": int(HUB + left)}
    answer = {"canonical_review": b64url(raw), "review": review, "digest": digest, "request_id": "r_1", "required_strength": "strong", "state": "pending"}
    if says is None:
        assert remote_approval.verify_review(answer, prepared, offer, binding, bob.profile).request_id == "r_1"
        return
    with pytest.raises(Mismatch, match=says) as said:
        remote_approval.verify_review(answer, prepared, offer, binding, bob.profile)
    assert "nothing was approved and nothing ran" in str(said.value) and "the request still waits" in str(said.value)
    (bob.profile.dir / hub_time.FILE).unlink()
    if 0 < left - wrong <= 630:
        return                                          # by this machine's date alone nothing is wrong with it, and `accept` ends before this where the hub's time is not known
    with pytest.raises(Mismatch, match="does not fit this machine's clock"):
        remote_approval.verify_review(answer, prepared, offer, binding, bob.profile)


@pytest.mark.parametrize("wrong", [-1200, -45, -31, -30, 0, 45, 115, 116, 300, 1200])
def test_no_window_is_opened_that_would_refuse_the_hubs_challenge(monkeypatch, wrong):
    """The bounds are the Hello window's own, asked of that window here, so that the two cannot part. PowerShell and the key are stand-ins."""
    from collab import consent_hello as hello
    from collab.server.approval_challenge import CHALLENGE_SECONDS
    monkeypatch.setattr(time, "time", lambda: HUB + wrong)
    monkeypatch.setattr(hello, "_run", lambda *args, **how: {"choice": "approve"})
    monkeypatch.setattr(hello, "_checked", lambda answer: answer)
    signed = []

    def sign(credential, challenge, deadline):
        signed.append(deadline)
        raise hello.Refused("Refused")
    monkeypatch.setattr(hello, "sign", sign)
    request = {"request_id": "r_1", "requester_id": "p_ann", "digest": "a" * 64, "credential_id": "collab-k", "review_text": "{}", "expires_at": HUB + 600}
    outcome = hello.open_window(request, lambda: {"api_version": 1, "request_id": "r_1", "credential_id": "collab-k", "digest": "a" * 64, "method": "hello", "challenge_id": "c_1",
                                                  "expires_at": int(HUB) + CHALLENGE_SECONDS, "challenge": hello.b64url(b"x" * 32)})
    assert bool(signed) is not remote_approval._too_far(wrong), outcome
    assert signed or outcome["choice"] in ("expired", "unavailable")


# -- approved, claimed and run ---------------------------------------------------------------------------

@pytest.fixture
def agent(bob, monkeypatch):
    """bob's agent stands behind a stand-in adapter; `step` does one of the three and says whether it was done."""
    monkeypatch.setattr(remote_delivery, "destination", lambda command: {"adapter": "stand-in", "session_id": "coding-session"})
    ran = bob.profile.dir / "ran.txt"
    command = [sys.executable, "-c", "import pathlib,sys; pathlib.Path(sys.argv[1]).write_text(sys.stdin.read())", str(ran)]
    wake.write_config(bob.profile.dir, wake.WakeConfig(command=command))
    cwd = remote_delivery.working_directory(bob.profile)
    bob.inbox.bind("coding-session", command, cwd)
    bob.reads_the_roster()
    bob.offer = _offer(ttl=600)
    _heard(bob, bob.offer)
    how = dict(reviewed_digest=requests.digest(bob.offer), session_id="s_1", recipient_id="p_bob", target="coding-session", command=command, cwd=cwd)
    held = {}

    def step(name):
        try:
            if name == "approve":
                held["attempt"] = bob.inbox.begin_strong_attempt(bob.offer["id"], **how)
            elif name == "record":
                bob.inbox.finish_strong_attempt(bob.offer["id"], held["attempt"], "rc_1", **how, delivery_digest=requests.delivery_sha256(bob.offer, "coding-session"))
            elif name == "claim":
                held["claimed"] = remote_delivery.prepare(bob.profile)
                return held["claimed"] is not None
            else:
                return asyncio.run(remote_delivery.deliver(bob.profile, held["claimed"])) and ran.exists()
        except ValueError:
            return False
        return True
    bob.step, bob.ran = step, ran
    return bob


STEPS = ("approve", "record", "claim", "run")


@pytest.mark.parametrize("at", STEPS)
@pytest.mark.parametrize("wrong", [8 * 60, 3 * 3600, -3 * 3600], ids=["eight minutes ahead", "three hours ahead", "three hours behind"])
def test_each_step_of_a_delivery_goes_by_the_hubs_time_and_not_by_this_machines_date(agent, at, wrong):
    """The last look before the agent is given it asked the date: on a machine eight minutes ahead one with seven minutes left ended as `failed`."""
    before = STEPS[:STEPS.index(at)]
    assert all(agent.step(name) for name in before)
    agent.wrong, agent.passed = wrong, 180
    agent.reads_the_roster()
    assert agent.step(at) is True


@pytest.mark.parametrize("at", STEPS)
@pytest.mark.parametrize("wrong", [0, -3 * 3600], ids=["its date is right", "three hours behind"])
def test_and_none_is_taken_once_it_is_over_at_the_hub(agent, at, wrong):
    assert all(agent.step(name) for name in STEPS[:STEPS.index(at)])
    agent.wrong, agent.passed = wrong, 601
    agent.reads_the_roster()
    assert agent.step(at) is False and not agent.ran.exists()


@pytest.mark.parametrize("at", STEPS)
def test_nothing_is_approved_claimed_or_run_while_the_hubs_time_is_not_known(agent, at, monkeypatch):
    """A machine that was started again, with its date three hours behind and no roster read yet, ran a request that had been over for 45 minutes."""
    assert all(agent.step(name) for name in STEPS[:STEPS.index(at)])
    monkeypatch.setattr(hub_time, "_boot", lambda: "another start")
    agent.wrong, agent.passed = -3 * 3600, 3300
    assert agent.step(at) is False and not agent.ran.exists()


def test_a_claim_waits_for_the_first_roster_and_loses_nothing(agent, monkeypatch):
    assert agent.step("approve") and agent.step("record")
    boot = hub_time._boot()
    monkeypatch.setattr(hub_time, "_boot", lambda: "another start")
    assert agent.step("claim") is False and agent.inbox.list()[0]["state"] == "accepted" and boot != "another start"
    agent.passed = 60
    agent.reads_the_roster()
    assert agent.step("claim") and agent.step("run") and agent.inbox.list()[0]["state"] == "delivered"


def test_accept_asks_the_hub_for_its_time_where_no_listener_has_and_ends_where_it_does_not_say(bob):
    """`collab remote accept` works without a listener."""
    from collab.client.hub_client import HubError
    asked = []

    class Hub:
        says = {"server_time": HUB}

        def participants(self):
            asked.append(1)
            if self.says is None:
                raise HubError("nobody there")
            return self.says
    hub = Hub()
    remote_approval._hub_says(hub, bob.profile)
    remote_approval._hub_says(hub, bob.profile)
    assert len(asked) == 1 and hub_time.now(bob.profile.dir) == HUB
    bob.passed = 400
    for hub.says in (None, {}):
        with pytest.raises(Mismatch, match="nobody can tell whether this request is over; nothing is handed to your agent"):
            remote_approval._hub_says(hub, bob.profile)


# -- the queue -------------------------------------------------------------------------------------------

def _from(bob, sender, seq, ago=0.0):
    offer = requests.make_offer(session_id="s_1", sender_id=sender, recipient_id="p_bob", target="coding-session", kind="prompt", text="x", now=HUB - ago, ttl=900)
    bob.inbox.receive(offer, session_id="s_1", sender_id=sender, recipient_id="p_bob", source_seq=seq)
    return offer["id"]


def test_with_no_hub_time_the_oldest_gives_way_and_it_is_said(bob, caplog):
    """Sixteen old ones of one sender, or 128 in all, filled the queue, and a good one was refused, also after a roster had come."""
    old = [_from(bob, "p_ann", n + 1, ago=1000) for n in range(requests.MAX_SENDER_RECORDS)]
    with caplog.at_level(logging.WARNING):
        good = _from(bob, "p_ann", 900)
    kept = {row["id"] for row in bob.inbox.waiting()}
    assert good in kept and old[0] not in kept and set(old[1:]) < kept and len(kept) == requests.MAX_SENDER_RECORDS
    assert "gave way to a newer one" in caplog.text and "the hub's time is not known" in caplog.text
    bob.reads_the_roster()
    assert [row["id"] for row in bob.inbox.waiting()] == [good]
    more = [_from(bob, "p_ann", 901 + n) for n in range(requests.MAX_SENDER_RECORDS - 1)]
    assert {row["id"] for row in bob.inbox.waiting()} == {good, *more}, "what is over gives way first, and does not count for an hour"
    with pytest.raises(requests.RemoteQueueFull):
        _from(bob, "p_ann", 990)


def test_nobody_puts_out_anothers_request_by_sending_many(bob):
    one = _from(bob, "p_ann", 1)
    for n in range(12):
        for k in range(requests.MAX_SENDER_RECORDS):
            _from(bob, f"p_{n:02}", 100 + n * 20 + k)
    kept = bob.inbox.waiting()
    assert len(kept) == requests.MAX_RECORDS and one in {row["id"] for row in kept}


# -- what else the change says ---------------------------------------------------------------------------

def test_a_panel_has_them_soonest_first_and_the_same_at_each_look(bob):
    """The end was worked out anew to the microsecond at each look, and the panel was drawn again for it."""
    bob.wrong = 1200
    bob.reads_the_roster()
    late, soon = _offer(ttl=900), _offer(ttl=300)
    # THE STORE GIVES THEM IN THE OTHER ORDER: heard at one moment they come by their ids, and by chance alone the soonest was first in half of the runs.
    late["id"], soon["id"] = sorted((late["id"], soon["id"]))
    for offer in (late, soon):
        _heard(bob, offer)
    assert [row["id"] for row in bob.inbox.list()] == [late["id"], soon["id"]]
    first = bob.inbox.waiting()
    bob.passed, bob.wrong = 0.4, 1200.01                       # the two clocks are not read at one moment
    assert [row["id"] for row in first] == [soon["id"], late["id"]] and bob.inbox.waiting() == first


def test_one_that_was_over_as_it_came_is_in_the_record_of_what_was_refused(bob, monkeypatch):
    bob.reads_the_roster()
    noted = []
    monkeypatch.setattr(requests.Inbox, "_audit", lambda self, event, offer, **how: noted.append((event, how.get("details"))))
    _heard(bob, _offer(ago=1000))
    assert noted == [("offer_refused", {"reason": "expired"})]


def test_one_stamped_by_the_hub_is_from_no_future_on_a_machine_that_is_behind(bob):
    """With no word of when it arrived: the hub's time here says it."""
    bob.wrong = -3600
    bob.reads_the_roster()
    offer = _offer()
    assert bob.inbox.receive(offer, session_id="s_1", sender_id="p_ann", recipient_id="p_bob", source_seq=3) is True
