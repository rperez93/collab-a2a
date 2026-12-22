"""benchmarks/responder_compare.py: a real hub, no provider, and what it cannot measure said apart (X0.4)."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

SOURCE = Path(__file__).parent.parent / "benchmarks" / "responder_compare.py"
spec = importlib.util.spec_from_file_location("responder_compare", SOURCE)
bench = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bench)


@pytest.fixture(scope="module")
def running(tmp_path_factory):
    found = bench.Bench(tmp_path_factory.mktemp("bench"), quick=True)
    yield found
    found.close()


def test_a_burst_is_answered_whole_either_way_and_no_program_is_started(running):
    today, daemon = running.run("worker", "burst"), running.run("daemon", "burst")
    for run in (today, daemon):
        assert (run["unanswered"], run["answered_twice"], run["programs_started"]) == (0, 0, [])
        assert run["put_to_the_main_agent"] == 1 and run["model_calls"] >= 1
        assert run["answered_by_daemon"] + run["answered_by_worker"] == 10
    assert (today["answered_by_daemon"], daemon["answered_by_daemon"]) == (0, 5)
    assert daemon["bytes_to_the_model"] < today["bytes_to_the_model"]


@pytest.mark.parametrize("arm,when", [("daemon", "before"), ("daemon", "after"), ("worker", "after")])
def test_one_that_dies_while_it_answers_answers_once(running, arm, when):
    found = running.killed(arm, when)
    assert found["exit"] == 9 and found["answers_in_the_end"] == 1
    assert found["answers_before_the_restart"] == (when == "after"), "it did not die where it was told to"


def test_the_providers_samples_are_in_no_measured_figure(monkeypatch, capsys):
    row = {"arm": "worker", "shape": "burst", "model_calls": 3, "programs_started": [], "longest_wait_s": 0.2}

    class Fake:
        gap = 5
        run = staticmethod(lambda arm, shape: {**row, "arm": arm, "shape": shape})
        killed = staticmethod(lambda arm, when: {"arm": arm, "died": when, "answers_in_the_end": 1})
        close = staticmethod(lambda: None)
    monkeypatch.setattr(bench, "Bench", lambda root, quick: Fake)
    found = bench.measure(True)
    assert found["assumed"]["calls_times_that_s"]["worker, burst"] == {"claude": 15.6, "codex": 17.7}
    assert not any(str(s) in json.dumps(found["measured"]) for s in (*bench.SAMPLES.values(), 15.6, 17.7))
    assert {"tokens", "the model's own time", "work completed"} <= set(found["not_measured"])
    bench.show(found)
    told = capsys.readouterr().out
    assert told.index("MEASURED") < told.index("NOT MEASURED") < told.index("ASSUMED") < told.index("15.6")
    assert "token" not in told[:told.index("NOT MEASURED")]
