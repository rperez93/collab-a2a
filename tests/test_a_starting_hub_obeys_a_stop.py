"""A hub that is told to stop while it starts ends, whatever its main thread was doing.

The stop was answered by raising `SystemExit` into it. That is mostly imports, some 150 between the moment its number is in hub.json and its serving, and there an
exception is dropped (the callback at the end of each import is called from C) or leaves the import machinery broken. 9 of 9,000 hubs stopped at random in the first third of a
second after that moment lived on, on record as stopped; three of them obeyed no second stop either (3.10.14, 2026-12-30; once in 4,000 on 2.5.1).

A real hub, held for a moment at the very place, and a signal from outside. By chance it takes thousands.
"""
from __future__ import annotations

import json
import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

from collab.client import exclusive
from collab.server.session import HubConfig, create_session

SRC = Path(__file__).resolve().parents[1] / "src"
pytestmark = pytest.mark.skipif(not hasattr(signal, "alarm"), reason="no such signals here")

#: Then the hub, as `python -m` runs it. After its number is in hub.json it says so at the place asked for and stays there for a moment.
HOLD = """
import os, runpy, signal, sys, time
kind, nth, record, session = sys.argv[1], int(sys.argv[2]), sys.argv[3], sys.argv[4]
seen = [0]
def here(frame, event, arg):
    code = frame.f_code
    if kind in ("callback", "callback after the start"):    # Python's own, at the end of each import
        if event != "call" or code.co_name != "cb" or "importlib._bootstrap" not in code.co_filename:
            return False
        if kind == "callback":
            return True
        stop = getattr(signal.getsignal(signal.SIGTERM), "__code__", None)      # the handler for a hub that serves, and uvicorn has not put its own in its place
        return stop is not None and "_graceful_stop" in (stop.co_name, *stop.co_names)
    if kind == "a thread's start":                          # begun, and not yet heard of: the starter waits
        return event == "call" and code.co_name == "wait" and frame.f_back.f_code.co_name == "start" and "threading" in frame.f_back.f_code.co_filename
    # The same one a moment later: it has the lock of all imports, and is not yet in the `try` that gives it back.
    return event == "c_return" and code.co_name == "cb" and arg.__name__ == "acquire_lock"
def look(frame, event, arg):
    if here(frame, event, arg) and (seen[0] or f'"pid": {os.getpid()},' in open(record).read()):
        seen[0] += 1
        if seen[0] == nth:
            os.write(1, b"HERE")
            itself(frame)
            until = time.perf_counter() + 0.2
            sys.setprofile(None)
            while time.perf_counter() < until:              # the stop comes now
                pass
def itself(frame):
    pass
sys.setprofile(look)
HANGS
sys.argv = ["hub_main", session]
runpy.run_module("collab.hub_main", run_name="__main__", alter_sys=True)
"""


@pytest.fixture
def hub(tmp_path, monkeypatch):
    monkeypatch.setenv("COLLAB_HOME", str(tmp_path / ".collab"))
    monkeypatch.setenv("COLLAB_PEERS_DIR", str(tmp_path / "peers"))
    monkeypatch.setenv("COLLAB_NO_TUNNEL", "1")
    from collab.server.tunnel import free_port
    cfg = create_session("alice", free_port())
    cfg.save()
    started = []

    def start(kind: str, nth: int = 1, hangs: str = ""):
        one = subprocess.Popen([sys.executable, "-c", HOLD.replace("HANGS\n", hangs), kind, str(nth), str(cfg.dir / "hub.json"), cfg.session_id], env={**os.environ, "PYTHONPATH": str(SRC)},
                               stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=True)
        started.append(one)
        return one
    start.cfg = cfg
    yield start
    for one in started:
        if one.poll() is None:
            one.kill()
        one.wait()
        one.stdout.close()


def _ended(one, cfg, within: float, why: str = "signal") -> int:
    began = time.monotonic()
    code = one.wait(within)
    print(f"ended with {code} after {time.monotonic() - began:.2f} s")
    now = HubConfig.load(cfg.session_id, cfg.home)
    assert now.stopped["why"] == why, "the listener brings back a hub without that word"
    assert exclusive.taken(cfg.dir, name=exclusive.HUB_LOCK_FILE) is not True
    with socket.socket() as port:
        port.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        port.bind(("127.0.0.1", now.port))
    return code


@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGINT], ids=["SIGTERM", "SIGINT"])
@pytest.mark.parametrize("kind, nth", [("callback", 1), ("callback", 20), ("callback", 120), ("callback with the lock", 1), ("callback with the lock", 60),
                                       ("callback after the start", 1), ("a thread's start", 1)])
def test_a_stop_ends_a_hub_that_starts_wherever_it_meets_it(hub, kind, nth, sig):
    """WITH THE LOCK is the hub that obeyed no second stop either: the lock of all imports stayed held, and a thread of the start waited for it for good. AFTER THE START:
    the handler for a hub that serves stands already, and uvicorn, which takes a stop itself from then on, has not come to it. A THREAD'S START ended before as well:
    one hub was found hanging there by chance, and how it came to it was not found."""
    one = hub(kind, nth)
    assert one.stdout.read(4) == b"HERE", "it never came to that place"
    one.send_signal(sig)
    assert _ended(one, hub.cfg, 5) == 0


@pytest.mark.parametrize("why", ["owner_gone", "handed_over"])
def test_a_hub_that_tells_itself_to_stop_before_it_serves_has_its_reason_on_record(hub, why):
    """Its threads run by then: the one that sees its agent gone, and the one that hears of another host. «signal» was on record for both."""
    one = hub("callback after the start", 1, hangs=f"""
import threading
def itself(frame):
    while frame.f_code.co_name != "main" or "handed_over" not in frame.f_locals:
        frame = frame.f_back
    known, tell = frame.f_globals, frame.f_locals["handed_over"]            # what the hub calls, for one of the two
    def gone():
        known["_STOP_WHY"] = "owner_gone"
        os.kill(os.getpid(), signal.SIGTERM)
    threading.Thread(target=tell if {why!r} == "handed_over" else gone).start()
""")
    assert one.stdout.read(4) == b"HERE", "it never came to that place"
    assert _ended(one, hub.cfg, 5, why) == 0


def test_a_hub_that_serves_goes_down_in_full(hub):
    """THE HARD END IS FOR THE START ALONE. A hub that serves ends its feeds and closes its store, so that no log of SQLite's is left beside it. It is told apart by uvicorn having had the
    stop (`stood_still.Server.handle_exit`): with a uvicorn that no longer calls that, this is what says so."""
    import httpx
    from this_version import OUR_HEADERS
    one, cfg = hub("nowhere"), hub.cfg
    until = time.monotonic() + 30
    with httpx.Client(headers={**OUR_HEADERS, "Authorization": f"Bearer {cfg.host_token}"}, timeout=5) as client:
        while True:
            base = f"http://127.0.0.1:{HubConfig.load(cfg.session_id, cfg.home).port}/ext/collab/v1"
            try:
                if client.get(f"{base}/health").status_code == 200:
                    break
            except httpx.TransportError:
                pass
            assert time.monotonic() < until and one.poll() is None, "it never served"
            time.sleep(0.05)
        with client.stream("GET", f"{base}/events", headers={"Accept": "text/event-stream"}) as feed:
            assert feed.status_code == 200
            assert (cfg.dir / "hub.db-wal").exists(), "or its absence below says nothing"
            one.send_signal(signal.SIGTERM)
            assert _ended(one, cfg, 10) == 0
    assert not (cfg.dir / "hub.db-wal").exists(), "the store was not closed"


@pytest.mark.parametrize("what, recorded, alarm", [("_record_stop", False, ""), ("_end_what_was_started", True, ""), ("end_logging", True, ""),
                                                  ("_record_stop", False, "put(signal.SIGALRM, signal.SIG_IGN)"),
                                                  ("_record_stop", False, "signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGALRM})")],
                         ids=["the record", "the tunnel's end", "the last lines", "the alarm ignored before", "the alarm blocked before"])
def test_the_kernel_ends_a_hub_whose_own_way_out_hangs(hub, what, recorded, alarm):
    """The code that was interrupted may hold a lock that the way out waits for. An alarm at its default action needs no Python, WHATEVER WAS DONE WITH IT BEFORE, by a library
    or by whoever started the hub (a child inherits both). And a second stop does not shorten the time that the way out has, nor lengthen it.

    With the seconds made short: it is the same alarm, and three times eight would go by at each run."""
    from collab import cli, hub_main
    assert hub_main.STOP_WITHIN > hub_main._CHILD_GRACE + 2 and hub_main.STOP_WITHIN + hub_main.FLUSH_WITHIN < cli.CUTOVER_WAIT, "the tunnel and the record have their time in it"
    assert hub_main.FLUSH_WITHIN > 0.5 + 2, "and the last lines theirs: half a second for the diagnostics, 2 for the log (`end_logging`)"
    one = hub("callback", 5, hangs=f"""
import threading
def hang(*args, **more):
    os.write(1, b"HANG")
    lock = threading.Lock()
    lock.acquire(), lock.acquire()
put = signal.signal
def signal_and_hang(sig, handler):                          # the handler knows the module that runs, which has no other name
    if "_stopped_while_starting" in getattr(handler, "__globals__", ()):
        handler.__globals__.update(STOP_WITHIN=2, FLUSH_WITHIN=1, {what}=hang)
    return put(sig, handler)
signal.signal = signal_and_hang
""" + alarm + """
""")
    assert one.stdout.read(4) == b"HERE"
    began = time.monotonic()
    one.send_signal(signal.SIGTERM)
    assert one.stdout.read(4) == b"HANG"
    time.sleep(0.5)
    one.send_signal(signal.SIGTERM)
    assert one.wait(10) == -signal.SIGALRM
    assert time.monotonic() - began < 5
    record = json.loads((hub.cfg.dir / "hub.json").read_text())
    assert bool(record.get("stopped")) == recorded and record["session_id"] == hub.cfg.session_id, "whole, or not at all"
