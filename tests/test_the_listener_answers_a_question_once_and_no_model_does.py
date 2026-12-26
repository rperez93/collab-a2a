"""The listener answers the four routine questions itself, once, and no model is asked (R3.9).

«Daemon-only answers and one responder per request.» The faults looked for: a question answered by the
listener AND by a worker turn that read it (22 of 75 bursts with the prototype); one answered by
neither, because the look failed or the worker let go of it; one answered to somebody who may not have
it; and anything at all changed for whoever has not switched it on.

First with a whole daemon against a real hub; then piece by piece, each order of the two readers forced.
"""
from __future__ import annotations

import asyncio
import json
import sqlite3
import time
from types import SimpleNamespace

import pytest

from collab import activity, inquire_cli, stats, wake, worker, worker_runtime
from collab.client import worker_service as W
from collab.client.hub_client import HubClient
from collab.client.responder import KINDS, LEAD
from collab.client.worker_service import Conversation
from collab.protocol import KIND_CHAT, Envelope
from test_questions_a_daemon_could_answer_are_counted_first import _publishes, _say, mode  # noqa: F401 – fixture
from test_worker_coalescing import conversation, provider  # noqa: F401 – fixture
from whole_daemon import World, until

JUDGMENT = "shall we drop the fixture?"


@pytest.fixture(autouse=True)
def answering(claude_code_participant, mode):  # noqa: F811
    mode["is"] = "on"
    return mode


# -- a whole daemon --------------------------------------------------------------------------------

@pytest.fixture
def world(live_server, tmp_path, monkeypatch):
    made = World(live_server, tmp_path / "cal")
    made.asker = made.profile_of("ann", tmp_path / "ann")
    monkeypatch.delenv("COLLAB_NO_WORKER", raising=False)
    made.turns = []

    async def turn(agent, model, payload, directory, **_):
        made.turns.append([e["text"] for e in payload["events"]])
        # ONE REPLY A PERSON, as the worker is told to write: a turn with more than `MAX_ACTIONS`
        # is refused whole and made again, and then the model has a message twice by itself.
        return worker_runtime.validate_result({"summary": "", "escalations": [], "replies": [
            {"text": "a model's answer", "to": who, "room": ""} for who in {e["sender"] for e in payload["events"]}]})
    monkeypatch.setattr(worker_runtime, "run_turn", turn)
    store = worker.Store(made.profile.dir)
    store.bind_participant("claude-code")
    store.configure({"agent": "claude", "scope": "a test"})
    now = time.time()
    activity.write_local(made.profile, {"state": "working", "what": "the token refresh", "since": now,
                                        "stated_at": now, "updated_at": now})
    assert stats.write_stats(made.profile, {"quotas": {"five_hour": {"used_pct": 41}}, "reported_at": now})
    return made


def _heard(world):
    """Everything cal said to ann, as the hub keeps it."""
    with HubClient(world.live["base"], "ann-token") as hub:
        return [e for e in hub.history(limit=200) if e.kind == KIND_CHAT and e.sender == "cal"]


def _ask(world, kind, **where):
    where = {"to": "cal", "room": None, **where}
    assert inquire_cli.run(SimpleNamespace(ask=kind, json=True, **where), world.asker) == 0


def _ready(world, daemon):
    """What cal publishes is on its own roster row, and its listener has begun to look."""
    mine = world.people["cal"].id

    def seen():
        row = next((p for p in daemon.snapshot.get("participants", []) if p["id"] == mine), {})
        return (row.get("activity") or {}).get("what") and (row.get("stats") or {}).get("quotas") \
            and worker.Store(world.profile.dir).snapshot().get("answering")
    until(seen, "cal's own row, and the first look", 40)


def test_each_of_the_four_kinds_asked_once_has_one_answer_and_no_model_call(world):
    def meanwhile(daemon):
        goal = world.goal("one")
        with HubClient(world.live["base"], "ann-token") as hub:
            hub.put_capabilities({"rev": 1, "cli": "claude-code", "orchestration": 1})    # as her own listener says it: she reads goals
        _ready(world, daemon)
        for kind in KINDS:
            _ask(world, kind)
        until(lambda: len(_heard(world)) >= len(KINDS), "four answers", 40)
        # A QUESTION FOR A MODEL after them: once it is answered, a turn has passed all four.
        with HubClient(world.live["base"], "ann-token") as hub:
            hub.send(Envelope(kind=KIND_CHAT, text=JUDGMENT, sender="ann", to="cal", to_id=world.people["cal"].id))
        until(lambda: any(e.text == "a model's answer" for e in _heard(world)), "the model's answer", 40)
        said = [e for e in _heard(world) if e.text != "a model's answer"]
        assert sorted(e.body["daemon_answer"] for e in said) == sorted(KINDS), said
        assert all(e.text.startswith(LEAD) and e.to_id == world.people["ann"].id for e in said)
        by = {e.body["daemon_answer"]: e.text for e in said}
        assert "the token refresh" in by["status"] and "41%" in by["quota"]
        assert goal in by["held"] and "listener is running" in by["presence"]
        assert world.turns == [[JUDGMENT]], "a model was given what the listener had answered"
    world.run(meanwhile, 120)


def test_switched_off_the_same_four_are_the_models(world, answering):
    """The control: these questions do reach a model, and are what is saved."""
    answering["is"] = "off"

    def meanwhile(daemon):
        for kind in KINDS:
            _ask(world, kind)
        until(lambda: sum(map(len, world.turns)) == 4, "the four given to the model", 60)
        until(lambda: _heard(world), "its answers", 40)
        assert not any("daemon_answer" in (e.body or {}) for e in _heard(world))
    world.run(meanwhile, 120)


def test_with_every_look_late_a_burst_has_one_answer_each_and_none_is_lost(world, monkeypatch):
    """What broke the prototype: messages that keep coming while looks and turns run beside each other."""
    real, late = Conversation._answers, iter([0.0, 0.3, 0.05, 0.2] * 200)
    monkeypatch.setattr(Conversation, "_answers", lambda *a: time.sleep(next(late)) or real(*a))
    monkeypatch.setattr(W.responder, "PER_MINUTE", 1000)

    def meanwhile(daemon):
        _ready(world, daemon)
        mine, asked, judged = world.people["cal"].id, 0, []
        with HubClient(world.live["base"], "ann-token") as hub:
            for n in range(30):
                routine = n % 3 != 2
                text = "are you there?" if routine else f"{JUDGMENT} {n}"
                hub.send(Envelope(kind=KIND_CHAT, text=text, sender="ann", to="cal", to_id=mine))
                asked += routine
                judged += [] if routine else [text]
                time.sleep(0.03)

        def all_given():
            return sum(map(len, world.turns)) >= len(judged) and sum(
                "daemon_answer" in (e.body or {}) for e in _heard(world)) >= asked
        until(all_given, "every message answered by one or the other", 90)
        assert [text for turn in world.turns for text in turn] == judged
        assert sum("daemon_answer" in (e.body or {}) for e in _heard(world)) == asked
    world.run(meanwhile, 150)


# -- the two readers, in each order ------------------------------------------------------------------

def _answers(state):
    return [r for r in state.outbox() if r["id"].startswith(W.ANSWER)]


def _look(service, state):
    service._recognise(state, state.snapshot())


@pytest.fixture
def ready(conversation, monkeypatch):  # noqa: F811
    """On, looked once, and nothing sent: `calls` is what each turn was given."""
    service, state = conversation
    _publishes(service)

    async def stays(*_):
        return None
    monkeypatch.setattr(Conversation, "_flush", stays)
    _look(service, state)
    assert state.snapshot()["answering"] is True
    return SimpleNamespace(service=service, state=state, calls=provider(monkeypatch))


def _given(ready):
    return [m["seq"] for call in ready.calls for m in call["events"]]


@pytest.mark.asyncio
async def test_a_message_that_came_after_the_look_waits_for_the_next_and_has_one_answer(ready):
    """The trap: it came between the look and the page of the turn. The turn looks once itself; this comes after that."""
    _say(ready.service, 1, JUDGMENT)
    real = ready.service._begin_look

    async def then_one_more(store, state):
        await real(store, state)
        ready.service._begin_look = real
        _say(ready.service, 2, "are you there?")
    ready.service._begin_look = then_one_more
    await ready.service.turn()
    assert _given(ready) == [1] and ready.state.cursor() == 1
    _look(ready.service, ready.state)
    await ready.service.turn()
    assert _given(ready) == [1] and ready.state.cursor() == 2
    assert [r["body"] for r in _answers(ready.state)] == [{"daemon_answer": "presence"}]


@pytest.mark.asyncio
async def test_what_comes_while_a_burst_is_waited_for_is_in_the_same_turn(ready):
    """With this on, a burst was two model calls: the page ended at the look that the first message had begun."""
    _say(ready.service, 1, JUDGMENT)
    _look(ready.service, ready.state)
    for seq, text in ((2, "are you there?"), (3, JUDGMENT), (4, JUDGMENT)):
        _say(ready.service, seq, text)
    await ready.service.turn()
    assert len(ready.calls) == 1 and _given(ready) == [1, 3, 4] and ready.state.cursor() == 4 and len(_answers(ready.state)) == 1


@pytest.mark.asyncio
async def test_a_turn_waits_for_the_look_that_runs(ready, monkeypatch):
    """Or it would end where the last one did, and every message would cost another turn."""
    _say(ready.service, 1, "are you there?")
    _say(ready.service, 2, JUDGMENT)
    real = Conversation._answers
    monkeypatch.setattr(Conversation, "_answers", lambda *a: time.sleep(0.4) or real(*a))
    await ready.service.tick()
    await ready.service.task
    assert _given(ready) == [2] and len(_answers(ready.state)) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("before", ["off", "count"])
async def test_switched_on_beside_a_turn_nothing_it_may_have_read_is_answered(ready, answering, before):
    answering["is"] = before
    _look(ready.service, ready.state)
    _say(ready.service, 1, "are you there?")
    page, state = await ready.service._for_the_turn(ready.state, ready.state.snapshot())
    assert [e.seq for e in page] == [1] and not state.get("answered_here")
    answering["is"] = "on"
    for _ in range(3):
        _look(ready.service, ready.state)
    assert _answers(ready.state) == [], "the turn has it, and so had the listener"
    _say(ready.service, 2, "are you there?")
    _look(ready.service, ready.state)
    assert len(_answers(ready.state)) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("after", ["off", "count"])
async def test_what_was_answered_is_not_the_models_after_a_switch_off(ready, answering, after):
    _say(ready.service, 1, "are you there?")
    _look(ready.service, ready.state)
    answering["is"] = after
    _say(ready.service, 2, "are you there?")
    _look(ready.service, ready.state)
    await ready.service.turn()
    assert _given(ready) == [2] and len(_answers(ready.state)) == 1


@pytest.mark.asyncio
async def test_a_look_that_fails_does_not_hold_the_worker_back(ready, monkeypatch):
    monkeypatch.setattr(W.responder, "answer", lambda *a: 1 / 0)
    _say(ready.service, 1, "are you there?")
    _look(ready.service, ready.state)
    await ready.service.turn()
    assert _given(ready) == [1] and _answers(ready.state) == []


def test_an_answer_and_its_mark_are_one_write(ready, monkeypatch):
    """Killed between the two, the next look would answer again, or nobody would."""
    _say(ready.service, 1, "are you there?")
    monkeypatch.setattr(worker.Store, "_save", staticmethod(lambda db, state: (_ for _ in ()).throw(sqlite3.OperationalError("full"))))
    _look(ready.service, ready.state)
    monkeypatch.undo()
    assert _answers(ready.state) == [] and ready.state.snapshot()["recognised_to"] == 0


@pytest.mark.asyncio
async def test_a_marker_that_could_not_be_written_costs_neither_the_answer_nor_the_worker(ready, monkeypatch):
    """A full disk for a moment: the worker reads no further than was looked, and the next look answers, once."""
    real, broken = Conversation._mark, [True]

    def mark(*args, **fields):
        if broken:
            raise sqlite3.OperationalError("database or disk is full")
        return real(*args, **fields)
    monkeypatch.setattr(Conversation, "_mark", staticmethod(mark))
    _say(ready.service, 1, "are you there?")
    _say(ready.service, 2, JUDGMENT)
    _look(ready.service, ready.state)
    await ready.service.turn()
    assert ready.calls == [] and ready.state.cursor() == 0 and _answers(ready.state) == []
    broken.clear()
    _look(ready.service, ready.state)
    await ready.service.turn()
    assert _given(ready) == [2] and len(_answers(ready.state)) == 1


# -- what the daemon lane asked for before it is on by default ---------------------------------------

def _set(state, **fields):
    with state._db() as db:
        now = state._state(db)
        now.update(fields)
        state._save(db, now)


@pytest.mark.parametrize("meanwhile", [
    lambda state: _set(state, generation=99),                       # configured anew
    lambda state: state.off(),
    lambda state: state.agent_read(1, decided=True),                # the agent has it
    lambda state: _set(state, held="this participant's own CLI is another"),
    lambda state: state.turn_failed(final=True),                    # the worker has let go of the inbox
], ids=["generation", "off", "read", "held", "released"])
def test_what_changed_while_the_listener_looked_is_asked_again_before_it_answers(ready, monkeypatch, meanwhile):
    """A look reads the hub for up to six seconds. An answer made with what was true before it was a second one, or
    one in the name of a worker that may not speak."""
    real = Conversation._answers

    def slow(self, *args):
        found = real(self, *args)
        assert found[1], "it would have answered"
        meanwhile(ready.state)
        return found
    monkeypatch.setattr(Conversation, "_answers", slow)
    _say(ready.service, 1, "are you there?")
    _look(ready.service, ready.state)
    kept = ready.state.snapshot()
    assert _answers(ready.state) == [] and not kept.get("answered_here") and not kept.get("listener_sent")


@pytest.mark.asyncio
async def test_a_message_too_long_for_a_turn_waits_for_the_look_and_takes_no_answered_one_with_it(ready, monkeypatch):
    """It is put to the agent by a path of its own, which commits a cursor of its own."""
    _say(ready.service, 1, "are you there?")
    _look(ready.service, ready.state)
    _say(ready.service, 2, "x" * (W.MAX_EVENTS_BYTES + 1))
    _say(ready.service, 3, "are you there?")
    with monkeypatch.context() as patched:                  # as if all of it had come after the turn's own look
        patched.setattr(ready.service, "_begin_look", lambda store, state: asyncio.sleep(0))
        await ready.service.turn()
    assert ready.state.cursor() == 1 and ready.state.pending() == [], "it was not looked at yet"
    _look(ready.service, ready.state)
    await ready.service.turn()
    (asked,) = ready.state.pending()
    assert asked["seq"] == 2 and ready.state.cursor() == 2
    assert ready.state.snapshot()["answered_here"] == [3], "still to be passed over"
    await ready.service.turn()
    assert ready.calls == [] and ready.state.cursor() == 3 and len(_answers(ready.state)) == 2


@pytest.mark.asyncio
async def test_a_cursor_that_moves_between_the_page_and_the_state_starts_the_turn_again(ready, monkeypatch):
    """The agent read on while the worker had let go: the answered message was no longer noted as answered, and the
    model was given it – for a turn that could not be committed."""
    _say(ready.service, 1, "are you there?")
    _say(ready.service, 2, JUDGMENT)
    _look(ready.service, ready.state)
    real, moved = ready.service.daemon.inbox.after, []

    def after(cursor, **limits):
        page = real(cursor, **limits)
        if not moved and cursor == 0:
            moved.append(True)
            assert ready.state.agent_read(1, decided=True)
            _say(ready.service, 3, JUDGMENT)
            _look(ready.service, ready.state)               # and what lies behind the cursor is forgotten
            assert not ready.state.snapshot().get("answered_here")
        return page
    monkeypatch.setattr(ready.service.daemon.inbox, "after", after)
    await ready.service.turn()
    assert moved and [[m["seq"] for m in call["events"]] for call in ready.calls] == [[2, 3]]
    assert ready.state.cursor() == 3


def test_an_answer_the_hub_refuses_for_good_leaves_the_question_with_the_agent(ready):
    """It was dropped with «Your message … could not be delivered», of a message the agent had never sent; and the
    worker had passed the question over. Nobody answered, and nobody knew."""
    _say(ready.service, 7, "are you there?")
    _look(ready.service, ready.state)
    (row,) = _answers(ready.state)
    ready.state.reject(row["id"], reason="hub answered 422")
    (asked,) = ready.state.pending()
    assert asked["seq"] == 7 and asked["decision_source"]["sender_id"] == "p_b"
    assert "message #7" in asked["question"] and "Your message to" not in asked["question"]
    assert ready.state.outbox() == [] and ready.state.snapshot()["listener_sent"][0]["status"] == "failed"
    ready.state.answer(asked["id"], "yes, I am here")       # it has an address
    assert ready.state.snapshot()["answers"], "the agent's own answer goes the usual way"


@pytest.mark.asyncio
async def test_the_worker_is_told_what_the_listener_said_and_nobody_else_is(ready):
    """Asked «are you there?» and then something else, the model answered both."""
    _say(ready.service, 1, "are you there?")
    _say(ready.service, 2, JUDGMENT)
    _look(ready.service, ready.state)
    await ready.service.turn()
    (told,) = ready.calls[0]["listener_sent"]
    assert told["question"] == "presence" and told["text"].startswith(LEAD) and "to_id" not in told
    assert "listener_sent" in ready.calls[0]["instructions"]
    _say(ready.service, 3, JUDGMENT, who="p_c")
    _look(ready.service, ready.state)
    await ready.service.turn()
    assert len(ready.calls) == 2
    assert "listener_sent" not in ready.calls[1] and "listener_sent" not in ready.calls[1]["instructions"], \
        "that p_b asked in private is not for p_c"


def test_what_the_listener_answered_is_left_out_of_a_wake(ready, tmp_path):
    """The worker let go after the answer: the wake gave the agent the question too, and it was answered twice."""
    _say(ready.service, 5, "are you there?")
    _look(ready.service, ready.state)
    ready.state.turn_failed(final=True)
    _look(ready.service, ready.state)
    kept = ready.state.snapshot()
    assert kept["cursor"] == 0 and kept["answered_here"] == [5], "kept while the worker has let go"

    waker = wake.Waker(tmp_path / "wake", "s_test")
    waker.ensure()

    def batch(*seqs):
        path = waker.batches / f"{seqs[0]}.jsonl"
        path.write_text("".join(json.dumps({"seq": n, "kind": "chat", "text": "?"}) + "\n" for n in seqs))
        return wake.Batch(path)
    left = waker.drop_handled(batch(5, 6), kept["cursor"], kept["answered_here"])
    assert [e["seq"] for e in left.events()] == [6]
    assert waker.drop_handled(batch(5), kept["cursor"], kept["answered_here"]) is None


def test_a_message_the_agent_has_is_not_answered(ready):
    """A failing worker has let go of the inbox: its direct messages are handed to the agent."""
    _say(ready.service, 1, "are you there?")
    before = ready.state.snapshot()
    ready.state.turn_failed(final=False)
    ready.service._recognise(ready.state, before)           # the look began before the failure
    assert _answers(ready.state) == []


def test_with_the_store_full_the_question_is_the_workers(ready, monkeypatch):
    monkeypatch.setattr(worker, "MAX_PENDING", 0)
    _say(ready.service, 1, "are you there?")
    _look(ready.service, ready.state)
    assert _answers(ready.state) == [] and not ready.state.snapshot().get("answered_here")


def test_who_reads_no_goals_is_not_told_of_one(ready, monkeypatch):
    held = [{"id": "g_1", "holder": "p_a", "state": "active", "revision": 1}]
    for readers, answers in ((frozenset(), 0), (frozenset({"p_b"}), 1)):
        monkeypatch.setattr(Conversation, "_goals", lambda self: (held, readers))
        monkeypatch.setattr(W.responder, "is_held", lambda goal: True)
        _say(ready.service, 1 + answers, ask="held")
        _look(ready.service, ready.state)
        assert len(_answers(ready.state)) == answers


def test_the_hub_is_asked_for_goals_only_when_somebody_asks_and_once_a_round(ready, monkeypatch):
    asked = []
    monkeypatch.setattr(Conversation, "_goals", lambda self: asked.append(1) or (None, frozenset()))
    for seq, kind in enumerate(("presence", "status", "quota"), 1):
        _say(ready.service, seq, ask=kind)
    _look(ready.service, ready.state)
    assert asked == []
    for seq in (4, 5, 6):
        _say(ready.service, seq, ask="held")
    _look(ready.service, ready.state)
    assert asked == [1]


def test_two_listeners_do_not_answer_each_other(ready):
    _say(ready.service, 1, "are you there?", daemon_answer="presence")
    _look(ready.service, ready.state)
    assert _answers(ready.state) == []
