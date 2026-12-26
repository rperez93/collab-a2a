"""One bounded runner for the worker's calls and the reasoner's, each with limits of its own (R3.6).

`tests/test_worker_runtime*.py` hold what the runner does; this holds that its
old names are the same objects and that its limits are the caller's.
"""
from __future__ import annotations

import asyncio
import contextlib
import os
import sys

import pytest

from collab import bounded_process, worker_runtime


def _run(tmp_path, script, *, result=None, **limits):
    return asyncio.run(bounded_process._exchange([sys.executable, "-c", script], b"", tmp_path, dict(os.environ), 20,
                                                 result, **limits))


def test_the_workers_names_are_the_same_objects():
    """A second `WorkerRuntimeError` would pass every test of its own and be caught by nobody."""
    for name in ("_exchange", "_reap", "_signal_group", "classify_exit", "WorkerRuntimeError", "MAX_OUTPUT_BYTES",
                 "MAX_RESULT_BYTES", "EXIT_CLASSES", "RETRY_AFTER", "MAX_PROVIDER_WAIT"):
        assert getattr(worker_runtime, name) is getattr(bounded_process, name), name
    assert (bounded_process.MAX_OUTPUT_BYTES, bounded_process.MAX_RESULT_BYTES) == (256 * 1024, 64 * 1024)


def test_the_output_limit_is_the_callers(tmp_path):
    script = "import sys; sys.stdout.write('x' * 3000); sys.stderr.write('y' * 3000)"
    assert _run(tmp_path, script) == b"x" * 3000
    assert _run(tmp_path, script, max_output=6000) == b"x" * 3000
    with pytest.raises(bounded_process.WorkerRuntimeError, match="output byte limit"):
        _run(tmp_path, script, max_output=5999)             # both pipes count


def test_the_result_files_limit_is_the_callers(tmp_path):
    result = tmp_path / "result"
    script = f"import time; open({str(result)!r}, 'w').write('x' * 3000); time.sleep(0.3)"
    assert _run(tmp_path, script, result=result) == b""
    with pytest.raises(bounded_process.WorkerRuntimeError, match="result byte limit"):
        _run(tmp_path, script, result=result, max_result=2999)


# --- a child that left the group ----------------------------------------------------------------

_LEAVES = """
import os, sys, time
if os.fork() == 0:
    os.setsid()                         # out of the group that is ended with the program
    open({pid!r}, "w").write(str(os.getpid()))
    time.sleep(30)
    os._exit(0)
while not os.path.exists({pid!r}) or not open({pid!r}).read():
    time.sleep(0.01)
sys.stdout.write("the answer"); sys.stdout.flush()
time.sleep({stays})
"""


@pytest.fixture
def left(tmp_path):
    """Where the child that got away says who it is; ended here, since nobody else can."""
    import signal
    path = tmp_path / "left.pid"
    yield path
    if path.exists():
        with contextlib.suppress(ProcessLookupError):
            os.kill(int(path.read_text()), signal.SIGKILL)


def test_an_answer_is_not_lost_to_a_child_that_holds_the_pipes(tmp_path, left, caplog):
    """The program had answered and ended; a child of it in a session of its own still had
    its output open, and the run waited for that until its deadline and called it late (R10C-7)."""
    import time
    began = time.monotonic()
    assert _run(tmp_path, _LEAVES.format(pid=str(left), stays=0)) == b"the answer"
    assert time.monotonic() - began < bounded_process.DRAIN_SECONDS + 3
    assert "left something running" in caplog.text


def test_a_deadline_is_a_deadline_whoever_holds_the_pipes(tmp_path, left, caplog):
    """It was as long as that child lived: 12 s with a deadline of 1.5."""
    import time
    began = time.monotonic()
    with pytest.raises(bounded_process.WorkerRuntimeError, match="timed out"):
        asyncio.run(bounded_process._exchange([sys.executable, "-c", _LEAVES.format(pid=str(left), stays=30)], b"", tmp_path,
                                              dict(os.environ), 1.5, None))
    assert time.monotonic() - began < 1.5 + 2 * bounded_process.DRAIN_SECONDS + 2
    assert "left something running" in caplog.text


def test_a_program_that_leaves_nobody_is_waited_for_no_longer_and_nothing_is_said(tmp_path, caplog):
    import time
    began = time.monotonic()
    assert _run(tmp_path, "print('x' * 100_000)") == b"x" * 100_000 + b"\n"
    assert time.monotonic() - began < bounded_process.DRAIN_SECONDS and caplog.text == ""


def test_no_descriptor_is_kept_of_one_that_got_away(tmp_path, left):
    before = len(os.listdir("/proc/self/fd"))
    _run(tmp_path, _LEAVES.format(pid=str(left), stays=0))
    assert len(os.listdir("/proc/self/fd")) <= before
