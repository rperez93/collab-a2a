"""A process of a test that dies of a signal leaves its stacks where they outlive the test (`crash_floor`)."""
import os
import subprocess
import sys


def _run(tmp_path, code):
    done = subprocess.run([sys.executable, "-c", code], env={**os.environ, "TESTS_LEAVE_CRASHES_IN": str(tmp_path)},
                          capture_output=True, timeout=30)
    return done.returncode, [p.read_text() for p in tmp_path.iterdir()]


def test_a_death_is_written_with_every_threads_stack_and_an_ordinary_end_leaves_nothing(tmp_path):
    # A LIMIT OF ONE BYTE, which the kernel takes for «no dump»: WSL keeps the newest few memory dumps of whatever dies on
    # the machine, and a death on purpose in every suite would push out the one that somebody needs.
    code, [said] = _run(tmp_path, "import resource, threading, time, os, signal\n"
                                  "resource.setrlimit(resource.RLIMIT_CORE, (1, 1))\n"
                                  "def beside(): time.sleep(20)\n"
                                  "threading.Thread(target=beside, daemon=True).start()\n"
                                  "os.kill(os.getpid(), signal.SIGSEGV)\n")
    assert code < 0 and "Segmentation fault" in said and "in beside" in said and said.startswith("ARGV ")
    for left in tmp_path.iterdir():
        left.unlink()
    assert _run(tmp_path, "pass") == (0, [])


def test_one_that_is_given_a_path_and_an_environment_of_its_own_stands_on_the_floor_too():
    """Some seventy places give one, several with nothing else but a PATH: their deaths would have been seen by nobody."""
    said = subprocess.run([sys.executable, "-c", "import faulthandler, os, sys; print(faulthandler.is_enabled(),"
                           " os.path.exists(os.path.join(os.environ['TESTS_LEAVE_CRASHES_IN'], f'{os.getpid()}.txt')),"
                           " '/of/its/own' in sys.path)"],
                          env={"PATH": "/usr/bin:/bin", "PYTHONPATH": "/of/its/own"}, capture_output=True, text=True, timeout=30)
    assert said.stdout.split() == ["True", "True", "True"], said.stderr
