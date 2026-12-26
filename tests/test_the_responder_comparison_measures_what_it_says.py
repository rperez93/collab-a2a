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
        assert run["twice"] == [], (run["arm"], run["twice"])       # which message, by whom, and what was sent
        assert (run["unanswered"], run["answered_twice"], run["programs_started"]) == (0, 0, []), run["arm"]
        assert run["put_to_the_main_agent"] == 1 and run["model_calls"] >= 1
        assert run["answered_by_daemon"] + run["answered_by_worker"] == 10
    assert (today["answered_by_daemon"], daemon["answered_by_daemon"]) == (0, 5)
    # MESSAGES, AND NOT BYTES: every call carries some 2 KiB that are the same, and a burst that fell into two
    # calls weighed more with half its messages gone (7,237 against 5,018, once in some eight runs).
    assert daemon["messages_put_to_the_model"] == today["messages_put_to_the_model"] - 5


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


# --- the real arrangement, with a stub in the model's place ------------------------------------

_CLAUDE = '''#!{python}
import json, re, sys
payload = json.loads(sys.stdin.read().split("\\nConversation input:\\n", 1)[1])
# The name the hub gives it, and what it is doing: a real model had neither, and it showed.
assert payload["self"]["name"] in ("daemon-burst", "worker-burst") and "token refresh" in payload["main_activity"]
who = {{e["sender"] for e in payload["events"] if e["text"].endswith("?")}}
print(json.dumps({{"type": "result", "structured_output": {{"summary": "", "escalations": [],
    "replies": [{{"text": "an answer", "to": w, "room": ""}} for w in sorted(who)]}},
    "usage": {{"input_tokens": 1, "cache_read_input_tokens": 10, "cache_creation_input_tokens": 100, "output_tokens": 5}}}}))
'''


def test_the_real_arrangement_counts_each_call_first_and_makes_no_more_than_it_may(tmp_path, monkeypatch):
    """A STUB named claude is all that PATH holds."""
    import sys
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "claude").write_text(_CLAUDE.format(python=sys.executable))
    (bin_dir / "claude").chmod(0o755)
    monkeypatch.setenv("PATH", str(bin_dir))
    monkeypatch.setenv("HOME", str(tmp_path))
    ledger = tmp_path / "ledger"
    ledger.mkdir()
    monkeypatch.setattr(bench.Bench.run_real, "__defaults__", (1.5,))
    running = bench.Bench(tmp_path, quick=True, real=str(ledger))
    try:
        found = running.run_real("daemon", "burst")
        assert found["answered_by_daemon"] == 4 and found["nobody_wrote_to_the_asker"] == 0 and found["programs_started"] == ["claude"]
        assert found["calls_that_failed"] == []
        assert found["input_tokens"] == 111 * found["model_calls"] and found["output_tokens"] == 5 * found["model_calls"]
        made = len((ledger / "worker.calls").read_text().splitlines())
        assert made == found["model_calls"] >= 1
        (ledger / "worker.calls").write_text("x\n" * bench.MOST_CALLS)
        capped = running.run_real("worker", "burst")
        assert capped["model_calls"] == 0 and capped["input_tokens"] == 0 and capped["nobody_wrote_to_the_asker"] == 7
    finally:
        running.close()


def test_a_real_run_is_not_started_without_saying_so_nor_twice(tmp_path, monkeypatch):
    import sys
    monkeypatch.setattr(bench, "measure_real", lambda ledger: pytest.fail("it was started"))
    (tmp_path / "worker.calls").write_text("x\n")
    for argv in (["--real"], ["--real", "--ledger", str(tmp_path)], ["--real", "--ledger", str(tmp_path), "--this-is-billed"]):
        monkeypatch.setattr(sys, "argv", ["responder_compare.py", *argv])
        with pytest.raises(SystemExit):
            bench.main()
