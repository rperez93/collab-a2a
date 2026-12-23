"""A process of a test that dies of a signal leaves its stacks where they outlive the test (`crash_floor`)."""
import os
import subprocess
import sys


def _run(tmp_path, code):
    done = subprocess.run([sys.executable, "-c", code], env={**os.environ, "COLLAB_TEST_CRASHES": str(tmp_path)},
                          capture_output=True, timeout=30)
    return done.returncode, [p.read_text() for p in tmp_path.iterdir()]


def test_a_death_is_written_with_every_threads_stack_and_an_ordinary_end_leaves_nothing(tmp_path):
    code, [said] = _run(tmp_path, "import threading, time, os, signal\n"
                                  "def beside(): time.sleep(20)\n"
                                  "threading.Thread(target=beside, daemon=True).start()\n"
                                  "os.kill(os.getpid(), signal.SIGSEGV)\n")
    assert code < 0 and "Segmentation fault" in said and "in beside" in said and said.startswith("ARGV ")
    for left in tmp_path.iterdir():
        left.unlink()
    assert _run(tmp_path, "pass") == (0, [])
