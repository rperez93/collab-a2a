"""One bounded runner for the worker's calls and the reasoner's, each with limits of its own (R3.6).

`tests/test_worker_runtime*.py` hold what the runner does; this holds that its
old names are the same objects and that its limits are the caller's.
"""
from __future__ import annotations

import asyncio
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
