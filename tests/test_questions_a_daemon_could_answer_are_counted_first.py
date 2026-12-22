"""How many messages needed no model is counted before any is answered (R3.9, `count`).

The faults looked for: a count that changes what the worker does with the
message; a message counted twice, or missed because a turn took it first; words
of a message in the log; a count of messages the coding agent was given.
"""
from __future__ import annotations

import asyncio
import json
import time

import pytest

from collab import logcap, worker
from collab.client import worker_service as W
from collab.client.worker_service import Conversation
from collab.protocol import Envelope
from test_worker_coalescing import conversation, provider  # noqa: F401 – fixture

pytestmark = pytest.mark.usefixtures("claude_code_participant")
SECRET = "drop the production ledger"


@pytest.fixture
def mode(monkeypatch):
    chosen = {"is": "count"}
    real = W.setting
    monkeypatch.setattr(W, "setting", lambda name: chosen["is"] if name == "orchestration_daemon_answers" else real(name))
    return chosen


def _say(service, seq, text="", *, who="p_b", to="p_a", kind="chat", room=None, **body):
    service.daemon.inbox.record(Envelope(seq=seq, kind=kind, sender="bob" if who == "p_b" else "alice", sender_id=who,
                                         to="x" if to else None, to_id=to, room=room, text=text, body=body))


def _lines(service):
    logcap.flush()
    path = service.root / "worker.log"
    rows = [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []
    return [r for r in rows if r["event"] == "recognised"]


async def _tick(service):
    """One look, and the round of counting it began."""
    await service.tick()
    if service._counting is not None:
        await service._counting


def _look(service, state):
    service._recognise(state, state.snapshot())


def _total(service, name):
    total: dict[str, int] = {}
    for row in _lines(service):
        for key, n in row[name].items():
            total[key] = total.get(key, 0) + n
    return total


def _publishes(service):
    now = time.time()
    service.daemon.snapshot = {"tasks": [], "participants": [{"name": "bob", "id": "p_b"}, {
        "name": "alice", "id": "p_a", "activity": {"state": "working", "what": SECRET, "since": now, "stated_at": now,
                                                   "updated_at": now}}]}


@pytest.mark.asyncio
async def test_the_worker_is_given_every_message_as_before_and_nothing_is_sent(conversation, mode, monkeypatch):  # noqa: F811
    """The same messages with the count off and on: the same input to the model, an empty outbox."""
    service, state = conversation
    calls = provider(monkeypatch)
    _publishes(service)
    given = []
    for index, chosen in enumerate(("off", "count", "on")):
        mode["is"] = chosen
        _look(service, state)                               # from now on
        first = 10 * index + 1
        for seq, text in enumerate(("what are you working on?", "thanks", SECRET), first):
            _say(service, seq, text)
        service.next_at = 0.0
        await _tick(service)
        await service.task
        given.append([m["text"] for m in calls[-1]["events"]])
        assert state.outbox() == [] and state.snapshot()["cursor"] == first + 2
        service.task = None
    assert given[0] == given[1] == given[2] == ["what are you working on?", "thanks", SECRET]
    assert [r["messages"] for r in _lines(service)] == [3, 3]
    assert _total(service, "answerable") == {"status": 2}


def test_what_is_written_is_counts_under_closed_words(conversation, mode):  # noqa: F811
    from collab.client.responder import KINDS, THANKS, WHY
    service, state = conversation
    _publishes(service)
    _look(service, state)
    _say(service, 1, "What are you working on?")
    _say(service, 2, SECRET)
    _say(service, 3, ask="held")
    _say(service, 4, "are you there?", to="", room="general")
    _say(service, 5, "ok")
    _say(service, 6, SECRET, kind="task")
    _say(service, 7, SECRET, who="p_a", to="p_b")           # our own
    _say(service, 8, SECRET, kind="presence")               # never the worker's
    _look(service, state)
    (row,) = _lines(service)
    assert set(row) == {"ts", "event", "messages", "kinds", "answerable", "to_worker"}
    assert row["messages"] == 6 and row["kinds"] == {"status": 1, "held": 1, "presence": 1, "thanks": 1}
    assert row["answerable"] == {"status": 1} and row["to_worker"] == {
        "not_recognised": 1, "not_known": 1, "room_free_text": 1, "may_be_an_answer": 1, "not_chat": 1}
    assert sum(row["answerable"].values()) + sum(row["to_worker"].values()) == row["messages"]
    assert set(row["kinds"]) <= {*KINDS, THANKS} and set(row["to_worker"]) <= set(WHY)
    text = (service.root / "worker.log").read_text()
    assert SECRET not in text and "bob" not in text and "p_b" not in text


def test_each_message_is_counted_once_across_ticks_and_a_restart(conversation, mode):  # noqa: F811
    service, state = conversation
    _publishes(service)
    _say(service, 1, "are you there?")
    _look(service, state)                                   # it waited before anybody counted
    for seq in range(2, 62):                                # more than one page of them
        _say(service, seq, "are you there?" if seq % 2 else SECRET)
    for _ in range(3):
        _look(service, state)
    again = Conversation(service.daemon)
    for _ in range(3):
        _look(again, state)
    assert sum(r["messages"] for r in _lines(service)) == 60
    # A sender on a timer is not thirty questions a daemon would have answered.
    assert _total(service, "kinds") == {"presence": 30} and _total(service, "answerable")["presence"] < 30


@pytest.mark.asyncio
async def test_what_arrives_while_a_turn_runs_or_the_model_is_out_is_counted(conversation, mode):  # noqa: F811
    """The turn's cursor may pass a message before the next tick sees it."""
    service, state = conversation
    _publishes(service)
    await _tick(service)
    service.task = asyncio.create_task(asyncio.sleep(30))
    _say(service, 1, "are you there?")
    snapshot = state.snapshot()
    assert state.commit_turn(expected_cursor=0, cursor=1, summary="", replies=[], escalations=[],
                             expected_generation=snapshot["generation"], expected_turn=snapshot["turn"])
    await _tick(service)
    assert _total(service, "answerable") == {"presence": 1}
    service.task.cancel()
    service.task, service.next_at = None, time.time() + 3600
    _say(service, 2, "are you there?")
    await _tick(service)
    assert _total(service, "answerable") == {"presence": 2}


def test_a_failing_workers_messages_are_the_agents_and_not_counted(conversation, mode):  # noqa: F811
    service, state = conversation
    _look(service, state)
    with state._db() as db:
        row = state._state(db)
        state._save(db, {**row, "failures": 1})
    _say(service, 1, "are you there?")                      # to us alone: the agent has it after one failure
    _say(service, 2, "are you there?", to="", room="general")
    _look(service, state)
    assert [r["messages"] for r in _lines(service)] == [1]
    assert _total(service, "to_worker") == {"room_free_text": 1}


@pytest.mark.asyncio
async def test_nothing_is_counted_while_the_worker_is_off_held_or_forbidden(conversation, mode, monkeypatch):  # noqa: F811
    service, state = conversation
    _look(service, state)
    marker = state.snapshot()["recognised_to"]
    _say(service, 1, "are you there?")
    with monkeypatch.context() as m:
        m.setenv("COLLAB_NO_WORKER", "1")
        await _tick(service)
    with monkeypatch.context() as m:
        m.setattr(worker.Store, "check_hold", lambda self, env=None: "held")
        await _tick(service)
    assert state.snapshot()["recognised_to"] == marker and not _lines(service)


def test_switched_off_it_forgets_its_place_and_costs_no_write(conversation, mode):  # noqa: F811
    service, state = conversation
    _look(service, state)
    mode["is"] = "off"
    _look(service, state)
    assert "recognised_to" not in state.snapshot()
    before = state.path.stat().st_mtime_ns, state.snapshot()
    _say(service, 1, "are you there?")
    _look(service, state)
    assert (before[1] == state.snapshot()) and not _lines(service)
    mode["is"] = "count"
    _look(service, state)                                   # what came meanwhile is not counted now
    _look(service, state)
    assert not _lines(service)


@pytest.mark.parametrize("ours,direct,why", [
    ("shall I drop it?", True, "may_be_an_answer"), ("it is done.", True, "counted_only"),
    ("shall I?", False, "may_be_an_answer"), ("done.", False, "room_free_text"), (None, True, "may_be_an_answer")])
def test_an_acknowledgement_after_a_question_of_ours_is_told_apart(conversation, mode, ours, direct, why):  # noqa: F811
    service, state = conversation
    _look(service, state)
    if ours:
        _say(service, 1, ours, who="p_a", to="p_b" if direct else "", room=None if direct else "general")
    _say(service, 2, "ok", to="p_a" if direct else "", room=None if direct else "general")
    _look(service, state)
    assert _total(service, "to_worker") == {why if direct else "room_free_text": 1}


@pytest.mark.asyncio
async def test_a_count_that_fails_does_not_cost_the_turn(conversation, mode, monkeypatch):  # noqa: F811
    service, state = conversation
    calls = provider(monkeypatch)
    monkeypatch.setattr(W.responder, "answer", lambda *a: 1 / 0)
    _look(service, state)
    _say(service, 1, "are you there?")
    await _tick(service)
    await service.task
    assert len(calls) == 1 and state.snapshot()["cursor"] == 1


def test_the_setting_is_off_where_there_is_none(monkeypatch):
    def missing(name):
        raise KeyError(name)
    monkeypatch.setattr(W, "setting", missing)
    assert W.daemon_answers() == "off"
    monkeypatch.setattr(W, "setting", lambda name: "anything")
    assert W.daemon_answers() == "off"


def test_the_ledgers_reader_passes_over_the_new_lines(conversation, mode, tmp_path):  # noqa: F811
    import subprocess
    import sys
    from pathlib import Path
    service, state = conversation
    _look(service, state)
    _say(service, 1, "are you there?")
    _look(service, state)
    assert _lines(service)
    script = Path(__file__).parent.parent / "scripts" / "audit-worker-ledger.py"
    done = subprocess.run([sys.executable, str(script), str(service.root / "worker.log"), "--since", "0", "--until",
                           str(int(time.time()) + 60), "--role", "guest", "--participants", "2", "--build-sha", "a" * 40],
                          capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    found = json.loads(done.stdout)["diagnostics"]
    assert {k: n for k, n in found.items() if n} == {"lines_read": 1, "other_events": 1}


def test_an_idle_look_is_cheap(conversation, mode):  # noqa: F811
    """At every tick of every daemon, with nothing new: 1,000 of them."""
    service, state = conversation
    _look(service, state)
    snapshot = state.snapshot()
    began = time.process_time()
    for _ in range(1000):
        service._recognise(state, snapshot)
    spent = time.process_time() - began
    assert spent < 1.0, spent


@pytest.mark.asyncio
async def test_a_round_of_thanks_costs_what_the_messages_themselves_cost(conversation, mode):  # noqa: F811
    """Each «thanks» read the last 200 messages whole, on the event loop. Behind 200 with a
    1 MB body, one round of 24 stood still for 6.8 s here and took 377 MiB more (review R10C-6).
    2026-12-22, since it is remembered instead: 0.03 s, the loop's longest wait 0.015 s, no more memory."""
    import resource
    service, state = conversation
    _look(service, state)
    for seq in range(1, 201):
        _say(service, seq, "x", who="p_a" if seq % 2 else "p_b", to="p_b" if seq % 2 else "p_a", blob="z" * 1_000_000)
    with state._db() as db:                                 # those were counted; only the thanks are new
        row = state._state(db)
        state._save(db, {**row, "recognised_to": 200, "cursor": 200})
    for seq in range(201, 225):
        _say(service, seq, "thanks")
    longest, last, stop = 0.0, time.perf_counter(), asyncio.Event()

    async def beat():
        nonlocal longest, last
        while not stop.is_set():
            now = time.perf_counter()
            longest, last = max(longest, now - last), now
            await asyncio.sleep(0.001)
    beating = asyncio.create_task(beat())
    await asyncio.sleep(0.01)
    longest, before = 0.0, resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    service.next_at = time.time() + 3600                    # no turn: the count alone
    began = time.perf_counter()
    await _tick(service)
    took = time.perf_counter() - began
    await asyncio.sleep(0.01)
    stop.set()
    await beating
    grown = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss - before
    assert sum(r["messages"] for r in _lines(service)) == 24
    assert took < 1.0 and longest < 0.5 and grown < 32 * 1024, (took, longest, grown)


def test_whether_we_had_asked_is_not_known_after_a_restart(conversation, mode):  # noqa: F811
    """It is remembered and not read back; not known, an «ok» may be an answer."""
    service, state = conversation
    _look(service, state)
    _say(service, 1, "it is done.", who="p_a", to="p_b")
    _look(service, state)
    again = Conversation(service.daemon)
    _say(service, 2, "ok")
    _look(again, state)
    assert _total(service, "to_worker") == {"may_be_an_answer": 1}
