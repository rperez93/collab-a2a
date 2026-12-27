"""One trace record for every model turn, whatever became of it, and for every choice of who has work next (G7.7).

The question a maintainer asks is «which model calls changed nothing?», and it had an answer for the conversation
worker alone, in a log of its own. The faults looked for: a turn with no record, or two; one that failed told as one
that did something; a word of anybody's in a record; and a turn that the report counts as an operation nobody finished.

No model: scripted reasoners against a real hub, and the worker's stand-in for a CLI.
"""
from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

import collab
from collab import diagnostics, log_export, log_report
from collab.client import reasoner as R
from collab.client import turn_trace
from collab.client.scheduler import Candidate, Choice, Reason, Row
from test_a_choice_refused_as_not_switched_on_is_made_again import REFUSED, TAKEN, free, ladder  # noqa: F401 – fixtures
from test_a_reasoning_turn_is_paid_for_once import Died, case, fake, world  # noqa: F401 – a fixture
from test_worker_service import conversation, configure, incoming  # noqa: F401 – a fixture

SECRET = "zqPRIVATEwords"


@pytest.fixture
def traced(tmp_path, monkeypatch):
    """`traced(event)`: the records on this machine's disk, as an export reads them."""
    root = tmp_path / "record"
    monkeypatch.setattr(diagnostics, "tracing_enabled", lambda: True)
    monkeypatch.setattr(diagnostics, "_record_enabled", lambda: True)
    monkeypatch.setattr(diagnostics, "_root", None)
    monkeypatch.setattr(diagnostics, "_proc", "daemon")
    diagnostics.begin(root, "daemon")

    def read(event="turn.ended"):
        diagnostics.flush()
        records, traced.coverage = log_export.read([root])
        traced.all = records
        return [r for r in records if r.get("event") == event]
    traced = read
    traced.root = root
    return read


def test_a_model_is_called_in_two_places_and_both_write_the_record():
    """A third would be a turn with no record. Whoever adds one: `turn_trace` has a function for each kind."""
    src = Path(collab.__file__).parent
    calls = {str(p.relative_to(src)) for p in src.rglob("*.py")
             if re.search(r"\breasoner\.run\(|worker_runtime\.run_turn\(", p.read_text(encoding="utf-8"))}
    assert calls == {"client/paid_turn.py", "client/worker_service.py"}


# --- a turn that was reserved -------------------------------------------------------------------

def _answers(outcome):
    """A reasoner that comes to just this: the class of a failure is what is asked about, not how it was read."""
    return SimpleNamespace(run=lambda turn: outcome, stop=lambda: None)


NOTHING_IN_IT = R.answer([], SECRET, usage={"input": 900, "output": 7})


@pytest.mark.parametrize("step, outcome, error, tokens", [
    (None, "action", None, (5400, 60)),
    (NOTHING_IN_IT, "no_action", None, (900, 7)),
    (R.Outcome(R.LATE, wall=3.0), "failed", "timeout", (None, None)),
    (R.Outcome(R.AUTH, detail="auth"), "failed", "auth", (None, None)),
    (R.Outcome(R.REFUSED, detail="rate_limit"), "failed", "rate_limit", (None, None)),
    (R.Outcome(R.REFUSED, detail=SECRET), "failed", "other", (None, None)),
    (R.Outcome(R.CUT, detail="cut at 4,000 tokens", usage={"input": 4458, "output": 4000}), "failed", "cut", (4458, 4000)),
])
def test_a_reserved_turn_has_one_record_of_what_it_came_to(world, traced, step, outcome, error, tokens):  # noqa: F811
    runner = world.runner(_answers(step) if isinstance(step, R.Outcome) else fake(*([dict(step)] if step else [])))
    runner.offer([case()])
    runner.tick()
    runner.tick()
    (record,) = traced()
    assert (record["outcome"], record.get("error_class"), record["stage"]) == (outcome, error, "turn")
    assert (record.get("tokens_in"), record.get("tokens_out")) == tokens, "a figure nobody gave is absent, and no nought"
    with world.store._lock:
        ops = [json.loads(r[0])["body"]["op"] for r in world.store._db.execute("SELECT payload FROM events WHERE kind='op'")]
    assert record["op"] == next(op["op_id"] for op in ops if op["kind"] == "budget.reserve"), "not one thread with its budget"
    written = b"".join(p.read_bytes() for p in traced.root.rglob("*") if p.is_file())
    assert SECRET.encode() not in written and b"SECRET" not in written


def test_a_turn_nobody_saw_the_end_of_is_uncertain_and_told_once(world, traced):  # noqa: F811
    """The listener died while the model was answering. The next one settles what it left, and that is where it is told."""
    def dies(turn):
        raise Died
    first = world.runner(SimpleNamespace(run=dies, stop=lambda: None))
    first.offer([case()])
    with pytest.raises(Died):
        first.tick()
    first._locked.close()                                   # what the system does for a process that is gone
    assert traced() == []
    second = world.runner(fake())
    for _ in range(3):
        second.tick()
    assert [r["outcome"] for r in traced()] == ["uncertain"]


def test_a_turn_of_which_nothing_was_sent_and_one_given_back_have_no_record(world, traced):  # noqa: F811
    runner = world.runner(_answers(R.Outcome(R.UNAVAILABLE, sent=False)))
    runner.offer([case()])
    runner.tick()
    assert world.states() == ["released"] and traced() == []


def test_a_turn_that_this_machines_hour_did_not_let_begin_has_no_record(world, traced, monkeypatch):  # noqa: F811
    """No model was asked. The hour can be used up between the reservation and the turn."""
    from collab.client import machine_budget
    monkeypatch.setattr(machine_budget.Hour, "begin", lambda self, *a, **kw: False)
    asked = []
    runner = world.runner(SimpleNamespace(run=asked.append, stop=lambda: None))
    runner.offer([case()])
    runner.tick()
    assert asked == [] and world.states() == ["released"] and traced() == []


def test_with_the_trace_off_a_turn_writes_nothing_and_begins_no_record(world, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(diagnostics, "tracing_enabled", lambda: False)
    monkeypatch.setattr(diagnostics, "_root", None)
    runner = world.runner(fake())
    runner.offer([case()])
    assert runner.tick().did == "asked"
    assert diagnostics._root is None


def test_a_record_that_cannot_be_written_costs_no_turn(world, traced, monkeypatch):  # noqa: F811
    monkeypatch.setattr(diagnostics, "trace", lambda *a, **k: 1 / 0)
    runner = world.runner(fake())
    runner.offer([case()])
    assert runner.tick().did == "asked" and world.states() == ["settled"]


# --- the conversation worker's ------------------------------------------------------------------

@pytest.mark.usefixtures("claude_code_participant")         # puts the stand-in that `configure` writes on PATH
def test_a_workers_turns_have_one_record_each_with_what_they_came_to(conversation, traced, tmp_path):  # noqa: F811
    configure(conversation, tmp_path)

    async def both():
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(200, json={"seq": 99}))) as client:
            conversation.daemon._http = client
            for seq, text in ((1, "Question"), (2, "just so you know")):
                incoming(conversation, seq, text)
                await conversation.turn()
    asyncio.run(both())
    lines = [json.loads(x) for x in (conversation.root / "worker.log").read_text().splitlines()]
    assert [x["outcome"] for x in lines] == ["output", "no-op"]
    assert [r["outcome"] for r in traced()] == ["action", "no_action"]


@pytest.mark.parametrize("phase, outcome, told", [
    ("launched", "failed", "failed"), ("launched", "invalid", "failed"), ("committed", "cancelled", "uncertain"),
    ("reserved", "failed", None), ("reserved", "cancelled", None), ("committed", "skipped-local", None)])
def test_an_attempt_that_started_no_model_is_no_turn(traced, phase, outcome, told):
    turn_trace.worker(phase, outcome, seconds=1.5, usage=[{"tokens_in": 10, "tokens_cached": 5, "tokens_out": 2}], kind="model")
    found = traced()
    assert [r["outcome"] for r in found] == ([told] if told else [])
    if told:
        assert (found[0]["tokens_in"], found[0]["tokens_out"], found[0]["dur_ms"]) == (15, 2, 1500)


def test_part_of_an_input_does_not_pass_for_the_whole(traced):
    """An answer that names what was cached and not the rest: the figure is absent, and the output's is there."""
    turn_trace.worker("committed", "output", seconds=1, usage=[{"tokens_in": 10, "tokens_out": 1}, {"tokens_cached": 9000, "tokens_out": 2}])
    (record,) = traced()
    assert "tokens_in" not in record and record["tokens_out"] == 3


# --- who has it next ------------------------------------------------------------------------------

def test_a_choice_is_recorded_with_the_operation_it_became(free, traced):  # noqa: F811
    assert free(0, TAKEN)[0] == 1
    (record,) = traced("schedule.chosen")
    assert (record["op"], record["stage"], record["outcome"], record["reason"]) == (
        free.ladder.ops[-1]["op_id"], "schedule", "ok", "capacity_ok")
    assert "p_liv" not in json.dumps(record), "who was chosen is in the operation, and no name goes into a trace"


def test_a_choice_of_nobody_says_what_kept_them_out(free, traced):  # noqa: F811
    free.ladder.candidates = [Candidate(id="p_liv", present=False)]
    assert free(0, TAKEN)[0] == 0
    (record,) = traced("schedule.chosen")
    assert (record["outcome"], record["reason"]) == ("unavailable", "no_capacity")
    for _ in range(3):
        free(60, TAKEN)
    assert len(traced("schedule.chosen")) == 1, "the same answer, on record at every pass"


@pytest.mark.parametrize("choice, first, outcome, reason", [
    (Choice(others=(Row("a", (Reason("no_skill"),)),)), False, "unavailable", "skill_missing,no_capacity"),
    (Choice(others=(Row("a", (Reason("quota_stale"),)),), unsure=(Row("a"),)), False, "unavailable", "stale_quota,no_capacity"),
    (Choice(ranked=(Row("a"),)), False, "needs_local_action", "capacity_ok"),
    (Choice(ranked=(Row("a", quota_left=4.0),)), True, "ok", "capacity_ok")])
def test_why_it_went_as_it_did_is_a_class_and_never_who(traced, choice, first, outcome, reason):
    turn_trace.chosen("op_" + "a" * 32, choice, choice.ranked[0] if first else None, 0.004)
    (record,) = traced("schedule.chosen")
    assert (record["outcome"], record["reason"], record["dur_ms"]) == (outcome, reason, 4)
    assert record.get("used_pct") == (96 if first else None)


# --- what the report makes of them ----------------------------------------------------------------

def test_the_report_counts_turns_by_what_they_came_to_and_takes_none_for_an_operation(traced):
    """A failed turn was counted among those that did something, and a worker's turn would have been «incomplete»."""
    for outcome in ("output", "output", "no-op", "failed", "cancelled"):
        turn_trace.worker("launched", outcome, seconds=1, usage=[{"tokens_in": 100, "tokens_out": 10}] if outcome == "output" else [])
    diagnostics.trace("review.pass", op="op_" + "b" * 32, stage="review", dur_ms=2, outcome="ok")
    traced()
    report = log_report.build(traced.all, traced.coverage)
    assert report.data["turns"] == {"recorded": True, "total": 5, "actions": 2, "no_action": 1, "failed": 1, "not_known": 1,
                                    "tokens_in": 200, "tokens_out": 20, "tokens_unknown": 3}
    assert "Operations 0 (success 0, failed 0, incomplete 0)" in report.text
    assert "Model turns 5: actions 2, no-action 1" in report.text and "unknown for 3 of those turns" in report.text


def test_the_plans_retry_example_is_written_by_the_real_writers_and_read_back(traced, monkeypatch):
    """The scheduler's choice, the operation, a launch refused and tried again, and the second orchestrator's: one thread."""
    from collab.client import op_trace
    op = "op_" + "7" * 32
    turn_trace.chosen(op, Choice(ranked=(Row("a", quota_left=4.0),)), Row("a", quota_left=4.0), 0.004)
    op_trace.failed(op, 600, "failed", "rate_limit", attempt=1)
    op_trace.waited(op, "quota_reset", 90000)
    op_trace.duplicate("op_" + "9" * 32, of=op)
    op_trace.started(op, 2910, profile="codex", attempt=2)
    chosen = traced("schedule.chosen")
    report = log_report.build(traced.all, traced.coverage)
    assert chosen[0]["used_pct"] == 96
    assert "Operations 1 (success 1, failed 0, incomplete 0) · 1 retried" in report.text
    assert "Duplicates suppressed 1" in report.text and "schedule 4" in report.text and "quota_reset" in report.text
