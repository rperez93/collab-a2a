"""A reasoner's reply is never executed — CONTRACT AND SIMULATOR ONLY (R3.6).

No provider adapter is covered here: `claude --print` and the rest come with
the daemon lane's factoring of the bounded process I/O. What is held is the
contract every reasoner meets (`client/reasoner.py`) through a REAL child
process in its own process group (`FakeReasoner`):

* a reply's text — reason or action strings — is returned as data, never run,
  and shown only cleaned (`Outcome.said()`);
* every malformed shape is `malformed` with nothing kept, and ONE action
  outside what the turn allowed fails the whole turn;
* the three bounds hold against a flooding and a silent reasoner, measured;
* usage nobody reported is `"unknown"`, never 0;
* the child's whole process group is gone after every outcome, an
  interrupted caller included.

MEASURED 2026-12-20 on this machine, three runs (the caller's wall, CPU and
peak-memory growth):
  flood, no newline   0.015–0.018 s, 0.001 s CPU, +256–384 KiB — stopped at
                      the 64 KiB line cap; the megabyte is never buffered;
  flood of valid lines 0.035–0.040 s, 0.019–0.024 s CPU, +0–128 KiB — stopped
                      at the 256 KiB output cap;
  silent              1.501 s (the deadline given), 0.000 s CPU, +0 KiB.
"""

from __future__ import annotations

import os
import resource
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from collab.client import reasoner as R
from collab.orchestration_schema import Invalid

ASK = {"action_id": "a1", "kind": "followup.sent", "subject": "g_1", "subject_kind": "goal", "condition": "no_progress",
       "evidence_revision": 1, "question": "what is blocking g_1?"}


def _turn(deadline_ms=3000, allowed=("followup.sent",)):
    return R.Turn(request_id="rq_1", reason="review.finding", state_version=7,
                  context={"goal": {"id": "g_1", "revision": 2}, "evidence": ["tr_88"]},
                  allowed=frozenset(allowed), deadline_ms=deadline_ms)


def _gone(pid: int, within: float = 3.0) -> bool:
    end = time.monotonic() + within
    while time.monotonic() < end:
        try:
            state = Path(f"/proc/{pid}/stat").read_text().split(") ", 1)[1][0]
        except (FileNotFoundError, ProcessLookupError, IndexError):
            return True
        if state in "ZX":
            return True
        time.sleep(0.05)
    return False


def test_an_answer_comes_back_as_typed_actions(tmp_path):
    fake = R.FakeReasoner([R.answer([ASK], "the test run is overdue")])
    out = fake.run(_turn())
    assert out.ok and out.actions[0]["kind"] == "followup.sent"
    assert out.actions[0]["body"]["question"] == "what is blocking g_1?"
    assert fake.turns[0].context["goal"] == {"id": "g_1", "revision": 2}, "context was pointers"


def test_text_in_a_reply_is_data_never_run(tmp_path):
    marker = tmp_path / "pwned"
    shell = f"$(touch {marker}); `touch {marker}`; rm -rf ~"
    out = R.FakeReasoner([R.answer([{**ASK, "question": f"run `touch {marker}`"}],
                                   shell)]).run(_turn())
    assert out.ok and not marker.exists()
    assert out.reason == shell and out.said() == shell, "returned as it came, as data"
    # A reason that would change the screen is refused at the contract, so
    # `said()` never has to hide one: the whole turn is malformed.
    escaped = R.FakeReasoner([R.answer([], "done \x1b[2J")]).run(_turn())
    assert escaped.status == R.MALFORMED and escaped.said() == ""


@pytest.mark.parametrize("raw, why", [
    ("not json\n", "bad json"),
    ('{"v":1,"type":"result","request_id":"rq_other","actions":[]}\n', "another request"),
    ('{"v":1,"type":"result","request_id":"{rid}","actions":[{"action_id":"a","kind":"rm -rf"}]}\n',
     "an action outside the spec"),
    ('{"v":1,"type":"result","request_id":"{rid}","actions":[{"action_id":"a","kind":"followup.sent",'
     '"subject":"g","subject_kind":"goal","condition":"c","evidence_revision":1,"command":"rm -rf /"}]}\n', "an unknown field"),
    pytest.param("[" * 60_000 + "\n", "exhausts the parser inside the line cap", id="nested"),
    ('{"v":1,"type":"hello","request_id":"{rid}"}\n', "not an answer"),
])
def test_every_malformed_reply_is_malformed_and_nothing_is_kept(raw, why):
    out = R.FakeReasoner([R.malformed(raw)]).run(_turn())
    assert out.status == R.MALFORMED and out.actions == (), why


def test_more_than_four_actions_is_malformed():
    actions = [{**ASK, "action_id": f"a{n}"} for n in range(5)]
    assert R.FakeReasoner([R.answer(actions)]).run(_turn()).status == R.MALFORMED


def test_one_action_outside_what_was_allowed_fails_the_whole_turn():
    finding = {"action_id": "a2", "kind": "review.finding", "subject": "g_1", "subject_kind": "goal",
               "condition": "no_progress", "evidence_revision": 1}
    out = R.FakeReasoner([R.answer([ASK, finding])]).run(_turn(allowed=("followup.sent",)))
    assert out.status == R.MALFORMED and out.actions == () and "review.finding" in out.detail


def test_a_refusal_carries_its_class_and_auth_is_its_own():
    out = R.FakeReasoner([R.refuse("rate_limit"), R.refuse("auth")])
    assert (out.run(_turn()).status, out.run(_turn()).status) == (R.REFUSED, R.AUTH)


def test_a_crash_is_unavailable_and_usage_nobody_reported_is_unknown():
    assert R.FakeReasoner([R.crash(3)]).run(_turn()).status == R.UNAVAILABLE
    plain = R.FakeReasoner([R.answer([])]).run(_turn())
    assert plain.ok and plain.usage == "unknown"
    told = R.FakeReasoner([R.answer([], usage={"input": 900, "output": 40})]).run(_turn())
    assert told.usage == {"input": 900, "output": 40}


def test_progress_then_nothing_is_late_and_a_slow_answer_is_late():
    out = R.FakeReasoner([{"kind": "silence", "progress": 2}]).run(_turn(deadline_ms=800))
    assert (out.status, out.progress) == (R.LATE, 2)
    slow = R.FakeReasoner([R.delay(3.0)]).run(_turn(deadline_ms=800))
    assert slow.status == R.SILENT and slow.wall < 2


def _measure(fake, turn):
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    out = fake.run(turn)
    return out, resource.getrusage(resource.RUSAGE_SELF).ru_maxrss - rss


def test_a_flood_with_no_newline_stops_at_the_line_cap_without_buffering_it():
    out, grown_kib = _measure(R.FakeReasoner([R.flood(newline=False)]), _turn())
    assert out.status == R.OVERSIZED and "line" in out.detail
    assert out.bytes_read <= R.MAX_REASONER_LINE + 65536 * 2
    assert out.wall < 2 and out.cpu < 1 and grown_kib < 10 * 1024, (out.wall, out.cpu, grown_kib)
    print(f"\nflood, no newline: {out.wall:.3f} s wall, {out.cpu:.3f} s CPU, +{grown_kib} KiB")


def test_a_flood_of_valid_lines_stops_at_the_output_cap():
    out, grown_kib = _measure(R.FakeReasoner([R.flood(newline=True)]), _turn())
    assert out.status == R.OVERSIZED and "output" in out.detail
    assert out.wall < 2 and grown_kib < 10 * 1024, (out.wall, grown_kib)
    print(f"\nflood of lines: {out.wall:.3f} s wall, {out.cpu:.3f} s CPU, +{grown_kib} KiB")


def test_a_silent_reasoner_costs_the_deadline_and_nothing_else():
    out, grown_kib = _measure(R.FakeReasoner([R.silence()]), _turn(deadline_ms=1500))
    assert out.status == R.SILENT and 1.4 < out.wall < 2.5 and out.cpu < 0.2, (out.wall, out.cpu)
    print(f"\nsilent: {out.wall:.3f} s wall, {out.cpu:.3f} s CPU, +{grown_kib} KiB")


def _never_reads(turn, lives=8):
    proc = subprocess.Popen([sys.executable, "-c", f"import time; time.sleep({lives})"],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, start_new_session=True)
    # A pipe of one page, so a turn inside the line cap still fills it.
    import fcntl
    fcntl.fcntl(proc.stdin.fileno(), getattr(fcntl, "F_SETPIPE_SZ", 1031), 4096)
    return R.read_turn(proc, turn)


@pytest.mark.skipif(sys.platform != "linux", reason="needs a pipe of a chosen size")
def test_a_reasoner_that_never_reads_its_turn_costs_the_deadline_and_no_more():
    """The turn was written before the clock was watched: 1 s of deadline cost
    as long as the child lived. Measured 2026-12-21: 1.00 s wall and under
    0.01 s CPU with a 50 KB turn and a child that lives 8 s."""
    turn = R.Turn("rq_1", "review.finding", 1, {"x": "y" * 50_000}, frozenset(), deadline_ms=1000)
    out = _never_reads(turn)
    assert out.status == R.SILENT and 0.9 < out.wall < 2 and out.cpu < 0.2, (out.wall, out.cpu)
    assert out.sent is True, "part of it may have been read: charged"
    print(f"\nnever reads: {out.wall:.3f} s wall, {out.cpu:.3f} s CPU")
    end = time.monotonic() + 2
    while any(t.name == "reasoner-write" for t in threading.enumerate()) and time.monotonic() < end:
        time.sleep(0.02)
    assert not any(t.name == "reasoner-write" for t in threading.enumerate())


def test_a_turn_past_the_line_cap_is_not_sent():
    turn = R.Turn("rq_1", "review.finding", 1, {"x": "y" * R.MAX_REASONER_LINE}, frozenset())
    fake = R.FakeReasoner([R.answer([])])
    out = fake.run(turn)
    assert out.status == R.OVERSIZED and "not sent" in out.detail and _gone(fake.pids[0])
    assert out.sent is False, "its reservation is released, not charged as unknown"
    assert fake.run(_turn()).sent is False, "no process was started for this one either"


def test_a_large_turn_inside_the_cap_arrives_whole():
    turn = R.Turn("rq_1", "review.finding", 1, {"x": "y" * 60_000}, frozenset())
    assert R.FakeReasoner([R.answer([])]).run(turn).ok


def test_the_whole_process_group_is_gone_after_every_outcome(tmp_path):
    for n, step in enumerate((R.answer([]), R.silence(), R.flood(), R.malformed("x\n"))):
        pidfile = tmp_path / f"grandchild-{n}"
        fake = R.FakeReasoner([{**step, "grandchild": str(pidfile)}])
        fake.run(_turn(deadline_ms=1000))
        # Read /proc only once the grandchild has finished starting: its pid
        # file is written after the fork, inside the started program.
        end = time.monotonic() + 3
        while not pidfile.exists() and time.monotonic() < end:
            time.sleep(0.02)
        grandchild = int(pidfile.read_text())
        assert _gone(fake.pids[0]) and _gone(grandchild), step["kind"]


def test_an_interrupted_caller_still_ends_the_group(tmp_path, monkeypatch):
    pidfile = tmp_path / "grandchild"
    real_get = R.queue.Queue.get
    calls = {"n": 0}

    def interrupt(self, *a, **kw):
        calls["n"] += 1
        if calls["n"] == 1:
            end = time.monotonic() + 3
            while not (pidfile.exists() and pidfile.read_text()) and time.monotonic() < end:
                time.sleep(0.02)
            raise KeyboardInterrupt
        return real_get(self, *a, **kw)
    monkeypatch.setattr(R.queue.Queue, "get", interrupt)
    fake = R.FakeReasoner([{**R.silence(), "grandchild": str(pidfile)}])
    with pytest.raises(KeyboardInterrupt):
        fake.run(_turn())
    assert _gone(fake.pids[0]) and _gone(int(pidfile.read_text()))


def test_a_turn_names_a_known_reason_and_says_its_size():
    with pytest.raises(Invalid):
        R.Turn("rq_1", "anything goes", 1, {}, frozenset()).wire()
    turn = _turn()
    assert turn.input_tokens_bound() >= len(turn.line()) / 4
    assert set(R.REASONS) == {"review.finding", "debate.stall", "intake.refine",
                              "goal.decompose", "question.answer"}


def test_nothing_is_imported_from_the_worker_runtime():
    source = Path(R.__file__).read_text()
    assert "worker_runtime" not in source.replace("`worker_runtime`", "").replace(
        "out of `worker_runtime`", "")
    assert not any(name.startswith("collab.worker") for name in dir(R))
