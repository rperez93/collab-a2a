"""What `benchmarks/growth.py` says of its samples, and whom it ends (the plan's 4.13: eight agents for eight hours, a day's soak).

The run itself takes hours and is made by hand. The faults looked for: growth hidden in noise, or seen in one step of Python's own; a
file that stops half way read as a whole run; a process that was started again judged by what the first one held; and somebody else's
process ended because its number was on record.
"""
from __future__ import annotations

import importlib.util
import json
import os
import random
import subprocess
import sys
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location("growth", Path(__file__).parents[1] / "benchmarks" / "growth.py")
G = importlib.util.module_from_spec(spec)
spec.loader.exec_module(G)

pytestmark = pytest.mark.skipif(not Path("/proc/self/stat").exists(), reason="reads /proc")
MIB = G.MIB
HEAD = {"kind": "began", "hours": 8, "tick": 100, "commit": "c" * 40, "wall": "w", "machine": "m"}
DONE = {"kind": "ended", "why": "its time was up"}


def proc(pid=1, cpu=0.0, mib=30.0):
    return {"pid": pid, "cpu": int(cpu * 100), "rss": int(mib * MIB), "own": int((mib - 10) * MIB), "threads": 2, "fds": 7}


def hours(of, minutes=480, name="dashboard"):
    """A sample a minute: `of(minute)` gives the process, or None where it is gone."""
    return [{"kind": "sample", "t": m * 60.0, "load": 1.0, "disk": 0, "procs": {name: p} if (p := of(m)) else {}} for m in range(minutes + 1)]


def bound(said, what):
    return next(b for b in said["bounds"] if (b["kind"], b["what"]) == ("dashboard", what))


@pytest.mark.parametrize("grows, met", [(0.0, True), (0.7, True), (1.4, False), (12.0, False)])
def test_growth_by_the_hour_is_found_in_the_noise(grows, met):
    noise = random.Random(4)
    said = G.judge(HEAD, hours(lambda m: proc(mib=30 + grows * m / 60 + noise.uniform(-0.5, 0.5))), DONE)
    assert said["processes"]["dashboard"]["growth"] == pytest.approx(grows, abs=0.05) and bound(said, "growth")["met"] is met


def test_one_step_of_an_arena_is_not_growth_and_what_loads_at_first_is_left_out():
    said = G.judge(HEAD, hours(lambda m: proc(mib=20 + min(m, 25) * 0.6 + (1 if m > 200 else 0))), DONE)
    assert said["processes"]["dashboard"]["growth"] < 0.3 and bound(said, "growth")["met"] is True


def test_processor_time_is_of_the_time_that_passed_and_not_of_the_samples():
    """A minute that took three, as when the machine sleeps, is one sample and three minutes."""
    rows = hours(lambda m: proc(cpu=m * 60 * 0.005))
    for row in rows[300:]:
        row["t"] += 120
    said = G.judge(HEAD, rows, DONE)
    assert said["processes"]["dashboard"]["cpu"] == pytest.approx(0.5, abs=0.01) and said["gap"] == 180


def test_a_process_that_was_started_again_is_judged_by_itself_and_it_is_said():
    said = G.judge(HEAD, hours(lambda m: proc(1, 10 + m, 44) if m < 200 else proc(2, 0, 30)), DONE)
    found = said["processes"]["dashboard"]
    assert found["started_again"] == 1 and found["rss"] == 30 and found["cpu"] == 0 and "STARTED AGAIN 1 times" in G.words(HEAD, said)


def test_one_that_went_is_not_passed_over():
    said = G.judge(HEAD, hours(lambda m: proc() if m < 300 else None), DONE)
    assert said["processes"]["dashboard"]["gone"] and "GONE at the end" in G.words(HEAD, said)


def test_a_file_that_stops_is_the_result_up_to_then_and_says_so(tmp_path):
    """The machine was restarted twice in the week before this. The line that it cut is no sample."""
    rows = hours(lambda m: proc(), minutes=150)
    (tmp_path / "samples.jsonl").write_text("\n".join(json.dumps(r) for r in (HEAD, *rows)) + '\n{"kind": "sample", "t": 9060.0, "pro')
    head, read, end = G.load(tmp_path)
    said = G.judge(head, read, end)
    assert len(read) == 151 and end is None and not said["whole"] and said["hours"] == 2.5
    assert "2.50 of 8 hours" in G.words(head, said) and "NO END IS ON RECORD" in G.words(head, said)


@pytest.mark.parametrize("back", [False, True])
def test_pages_that_went_to_swap_are_neither_a_loss_nor_a_growth(back):
    """2026-12-24: the machine ran short of memory, and 89 MiB read 45. Judged so, it had shrunk; as they came back it had grown."""
    def of(m):
        out = 0 if m < 60 else max(0.0, 12 - (m - 60) / 30) if back else 12
        return {**proc(mib=30), "rss": int((30 - out) * MIB), "own": int((20 - out) * MIB), "swap": int(out * MIB)}
    said = G.judge(HEAD, hours(of), DONE)
    found = said["processes"]["dashboard"]
    assert found["growth"] == pytest.approx(0, abs=0.01) and found["rss"] == pytest.approx(30, abs=0.01) and found["swap"] == pytest.approx(12, abs=0.1)


def test_swap_that_another_recorder_wrote_is_read_with_the_samples_it_belongs_to(tmp_path):
    rows = hours(lambda m: proc(mib=20), minutes=100)
    (tmp_path / "samples.jsonl").write_text("\n".join(json.dumps(r) for r in (HEAD, *rows)) + "\n")
    (tmp_path / "swapped.jsonl").write_text("\n".join(json.dumps({"t": r["t"], "procs": {"dashboard": {"pid": 1, "rss": 19 * MIB, "own": 9 * MIB, "swap": 11 * MIB}}})
                                                       for r in rows[60:]) + "\n")
    head, read, end = G.load(tmp_path)
    found = G.judge(head, read, end)["processes"]["dashboard"]
    assert len(read) == 101 and found["rss"] == 30 and found["growth"] == 0, "a sample with no swap beside it was taken for one with none"


def test_a_minute_in_which_the_machine_swapped_is_set_aside_and_counted():
    """By a rule made before the run. In these three the process was slow and large; all others are as they were."""
    bad = {200, 201, 202}
    rows = hours(lambda m: proc(cpu=m * 0.3 + sum(30 for b in bad if m >= b), mib=80 if m in bad else 30))
    for m, row in enumerate(rows):
        row["machine"] = {"available": 100 if m in bad else 20_000, "pswpin": 5 + m, "pswpout": 7 + 1000 * sum(m >= b for b in bad)}
    said = G.judge(HEAD, rows, DONE)
    found = said["processes"]["dashboard"]
    assert found["rss"] == 30 and found["cpu"] == pytest.approx(0.5, abs=0.01) and all(b["met"] is not False for b in said["bounds"])
    assert said["aside"] == 3 and "swapped: 3 after the warm-up, 0 in it; it had 100 MiB" in G.words(HEAD, said)
    for row in rows:
        del row["machine"]                                  # the control: with nothing on record of it, they count
    assert G.judge(HEAD, rows, DONE)["processes"]["dashboard"]["rss"] == 80


def test_too_little_is_no_verdict():
    said = G.judge(HEAD, hours(lambda m: proc(mib=99), minutes=20), None)
    assert all(b["met"] is None for b in said["bounds"]) and "too few samples" in G.words(HEAD, said)


def test_only_the_process_that_is_on_record_is_ended(tmp_path):
    """By number, start and boot. A number that came round again is somebody else's."""
    from dataclasses import replace

    from collab.client.exclusive import stamp_for
    ours, theirs = (subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"]) for _ in range(2))
    try:
        (tmp_path / "world.json").write_text(json.dumps({"root": str(tmp_path / "gone"), "tmux": "default", "code": os.getcwd()}))
        stamp = stamp_for(theirs.pid)
        (tmp_path / "started.jsonl").write_text("".join(json.dumps({"label": name, "stamp": one.encode()}) + "\n" for name, one in (
            ("harness", stamp_for(os.getpid())), ("hub", stamp_for(ours.pid)), ("daemon p1", replace(stamp, started="1")))))
        said = []
        assert G.end(tmp_path, said.append) == [] and ours.wait(5) == -15 and theirs.poll() is None
        assert len(said) == 1 and "hub" in said[0]
    finally:
        for one in (ours, theirs):
            one.kill()
            one.wait()


def test_a_handoff_on_record_is_no_sample_and_no_end(tmp_path):
    """The row that says when the session went to another host stands among the samples."""
    rows = hours(lambda m: proc(), minutes=100)
    rows.insert(50, {"kind": "handoff", "t": 2990.0, "done": 2994.0})
    (tmp_path / "samples.jsonl").write_text("\n".join(json.dumps(r) for r in (HEAD, *rows, DONE)) + "\n")
    head, read, end = G.load(tmp_path)
    assert len(read) == 101 and end == DONE and G.judge(head, read, end)["whole"]


def test_the_one_that_is_to_host_is_another_machine_from_its_joining_on_and_only_where_it_is(tmp_path):
    """«Another machine» is a registry of its own. Given to p1 only at the handoff, it had joined as the host's own machine and could be no standby;
    given to it in a run without one, that run would no longer be the one of the runs before it."""
    from types import SimpleNamespace
    for minute, others in ((40, {"COLLAB_PEERS_DIR"}), (0, set())):
        one = G.Run(tmp_path, 1, tmp_path, minute * 60)
        one.world = SimpleNamespace(root=tmp_path)
        assert set(one.env(1)) - set(one.env(2)) == others and set(one.env(0)) == set(one.env(7)) == {"COLLAB_HOME"}


@pytest.mark.parametrize("minute", ["5", "14.9", "60"])
def test_a_handoff_before_the_copy_is_there_or_after_the_end_is_refused_at_once(tmp_path, monkeypatch, capsys, minute):
    """And not forty minutes into a run that then ends."""
    monkeypatch.setattr(sys, "argv", ["growth.py", "run", str(tmp_path / "run"), "--hours", "1", "--handoff-at", minute, "--scratch", str(tmp_path)])
    with pytest.raises(SystemExit) as ended:
        G.main()
    assert ended.value.code == 2 and "--handoff-at" in capsys.readouterr().err and not (tmp_path / "run").exists()


def test_a_command_that_fails_leaves_its_words_and_one_that_does_not_leaves_nothing(tmp_path):
    from types import SimpleNamespace
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "collab").write_text("#!/bin/sh\necho \"about $1\"\nexec test \"$1\" = good\n")
    (tmp_path / "bin" / "collab").chmod(0o755)
    one = G.Run(tmp_path, 1, tmp_path)
    one.world = SimpleNamespace(root=tmp_path, bin=tmp_path / "bin", repo=tmp_path, env={"PATH": "/usr/bin:/bin"})
    one.do(3, "good")
    one.do(5, "bad", "note 33")
    for process, _, _ in one.pending:
        process.wait(10)
    one.reap()
    log = (tmp_path / "run.log").read_text()
    assert (one.sent, one.failed, one.pending) == (2, 1, []) and not list(tmp_path.glob("said-*"))
    assert "FAILED (1): p5 bad note 33" in log and "about bad" in log and "good" not in log
