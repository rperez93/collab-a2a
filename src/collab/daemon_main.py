"""Entry point for the detached daemon process: ``python -m collab.daemon_main <session>``."""

from __future__ import annotations

import asyncio
import logging
import sys

from . import first_start                                    # notes when this began, and imports nothing
# FIRST OF ALL: whoever imports httpx first decides whether its command line comes with it, 4.9 MiB for good.
from . import httpx_alone  # noqa: F401
from . import logcap, own_python
from .config import SessionProfile, of_a_program
from .client.daemon import run_daemon
from .client.daemon_files import DaemonPaths, capture_logging_into, setup_logging


#: From this size on the C library gives a block a mapping of its own: the value that was measured, below.
OWN_MAPPING = 1024 * 1024
_M_MMAP_THRESHOLD, _M_ARENA_MAX = -3, -8                     # glibc's malloc.h


def give_large_blocks_back() -> bool:
    """Have what this process frees in one large piece go back to the system. True where the C library took the order.

    A LISTENER GREW BY 1.7 TO 1.9 MiB AT A TIME, the first after an hour and then twenty minutes apart at the closest, by the
    hour and not by the message. That is the size of Python's table of interned names with 131,072 places. `pathlib` interns
    every part of every path, and a listener makes the same few paths afresh on each beat: 32 new names a second (24 in 2.4.4),
    counted over three minutes in an idle one. Dead names fill the table about every twenty to twenty-five minutes, and Python
    makes another of the same size and frees the old one.

    THE OLD ONE STAYED. glibc gives a large block a mapping of its own, which ends as the block is freed – but raises the size
    that counts as large to that of any such block it sees freed. After the first, the next table can come out of a heap –
    the main one or a thread's – and what is freed in the middle of a heap is kept. SAYING THE SIZE AT ALL ends the raising
    (mallopt(3)). 1 MiB is under this table and over nearly everything else a listener asks for. A table of half the size,
    65,536 places, would not be covered; a listener is past it with the 33,734 names that are alive after its imports.

    WHAT IT COSTS: the size at which glibc gives back the top of its heap stops rising as well, so a block under 1 MiB that is
    taken and freed there costs more. One read of 900 KiB took 15 µs before and 158 after, measured once. No way was found by
    which a listener does that often.

    MEASURED for 174 minutes, two listeners of each kind, one run, with a note every half minute; a listener's own memory. As they
    were: from 40.1 and 40.0 MiB at ten minutes to 48.2 and 46.3, in four steps each. With this size set from outside, by
    MALLOC_MMAP_THRESHOLD_: from 40.9 and 40.8 to 41.9 and 41.7, with no step. 2.4.4 makes the names too and did not grow in
    104 minutes; what else differs between the two is not known.

    AND ONE HEAP FOR ALL THREADS. glibc gives a thread that asks for memory while another does a heap of its own, up to eight for each core, and what is freed in
    one is of use to that one alone. A listener's threads each do a little now and then: ten to thirteen heaps, 4 MiB of them, most of it free.

    WHAT IT IS: ROOM, ABOUT HALF A DAY OF IT. Two listeners side by side at one hub, the clock 80 times as fast, after some 13,100 beats, which are eleven hours of
    them: 35.9, 35.9 and 36.0 MiB of its own with one heap, 38.2 to 38.3 without, three runs (2026-12-30, Python 3.13.18). In real time less: two sessions side by
    side for a day, eight agents at work in each, ONE RUN (2026-12-29 to 30, Python 3.13.18), the median of seven listeners' own memory: 1.4 to 1.5 MiB less in the
    first ten hours, 1.2 at twelve, 0.4 at twenty-four. All seven kept to their 60 MB for that day, the highest at 56.95 MiB of 57.22, at its end; without it four of seven went over, the
    first after 13.5 hours.

    WHAT IT IS NOT: AN END TO THE RISE. In the last six hours of that day a listener with the one heap still went up by 0.13 MiB an hour, and one without by 0.08 (medians of seven). At that
    pace the highest would have been over the bound some two hours later; that is reckoned and was not waited for. What gathers in glibc's heap is not found.

    WHAT IT COSTS: 1 to 3 % more of the processor's time, in each of four pressed runs (2026-12-29 and 30); 1.32 % of a core against 1.31 in the day at work, medians.
    NOBODY WAITS FOR IT that could be seen: of 180 bursts of 500 messages in some 1.5 s three had the listener's loop late by more than 0.06 s (0.13 at the most), as two of 246
    had without it (2026-12-28). Python's own lock lets one thread work at a time as it is, and Python's small objects lie in no heap of glibc's. BEFORE THE FIRST THREAD: a heap that
    is there stays. OVER A `MALLOC_ARENA_MAX` OF THE PERSON'S, which is meant for their programs: a listener has a bound of ours to keep.

    ITS `True` IS NO PROOF OF THE ONE HEAP. Told once there are heaps the C library does nothing of it, or half – with twelve there two more came – and answers 1 all the
    same. What proves it is the test that reads the maps of a living listener.

    BY A CALL AND NOT BY THE VARIABLE, which every program a listener starts would have inherited. For the listener alone: it is
    what runs for days. NOTHING HAPPENS where there is no glibc, and nothing is raised: a listener that cannot be told this is
    the listener it always was."""
    if not sys.platform.startswith("linux"):
        return False
    try:
        import ctypes
        libc = ctypes.CDLL(None)
        libc.gnu_get_libc_version                            # musl and others have a `mallopt` of another meaning, or none
        one_heap = libc.mallopt(_M_ARENA_MAX, 1) == 1
        return libc.mallopt(_M_MMAP_THRESHOLD, OWN_MAPPING) == 1 and one_heap
    except Exception:                                        # noqa: BLE001 – no ctypes, no such symbol
        return False


def main() -> int:
    # BEFORE ANYTHING LARGE IS FREED, so that no table is ever put in the heap.
    give_large_blocks_back()
    setup_logging()
    if len(sys.argv) < 2:
        print("usage: python -m collab.daemon_main <session_id>", file=sys.stderr)
        return 2
    profile = of_a_program(lambda: SessionProfile.load(sys.argv[1]))
    if profile is None:
        print(f"no such session: {sys.argv[1]}", file=sys.stderr)
        return 1
    # CAPPED WHILE IT RUNS, not only when the next daemon is spawned: a daemon
    # stays up for the life of a session, and its log used to grow for as long.
    # `worker.log` is capped by its own writer, a line at a time.
    #
    # On a host it watches `hub.log` and `ngrok.log` as well, beside the hub's
    # own watcher (the trim lock keeps the two from racing). ngrok is started
    # in a session of its own and outlives a hub that was SIGKILLed; with only
    # the hub watching, its log grew uncapped until the next hub came up. For a
    # guest the two paths do not exist and cost a failed `stat` a pass.
    paths = DaemonPaths(profile.dir)
    logcap.watch(paths.log, paths.root / "hub.log", paths.root / "ngrok.log")
    # AND CAPPED AT WRITE TIME, which the watcher is not: a burst of `logging`
    # goes through a capped handler that rotates before the file could pass
    # its budget. The watcher stays as the net for raw writes to stderr.
    capture_logging_into(paths.log)
    after = None
    if first_start.cost:
        logging.getLogger("collab.daemon").warning("%s", first_start.cost)
    try:
        after = asyncio.run(run_daemon(profile))
    except KeyboardInterrupt:
        pass
    finally:
        # The worker's last lines may still be queued for the writer thread.
        # Bounded (`logcap.FLUSH_WAIT`); `atexit` asks again on any other exit.
        logcap.flush()
    if after is not None:
        after()                                              # does not come back
    return 0


if __name__ == "__main__":
    # HERE, not in `main`: it puts another program in the place of this one, and a test that calls `main` is none of ours to end.
    first_start.again()
    own_python.restore()                                     # after it: the one it starts loads the same again
    raise SystemExit(main())
