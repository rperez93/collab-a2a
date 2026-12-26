"""What was tried again is one operation in the records, each try with its number (G7.2, plan 4.12).

«Did a retry help?» could be asked of the event stream's reconnects alone. A launch that is retried has had one id
since the station keeps its journal; a conversation worker's attempts had one each, so three failures and the answer
that came of the fourth read as four things that had nothing to do with one another.
"""
from __future__ import annotations

import asyncio
import json

import pytest

from collab import diagnostics, log_report, worker, worker_runtime
from collab.client import op_trace
from test_every_model_turn_has_an_outcome_record import traced  # noqa: F401 – a fixture
from test_worker_service import conversation, configure, incoming, workers_allowed  # noqa: F401 – fixtures

pytestmark = pytest.mark.usefixtures("claude_code_participant")


@pytest.fixture
def tried(conversation, tmp_path, monkeypatch):  # noqa: F811
    """`tried(failure, …, None)`: one turn a step, None for one that is answered; the service each was had by."""
    configure(conversation, tmp_path)
    steps = []

    async def run(*args, **kwargs):
        if (kind := steps.pop(0)) is not None:
            error = worker_runtime.WorkerRuntimeError("the provider failed")
            error.kind = kind
            raise error
        return {"summary": "Nothing to say.", "replies": [], "escalations": []}
    monkeypatch.setattr("collab.worker_runtime.run_turn", run)

    def go(*given, service=conversation):
        steps.extend(given)
        for _ in given:
            service.next_at = 0
            asyncio.run(service.turn())
        return service
    return go


def _lines(service):
    return [json.loads(x) for x in (service.root / "worker.log").read_text().splitlines()]


def test_the_attempts_at_one_turn_are_one_operation_and_the_next_turn_is_another(conversation, tried, traced):  # noqa: F811
    incoming(conversation, 1, "what is it?")
    tried("rate_limit", "network", None)
    incoming(conversation, 2, "and this?")
    tried(None)
    records = traced()
    assert [(r["attempt"], r["outcome"]) for r in records] == [(1, "failed"), (2, "failed"), (3, "no_action"), (1, "no_action")]
    first, second = {r["op"] for r in records[:3]}, records[3]["op"]
    assert len(first) == 1 and second not in first
    assert [(x["op"], x["try"]) for x in _lines(conversation)] == [(r["op"], r["attempt"]) for r in records], "two names for one thing"
    assert len({x["attempt"] for x in _lines(conversation)}) == 4, "each attempt has a name of its own as well"


def test_a_restart_between_two_attempts_does_not_part_them(conversation, tried, traced):  # noqa: F811
    from collab.client.worker_service import Conversation
    incoming(conversation, 1, "what is it?")
    tried("network")
    tried(None, service=Conversation(conversation.daemon))
    records = traced()
    assert len({r["op"] for r in records}) == 1 and [r["attempt"] for r in records] == [1, 2]


def test_another_configuration_begins_another_operation(conversation, tried, tmp_path, traced):  # noqa: F811
    """It is answered by somebody else then: whether the second one helped is no longer the question."""
    incoming(conversation, 1, "what is it?")
    tried("network")
    worker.Store(conversation.root).configure({"agent": "claude", "scope": "Something else."})
    tried(None)
    assert [r["attempt"] for r in traced()] == [1, 1] and len({r["op"] for r in traced()}) == 2


def test_the_report_says_that_a_launch_was_retried_and_what_became_of_it(traced):  # noqa: F811
    """The plan's own example: refused for its rate, waited for, and started, all under one id."""
    op = "op_" + "7" * 32
    op_trace.received({"op_id": op, "kind": "launch.request"}, hub_seq=1902)
    op_trace.failed(op, 600, "failed", "rate_limit", attempt=1)
    op_trace.waited(op, "quota_reset", 90000)
    op_trace.duplicate(op, of=op)
    op_trace.started(op, 2910, profile="codex", attempt=2)
    op_trace.reply_seen(op, 41200)
    diagnostics.flush()
    traced()
    report = log_report.build(traced.all, traced.coverage)
    assert report.data["operations"] == {**report.data["operations"], "total": 1, "success": 1, "failed": 0, "retried": 1}
