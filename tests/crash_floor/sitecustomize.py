"""Read by every Python that a test starts (`conftest.py` puts this folder first on PYTHONPATH): one that dies of a
signal writes every thread's stack into a file that outlives its test.

On 2026-12-23 the kernel's log held six deaths of a `python3` with one signature, over two days of suites, and none of
our logs named one: a hub that dies so is «the hub did not come up», and its log goes with its test's folder."""
import atexit
import faulthandler
import os
import sys

try:
    _folder = os.environ["TESTS_LEAVE_CRASHES_IN"]
    _path = os.path.join(_folder, f"{os.getpid()}.txt")
    _kept = open(_path, "a", encoding="utf-8")
    print("ARGV", *sys.orig_argv, file=_kept, flush=True)
    faulthandler.enable(_kept)

    def _none_needed(pid=os.getpid()):
        if os.getpid() == pid:          # and not a fork's, which ends with its parent's file
            os.unlink(_path)
    atexit.register(_none_needed)
except (KeyError, OSError):
    pass

import no_other_machine

no_other_machine.watch()
