"""The bell says how many stand unread from before it, and `collab recv --notice` shows them: NONE THAT THE WORKER OR THE LISTENER HAS ANSWERED IS AMONG THEM, however
many bells there were. The stretches that were the agent's were joined past 32, over the answers in between (`worker.Store.agent_read`).

Each step is the product's own function: what arrives (`Inbox.record`, `Waker.note`), the beat (`Waker.due`, `take`, which keeps the newest 40 lines, `drop_handled`,
`succeeded`), the ageing (`Daemon._age_unread`), the listener's next look (`Conversation._mark`), the command itself. STOOD IN FOR: the worker's model, by the end of its
turn (`Store.commit_turn`) or its failure; that a question is a routine one; the beat as a whole (`Daemon._maybe_wake`); and the clock.

ASKED AT EVERY BELL AND NOT AT THE LAST ALONE: with reads in between the wrong number came and went again. And in two parts. From before the bell's own messages
nothing answered is shown; from its first one on the command shows all that is unread, answered or not, as it always did.
"""
from __future__ import annotations

import gc
import json
import time

import pytest

from collab import attention, cli, wake, worker
from collab.client import daemon as d
from collab.client.inbox import Inbox
from collab.client.worker_service import Conversation
from collab.protocol import Envelope
from test_an_agent_that_has_read_is_rung_for_again import _command


class Session:
    def __init__(self, profile, monkeypatch):
        profile.participant_id = "p_me"
        profile.save()
        self.profile, self.root = profile, d.DaemonPaths(profile.dir).root
        self.inbox, self.store = Inbox(profile.dir), worker.Store(self.root)
        self.last, self.ahead, self.agents, self.answered, self.bells = 0, 0.0, [], set(), []
        wake.write_config(self.root, wake.WakeConfig(settle=0, min_gap=0, delivery="notice", command=["true"]))
        self.store.configure({"agent": "codex", "scope": "Coordinate"})
        self.waker = wake.Waker(self.root, "s_test", attended=lambda: False)
        real = time.time
        monkeypatch.setattr(attention.time, "time", lambda: real() + self.ahead)
        monkeypatch.setattr(cli, "_require_profile", lambda args: profile)
        monkeypatch.setattr(cli, "is_running", lambda p: 1)

    def comes(self, kind="room"):
        self.last += 1
        env = (Envelope(kind="system", seq=self.last, sender="collab", text=f"message {self.last}", room="general", body={"event": "approval-security"}) if kind == "alarm" else
               Envelope(kind="chat", seq=self.last, sender="ann", sender_id="p_ann", text=f"message {self.last}", room="general", **({"to": "me", "to_id": "p_me"} if kind == "to me" else {})))
        self.inbox.record(env)
        self.waker.note(env, own_name=self.profile.name)
        return self.last

    def turn(self):
        """The worker answers all that waits for it."""
        state = self.store.snapshot()
        here = set(state.get("answered_here") or ())
        assert self.store.commit_turn(expected_cursor=state["cursor"], cursor=self.last, summary="", replies=[], escalations=[], expected_generation=state["generation"])
        self.answered |= set(range(state["cursor"] + 1, self.last + 1)) - set(self.agents) | here

    def fails(self, times=1):
        for _ in range(times):
            self.store.turn_failed(final=False)

    def beat(self, later=90.0):
        """One bell, and what it says and what its command would show then: (number, said, true, answered ones from before it, answered ones from its first message on, passed over)."""
        self.ahead += later
        released = self.store.released(direct_pending=self.waker.direct_pending())
        self.waker.ring_again(for_main_only=not released)
        if not self.waker.due(for_main_only=not released)[0]:
            return None
        batch = self.waker.take() if released else self.waker.take_for_main()
        kept = self.store.snapshot()
        batch = self.waker.drop_handled(batch, kept["cursor"], kept.get("answered_here") or ()) if released else batch
        seqs = [event["seq"] for event in batch.events() if event.get("seq") and (released or event["kind"] == "system")]
        assert attention.claim(self.root, max(seqs), seqs)
        # IN ITS WORDS, which are made before the worker's place moves (`Waker.prompt`); a head without the number says none.
        said = getattr(attention, "owed", lambda root, seq: 0)(self.root, max(seqs))
        # The agent's: what the worker's place was moved past, and with everything let go of also what waits beyond it. By this test's own book of who answered what.
        waits = range(kept["cursor"] + 1, min(seqs)) if self.store.released() else ()
        true = {seq for seq in (*self.agents, *waits) if seq < min(seqs) and seq not in self.answered and self.unread(seq)}
        self.waker.succeeded(batch)
        if released:
            self.store.agent_read(max(seqs), decided=True)
            self.agents += [seq for seq in range(kept["cursor"] + 1, max(seqs) + 1) if seq not in self.agents and seq not in (kept.get("answered_here") or ())]
        else:
            self.agents += seqs
        self.looks()
        self.bells.append((len(self.bells) + 1, said, len(true), *self.shows(min(seqs))))
        return self.bells[-1]

    def shows(self, first):
        """What the command that the bell names would show. By `--peek`, which marks nothing."""
        status, out, _ = _command("--notice", "--peek", "--limit", "100000")
        shown = {int(line.rpartition("message ")[2]) for line in out.splitlines() if "message " in line}
        rung = attention.named(self.root) if hasattr(attention, "named") else [first]
        passed = [seq for seq in self.agents if min(rung) <= seq and self.unread(seq) and seq not in shown]
        return len({seq for seq in shown & self.answered if seq < first}), len({seq for seq in shown & self.answered if seq > first}), len(passed)

    def unread(self, seq):
        return bool(self.inbox._db.execute("SELECT 1 FROM inbox WHERE seq=? AND read=0", (seq,)).fetchone())

    def listener_answers(self, seqs):
        """What the worker has not come to yet."""
        with self.store._db() as db:
            self.store._save(db, {**self.store._state(db), "answered_here": list(seqs)})
        self.answered |= set(seqs)

    def looks(self):
        """The listener's next look: it forgets the numbers of its own answers that the worker's place is past."""
        now = self.store.snapshot()
        assert Conversation._mark(self.store, now["generation"], now.get("recognised_to"), self.last, answering=True)

    def ages(self):
        daemon = d.Daemon.__new__(d.Daemon)
        daemon.profile, daemon.paths = self.profile, d.DaemonPaths(self.root)
        with pytest.MonkeyPatch.context() as own:
            own.setattr(d.Daemon, "inbox", self.inbox)
            daemon._age_unread()


def no_read(session, cycles):
    """The worker fails once on a message to the agent, which rings; then it is well again and answers the next. Nobody reads: half an hour and more to a bell."""
    for _ in range(cycles):
        session.comes("to me")
        session.fails()
        session.beat(1_900)
        session.comes()
        session.turn()


def a_page_that_does_not_reach_it(session, cycles, limit, old=600):
    """The same, and the agent answers each bell with a plain `collab recv --limit N`. It shows the oldest of what the worker had answered and nobody has marked,
    of which the ageing keeps the newest 500."""
    for _ in range(old):
        session.comes()
    session.turn()
    for _ in range(cycles):
        session.ages()
        session.comes("to me")
        session.fails()
        session.beat()
        assert _command("--limit", str(limit))[0] == 0
        session.comes()
        session.turn()


def one_bell(session, answers):
    """An alarm's bell stands unread. The listener answers routine questions itself while the worker is behind, an ordinary message between any two; the third failure,
    and ONE bell past them all. Then one message more."""
    session.comes("alarm")
    session.beat()
    came = [session.comes() for _ in range(2 * answers + 1)]
    session.listener_answers(came[1::2])
    session.fails(3)
    session.beat(1_900)
    session.comes("to me")
    session.beat(1_900)


@pytest.fixture
def session(profile, monkeypatch):
    made = Session(profile, monkeypatch)
    yield made
    made.inbox.close()


def _right(session, bells):
    assert len(session.bells) == bells
    wrong = [bell for bell in session.bells if bell[1] != bell[2] or bell[3] or bell[5]]
    assert wrong == [], "(bell, said, true, answered ones shown from before it, from it on, passed over)"


@pytest.mark.parametrize("cycles", [33, 40, 60, 100])
def test_with_no_read_in_between(session, cycles):
    no_read(session, cycles)
    _right(session, cycles)
    assert session.bells[-1][1] == cycles - 1 and len(session.store.snapshot()["agents"]) == cycles


@pytest.mark.parametrize("limit, cycles", [(5, 40), (5, 100), (10, 40), (15, 40)])
def test_with_a_page_at_each_bell_that_does_not_reach_what_rang(session, limit, cycles):
    """Above 15 lines a page reaches it in time, whatever the stretches are; so nothing is asked of the 100 that are shipped, where this could not fail."""
    a_page_that_does_not_reach_it(session, cycles, limit)
    _right(session, cycles)


@pytest.mark.parametrize("answers", [33, 40, 60, 100])
def test_with_one_bell_past_what_the_listener_answered_itself(session, answers):
    one_bell(session, answers)
    _right(session, 3)
    assert session.store.snapshot()["agents"][0][0] <= 2 and len(session.store.snapshot()["agents"]) > 32


def test_what_the_worker_answers_after_the_bell_is_shown_as_it_always_was(session):
    """Known, older than any of this, and not what these tests are about: so that it is not taken for that."""
    no_read(session, 40)
    session.comes("to me")
    session.fails()
    session.beat(1_900)
    first = session.last
    for _ in range(6):
        session.comes()
    session.turn()
    assert session.shows(first) == (0, 6, 0)


@pytest.mark.parametrize("stretches", [5_000, 50_000])
def test_a_list_that_nothing_shortens_is_looked_up_in_a_moment_and_printed_nowhere(session, stretches, capsys):
    """NO BOUND, AND NAMED. MEASURED at 32, 5,000 and 50,000: the record 20, 96 and 852 KiB; one look 0.2, 1.5 and 16 ms; a listener at rest 1.7 % of a core with no
    list, then 3.0 % and 15.6 %. 50,000 are twenty days of a worker that fails and comes back every 35 s. `collab worker status` had four lines for each.

    THE LOOK IS HELD AGAINST DECODING THE SAME RECORD, measured beside it, so that no machine and no Python moves the bound: a look is that and little more, 0.8 to
    2.0 times of it on 3.10, 3.11 and 3.13 (on 3.10, the slowest, 7 to 10 ms at 50,000). Four are allowed, and a look five times as dear is red. The record's own size
    is held beside it. 501 messages asked about took 0.2 to 0.5 ms; the list walked from its beginning for each of them is over the ten allowed at 5,000 already."""
    def least(call):
        """The least of five calls in seconds, and what the last gave back. THIS THREAD'S TIME ALONE, WITH THE COLLECTOR HELD OFF: a full collection looks at every object
        that the process holds, after some thousand tests too, and falls into whichever call makes the one that is too many; and a process's time is that of all its
        threads. The same word for word in `test_half_a_line_of_the_record_is_no_line_yet`: no module of their own yet, so that two files change and no other."""
        spent, answer, collects = [], None, gc.isenabled()
        gc.disable()
        try:
            for _ in range(5):
                began = time.thread_time()
                answer = call()
                spent.append(time.thread_time() - began)
        finally:
            if collects:
                gc.enable()
        return min(spent), answer

    store, end = session.store, 2 * stretches
    plain = len(json.dumps(store.status(), indent=2).splitlines())
    with store._db() as db:
        store._save(db, {**store._state(db), "cursor": end, "agents": [[n, n] for n in range(1, end, 2)]})
    look, state = least(store.snapshot)
    with store._db() as db:
        record = db.execute("SELECT data FROM state").fetchone()[0]
    decoded, _ = least(lambda: json.loads(record))
    asks = store.leaves_to_the_agent()
    took, found = least(lambda: [seq for seq in range(end - 500, end + 1) if asks(seq, False)])
    assert len(state["agents"]) == stretches and found == list(range(end - 499, end, 2)) and not asks(0, False)
    assert look < 4 * decoded and took < 0.01, (look, decoded, took)
    size = sum(path.stat().st_size for path in store.path.parent.glob(store.path.name + "*"))
    assert size < 2 * 1024 * 1024, size
    shown = store.status()
    assert "agents" not in shown and len(json.dumps(shown, indent=2).splitlines()) == plain
