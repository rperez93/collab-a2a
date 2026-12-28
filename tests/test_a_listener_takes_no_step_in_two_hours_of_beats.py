"""The 60 MB of a listener OVER TIME, in about two minutes: a whole listener whose clock runs eighty times as fast.

The budgets' own test looks at a listener about a minute old. On 24 December 2026 one that passed it grew by 1.7 to 1.9 MiB at a time, the
first after an hour, and stood at 62 to 75 MiB after eight (`daemon_main.give_large_blocks_back`). No test could have said so.

WHAT IS MADE FASTER IS `time.monotonic`, by which a listener paces everything it does by itself: its beats, its looks at the board and at its files,
its polls of the hub; and the wait between two beats is an eightieth. That is what it grew by: names made on each beat, and not messages. NOT THE
EVENT LOOP'S CLOCK and not the deadlines of what is asked of the hub: with those cut as well the feed was given up after half a second of
silence, again and again, and what was measured was a listener that never stops connecting. Nor the clock on the wall, whose stamps the hub reads.

COUNTED IN BEATS AND NOT IN SECONDS: a slow machine takes longer and has done the same.

WHAT IT DOES NOT SEE: what comes with messages, tasks, connections or real time. The slow rise of a listener at work, 0.29 to 0.31 MiB an hour, is
such a one: nineteen hours of beats at this pace brought 0.02 and 0.03 an hour. That is for the runs of hours (`benchmarks/growth.py`).
"""
from __future__ import annotations

import compileall
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

import collab
from collab.config import SessionProfile
from test_a_listener_gives_a_large_block_back import glibc_only

SRC = Path(collab.__file__).resolve().parents[1]
MIB = 1024 * 1024
#: Two hours of them, at three seconds each; and on until the one without the mend has stepped, but no further than this.
BEATS, FURTHEST = 2400, 6000
#: The first are left out: it still loads what it uses once.
WARM = 400
#: THE STEP IS PYTHON 3.13's. On 3.10.14 and 3.12.3 a listener without the mend took none in 6,000 beats, three runs of three (2026-12-27): 37.7 and
#: 42.8 MiB of its own at the end, as the one with it. So there the one with the mend is held to the same, and the other proves nothing and is not started.
STEPS = sys.version_info >= (3, 13)
#: Within ten seconds or so. The step was 1.7 to 1.9 MiB. The table of names doubling, once in a listener's life, is 0.92.
STEP = 1.4 * MIB
MOST = 60_000_000

#: Not in a listener that has no station, no report kept for its hub, no words given back and no hub of its own: `station` alone is 0.2 MiB, asked for
#: a file that is not there. And httpx's command line, 4.9 MiB (`httpx_alone`).
NOT_LOADED = {"collab.client.station", "collab.client.kept_reports", "collab.client.given_back", "collab.server.store", "httpx._main", "click", "rich", "pygments"}

#: IT STARTS THE REAL ENTRY, `python -m collab.daemon_main` as Python itself does it, and imports nothing of ours before. It had a copy of the entry's first lines, and as the
#: entry got `httpx_alone` the copy did not: on Python 3.12.3 its listener stood at 57.8 MiB of the 57.2 it may have, where a person's stands at 53.
#: So what it changes it changes in Python (the clock, the one call to the C library), or once the entry has done all it does and hands over to `asyncio.run`.
FAST = """
import asyncio, ctypes, runpy, sys, time, warnings
TIMES, mended, beats, session = 80.0, sys.argv[1] == "mended", sys.argv[2], sys.argv[3]
real, began = time.monotonic, time.monotonic()
class Loop(asyncio.SelectorEventLoop):
    def time(self):
        return real()
warnings.simplefilter("ignore")
class Policy(asyncio.DefaultEventLoopPolicy):
    def new_event_loop(self):
        return Loop()
asyncio.set_event_loop_policy(Policy())
BY_THE_REAL_ONE = {"collab.client.asks_first", "collab.client.light_http"}     # the deadlines of what is asked of the hub
def fast():
    now = real()
    return now if sys._getframe(1).f_globals.get("__name__") in BY_THE_REAL_ONE else began + (now - began) * TIMES
time.monotonic = fast
library = ctypes.CDLL
def none_for_the_mend(*args, **more):
    if sys._getframe(1).f_code.co_name == "give_large_blocks_back":
        raise OSError("as it was")
    return library(*args, **more)
if not mended:
    ctypes.CDLL = none_for_the_mend
run, done = asyncio.run, 0
def begun(life, **more):
    daemon = sys.modules["collab.client.daemon"]
    daemon.STATUS_HEARTBEAT /= TIMES
    write = daemon.Daemon.write_status
    def counted(self, *args, **more):
        global done
        done += sys._getframe(1).f_code.co_name == "_heartbeat_loop"
        if done == 200:
            with open(beats + ".modules", "w") as out:
                out.write(" ".join(sys.modules))
        with open(beats, "w") as out:
            out.write(str(done))
        return write(self, *args, **more)
    daemon.Daemon.write_status = counted
    return run(life, **more)
asyncio.run = begun
sys.argv = ["collab.daemon_main", session]
runpy.run_module("collab.daemon_main", run_name="__main__", alter_sys=True)
"""


def _holds(pid: int) -> tuple[int, int]:
    """(its own memory, all that is counted for it), in bytes, with what lies in swap."""
    said = dict(line.split(":", 1) for line in Path(f"/proc/{pid}/status").read_text().splitlines() if ":" in line)
    kib = {k: int(said[k].split()[0]) for k in ("RssAnon", "VmRSS", "VmSwap")}
    return (kib["RssAnon"] + kib["VmSwap"]) * 1024, (kib["VmRSS"] + kib["VmSwap"]) * 1024


def _steps(rows: list[tuple[int, int, int]]) -> list[str]:
    found, after = [], 0
    for n in range(2, len(rows)):
        rise = rows[n][1] - rows[n - 2][1]
        if rows[n - 2][0] >= WARM and rise >= STEP and n >= after:
            found.append(f"+{rise / MIB:.1f} MiB by beat {rows[n][0]}")
            after = n + 3
    return found


@glibc_only
@pytest.mark.skipif(not Path("/proc/self/status").exists(), reason="how much a process holds is read from /proc")
def test_a_listener_takes_no_step_in_two_hours_of_beats_and_one_without_the_mend_does(live_server, tmp_path):
    """Two side by side at one hub. THE SECOND IS THE PROOF THAT THIS CAN SEE IT: without the size said to the C library it steps, as those of 24 December
    did. Measured (WSL2, 14 cores, Python 3.13): its step came at about beat 1,700, the other's largest rise is the table of names doubling."""
    compileall.compile_dir(SRC, quiet=2)                     # a first start keeps 6 MiB of what it compiled
    listeners, rows = {}, {"mended": [], **({"as it was": []} if STEPS else {})}
    try:
        for kind in rows:
            name = kind.split()[0]
            own = tmp_path / name
            own.mkdir()
            (own / "config.json").write_text(json.dumps({"worker_auto_start": False, "proxy": "off"}))
            me = live_server["store"].add_participant(name, f"{name}-token").id
            SessionProfile(session_id="s_test", url=live_server["base"], name=name, host_name="alice", token=f"{name}-token",
                           home=str(own / "home"), participant_id=me, is_host=False).save(make_current=False)
            # NOTHING OF WHOEVER RUNS THE TESTS: a MALLOC_ variable of theirs would make both the same.
            env = {"PATH": "/usr/bin:/bin", "HOME": str(own), "LANG": "C.UTF-8", "PYTHONPATH": str(SRC), "COLLAB_HOME": str(own / "home"),
                   "COLLAB_CONFIG": str(own / "config.json"), "COLLAB_STATE_DIR": str(own / "state"), "COLLAB_PEERS_DIR": str(tmp_path / "peers"),
                   "COLLAB_NO_WORKER": "1", "COLLAB_NO_TUNNEL": "1"}
            with (own / "log").open("w") as log:
                listeners[kind] = subprocess.Popen([sys.executable, "-c", FAST, name, str(own / "beats"), "s_test"], env=env, cwd=own, stdout=log, stderr=log,
                                                   stdin=subprocess.DEVNULL, start_new_session=True)

        def beats(kind: str) -> int:
            try:
                return int((tmp_path / kind.split()[0] / "beats").read_text() or 0)
            except (OSError, ValueError):                    # not begun, or being written
                return 0
        until = time.monotonic() + 500
        while (least := min(beats(kind) for kind in rows)) < BEATS or (STEPS and least < FURTHEST and not _steps(rows["as it was"])):
            assert time.monotonic() < until, f"{least} beats in 500 s"
            time.sleep(3)
            for kind, one in listeners.items():
                log = (tmp_path / kind.split()[0] / "log").read_text(errors="replace")
                assert one.poll() is None, log[-2000:]
                if n := beats(kind):
                    rows[kind].append((n, *_holds(one.pid)))
        for kind in rows:
            at = json.loads(next((tmp_path / kind.split()[0] / "home").rglob("status.json")).read_text())
            assert at["state"] == "live", f"{kind}: it was not at its hub, and did not do what one does"
            loaded = set((tmp_path / kind.split()[0] / "beats.modules").read_text().split())
            assert "collab.client.daemon" in loaded and not loaded & NOT_LOADED, f"{kind}: {sorted(loaded & NOT_LOADED)}"
    finally:
        for one in listeners.values():
            one.terminate()
        for one in listeners.values():
            try:
                one.wait(20)
            except subprocess.TimeoutExpired:
                one.kill()
                one.wait()
    said = {kind: f"{of[-1][1] / MIB:.1f} MiB own, {of[-1][2] / MIB:.1f} whole after {of[-1][0]} beats; steps: {_steps(of) or 'none'}" for kind, of in rows.items()}
    print(f"\n{said}")
    assert not _steps(rows["mended"]), said
    assert max(whole for _, _, whole in rows["mended"]) <= MOST, said
    assert not STEPS or _steps(rows["as it was"]), (f"{said} – WITHOUT THE MEND IT DOES NOT STEP EITHER. If Python or `pathlib` no longer make the names, `give_large_blocks_back` "
                                       "has nothing left to do; if this test no longer drives the beats, it proves nothing of the other one.")
