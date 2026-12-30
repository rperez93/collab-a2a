"""What a listener frees in one large piece goes back to the system, each time and not only the first.

It grew by 1.7 to 1.9 MiB at a time: Python's table of interned names, freed and kept (`daemon_main.give_large_blocks_back`).
Asked of the C library itself, in a process of its own: a setting is a promise, and where the block lies is what counts.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from collab import daemon_main

SRC = str(Path(daemon_main.__file__).resolve().parents[1])


def _glibc() -> bool:
    try:
        return os.confstr("CS_GNU_LIBC_VERSION").startswith("glibc")
    except (ValueError, OSError, AttributeError):
        return False


glibc_only = pytest.mark.skipif(not _glibc(), reason="the C library here is not glibc")

#: Three blocks of the table's size, one after another. For each: did it lie in a mapping made for it, and is that place
#: still mapped once it is freed? MADE FOR IT BY GLIBC'S OWN MARK on the block (`IS_MMAPPED`, the second bit of the size it
#: keeps before it) and not in `[heap]`. Not by the mapping's size: the kernel joins it with a neighbour, and a block of 1,900
#: KiB was seen in one line of 3,952.
BLOCKS = """
import ctypes, json
libc = ctypes.CDLL(None)
libc.malloc.restype, libc.malloc.argtypes, libc.free.argtypes = ctypes.c_void_p, [ctypes.c_size_t], [ctypes.c_void_p]
def lies(at):
    for line in open("/proc/self/maps"):
        low, high = (int(x, 16) for x in line.split()[0].split("-"))
        if low <= at < high:
            return "heap" if "[heap]" in line else "elsewhere"
    return ""
def its_own(block):
    size = ctypes.c_size_t.from_address(block - ctypes.sizeof(ctypes.c_size_t)).value
    return bool(size & 2) and lies(block) == "elsewhere"
said = []
for _ in range(3):
    block = libc.malloc(1900 * 1024)
    own = its_own(block)
    libc.free(block)
    said.append([own, bool(lies(block))])
print(json.dumps(said))
"""


def _run(code: str, **more: str) -> str:
    # NOTHING OF WHOEVER RUNS THE TESTS: the variable of the same meaning would make every case pass.
    env = {k: v for k, v in os.environ.items() if not k.startswith(("MALLOC_", "GLIBC_TUNABLES"))}
    done = subprocess.run([sys.executable, "-c", code], env={**env, "PYTHONPATH": SRC, **more}, capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    return done.stdout


@glibc_only
def test_without_it_the_second_block_stays():
    """The fault itself: the first has a mapping of its own and is gone; the next two lie in the heap and stay. If a C library
    no longer does this, the call has nothing left to do."""
    first, *later = json.loads(_run(BLOCKS))
    assert first == [True, False] and later == [[False, True]] * 2


@glibc_only
def test_a_listeners_start_has_every_block_given_back():
    """THROUGH `main`, which ends here for want of a session: taken out of there, the call is worth nothing. ALSO AFTER ONE
    WAS FREED BEFORE, as the imports may have done: the size had been raised by then."""
    code = """
import sys, ctypes
libc = ctypes.CDLL(None)
libc.malloc.restype, libc.malloc.argtypes, libc.free.argtypes = ctypes.c_void_p, [ctypes.c_size_t], [ctypes.c_void_p]
libc.free(libc.malloc(1900 * 1024))
from collab import daemon_main
sys.argv = ["daemon_main"]
assert daemon_main.main() == 2
""" + BLOCKS
    assert json.loads(_run(code)) == [[True, False]] * 3


#: Six threads at one time, each with small blocks of the C library's: how many of them have a heap of their own? BY GLIBC'S OWN MARK again, the third bit of that size:
#: a block that is not of the main heap.
HEAPS = """
import ctypes, threading
libc = ctypes.CDLL(None)
libc.malloc.restype, libc.malloc.argtypes = ctypes.c_void_p, [ctypes.c_size_t]
at, together = [], threading.Barrier(6)
def asks():
    together.wait()
    mine = [libc.malloc(2000) for _ in range(200)]
    at.append(bool(ctypes.c_size_t.from_address(mine[-1] - ctypes.sizeof(ctypes.c_size_t)).value & 4))
    together.wait()
threads = [threading.Thread(target=asks) for _ in range(6)]
[t.start() for t in threads]
[t.join() for t in threads]
print(sum(at))
"""


@glibc_only
def test_a_listeners_threads_have_one_heap_between_them():
    """THROUGH `main` again. Without the call each has its own, and keeps what was freed in it: some 4 MiB in a listener at work. What one heap
    saves of that, and for how long, stands beside the call."""
    assert int(_run(HEAPS)) >= 5, "without the call: glibc no longer does this, and there is nothing left to do"
    began = "import sys\nfrom collab import daemon_main\nsys.argv = ['daemon_main']\nassert daemon_main.main() == 2\n" + HEAPS
    assert int(_run(began)) == 0
    assert int(_run(HEAPS, MALLOC_ARENA_MAX="16")) >= 5 and int(_run(began, MALLOC_ARENA_MAX="16")) == 0, "also where the person's environment says another number"


@glibc_only
def test_no_program_that_a_listener_starts_inherits_it():
    said = _run("""
import os, subprocess, sys
from collab import daemon_main
before = dict(os.environ)
assert daemon_main.give_large_blocks_back() is True
assert dict(os.environ) == before
print(subprocess.run([sys.executable, "-c", %r], capture_output=True, text=True, check=True).stdout)
""" % BLOCKS)
    assert json.loads(said)[1] == [False, True]


@pytest.mark.parametrize("missing", ["gnu_get_libc_version", "mallopt"])
def test_where_the_c_library_has_no_such_call_nothing_happens(monkeypatch, missing):
    import ctypes

    class Libc:
        """As `CDLL` answers for a symbol that is not there."""
        def __getattr__(self, name):
            if name == missing:
                raise AttributeError(f"undefined symbol: {name}")
            return lambda *a: pytest.fail("called") if name == "mallopt" else 0
    monkeypatch.setattr(ctypes, "CDLL", lambda name: Libc())
    assert daemon_main.give_large_blocks_back() is False


def test_without_ctypes_or_on_another_system_nothing_happens(monkeypatch):
    with monkeypatch.context() as m:
        m.setitem(sys.modules, "ctypes", None)               # `import ctypes` raises ImportError
        assert daemon_main.give_large_blocks_back() is False
    import ctypes
    monkeypatch.setattr(ctypes, "CDLL", lambda name: pytest.fail("the C library was asked"))
    for system in ("darwin", "win32", "freebsd14"):
        monkeypatch.setattr(sys, "platform", system)
        assert daemon_main.give_large_blocks_back() is False
