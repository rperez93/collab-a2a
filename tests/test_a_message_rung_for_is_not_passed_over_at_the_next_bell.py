"""A message was rung for and nobody has read it yet; another one comes, and the next bell rings (`attention._rung`).

THE NEXT BELL'S RECORD HELD ITS OWN MESSAGES ALONE: it said «1 new event(s)» beside two unread, and `collab recv --notice`, which it names, showed the second. The
first stood unread until somebody typed a plain `collab recv`. No fault of the machine and no kill was needed, only an agent in a turn of more than half an hour.
New with the bell that rings again after that time; before it the first record stood until it was read. THE OTHER FAULTS TO LOOK FOR: a bell that stays shut, for
a security alarm above all, over something that no `recv` will ever mark; and the same work named again at every bell.
"""
from __future__ import annotations

import contextlib
import json
import os
import threading
import time

import pytest

from collab import attention, cli, wake, worker
from collab.client import daemon as d
from collab.client.hub_client import HubClient
from collab.client.inbox import Inbox
from collab.client.worker_service import Conversation
from collab.protocol import Envelope
from collab.remote_requests import RECEIVER_TARGET, make_offer, wire_text
from test_a_debate_that_goes_round_is_put_to_somebody_once import ladder, say, table  # noqa: F401 – fixtures
from test_an_agent_that_has_read_is_rung_for_again import _command, _passes
from whole_daemon import until


def _said(seq, who="peer", **more):
    return Envelope(kind=more.pop("kind", "chat"), sender=who, sender_id=f"p_{who}", text=more.pop("text", f"message {seq}"), seq=seq, room="general", **more)


def _alarm(seq):
    return Envelope(kind="system", sender="collab", seq=seq, text="SECURITY", room="general", body={"event": "approval-security"})


class Bells:
    """An inbox, its bell, and a clock that can be moved on."""

    def __init__(self, profile, monkeypatch):
        self.profile, self.root, self.inbox, self.ahead = profile, d.DaemonPaths(profile.dir).root, Inbox(profile.dir), 0.0
        real = time.time
        monkeypatch.setattr(attention.time, "time", lambda: real() + self.ahead)
        monkeypatch.setattr(cli, "_require_profile", lambda args: profile)
        monkeypatch.setattr(cli, "is_running", lambda p: 1)

    def come(self, *seqs):
        for seq in seqs:
            self.inbox.record(_said(seq))

    def claims(self, *seqs):
        return attention.claim(self.root, max(seqs), list(seqs))

    def rings(self, *seqs):
        """A whole bell for these, once the latch has let go."""
        self.ahead += 1_900
        assert self.claims(*seqs)
        attention.delivered(self.root, max(seqs), list(seqs))

    def recv(self, *flags):
        status, out, _ = _command("--notice", *flags)
        assert status == 0
        return [int(line.rpartition("message ")[2]) for line in out.splitlines() if "message " in line and line.startswith("[")]

    def record(self):
        return attention._load(self.root)


@pytest.fixture
def bells(profile, monkeypatch):
    profile.participant_id = "p_me"
    profile.save()
    one = Bells(profile, monkeypatch)
    yield one
    one.inbox.close()


# --- every state of the record before it -----------------------------------------------------------

def test_one_that_was_rung_for_once(bells):
    bells.come(1)
    bells.rings(1)
    bells.come(2)
    assert not bells.claims(2), "before the half hour there is no second bell"
    bells.rings(2)
    assert attention.owed(bells.root, 2) == 1 and bells.recv() == [1, 2] and bells.recv() == []
    bells.come(3)
    bells.rings(3)
    assert attention.owed(bells.root, 3) == 0 and bells.recv() == [3]


def test_one_that_was_rung_for_twice_and_seven_bells_that_nobody_read(bells):
    bells.come(1)
    bells.rings(1)
    bells.ahead += 1_900
    assert attention.overdue(bells.root) == [1]
    bells.rings(1)
    for seq in range(2, 8):
        bells.come(seq)
        bells.rings(seq)
    assert attention.owed(bells.root, 7) == 6 and bells.recv() == [1, 2, 3, 4, 5, 6, 7] and not attention.pending(bells.root)


@pytest.mark.parametrize("beside", ["no worker", "a worker that has let go"])
def test_an_alarm_behind_an_unread_message_rings_no_later_than_before(bells, beside):
    """Not within the half hour of the bell before it, as ever since there is one; and at once behind that, with a word of the older message."""
    wake.write_config(bells.root, wake.WakeConfig(command=["true"], delivery="notice", settle=0, min_gap=0))
    waker = wake.Waker(bells.root, "s", attended=lambda: False)
    bells.come(1)
    bells.rings(1)
    if beside != "no worker":
        store = worker.Store(bells.root)
        store.configure({"agent": "codex", "scope": "Coordinate"})
        for _ in range(worker.RELEASE_AFTER):
            store.turn_failed(final=False)
        assert store.agent_read(1, decided=True)            # as the listener does once its bell is there
    rang = time.time()
    bells.inbox.record(Envelope(kind="system", sender="collab", seq=2, text="message 2", room="general", body={"event": "approval-security"}))
    waker.note(_alarm(2))
    for minutes, due in ((1, False), (29, False), (30.1, True)):
        bells.ahead += rang + 60 * minutes - time.time()
        assert waker.due()[0] is due, minutes
    batch = waker.take()
    assert bells.claims(2)
    assert waker.prompt(batch).startswith("Collab: 1 new event(s), through sequence 2, and 1 from before that you have not read.")
    waker.succeeded(batch)
    assert bells.recv() == [1, 2]


def test_the_second_ring_with_nothing_new_still_begins_at_the_oldest(bells):
    bells.come(1, 2)
    bells.rings(1)
    bells.rings(2)
    wake.write_config(bells.root, wake.WakeConfig(command=["true"], delivery="notice", settle=0, min_gap=0))
    record = bells.record()
    (bells.root / "attention.json").write_text(json.dumps({**record, "times": 1}))
    bells.ahead += 1_900
    waker = wake.Waker(bells.root, "s", attended=lambda: False)
    assert waker.ring_again()
    batch = waker.take()
    bells.claims(*[event["seq"] for event in batch.events()])
    assert "1 new event(s), through sequence 2, and 1 from before that you have not read." in waker.prompt(batch)
    waker.succeeded(batch)
    assert bells.recv() == [1, 2]


@pytest.mark.parametrize("seen", [0, 2])
def test_a_page_that_was_cut_off_leaves_the_rest_to_the_next_bell(bells, seen):
    """`collab recv --notice | head`: what had been shown is read, and the notice is answered."""
    bells.come(*range(1, 6))
    bells.rings(*range(1, 6))
    if seen:
        bells.inbox.mark_read(list(range(1, seen + 1)))
        attention.answered(bells.root, 5)
    bells.come(6)
    bells.rings(6)
    assert attention.owed(bells.root, 6) == 5 - seen and bells.recv() == list(range(seen + 1, 7))


@pytest.mark.parametrize("unread, bell, seen", [(201, 67, 100), (90, 90, 50)])
def test_past_a_page_and_past_the_numbers_of_a_record_nothing_is_passed_over(bells, unread, bell, seen):
    """With a list of numbers taken along, 61 of 201 and 39 of 90 were: what lay between the numbers was carried by nobody once the first of them were read."""
    bells.come(*range(1, unread + 1))
    for first in range(1, unread + 1, bell):
        bells.rings(*range(first, first + bell))
    assert bells.recv("--limit", str(seen)) == list(range(1, seen + 1))
    bells.come(unread + 1)
    bells.rings(unread + 1)
    assert attention.owed(bells.root, unread + 1) == unread - seen
    shown = []
    while page := bells.recv():
        shown += page
    assert shown == list(range(seen + 1, unread + 2))


def test_a_delivery_that_fails_leaves_the_record_as_it_was(bells):
    """Taken away with the claim, nobody knew of the first message at the next try."""
    bells.come(1)
    bells.rings(1)
    before = bells.record()
    bells.come(2)
    bells.ahead += 1_900
    for _ in range(2):
        assert bells.claims(2)
        attention.release(bells.root, 2, provisional_only=True)
        assert bells.record() == before
    bells.rings(2)
    assert bells.recv() == [1, 2]


def test_the_first_bell_of_all_that_fails_leaves_none(bells):
    bells.come(1)
    assert bells.claims(1)
    attention.release(bells.root, 1, provisional_only=True)
    assert not (bells.root / "attention.json").exists()


def test_killed_between_the_claim_and_its_end(bells):
    bells.come(1, 2, 3)
    bells.rings(1)
    bells.ahead += 1_900
    assert bells.claims(2)
    bells.rings(3)
    assert "was" not in bells.record() and bells.recv() == [1, 2, 3]
    bells.come(4)
    bells.ahead += 1_900
    assert bells.claims(4)
    attention.release(bells.root, 4, provisional_only=True)
    assert bells.record()["seq"] == 3, "one record back, whatever came between"


def test_killed_in_one_delivery_and_failed_in_the_next_the_last_bell_that_rang_is_back(bells):
    """And not the claim of the one that was killed: nobody had been rung for that."""
    bells.come(1, 2, 3)
    bells.rings(1)
    rang = bells.record()
    for seq in (2, 3):
        bells.ahead += 1_900
        assert bells.claims(seq)
    attention.release(bells.root, 3, provisional_only=True)
    assert bells.record() == rang


def test_what_is_read_while_the_bell_is_delivered_is_answered_whole(bells):
    bells.come(1, 2)
    bells.rings(1)
    bells.ahead += 1_900
    assert bells.claims(2) and bells.recv() == [1, 2]
    attention.delivered(bells.root, 2, [2])
    assert not attention.pending(bells.root) and attention.owed(bells.root, 2) == 0


def test_an_inbox_that_does_not_answer_passes_nothing_over(bells, monkeypatch):
    bells.come(1, 2)
    bells.rings(1)
    with monkeypatch.context() as away:
        away.setattr(attention, "_earlier", lambda *a: None)
        bells.rings(2)
        assert attention.owed(bells.root, 2) == 0, "no number is made up"
    assert bells.recv() == [1, 2]


@pytest.mark.parametrize("kept", ["{", "[]", '{"seq": 1, "owed": "x"}', '{"seq": 1, "owed": 1.5}', None])
def test_a_record_that_cannot_be_read_has_nothing_to_give(bells, kept):
    bells.come(1, 2)
    if kept is not None:
        (bells.root / "attention.json").write_text(kept)
        os.utime(bells.root / "attention.json", (1, 1))
    bells.rings(2)
    assert bells.recv() == [2]


# --- what is not taken along, and does not shut the bell -------------------------------------------

def _an_offer(bells):
    offer = make_offer(session_id="s_test", sender_id="p_peer", recipient_id=bells.profile.participant_id, target=RECEIVER_TARGET, kind="prompt", text="work")
    bells.inbox.record(_said(1, text=wire_text(offer), to_id=bells.profile.participant_id))


def _answers_up_to(store, seq):
    """A turn of the worker over these, as it ends."""
    state = store.snapshot()
    assert store.commit_turn(expected_cursor=state["cursor"], cursor=seq, summary="", replies=[], escalations=[], expected_generation=state["generation"])


def _one_a_worker_answered(bells):
    bells.come(1)
    store = worker.Store(bells.root)
    store.configure({"agent": "codex", "scope": "Coordinate"})
    _answers_up_to(store, 1)
    store.off()


@pytest.mark.parametrize("kind", ["an offer that its person settled", "answered by a worker", "said to the room and not read"])
def test_the_alarm_rings_at_once_whatever_stands_from_before(bells, kind):
    """What is taken along holds the bell for nobody. Among the numbers that the latch waits for, it did at every bell: an alarm came half an hour late."""
    {"an offer that its person settled": _an_offer, "answered by a worker": _one_a_worker_answered}.get(kind, lambda one: one.come(1))(bells)
    bells.rings(1)
    outcome = Envelope(kind="system", sender="collab", seq=2, text="", body={"event": "remote-outcome", "remote_outcome": {"offer_id": "rq_" + "a" * 32}})
    bells.inbox.record(outcome)
    bells.rings(2)
    assert attention.owed(bells.root, 2) == (1 if kind.startswith("said") else 0)
    bells.inbox.mark_read([2])                              # as `collab remote result` leaves it
    bells.inbox.record(_alarm(3))
    assert not attention.pending(bells.root) and bells.claims(3)


@pytest.mark.parametrize("config", ["it has the inbox", "it let go", "it is off and has answered none"])
def test_with_a_worker_only_what_it_leaves_to_the_agent_is_counted(bells, config):
    bells.come(1, 2, 3)
    store = worker.Store(bells.root)
    store.configure({"agent": "codex", "scope": "Coordinate"})
    bells.rings(1)
    if config == "it let go":
        for _ in range(worker.RELEASE_AFTER):
            store.turn_failed(final=False)
    elif config.startswith("it is off"):
        store.off()
    bells.rings(3)
    assert attention.owed(bells.root, 3) == (0 if config == "it has the inbox" else 2)


@pytest.mark.parametrize("then", ["it has still let go", "it has recovered and answered what came", "it is off"])
def test_what_the_agent_was_rung_for_in_a_workers_place_stays_the_agents(bells, then):
    """The bell that arrives moves the worker past its message, so that it does not answer that too. Nobody else will: taken for answered, it was passed over, and
    by everybody once the worker had recovered."""
    store = worker.Store(bells.root)
    store.configure({"agent": "codex", "scope": "Coordinate"})
    bells.come(1, 2, 3)
    _answers_up_to(store, 2)
    for _ in range(worker.RELEASE_AFTER):
        store.turn_failed(final=False)
    bells.rings(3)
    assert store.agent_read(3, decided=True)
    bells.come(4, 5)
    if then.startswith("it has recovered"):
        _answers_up_to(store, 4)
        bells.inbox.record(_alarm(6))
        bells.rings(6)
    else:
        store.off() if then == "it is off" else None
        bells.rings(5)
    assert attention.owed(bells.root, 5 if "recovered" not in then else 6) == (1 if "recovered" in then else 2) and attention.named(bells.root)[0] == 3


def test_after_one_failure_it_leaves_what_is_addressed_to_the_agent(bells):
    """Room chat waits for it until the third. And what the listener answered in its place is nobody's any more."""
    store = worker.Store(bells.root)
    store.configure({"agent": "codex", "scope": "Coordinate"})
    store.turn_failed(final=False)
    with store._db() as db:
        store._save(db, {**store._state(db), "answered_here": [4]})
    bells.inbox.record(_said(1, to_id="p_me"))
    bells.inbox.record(_said(2, to="me"))
    bells.come(3)
    bells.inbox.record(_said(4, to_id="p_me"))
    bells.come(5)
    bells.rings(1)
    bells.rings(5)
    assert attention.owed(bells.root, 5) == 2 and bells.recv() == [1, 2, 5], "addressed by its name alone is addressed, for the command as for the count"


def test_the_command_shows_nothing_that_the_worker_answered_meanwhile(bells):
    """Rung for in the worker's place and not read; the worker is well again, and answers six; then an alarm. The command began at the one that is owed and showed
    all from there on: the six as well, for the agent to answer a second time. THE BELL HAD COUNTED RIGHTLY, «and 1 from before»."""
    store = worker.Store(bells.root)
    store.configure({"agent": "codex", "scope": "Coordinate"})
    for _ in range(worker.RELEASE_AFTER):
        store.turn_failed(final=False)
    bells.come(1)
    bells.rings(1)
    assert store.agent_read(1, decided=True)
    bells.come(*range(2, 8))
    _answers_up_to(store, 7)
    bells.inbox.record(Envelope(kind="system", sender="collab", seq=8, text="message 8", room="general", body={"event": "approval-security"}))
    bells.rings(8)
    assert attention.owed(bells.root, 8) == 1 and bells.recv("--limit", "1") == [1] and bells.recv() == [8]
    assert _command()[1].count("message ") == 6, "a plain `collab recv` has them, as ever"


def test_what_the_bell_named_itself_and_what_the_hub_says_are_shown_all_the_same(bells):
    """A bell that names a message and a command that does not show it would send the agent to look for nothing; and no worker answers for the hub."""
    store = worker.Store(bells.root)
    store.configure({"agent": "codex", "scope": "Coordinate"})
    bells.come(1)
    bells.rings(1)
    assert store.agent_read(1, decided=True)
    bells.come(2)
    bells.inbox.record(Envelope(kind="system", sender="collab", seq=3, text="message 3", room="general", body={"event": "approval-security"}))
    bells.come(4, 5)
    bells.rings(5)
    _answers_up_to(store, 5)
    assert bells.recv() == [1, 3, 5]


def test_what_the_listener_answered_is_not_the_agents_though_its_bell_went_past(bells):
    """Its numbers are forgotten once the cursor is past them, and the stretch is what remains."""
    store = worker.Store(bells.root)
    store.configure({"agent": "codex", "scope": "Coordinate"})
    with store._db() as db:
        store._save(db, {**store._state(db), "answered_here": [1, 3, 4, 6]})
    assert store.agent_read(6, decided=True)
    with store._db() as db:
        store._save(db, {**store._state(db), "answered_here": []})
    asks = store.leaves_to_the_agent()
    assert store.snapshot()["agents"] == [[2, 2], [5, 5]] and [seq for seq in range(1, 7) if asks(seq, True)] == [2, 5]


def test_an_answer_from_before_the_workers_place_opens_no_stretch_behind_it(bells):
    """Such a number stays on the list until the next look takes it off. Followed from there, all that the worker had answered since counted as the agent's."""
    store = worker.Store(bells.root)
    store.configure({"agent": "codex", "scope": "Coordinate"})
    _answers_up_to(store, 5)
    with store._db() as db:
        store._save(db, {**store._state(db), "answered_here": [2, 6]})
    assert store.agent_read(8, decided=True) and store.snapshot()["agents"] == [[7, 8]]


def test_each_stretch_stands_for_itself_however_many_there_are(bells):
    """Bounded to 32 by joining the two oldest, they covered what the worker had answered in between. Asked of its newest answer alone this test did not see it."""
    store = worker.Store(bells.root)
    store.configure({"agent": "codex", "scope": "Coordinate"})
    for seq in range(1, 201, 2):
        assert store.agent_read(seq, decided=True)
        _answers_up_to(store, seq + 1)
    asks = store.leaves_to_the_agent()
    assert store.snapshot()["agents"] == [[seq, seq] for seq in range(1, 201, 2)], "in order, which the lookup leans on"
    assert [seq for seq in range(0, 202) if asks(seq, False)] == list(range(1, 201, 2))
    assert store.agent_read(201, decided=True) and store.agent_read(203, decided=True)
    assert store.snapshot()["agents"][-1] == [201, 203], "one stretch, where no turn of the worker lies between"


def test_one_bell_past_many_answers_of_the_listeners_takes_none_of_them(bells):
    """The listener had answered every second one of a hundred, and the agent's bell went past them all at once. ITS NEXT LOOK FORGETS THOSE NUMBERS, which the
    worker's place is past; until then they hide what is wrong with the stretches."""
    store = worker.Store(bells.root)
    store.configure({"agent": "codex", "scope": "Coordinate"})
    with store._db() as db:
        store._save(db, {**store._state(db), "answered_here": list(range(2, 101, 2))})
    assert store.agent_read(100, decided=True)
    now = store.snapshot()
    assert Conversation._mark(store, now["generation"], now.get("recognised_to"), 100, answering=True) and not store.snapshot().get("answered_here")
    asks = store.leaves_to_the_agent()
    assert store.snapshot()["agents"] == [[seq, seq] for seq in range(1, 101, 2)]
    assert [seq for seq in range(0, 102) if asks(seq, False)] == list(range(1, 101, 2))


def test_ones_own_words_and_outcomes_are_not_counted_and_an_alarm_is(bells):
    me = bells.profile
    bells.come(1)
    bells.inbox.record(Envelope(kind="chat", sender="an older name", sender_id=me.participant_id, text="mine", seq=2))
    bells.inbox.record(Envelope(kind="chat", sender=me.name, sender_id="", text="mine, before there were ids", seq=3))
    bells.inbox.record(Envelope(kind="presence", sender="peer", sender_id="p_peer", text="came", seq=4))
    bells.inbox.record(Envelope(kind="system", sender="collab", seq=5, text="", body={"event": "remote-outcome"}))
    bells.inbox.record(_alarm(6))
    bells.come(7)
    bells.rings(1)
    bells.rings(7)
    assert attention.owed(bells.root, 7) == 2, "the first message and the alarm"


# --- what is said, and what is kept ----------------------------------------------------------------

def test_the_bell_says_how_many_stand_from_before_and_only_then(bells):
    wake.write_config(bells.root, wake.WakeConfig(command=["true"], delivery="notice", settle=0, min_gap=0))
    waker = wake.Waker(bells.root, "s", attended=lambda: False)
    said = []
    for seq in (1, 2):
        bells.come(seq)
        waker.note(_said(seq), own_name="me")
        batch = waker.take()
        bells.ahead += 1_900
        assert bells.claims(seq)
        said.append(waker.prompt(batch))
        waker.succeeded(batch)
    assert said[0].startswith("Collab: 1 new event(s), through sequence 1. Conversation")
    assert said[1].startswith("Collab: 1 new event(s), through sequence 2, and 1 from before that you have not read. Conversation")
    assert attention.owed(bells.root, 1) == 0, "the record is another bell's"


def test_a_bell_that_is_only_of_an_outcome_says_nothing_of_them(bells):
    """It names its own command, and `collab recv` is not it."""
    wake.write_config(bells.root, wake.WakeConfig(command=["true"], delivery="notice", settle=0, min_gap=0))
    waker = wake.Waker(bells.root, "s", attended=lambda: False)
    bells.come(1)
    bells.rings(1)
    outcome = Envelope(kind="system", sender="collab", seq=2, text="", body={"event": "remote-outcome", "remote_outcome": {"offer_id": "rq_" + "a" * 32}})
    bells.inbox.record(outcome)
    waker.note(outcome)
    bells.ahead += 1_900
    bells.claims(2)
    assert "from before" not in waker.prompt(waker.take())


def test_what_waits_for_no_bell_is_not_called_read(bells):
    """`collab status` had «unread 2» and beside it «nothing unread»."""
    wake.write_config(bells.root, wake.WakeConfig(command=["true"], delivery="notice", settle=0, min_gap=0))
    bells.come(1)
    bells.rings(1)
    bells.ahead += 1_900
    assert wake.Waker(bells.root, "s", attended=lambda: False).due() == (False, "nothing new to ring for")


def test_the_advice_of_check_followed_to_the_letter_shows_all_that_was_rung_for(bells, monkeypatch):
    bells.come(1)
    bells.rings(1)
    bells.come(2)
    bells.rings(2)
    monkeypatch.setattr(cli, "watchers", lambda p: [])
    (bells.profile.dir / "status.json").write_text(json.dumps({"state": "live", "heartbeat": time.time(), "unread_messages": 2, "wake": {
        "armed": True, "last_wake": time.time(), "unanswered": attention.unanswered(bells.root)}}))
    fix = {row["check"]: row for row in cli._checks(bells.profile)}["wake"]["fix"]
    first, plain = fix.partition(" run: ")[2].split(", or a plain ")
    assert first.endswith(" recv --notice") and plain.endswith(" recv")
    assert bells.recv() == [1, 2]


def test_an_answer_that_comes_as_the_bell_is_written_down_is_not_lost(bells, monkeypatch):
    """The end of a delivery looked at the record, a `recv` answered it, and the end wrote over that: the latch stayed shut behind an agent that had read."""
    bells.come(1, 2)
    bells.rings(1)
    bells.ahead += 1_900
    assert bells.claims(2)
    write, answers = attention._write, []

    def writes(root, data):
        if not answers and not data.get("answered"):
            answers.append(threading.Thread(target=attention.answered, args=(root, 2)))
            answers[0].start()
            answers[0].join(0.3)                            # it waits for the lock, or has written by now
        write(root, data)
    monkeypatch.setattr(attention, "_write", writes)
    attention.delivered(bells.root, 2, [2])
    answers[0].join(5)
    assert bells.record().get("answered") is True and not attention.pending(bells.root)


@pytest.mark.parametrize("kept_by", ["the record", "the record and the worker"])
def test_what_was_rung_for_and_not_read_is_not_aged_away(bells, kept_by):
    """Five hundred comings and goings were enough, and a plain `collab recv` had it no more. What a worker keeps for the agent is kept beside it as before."""
    with_worker = kept_by.endswith("worker")
    bells.come(1, 2)
    if with_worker:
        bells.come(3)
        store = worker.Store(bells.root)
        store.configure({"agent": "codex", "scope": "Coordinate"})
        state = store.snapshot()
        assert store.commit_turn(expected_cursor=0, cursor=3, summary="", replies=[], escalations=[{"seq": 3, "reason": "scope", "question": "which one?"}],
                                 expected_generation=state["generation"])
    bells.rings(1)
    bells.rings(2)
    for seq in range(3 + with_worker, 510):
        bells.inbox.record(Envelope(kind="presence", sender="peer", sender_id="p_peer", text="", seq=seq))
    daemon = d.Daemon.__new__(d.Daemon)
    daemon.profile, daemon.paths = bells.profile, d.DaemonPaths(bells.profile.dir)
    with pytest.MonkeyPatch.context() as own:
        own.setattr(d.Daemon, "inbox", bells.inbox)
        daemon._age_unread()
    # With the worker at 3, 1 is owed to nobody: it answered that. 2 is the bell's own, and 3 waits with a question of the worker's for its person.
    assert [one.seq for one in attention.unread(bells.root, [1, 2, 3]) if one.kind == "chat"] == ([2, 3] if with_worker else [1, 2])


# --- through a monitor and a whole listener --------------------------------------------------------

@contextlib.contextmanager
def _monitor(bells, monkeypatch, prints):
    """`collab listen --follow`, as an agent holds it."""
    import argparse
    from collab import runtime_settings
    alive, original, ended = threading.Event(), runtime_settings.get, []
    alive.set()
    monkeypatch.setattr(cli, "is_running", lambda p: 1 if alive.is_set() else None)
    monkeypatch.setattr(cli, "print", prints, raising=False)
    monkeypatch.setattr(runtime_settings, "get", lambda key: 0.05 if key in ("attention_settle", "attention_gap") else original(key))
    args = argparse.Namespace(follow=True, delivery="notice", replay=0, json=False, room=None, mine_too=False, exit_when_idle=True, limit=50)

    def listens():
        try:
            cli.cmd_listen(args)
        except BrokenPipeError:
            ended.append("broken")
    running = threading.Thread(target=listens, daemon=True)
    running.start()
    try:
        yield ended
    finally:
        alive.clear()
        running.join(5)
        monkeypatch.undo()


def test_a_monitor_names_the_one_before_too(bells, monkeypatch):
    printed = []
    bells.come(1)
    with _monitor(bells, monkeypatch, lambda *a, **k: printed.append(str(a[0])) if a and "Collab:" in str(a[0]) else None):
        until(lambda: len(printed) == 1, "the first bell", 10)
        bells.come(2)
        time.sleep(1.5)
        assert len(printed) == 1
        bells.ahead += 1_900
        until(lambda: len(printed) == 2, "the second", 10)
        until(lambda: not bells.record()["expires_at"], "its end", 10)
    assert "Collab: 1 new event(s), through sequence 2, and 1 from before that you have not read." in printed[1] and attention.named(bells.root) == [1, 2]


def test_a_monitor_whose_pipe_breaks_leaves_the_record_as_it_was(bells, monkeypatch):
    bells.come(1)
    bells.rings(1)
    bells.ahead += 1_900
    bells.rings(1)                                          # twice, so that only something new rings
    before = bells.record()
    bells.ahead += 1_900
    bells.come(2)

    def breaks(*a, **k):
        if a and "Collab:" in str(a[0]):
            raise BrokenPipeError
    with _monitor(bells, monkeypatch, breaks) as ended:
        until(lambda: ended, "its end", 10)
    assert bells.record() == before


def _bells(team, name):
    return [text for _, text in team.typed(name) if "new event(s)" in text]


def _rings(team, daemon, count, what, step=1, within=3_600):
    """Until so many bells have rung, WITH THEIR CLOCK MOVING: 15 seconds of theirs in one of ours. Standing still, the burst's 20 seconds were waited for in
    real time, and one delivery that failed on a busy machine was the end: its next try comes after two minutes, «no rung for within 60 s». Where none comes it
    says what the listener is waiting for. AND HOW LATE BY THEIR CLOCK: one that came hours after its time passed here."""
    name, end, began = daemon.profile.name, time.monotonic() + 60, team.clock.ahead
    while len(_bells(team, name)) < count or not daemon.waker.last_delivery or daemon._waking is not None:
        assert time.monotonic() < end, (f"no {what}", daemon._wake_note, f"{daemon.waker.failures} deliveries failed", f"{daemon.waker.waiting()} wait", team.typed(name))
        team.clock.ahead += step
        time.sleep(0.07)
    assert team.clock.ahead - began < within, f"{what}: {(team.clock.ahead - began) / 60:.0f} minutes of theirs"


@pytest.mark.parametrize("fails", [False, True], ids=["delivered", "the second delivery fails first"])
def test_a_listener_whose_agent_is_busy_for_more_than_half_an_hour(table, monkeypatch, fails):  # noqa: F811
    """The fault as it was found: two messages ten minutes apart, and no read between them."""
    team, kept = table("ann", "bob"), {}
    monkeypatch.setattr(cli, "is_running", lambda p: 1)
    monkeypatch.setattr(cli, "_require_profile", lambda args: team.profiles["bob"])

    def life(daemons):
        say(team, "ann", "the FIRST")
        _rings(team, daemons["bob"], 1, "bell for the first")
        _passes(team, "bob", 600)
        say(team, "ann", "the SECOND")
        assert _passes(team, "bob", 600) == 0
        if fails:
            once, real = [], d.Daemon._wake_once

            async def wake_once(self, *a, **k):
                if self.profile.name == "bob" and not once:
                    once.append(1)
                    return None                             # nothing arrived: no `succeeded`
                return await real(self, *a, **k)
            monkeypatch.setattr(d.Daemon, "_wake_once", wake_once)
        kept["rung"] = _passes(team, "bob", 2_400, due=1)
        kept["bell"] = team.typed("bob")[-1]
        kept["shown"] = _command("--notice")[1]
    team.run_all(list(team.profiles.values()), life, 300)
    assert kept["rung"] == 1 and "the FIRST" in kept["shown"] and "the SECOND" in kept["shown"], kept
    assert "and 1 from before that you have not read" in str(kept["bell"]), kept["bell"]


@pytest.mark.parametrize("failures, direct", [(worker.RELEASE_AFTER, False), (1, True)], ids=["let go of all", "let go of what is addressed to the agent"])
def test_a_listener_beside_a_worker_that_has_let_go(table, monkeypatch, failures, direct):  # noqa: F811
    """The same, with a worker that fails: the agent is rung for messages in its place. The listener itself moves the worker's cursor as its bell arrives."""
    team, kept = table("ann", "bob"), {}
    bob = team.profiles["bob"]
    monkeypatch.setattr(cli, "is_running", lambda p: 1)
    monkeypatch.setattr(cli, "_require_profile", lambda args: bob)
    store = worker.Store(bob.dir)
    store.configure({"agent": "codex", "scope": "Coordinate"})
    for _ in range(failures):
        store.turn_failed(final=False)

    async def no_turn(self):
        """Its model is not asked here: it has failed, and waits."""
    monkeypatch.setattr(d.Daemon, "_tick_conversation", no_turn)

    def says(text):
        with HubClient(team.live["base"], "ann-token") as hub:
            hub.send(Envelope(kind="chat", sender="ann", sender_id=team.people["ann"].id, text=text, room="general",
                              **({"to": "bob", "to_id": team.people["bob"].id} if direct else {})))

    def life(daemons):
        says("the FIRST")
        _rings(team, daemons["bob"], 1, "bell for the first")
        until(lambda: store.cursor() > 0, "the worker moved past it", 20)
        _passes(team, "bob", 600)
        says("the SECOND")
        _rings(team, daemons["bob"], 2, "second bell", 10)
        kept["bell"], kept["shown"] = _bells(team, "bob")[1], _command("--notice")[1]
    team.run_all(list(team.profiles.values()), life, 300)
    assert "the FIRST" in kept["shown"] and "the SECOND" in kept["shown"], kept
    assert "and 1 from before that you have not read" in kept["bell"], kept["bell"]


def test_a_listener_whose_worker_is_well_again_before_the_agent_has_read(table, monkeypatch):  # noqa: F811
    """The same through a whole listener: one message in the worker's place, six that the worker answers, an alarm of the hub."""
    team, kept = table("ann", "bob"), {}
    bob = team.profiles["bob"]
    monkeypatch.setattr(cli, "is_running", lambda p: 1)
    monkeypatch.setattr(cli, "_require_profile", lambda args: bob)
    store = worker.Store(bob.dir)
    store.configure({"agent": "codex", "scope": "Coordinate"})
    for _ in range(worker.RELEASE_AFTER):
        store.turn_failed(final=False)

    async def no_turn(self):
        """Its turns are made by this test."""
    monkeypatch.setattr(d.Daemon, "_tick_conversation", no_turn)

    def life(daemons):
        say(team, "ann", "the one it was rung for")
        _rings(team, daemons["bob"], 1, "bell for the first")
        until(lambda: store.cursor() > 0, "the worker moved past it", 20)
        last = [say(team, "ann", f"answered {n}") for n in range(6)][-1]
        until(lambda: daemons["bob"].inbox.last_seq() >= last, "the six here", 20)
        _answers_up_to(store, last)
        team.store.append(Envelope(kind="system", sender="collab", sender_id="", text="SECURITY", room="general", body={"event": "approval-security"}))
        # Put into the store by hand it is sent to nobody; the feed brings it as it is opened again.
        changed = daemons["bob"]._route_changed
        changed._loop.call_soon_threadsafe(changed.set)
        until(lambda: daemons["bob"].inbox.last_seq() > last, "the alarm here", 30)
        _rings(team, daemons["bob"], 2, "bell for the alarm", 10)
        kept["bell"], kept["shown"] = _bells(team, "bob")[1], _command("--notice")[1]
    team.run_all(list(team.profiles.values()), life, 300)
    assert "and 1 from before that you have not read" in kept["bell"], kept["bell"]
    assert "the one it was rung for" in kept["shown"] and "SECURITY" in kept["shown"] and "answered" not in kept["shown"], kept["shown"]
