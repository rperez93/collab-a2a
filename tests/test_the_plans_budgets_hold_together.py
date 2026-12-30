"""The resource budgets of the plan (section 4.13), measured on one running session.

ONE SESSION, EIGHT PARTICIPANTS: a real hub, eight real daemons, the station
and the dashboard a person opens, all this worktree's code, in directories of
the test's own. The participants are stubs in the one way that matters here: no
agent CLI runs behind any of them, no conversation worker starts, and no model
is called. The plan asks for Collab's cost apart from the agents', and that is
what is left. Loopback only, no tunnel.

Each test holds ONE of the plan's bounds, with the figure measured here in its
docstring (WSL2, 14 cores, Python 3.13, 2026-12-21): two runs with other suites
on the machine (load average 6-7), then one «loaded», with 28 busy loops beside
it (37). CPU is read in clock ticks from /proc over one idle window shared by
all of them. It is the processes' own, and still costs up to half as much again
where every core is taken twice over, so there – a load average above the
number of cores – the CPU bounds are doubled (`allowed`), and a slower Python or
processor has as much more as it takes for the same work (`slower`). The last section names every budget of the plan that
is held in another file, that differs from what was built, or that nothing
measures – and why.
"""
from __future__ import annotations

import ast
import compileall
import concurrent.futures
import contextlib
import fcntl
import functools
import json
import os
import pty
import random
import select
import shutil
import socket
import sqlite3
import statistics
import struct
import subprocess
import sys
import termios
import threading
import time
from pathlib import Path

import pytest

from stand_in import hang_up
from test_a_deleted_summary_is_rebuilt_the_same import story, team  # noqa: F401 – fixtures
from test_an_agent_that_starts_collab_appears_once import SRC, World

pytestmark = pytest.mark.skipif(not Path("/proc/self/stat").exists() or not shutil.which("git"),
                                reason="reads /proc, and a session needs git")

PARTICIPANTS = 8
#: Long enough for five of the daemons' nine-second roster reads and four of
#: the dashboard's ten-second polls; one tick of 10 ms is 0.02% of a core.
IDLE_SECONDS = 45.0
TICK = os.sysconf("SC_CLK_TCK")
MIB = 1024 * 1024


def _ticks(pid: int) -> int:
    """User and system time, with that of children already waited for: the git
    a daemon forks is the daemon's cost."""
    return sum(int(x) for x in Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[11:15])


def _rss(pid: int) -> int:
    return next(int(line.split()[1]) * 1024 for line in Path(f"/proc/{pid}/status").read_text().splitlines()
                if line.startswith("VmRSS"))


#: Processor time of `_fixed_work` where these bounds were measured: here, on Python 3.13.18, at rest.
FIXED_WORK_S = 0.0120


def _fixed_work() -> None:
    """What collab does most of the time, always as much of it: records to JSON and back, lines put together, sorted and measured."""
    row = {"id": "p_1", "name": "claude-1", "stats": {"q": [1.5, 2.25, None], "w": {"a": "é", "b": True}}, "text": "x" * 60}
    for _ in range(60):
        said = json.dumps([{**row, "k": k} for k in range(40)])
        lines = [f"{r['name']:<12} {r['k']:>4} · {r['text'][:20]}" for r in json.loads(said)]
        sum(len(" ".join(line.split())) for line in sorted(lines, key=lambda line: (line[5], line)))
        sum(1 for char in said[:3000] if char.isalnum())


@functools.lru_cache(maxsize=1)
def slower() -> float:
    """How many times as long this Python on this processor takes for the same work: 1 where it is as quick or quicker, never over 2.

    A SHARE OF A CORE IS WORK BY THE SPEED OF THE CORE, and the bounds knew only how many wanted it. Python 3.10 takes 1.25 to 1.3 times as
    long as 3.13 here. On GitHub's machine two bounds were passed on 3.10 alone, by 3 % and by 1 %, with nothing wrong in collab."""
    took = []
    for _ in range(7):
        began = time.process_time()
        _fixed_work()
        took.append(time.process_time() - began)
    return min(max(min(took) / FIXED_WORK_S, 1.0), 2.0)


def allowed(bound: float, run) -> float:
    """The plan's CPU bound for the speed of this machine (`slower`), or twice it on one with more to run than cores.

    The same idle dashboard read 0.67-0.69% on a busy machine and 1.04% on an
    oversubscribed one. Doubled and not skipped: a process that spins is a
    hundred times over, and is still caught."""
    return bound * max(slower(), 2 if run.load > (os.cpu_count() or 1) else 1)


def test_a_bound_knows_the_speed_of_the_machine_and_gives_no_more_than_twice_itself(monkeypatch):
    """By the clock of the process alone, so that others who want the core do not count as slowness."""
    from types import SimpleNamespace
    here = sys.modules[__name__]
    for each, times in ((0.006, 1.0), (0.012, 1.0), (0.0156, 1.3), (0.6, 2.0)):
        at = iter(n * each for n in range(100))
        monkeypatch.setattr(here.time, "process_time", lambda: next(at))
        slower.cache_clear()
        assert slower() == pytest.approx(times), each
        assert allowed(0.010, SimpleNamespace(load=0.1)) == pytest.approx(0.010 * times)
        assert allowed(0.010, SimpleNamespace(load=10_000.0)) == pytest.approx(0.020), "and not one on top of the other"
    monkeypatch.undo()
    slower.cache_clear()


def p95(values: list[float]) -> float:
    return sorted(values)[max(0, -(-len(values) * 95 // 100) - 1)]


class Relay:
    """A loopback relay in front of the hub for ONE participant: what crosses it is
    that participant's traffic, both ways, HTTP and event stream together."""

    def __init__(self, port: int) -> None:
        self.port, self.bytes, self.lock = port, 0, threading.Lock()
        self.server = socket.create_server(("127.0.0.1", 0))
        self.url = f"http://127.0.0.1:{self.server.getsockname()[1]}"
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self) -> None:
        while True:
            try:
                near, _ = self.server.accept()
                far = socket.create_connection(("127.0.0.1", self.port), timeout=5)
                far.settimeout(None)
            except OSError:
                if self.server.fileno() < 0:
                    return
                continue
            for a, b in ((near, far), (far, near)):
                threading.Thread(target=self._pump, args=(a, b), daemon=True).start()

    def _pump(self, a: socket.socket, b: socket.socket) -> None:
        try:
            while data := a.recv(65536):
                with self.lock:
                    self.bytes += len(data)
                b.sendall(data)
        except OSError:
            pass
        for end in (a, b):
            try:
                end.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            end.close()


#: NOT THE COMMAND ITSELF, which asks its plan first and would start agents here. What that plan loads is not in it: at most 1.4 MiB more (2026-12-28), and there are nine to spare.
VIEWER = """
import sys
import collab.cli                                  # what a person's `collab` has loaded by then
from collab.config import SessionProfile
from collab.launch_cli import open_dashboard
sys.exit(open_dashboard(SessionProfile.load(sys.argv[1])))
"""


class Viewer:
    """The dashboard on a 120×40 terminal of its own, with its output read as it comes."""

    def __init__(self, world: World, home: Path, session: str) -> None:
        self.fd, theirs = pty.openpty()
        fcntl.ioctl(theirs, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 120, 0, 0))
        self.proc = subprocess.Popen([sys.executable, "-c", VIEWER, session], cwd=world.repo, start_new_session=True,
                                     env={**world.env, "COLLAB_HOME": str(home)},
                                     stdin=theirs, stdout=theirs, stderr=theirs,
                                     # ITS OWN TERMINAL, as a person's is: then the kernel sends a hangup when the other end closes. Without
                                     # that a run of this file that was cut off left its dashboard at a full core for 52 minutes (2026-12-25).
                                     preexec_fn=lambda: fcntl.ioctl(0, termios.TIOCSCTTY, 0))
        os.close(theirs)
        self.seen: list[tuple[float, bytes]] = []
        self.alive = True
        self.thread = threading.Thread(target=self._read, daemon=True)
        self.thread.start()

    def _read(self) -> None:
        while self.alive:
            if select.select([self.fd], [], [], 0.2)[0]:
                try:
                    data = os.read(self.fd, 65536)
                except OSError:
                    return
                self.seen.append((time.monotonic(), data))

    def wait(self, text: bytes, start: int, seconds: float) -> float | None:
        """When `text` had been drawn, counting output from chunk `start` on."""
        until = time.monotonic() + seconds
        while time.monotonic() < until:
            drawn = b""
            for at, data in self.seen[start:]:
                drawn += data
                if text in drawn:
                    return at
            time.sleep(0.001)
        return None

    def close(self) -> None:
        if self.proc.poll() is None:
            os.write(self.fd, b"q")
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(timeout=10)
        self.alive = False
        self.thread.join(timeout=2)
        os.close(self.fd)


class Running:
    """The session, and what one idle window of it cost."""


@pytest.fixture(scope="module")
def session8(tmp_path_factory):
    # COMPILED FIRST. In a fresh checkout the first process to start compiles all
    # it imports, and keeps 6 MiB of that: the host's daemon, 57.6 against 51.7,
    # over its bound on every first run of a clean tree and on no second one.
    compileall.compile_dir(SRC, quiet=2)
    world = World(tmp_path_factory.mktemp("budgets"))
    world.configure([])                             # no team, and no conversation worker
    world.guard_programs()
    # No TLS entrance for this hub: every guest is told of it at join and moves to
    # it, past the relay that meters one of them. The hub does without when
    # `openssl` cannot make it a certificate.
    (world.bin / "openssl").write_text("#!/bin/sh\nexit 1\n")
    (world.bin / "openssl").chmod(0o755)
    run, viewer, relay = Running(), None, None
    homes = [world.root / "homes" / f"p{n}" for n in range(PARTICIPANTS)]
    env = pytest.MonkeyPatch()
    try:
        hosted = world.collab("host", "--name", "p0", home=homes[0])
        assert hosted.returncode == 0, hosted.stderr
        link = next(w for w in world.collab("url", home=homes[0]).stdout.split() if w.startswith("http"))
        base, invite = link.split("#", 1)
        relay = Relay(int(base.rsplit(":", 1)[1].strip("/")))

        def join(n: int) -> subprocess.CompletedProcess:
            if n < PARTICIPANTS - 1:
                return world.collab("join", f"{base}#{invite}", "--name", f"p{n}", home=homes[n])
            # The metered guest has a peers directory of its own, as one on another
            # machine would: from the shared one it finds the hub's direct address
            # and leaves the relay.
            return subprocess.run(
                [str(world.bin / "collab"), "join", f"{relay.url}#{invite}", "--name", f"p{n}"],
                env={**world.env, "COLLAB_HOME": str(homes[n]), "COLLAB_PEERS_DIR": str(world.root / "far-peers")},
                cwd=world.repo, capture_output=True, text=True, timeout=120, stdin=subprocess.DEVNULL)
        with concurrent.futures.ThreadPoolExecutor(PARTICIPANTS) as pool:
            for done in pool.map(join, range(1, PARTICIPANTS)):
                assert done.returncode == 0, done.stderr
        (hub,), daemons = world.running("hub_main"), world.running("daemon_main")
        assert len(daemons) == PARTICIPANTS, world.processes()
        run.session = next((homes[0] / "sessions").glob("s_*")).name
        ensured = subprocess.run(
            [sys.executable, "-c", "import sys; from collab.client.station_ipc import StationClient as S;"
             " print(S.ensure(sys.argv[1]).status()['pid'])", run.session],
            env=world.env, capture_output=True, text=True, timeout=60)
        assert ensured.returncode == 0, ensured.stderr
        viewer = Viewer(world, homes[0], run.session)
        assert viewer.wait(b"NEEDS YOU", 0, 30), viewer.seen[-3:]
        world.wait(lambda: sum(bool(p.get("connected")) for p in world.roster(homes[0])) == PARTICIPANTS,
                   "eight connected participants", 30)
        hosts = [p for p in daemons if f"COLLAB_HOME={homes[0]}".encode()
                 in Path(f"/proc/{p}/environ").read_bytes().split(b"\0")]
        assert len(hosts) == 1, hosts
        run.pids = {"hub": [hub], "daemon": hosts + sorted(set(daemons) - set(hosts)), "station": [int(ensured.stdout)],
                    "viewer": [viewer.proc.pid]}
        time.sleep(5)                               # past start-up and the first reads of everything
        everyone = [pid for pids in run.pids.values() for pid in pids]
        before, crossed, began = {p: _ticks(p) for p in everyone}, relay.bytes, time.monotonic()
        time.sleep(IDLE_SECONDS)
        run.seconds = time.monotonic() - began
        run.cpu = {k: [(_ticks(p) - before[p]) / TICK / run.seconds for p in v] for k, v in run.pids.items()}
        run.load = os.getloadavg()[0]
        run.crossed = relay.bytes - crossed
        run.rss = {k: [_rss(p) for p in v] for k, v in run.pids.items()}
        run.world, run.homes, run.viewer, run.relay = world, homes, viewer, relay
        for name in ("COLLAB_CONFIG", "COLLAB_STATE_DIR", "COLLAB_PEERS_DIR", "XDG_RUNTIME_DIR", "COLLAB_NO_TUNNEL"):
            env.setenv(name, world.env[name])
        print(f"\nidle for {run.seconds:.0f} s, load average {run.load:.1f}:")
        for kind, pids in run.pids.items():
            print(f"  {kind}: CPU " + " ".join(f"{c:.2%}" for c in run.cpu[kind])
                  + " · RSS MiB " + " ".join(f"{r / MIB:.1f}" for r in run.rss[kind]))
        print(f"  one participant's traffic: {run.crossed / run.seconds * 60 / 1024:.0f} KiB a minute")
        yield run
    finally:
        env.undo()
        if viewer is not None:
            viewer.close()
        # The guests by their own command: `kill --all` ends what a home hosts.
        for home in homes:
            for found in (home / "sessions").glob("s_*"):
                world.collab("daemon", "stop", "--session", found.name, home=home)
                subprocess.run([sys.executable, "-c", "import sys; from collab.client.station_ipc import"
                                " StationClient as S; S.connect(sys.argv[1]).stop()", found.name],
                               env=world.env, capture_output=True, timeout=30)
        world.collab("kill", "--all", home=homes[0])
        if relay is not None:
            hang_up(relay.server)
        left = world.teardown()
        assert not left, f"processes outlived the test: {left}"


# --- one idle session of eight -----------------------------------------------------------------

def test_the_idle_dashboard_takes_at_most_one_percent_of_a_core(session8):
    """Plan: at most 1.0%, idle. The viewer a person opens, its one-second
    refresh and its polls included. Measured: 0.36-0.47% (2026-12-24, load 4-7); 0.67-0.69% and loaded 1.04% while each paint
    read the settings a dozen times (test_a_paint_reads_the_settings_once)."""
    assert session8.cpu["viewer"][0] <= allowed(0.010, session8), session8.cpu


def test_the_dashboard_holds_at_most_45_mib(session8):
    """Plan: at most 45 MiB resident. Measured: 35.3 MiB, loaded 35.1. It was
    46.1 on this suite's first run, and growing: each poll built a TLS context
    (test_the_dashboard_reads_without_httpx)."""
    assert session8.rss["viewer"][0] <= 45 * MIB, session8.rss["viewer"][0] / MIB


def test_each_guests_daemon_holds_at_most_60_mb(session8):
    """Plan: at most 60 MB WITH the review loop, which every daemon here runs, at
    its default interval. Measured, a minute old: 53.1-53.4 MB; 55.8-57.5 before
    its clients shared one set of CA roots, and without the loop."""
    assert max(session8.rss["daemon"][1:]) <= 60_000_000, [r / 1e6 for r in session8.rss["daemon"]]


def test_the_hosts_own_daemon_holds_at_most_60_mb(session8):
    """The same bound, for the daemon that keeps the hub. Measured: 53.0 MB, as a
    guest's. It was over,
    60.5-61.2 MB: every client it made loaded the public CA roots again
    (test_a_client_does_not_load_the_ca_roots_again), and a host makes more."""
    assert session8.rss["daemon"][0] <= 60_000_000, session8.rss["daemon"][0] / 1e6


def test_each_idle_daemon_takes_under_one_percent_of_a_core(session8):
    """Plan: under 1% per idle daemon at eight participants. Measured: 0.60-0.76%,
    loaded 0.76-0.84%."""
    assert max(session8.cpu["daemon"]) < allowed(0.010, session8), session8.cpu["daemon"]


def test_the_station_takes_under_a_fifth_of_a_percent_and_40_mb(session8):
    """Plan: under 0.2% of a core and 40 MB. Measured: 0.00-0.04% and
    28.9-29.2 MB, loaded the same."""
    assert session8.cpu["station"][0] < allowed(0.002, session8), session8.cpu["station"]
    assert session8.rss["station"][0] < 40_000_000, session8.rss["station"][0] / 1e6


def test_all_of_collab_idles_under_ten_percent_of_a_core(session8):
    """Plan: under 10% combined on one machine: hub, eight daemons, station and
    one dashboard. Measured: 7.1-7.7%, loaded 9.0%."""
    total = sum(sum(v) for v in session8.cpu.values())
    assert total < allowed(0.10, session8), session8.cpu


def test_all_of_collab_holds_under_650_mib(session8):
    """Plan: under 650 MiB combined resident. Pages the processes share are
    counted in each of them, so the true figure is lower. Measured: 577-580 MiB,
    loaded 587."""
    total = sum(sum(v) for v in session8.rss.values())
    assert total < 650 * MIB, {k: [r // MIB for r in v] for k, v in session8.rss.items()}


def test_an_idle_participant_moves_under_a_mebibyte_a_minute(session8):
    """Plan: under 1 MiB a minute of idle control traffic per participant, the
    initial sync excluded. Both directions of one guest that reaches the hub
    through a counting relay and nothing else, without TLS. Measured: 43 KiB a minute,
    loaded 51."""
    from collab.config import SessionProfile
    guest = SessionProfile.load_from(next((session8.homes[-1] / "sessions").glob("s_*")))
    assert guest.url.rstrip("/") == session8.relay.url, "the guest left the relay: nothing was measured"
    assert session8.crossed > 0
    assert session8.crossed / session8.seconds * 60 < MIB, session8.crossed


# --- the same session, asked something ---------------------------------------------------------

def test_a_key_is_redrawn_within_100_ms_at_p95(session8):
    """Plan: key to redraw under 100 ms at p95. Sixty focus keys at random
    moments, timed from the write to the terminal until the marker has been
    drawn at the new panel. Measured: 1.9 ms (2026-12-24); 3.5-4.7, loaded 12.5, before a paint read the settings once."""
    viewer, took = session8.viewer, []
    rng = random.Random(8)
    for n in range(60):
        time.sleep(rng.uniform(0.02, 0.30))         # not in step with the 250 ms loop
        start, began = len(viewer.seen), time.monotonic()
        os.write(viewer.fd, b"21"[n % 2:n % 2 + 1])     # it opens on 1, the team
        drawn = viewer.wait("▶".encode(), start, 5)
        assert drawn is not None, f"key {n} moved nothing"
        took.append(drawn - began)
    print(f"\nkey to redraw: p50 {statistics.median(took) * 1e3:.1f} ms, p95 {p95(took) * 1e3:.1f} ms, "
          f"max {max(took) * 1e3:.1f} ms")
    assert p95(took) < 0.100, sorted(took)[-6:]


def test_a_submission_is_recorded_by_the_hub_within_a_second_at_p95(session8):
    """Plan: p95 under 1 s from local submission to the hub's durable
    acknowledgement. Six private requests from each of eight participants, all
    eight at once: outbox write, session check, POST, the hub's commit and its
    answer. Measured: 222-243 ms, loaded 519 ms.

    DURABLE MEANS THE DISK HAS IT, so the bound is the plan's only while the disk
    answers. A 4 KiB write and fsync beside the session is timed throughout, and
    four of the slowest are allowed on top: one submission is several commits
    here and at the hub, which takes the eight in turn. On a quiet disk that is
    1.0-1.2 s; of 30 runs, the two that took 3.6 and 4.7 s were those where that
    one fsync took 3.3 and 2.7 (2026-12-21, other suites on the machine)."""
    from collab.client import intake
    from collab.config import SessionProfile
    profiles = [SessionProfile.load_from(next((home / "sessions").glob("s_*"))) for home in session8.homes]

    def ask(profile) -> list[float]:
        spent = []
        for n in range(6):
            began = time.monotonic()
            answer = intake.create(profile, f"budget request {n} of {profile.name}")
            spent.append(time.monotonic() - began)
            assert answer["result"] == "received", answer
        return spent
    done, syncs = threading.Event(), []

    def disk() -> None:
        while not done.is_set():
            began = time.monotonic()
            with open(session8.world.root / "fsync.probe", "wb") as fh:
                fh.write(b"x" * 4096)
                fh.flush()
                os.fsync(fh.fileno())
            syncs.append(time.monotonic() - began)
            time.sleep(0.02)
    probe = threading.Thread(target=disk, daemon=True)
    probe.start()
    try:
        with concurrent.futures.ThreadPoolExecutor(PARTICIPANTS) as pool:
            took = [t for spent in pool.map(ask, profiles) for t in spent]
    finally:
        done.set()
        probe.join(60)
    assert len(took) == 48
    print(f"\nsubmission to ack: p50 {statistics.median(took) * 1e3:.0f} ms, p95 {p95(took) * 1e3:.0f} ms, "
          f"slowest fsync {max(syncs) * 1e3:.0f} ms")
    assert p95(took) < 1.0 + 4 * max(syncs), (sorted(took)[-6:], max(syncs))


# --- an hour and a long record, without waiting for them ---------------------------------------

HOUR = """
import gc, sys, time
from collab.config import SessionProfile
from collab.client import dashboard, tui
rss = lambda: next(int(l.split()[1]) for l in open('/proc/self/status') if l.startswith('VmRSS')) / 1024
model = tui.Model(SessionProfile.load(sys.argv[1]))
model.load_start()
viewer, start = tui.Tui(model, view='dashboard'), time.time()
def second(n):
    model.refresh_side()
    if n % 9 == 0:                                 # the daemon rewrites the roster every nine seconds
        model.snapshot = dict(model.snapshot, fetched_at=start + n)
    if n % 10 == 0:                                # and the viewer polls every ten
        dash = viewer.dash
        dash.station_at = dash.intakes_at = dash.goals_at = float('-inf')
    if n % 60 == 0:                                # who keeps a copy of the session, once a minute
        viewer.dash.standing_at = float('-inf')
    for quarter in range(4):
        dashboard.frame(viewer, 120, 40, now=start + n + quarter / 4)
    until = time.monotonic() + 10
    while (viewer.dash.station_busy or viewer.dash.intakes_busy or viewer.dash.goals_busy or viewer.dash.standing_busy) and time.monotonic() < until:
        time.sleep(.001)
for n in range(600):
    second(n)
gc.collect(); before, held = rss(), sys.getallocatedblocks()
for n in range(600, 4200):
    second(n)
assert viewer.dash.standing['asked']
gc.collect(); print(before, rss(), sys.getallocatedblocks() - held)
"""


def test_an_hour_of_the_dashboards_work_grows_it_by_under_a_mebibyte(session8):
    """Plan: growth under 1 MiB an hour. AN HOUR OF WORK, NOT AN HOUR: 14,400
    frames, 3,600 refreshes, 400 changed rosters and 360 rounds of the three
    polls, 60 of the one about the standby, against the live session, after ten minutes' worth to settle. What
    grows with time alone, or with the terminal, is not in it; nor is the level, for which the viewer above is weighed: this
    begins by a script of its own, since nobody can press an hour into a real one. Measured: 0.0-0.1 MiB;
    17.4 before the polls stopped building TLS contexts.

    ONE ARENA IS NOT GROWTH. Python takes memory from the system 1 MiB at a time, and where in the hour the last one is
    full moves with every line of code that is loaded: one step of 0.95 and then nothing for two hours (2026-12-22) was
    1.07 in all, and failed. So one is allowed, and what Python holds is counted beside it, which has no such steps:
    930 blocks in the hour. What is taken outside Python, as those contexts were, is still in the first figure."""
    done = subprocess.run([sys.executable, "-c", HOUR, session8.session], cwd=session8.world.repo,
                          env={**session8.world.env, "COLLAB_HOME": str(session8.homes[0])},
                          capture_output=True, text=True, timeout=150)
    assert done.returncode == 0, done.stderr
    before, after, blocks = (float(x) for x in done.stdout.split())
    print(f"\nan hour's work: {before:.1f} -> {after:.1f} MiB, {blocks:.0f} blocks more")
    assert after - before < 1.0 + 1.0 and blocks < 3000, (before, after, blocks)


ASKS = """
import gc, sys, threading, time
from types import SimpleNamespace
from collab.client import ask_record, dashboard, light_http, tui
def status(name): return next(int(l.split()[1]) for l in open('/proc/self/status') if l.startswith(name)) / 1024
base, home = sys.argv[1:3]
profile = SimpleNamespace(url=base, token='budget-token', session_id='s_test', name='ann', participant_id='', dir=home)
light_http.get_json(profile, '/ext/collab/v1/rooms', maximum=65536)       # as its polls have, long since
dash = dashboard.State()
viewer = SimpleNamespace(dash=dash, model=SimpleNamespace(profile=profile))
def ask(text):
    assert ask_record.ask(viewer, text) == '', dash.notice
    while dash.asking: time.sleep(.005)
    return ask_record.render(dash.asked, 0, 118, 34)
gc.collect(); before = status('VmRSS')
began = time.process_time(); rows = ask('what is unfinished?'); took = time.process_time() - began
gc.collect(); shown = status('VmRSS'); most = status('VmHWM')
kept = len(dash.asked['lines']), any('stopped reading' in n for n in dash.asked['notes'])
for _ in range(9): ask('what is unfinished?')
ask_record.handle(dash, 27); gc.collect()
print(before, most, shown, status('VmRSS'), took, kept[0], int(kept[1]), int('httpx' in sys.modules))
"""


def test_a_question_to_the_record_fits_in_what_the_dashboard_may_hold(live_server, monkeypatch, tmp_path):
    """The dashboard has 45 MiB, and weighs some 35.3: a question may take what is left. It
    reads ten pages of a record longer than that, the most it ever reads, and picks from
    them. Measured in a bare process, 2026-12-22: from 29.1 MiB to 34.7 while it is shown
    and 35.3 when ten have been asked and closed – kept by the allocator, not growing:
    36.2 after ten, thirty and sixty in one run."""
    from collab import orchestration_schema as schema
    from collab.client.hub_client import HubClient
    from collab.server import memory, policy
    monkeypatch.setattr(policy, "INTAKE_REQUIRED_FOR_COMMITTED_GOALS", False)
    store = live_server["store"]
    store.set_policy("shared", set_by="test")
    store.add_participant("budget", "budget-token", meta={"orchestration": 1})
    with HubClient(live_server["base"], "budget-token") as hub:
        hub.submit_op({"op_id": schema.new_op_id(), "kind": "goal.set", "session": "s_test",
                       "body": {"objective": "an objective of a usual length " * 4}})
    memory.catch_up(store)
    with store._lock:
        db = store._db
        columns = [r[1] for r in db.execute("PRAGMA table_info(events)") if r[1] != "seq"]
        source = db.execute(f"SELECT {','.join(columns)} FROM events WHERE seq IN (SELECT seq FROM timeline)").fetchall()
        top = db.execute("SELECT MAX(seq) FROM events").fetchone()[0]
        db.executemany(f"INSERT INTO events (seq,{','.join(columns)}) VALUES ({','.join('?' * (len(columns) + 1))})",
                       [(top + 1 + n, *source[n % len(source)]) for n in range(8_000)])
        db.commit()
    memory.catch_up(store)
    done = subprocess.run([sys.executable, "-c", ASKS, live_server["base"], str(tmp_path)], capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr
    before, most, shown, after, took, lines, stopped, httpx = (float(x) for x in done.stdout.split())
    print(f"\na question: {before:.1f} MiB before, {most:.1f} at most, {shown:.1f} while it is shown, {after:.1f} after ten; "
          f"{took:.2f} s CPU, {lines:.0f} lines kept")
    assert stopped and lines > 50 and not httpx, "not the longest there is: the case tests less"
    assert max(most, after) - before < 45 - 35.3, (before, most, shown, after)


def test_a_timeline_row_costs_about_300_bytes(client, session, team, story, tmp_path):  # noqa: F811
    """Plan: a timeline of about 300 B a row. The decisions of one real story
    (goals set, revised and disputed, a handoff, a pause), repeated to 20,000
    events and built by the hub's own builder; the cost is the file with the
    timeline less the file without it, index included. «About» is held at a
    quarter over. Measured: 143 B."""
    from collab.server import memory
    store = session["store"]
    memory.catch_up(store)                          # takes the store's lock itself
    with store._lock:
        db = store._db
        columns = [r[1] for r in db.execute("PRAGMA table_info(events)") if r[1] != "seq"]
        source = db.execute(f"SELECT {','.join(columns)} FROM events WHERE seq IN (SELECT seq FROM timeline)").fetchall()
        top = db.execute("SELECT MAX(seq) FROM events").fetchone()[0]
        assert len(source) >= 5, "the story made too few decisions to be typical"
        db.executemany(f"INSERT INTO events (seq,{','.join(columns)}) VALUES ({','.join('?' * (len(columns) + 1))})",
                       [(top + 1 + n, *source[n % len(source)]) for n in range(20_000)])
        db.commit()
    memory.catch_up(store)
    sizes = []
    with store._lock:
        rows = store._db.execute("SELECT COUNT(*) FROM timeline").fetchone()[0]
        store._db.execute("VACUUM INTO ?", (str(tmp_path / "with.db"),))
    copy = sqlite3.connect(tmp_path / "with.db")
    sizes.append((tmp_path / "with.db").stat().st_size)
    copy.execute("DROP TABLE timeline")
    copy.commit()
    copy.execute("VACUUM INTO ?", (str(tmp_path / "without.db"),))
    copy.close()
    sizes.append((tmp_path / "without.db").stat().st_size)
    per_row = (sizes[0] - sizes[1]) / rows
    print(f"\ntimeline: {rows} rows, {per_row:.0f} B a row")
    assert rows > 20_000 and per_row < 375, per_row


# --- the dashboard otherwise than as it opens ---------------------------------------------------
#
# AFTER ALL THAT ASKS THE FIRST VIEWER: a layout is one setting for every dashboard of the machine, and takes its focus along.

def _wakes(pid: int) -> int:
    """How often its threads have waited and been woken."""
    return sum(int(line.split()[1]) for task in Path(f"/proc/{pid}/task").glob("*/status") for line in task.read_text().splitlines()
               if line.startswith("voluntary_ctxt_switches"))


class Window:
    """What one process cost over some seconds, those it waited for included."""

    def __init__(self, pid: int, seconds: float) -> None:
        before, wakes, began = _ticks(pid), _wakes(pid), time.monotonic()
        time.sleep(seconds)
        self.seconds = time.monotonic() - began
        self.cpu = (_ticks(pid) - before) / TICK / self.seconds
        self.wakes = (_wakes(pid) - wakes) / self.seconds
        self.load, self.mib = os.getloadavg()[0], _rss(pid) / MIB

    def __str__(self) -> str:
        return f"CPU {self.cpu:.2%} of a core, {self.wakes:.0f} wakes a second, {self.mib:.1f} MiB, over {self.seconds:.0f} s at load {self.load:.1f}"


@pytest.fixture
def arranged(session8):
    """`arranged(layout)`: the dashboard's layout for whatever opens next; put back at the end."""
    path = Path(session8.world.env["COLLAB_CONFIG"])
    kept = path.read_text()

    def arrange(layout: dict, **more) -> None:
        path.write_text(json.dumps({**json.loads(kept), "dashboard_layout": layout, **more}))
    yield arrange
    path.write_text(kept)


def test_a_scene_at_two_frames_a_second_keeps_the_dashboard_under_one_percent(session8, arranged):
    """Plan: at most 1.0% WITH scenes at two frames a second. The team map beside everything the dashboard opens with, and
    messages in the room for it to move. Measured, 2026-12-24, three runs at load 4-6: 0.53-0.60%, and 0.40-0.50% with the scene standing still. It was
    1.43%, over the plan: every panel was laid out again with each step, and the settings read a dozen times a paint."""
    layout = {"default": {"split": "rows", "sizes": [30, 70], "children": [{"panel": "scene"}, {
        "split": "columns", "sizes": [34, 66], "children": [
            {"split": "rows", "sizes": [50, 25, 25], "children": [{"panel": "team"}, {"panel": "since_you_left"}, {"panel": "health"}]},
            {"split": "rows", "sizes": [45, 55], "children": [{"panel": "tasks"}, {"panel": "conversation"}]}]}]},
        "hidden": ["timeline", "goal"], "pinned": ["needs_you"]}
    arranged(layout)
    for n in range(1, 5):
        assert session8.world.collab("send", f"zq {n} is moving", home=session8.homes[n]).returncode == 0
    viewer = Viewer(session8.world, session8.homes[0], session8.session)
    try:
        assert viewer.wait(b"SCENE", 0, 30) and viewer.wait(b"zq 4 is moving", 0, 30), viewer.seen[-3:]
        time.sleep(5)
        chunks = len(viewer.seen)
        found = Window(viewer.proc.pid, 30)
        drawn = len({round(at * 4) for at, _ in viewer.seen[chunks:]}) / found.seconds
        arranged(layout, watch_reduced_motion=True)
        time.sleep(3)
        still = Window(viewer.proc.pid, 20)
    finally:
        viewer.close()
    print(f"\na scene: {found}; drawn {drawn:.1f} times a second\n  standing still: {still}")
    assert drawn > 1.5, "the scene stood still, and nothing was measured"
    assert found.cpu <= allowed(0.010, found)


@pytest.mark.skipif(not shutil.which("tmux"), reason="needs tmux")
def test_a_dashboard_that_nobody_is_attached_to_costs_next_to_nothing(session8):
    """THE PLAN SAYS «A DETACHED DASHBOARD COSTS NOTHING», AND IT COSTS A LITTLE (`NOT_MET`): once a minute it reads and paints, for who reads
    the pane without attaching (`looked_at`). In a tmux session that no client is attached to. Measured, 2026-12-27, over 660 s at load 26:
    0.08%, beside 0.68% for the one before, which did not ask; over 610 s on a machine at rest 0.06% beside 0.50%. The bound is chosen:
    a minute holds one such turn or two, and one that goes on as before is over it at any load."""
    world, socket = session8.world, str(session8.world.root / "budget.sock")
    env = {**world.env, "COLLAB_HOME": str(session8.homes[0]), "TERM": "xterm-256color"}

    def tmux(*args):
        return subprocess.run(["tmux", "-S", socket, "-f", "/dev/null", *args], env=env, cwd=world.repo, capture_output=True, text=True, timeout=10, check=True).stdout.strip()
    try:
        tmux("new-session", "-d", "-x", "120", "-y", "40", sys.executable, "-c", VIEWER, session8.session)
        pid = int(tmux("display-message", "-p", "#{pane_pid}"))
        world.wait(lambda: "NEEDS YOU" in tmux("capture-pane", "-p"), "the dashboard in tmux", 30)
        assert tmux("display-message", "-p", "#{session_attached}") == "0" and "dashboard" in Path(f"/proc/{pid}/cmdline").read_text()
        from collab.client.looked_at import TOUCHED_SECONDS
        time.sleep(TOUCHED_SECONDS + 5)                     # its first seconds are worked as if somebody looked
        found = Window(pid, 60)
    finally:
        subprocess.run(["tmux", "-S", socket, "kill-server"], capture_output=True, timeout=10)
    print(f"\nnobody attached: {found}")
    assert found.cpu <= allowed(0.002, found)


def test_six_panels_of_ones_own_cost_under_two_percent(session8, arranged):
    """No bound of the plan's: they came after it. Each a Python script as `collab panel new` writes it, every thirty seconds, the
    scripts' own time counted. Measured, 2026-12-24, three runs at load 4-5: 0.93-1.03%, so some 0.6 for the six. The bound is chosen, at twice that."""
    from collab.panel_cli import EXAMPLE
    folder = Path(session8.world.env["COLLAB_CONFIG"]).parent / "panels"
    folder.mkdir(mode=0o700)
    for n in range(6):
        path = folder / f"p{n}.py"
        path.write_text(EXAMPLE.replace("every=60", "every=30") % {"name": f"p{n}", "title": f"ZQ{n}"})
        path.chmod(0o700)
    arranged({"default": {"split": "columns", "sizes": [50, 50], "children": [
        {"split": "rows", "sizes": [34, 33, 33], "children": [{"panel": f"my:p{n}"} for n in half]} for half in ((0, 1, 2), (3, 4, 5))]},
        "hidden": ["scene", "timeline", "goal"], "pinned": ["needs_you"]})
    viewer = Viewer(session8.world, session8.homes[0], session8.session)
    try:
        for n in range(6):
            assert viewer.wait(f"ZQ{n}".encode(), 0, 30), viewer.seen[-3:]
        found = Window(viewer.proc.pid, 60)
    finally:
        viewer.close()
        shutil.rmtree(folder)
    print(f"\nsix panels: {found}")
    assert found.cpu <= allowed(0.020, found)


# --- the same session, talking --------------------------------------------------------------------

#: Messages a second, all eight together, and for how long. Eight a second is a flood by the measure of agents: a talkative session
#: of five sent one.
RATE, TALK_SECONDS = 8, 30.0
#: OURS, NOT THE PLAN'S, which names no figure: CPU at twice what was measured; MiB the hub may keep of the talk, one arena of Python's
#: and room for it; MiB the proxy may hold, a third over.
HUB_CPU, HUB_GROWS, PROXY_CPU, PROXY_HOLDS = 0.10, 4.0, 0.04, 60.0


def _talk(session8, base: str, mark: str) -> list[float]:
    """Each participant sends one message a second for TALK_SECONDS, by the way Collab's own client does; how long each took."""
    from collab.client.hub_client import HubClient
    from collab.config import SessionProfile
    from collab.protocol import Envelope
    profiles = [SessionProfile.load_from(next((home / "sessions").glob("s_*"))) for home in session8.homes]
    clients = [HubClient(base or profile.url, profile.token) for profile in profiles]
    began = time.monotonic() + 0.5

    def says(n: int) -> list[float]:
        took = []
        for k in range(int(TALK_SECONDS * RATE / PARTICIPANTS)):
            time.sleep(max(0.0, began + k * PARTICIPANTS / RATE + n / RATE - time.monotonic()))
            at = time.monotonic()
            clients[n].send(Envelope(kind="chat", sender=profiles[n].name, text=f"{mark} {n}.{k} " + "x" * 200, room="general"))
            took.append(time.monotonic() - at)
        return took
    try:
        with concurrent.futures.ThreadPoolExecutor(PARTICIPANTS) as pool:
            return [t for spent in pool.map(says, range(PARTICIPANTS)) for t in spent]
    finally:
        for client in clients:
            client.close()


def _heard(home: Path, mark: str) -> list[str]:
    """What of it is in that participant's inbox, each as often as it is there."""
    db = sqlite3.connect(f"file:{next((home / 'sessions').glob('s_*')) / 'inbox.db'}?mode=ro", uri=True)
    try:
        return [json.loads(p)["text"].split()[1] for (p,) in db.execute("SELECT payload FROM inbox WHERE kind='chat'") if mark in p]
    finally:
        db.close()


def _heard_by(homes: list[Path], mark: str, seconds: float = 30.0) -> None:
    """Every message of a talk, once, in each of these inboxes. WAITED FOR, since a talk ends as the hub has answered the last of it, and a listener writes it down
    some moments later: read at once, one run on GitHub had 237 of 240 and did not say which. Here the last was not there yet in 4 talks of 12
    under load, and 0.01 to 0.06 s later it was (2026-12-29)."""
    said = {f"{n}.{k}" for n in range(PARTICIPANTS) for k in range(int(TALK_SECONDS * RATE / PARTICIPANTS))}
    until = time.monotonic() + seconds
    while True:
        heard = {home.name: _heard(home, mark) for home in homes}
        missing = {name: sorted(said - set(some)) for name, some in heard.items() if said - set(some)}
        if not missing or time.monotonic() > until:
            break
        time.sleep(0.1)
    twice = {name: sorted({one for one in some if some.count(one) > 1}) for name, some in heard.items() if len(some) > len(set(some))}
    assert not missing and not twice, f"after {seconds:g} s at the most, by listener: missing {missing}; more than once {twice}"


def test_a_talk_is_heard_once_it_is_written_down_and_what_is_not_is_named(tmp_path):
    """The wait and the words, without the talk: an inbox whose last messages come late, one that lacks some, and one that has one twice."""
    all_of_it = [f"{n}.{k}" for k in range(int(TALK_SECONDS * RATE / PARTICIPANTS)) for n in range(PARTICIPANTS)]

    def home(name: str, texts: list[str]) -> Path:
        (tmp_path / name / "sessions" / "s_1").mkdir(parents=True)
        with contextlib.closing(sqlite3.connect(tmp_path / name / "sessions" / "s_1" / "inbox.db")) as db:
            db.execute("CREATE TABLE inbox (kind TEXT, payload TEXT)")
            write(db, texts)
        return tmp_path / name

    def write(db: sqlite3.Connection, texts: list[str]) -> None:
        db.executemany("INSERT INTO inbox VALUES ('chat', ?)", [(json.dumps({"text": f"zq {one} x"}),) for one in texts])
        db.commit()
    late = home("late", all_of_it[:-3])

    def goes_on() -> None:
        with contextlib.closing(sqlite3.connect(late / "sessions" / "s_1" / "inbox.db")) as db:
            write(db, all_of_it[-3:])
    then = threading.Timer(0.5, goes_on)
    then.start()
    _heard_by([home("whole", all_of_it), late], "zq")
    then.join()
    with pytest.raises(AssertionError, match=r"missing \{'lacks': \['5.29', '6.29', '7.29'\]\}; more than once \{\}"):
        _heard_by([home("lacks", all_of_it[:-3])], "zq", 0.3)
    with pytest.raises(AssertionError, match=r"missing \{\}; more than once \{'doubled': \['0.0'\]\}"):
        _heard_by([home("doubled", [*all_of_it, "0.0"])], "zq", 0.3)


class Cost:
    """What a process used from here to `end`."""

    def __init__(self, pid: int) -> None:
        self.pid, self.at, self.ticks, self.rss = pid, time.monotonic(), _ticks(pid), _rss(pid)

    def end(self) -> Cost:
        self.seconds = time.monotonic() - self.at
        self.cpu = (_ticks(self.pid) - self.ticks) / TICK / self.seconds
        self.grew, self.load = (_rss(self.pid) - self.rss) / MIB, os.getloadavg()[0]
        return self


def test_the_hub_carries_eight_messages_a_second_to_eight_listeners(session8):
    """THE PLAN NAMES «ACTIVE TRAFFIC» AND GIVES NO FIGURE. The bounds here are ours, chosen at about twice what was measured.
    Eight participants send one message of 200 characters a second each, and all eight listeners get every one: 64 deliveries a second.
    Measured, 2026-12-24, six runs at load 2-6: 4.7-5.2% of a core, 6.0-6.5 ms a message, no growth (-0.7 to -3.7 MiB); sent in
    6-7 ms at the median and 9-20 at p95; 0.8 KiB crossed to one participant for each message."""
    hub, sent = session8.pids["hub"][0], int(TALK_SECONDS * RATE)
    crossed = session8.relay.bytes
    cost = Cost(hub)
    took = _talk(session8, "", "zqtalk")
    cost.end()
    _heard_by(session8.homes, "zqtalk")
    print(f"\n{sent} messages at {RATE} a second to {PARTICIPANTS} listeners, load {cost.load:.1f}: hub CPU {cost.cpu:.1%} of a core "
          f"({cost.cpu * cost.seconds / sent * 1e3:.1f} ms a message), memory {cost.grew:+.1f} MiB; sent in p50 {statistics.median(took) * 1e3:.0f} ms, p95 {p95(took) * 1e3:.0f} ms; "
          f"one participant's traffic {(session8.relay.bytes - crossed) / sent / 1024:.1f} KiB a message")
    assert cost.cpu < allowed(HUB_CPU, cost) and cost.grew < HUB_GROWS


def test_the_proxy_carries_eight_messages_a_second(session8, tmp_path):
    """The same talk through the machine's proxy, which passes the hub's answers on. NO FIGURE IN THE PLAN here either.
    Sent through it and heard directly: the listeners' streams do not go through it here. Measured, 2026-12-24, three runs at load
    3-5: 1.7-1.8% of a core, 2.1-2.3 ms a message, 45.8-45.9 MiB, of which 3 came with the first requests; sent in 8 ms at the
    median and 10-11 at p95."""
    registry = tmp_path / "registry"
    env = {**session8.world.env, "COLLAB_PEERS_DIR": str(registry), "COLLAB_CONFIG": str(tmp_path / "config.json")}
    from collab.config import SessionProfile
    url = SessionProfile.load_from(next((session8.homes[0] / "sessions").glob("s_*"))).url
    port, home = _port(), tmp_path / "home"
    # THE PROXY ROUTES ONLY A SESSION WHOSE OWN RECORD SAYS SO, and this one is kept local: so it reads one that is made up. It has no
    # tunnel, so nothing is public by that.
    (home / "sessions" / session8.session).mkdir(parents=True)
    (home / "sessions" / session8.session / "hub.json").write_text(json.dumps({
        "session_id": session8.session, "host_name": "p0", "port": 1, "bind": "127.0.0.1", "invite": "i", "host_token": "t", "no_tunnel": False, "tunnel": "proxy"}))
    told = subprocess.run([sys.executable, "-c", "import os, sys; from collab import peers; peers.announce(session_id=sys.argv[1], name='h', role='host', url=sys.argv[2], "
                           "repo='/r', home=sys.argv[3], local_url=sys.argv[2], pid=int(sys.argv[4]))", session8.session, url, str(home), str(os.getpid())],
                          env=env, capture_output=True, text=True, timeout=30)
    assert told.returncode == 0, told.stderr
    proxy = subprocess.Popen([sys.executable, "-m", "collab.proxy_main", "--no-tunnel", "--port", str(port)], env=env, cwd=session8.world.repo,
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        def answers() -> bool:
            with socket.socket() as one:
                return one.connect_ex(("127.0.0.1", port)) == 0
        session8.world.wait(answers, "the proxy", 20)
        cost = Cost(proxy.pid)
        took = _talk(session8, f"http://127.0.0.1:{port}/s/{session8.session}", "zqproxied")
        cost.end()
        rss = _rss(proxy.pid) / MIB
    finally:
        proxy.terminate()
        proxy.wait(20)
    sent = int(TALK_SECONDS * RATE)
    print(f"\nthe proxy, {sent} messages at {RATE} a second, load {cost.load:.1f}: CPU {cost.cpu:.1%} of a core ({cost.cpu * cost.seconds / sent * 1e3:.1f} ms a message), "
          f"{rss:.1f} MiB, {cost.grew:+.1f}; sent in p50 {statistics.median(took) * 1e3:.0f} ms, p95 {p95(took) * 1e3:.0f} ms")
    _heard_by(session8.homes[:1], "zqproxied")
    assert cost.cpu < allowed(PROXY_CPU, cost) and rss < PROXY_HOLDS


def _port() -> int:
    with socket.socket() as one:
        one.bind(("127.0.0.1", 0))
        return one.getsockname()[1]


# --- what is held elsewhere, what differs, and what nothing measures ---------------------------

HERE = Path(__file__).stem

#: Every budget the plan's 4.13 states, once, and where it is held: one or more
#: `file::test`, or None with the reason in NOT_MEASURED.
BUDGETS: dict[str, tuple[str, ...] | None] = {
    "dashboard idle CPU, at most 1.0%": (f"{HERE}::test_the_idle_dashboard_takes_at_most_one_percent_of_a_core",),
    "dashboard RSS, at most 45 MiB": (f"{HERE}::test_the_dashboard_holds_at_most_45_mib",
        f"{HERE}::test_a_question_to_the_record_fits_in_what_the_dashboard_may_hold",),
    "dashboard growth, under 1 MiB an hour (an hour's work, done at once)": (
        f"{HERE}::test_an_hour_of_the_dashboards_work_grows_it_by_under_a_mebibyte",),
    "daemon RSS, at most 60 MB, the review loop on": (
        f"{HERE}::test_each_guests_daemon_holds_at_most_60_mb",
        f"{HERE}::test_the_hosts_own_daemon_holds_at_most_60_mb",
        "test_a_listener_holds_its_60_mb_after_a_handoff::test_a_listener_that_followed_its_session_holds_the_60_mb_and_loads_no_library_for_it",
        "test_a_listener_takes_no_step_in_two_hours_of_beats::test_a_listener_takes_no_step_in_two_hours_of_beats_and_one_without_the_mend_does",
        "test_a_standbys_round_leaves_nothing_in_its_listener::test_the_listener_of_a_standby_holds_the_60_mb_and_keeps_its_copy_up"),
    "review pass, under 20 ms and no model call": (
        "test_ten_idle_reviews_call_no_model::test_ten_idle_passes_call_no_model_and_fit_the_plans_budget",
        "test_the_daemon_reviews_without_a_model::test_ten_idle_passes_ask_nobody_and_find_nothing",
        "test_the_daemon_reviews_without_a_model::"
        "test_a_busy_session_of_eight_is_looked_over_in_a_few_milliseconds"),
    "station, under 0.2% and 40 MB": (
        f"{HERE}::test_the_station_takes_under_a_fifth_of_a_percent_and_40_mb",),
    "redraw only what changed": (
        "test_the_dashboard_answers_the_five_questions::test_an_idle_dashboard_builds_no_frame_twice",),
    "key to redraw, p95 under 100 ms": (f"{HERE}::test_a_key_is_redrawn_within_100_ms_at_p95",),
    "timeline, about 300 B a row": (f"{HERE}::test_a_timeline_row_costs_about_300_bytes",),
    "diagnostics capped by the day": (
        "test_diagnostics::test_the_day_cap_stops_healthy_records_with_one_marker_and_keeps_failures",),
    "idle daemon, under 1%": (f"{HERE}::test_each_idle_daemon_takes_under_one_percent_of_a_core",),
    "combined idle CPU, under 10%": (f"{HERE}::test_all_of_collab_idles_under_ten_percent_of_a_core",),
    "combined idle RSS, under 650 MiB": (f"{HERE}::test_all_of_collab_holds_under_650_mib",),
    "idle traffic, under 1 MiB a minute each": (
        f"{HERE}::test_an_idle_participant_moves_under_a_mebibyte_a_minute",),
    "submission to acknowledgement, p95 under 1 s": (
        f"{HERE}::test_a_submission_is_recorded_by_the_hub_within_a_second_at_p95",),
    "operations queue, bounded and durable": (
        "test_an_operation_waits_in_the_outbox_until_the_hub_answers::"
        "test_a_full_outbox_says_what_waits_and_for_how_long_and_drops_nothing",
        "test_a_thousand_requests_wait_and_what_becomes_of_them::"
        "test_a_thousand_are_held_and_the_next_is_said_to_have_no_room",),
    "reasoner killed at its deadline": (
        "test_a_reasoner_reply_is_never_executed::test_a_silent_reasoner_costs_the_deadline_and_nothing_else",),
    "dashboard CPU with scenes at 2 frames a second": (
        f"{HERE}::test_a_scene_at_two_frames_a_second_keeps_the_dashboard_under_one_percent",),
    "a custom plugin: six panels of one's own (the plan names no figure)": (f"{HERE}::test_six_panels_of_ones_own_cost_under_two_percent",),
    "eight agents for eight hours": None,
    "24 h soak": None,
    "orchestration, 12 turns an hour per account": (
        "test_an_exhausted_budget_loses_no_message::test_with_the_policy_nobody_touched_an_account_has_twelve_turns_in_any_hour",
        "test_an_exhausted_budget_loses_no_message::test_two_machines_share_one_accounts_hour"),
    "no-action share of model turns, reported": (
        "test_every_model_turn_has_an_outcome_record::test_the_report_counts_turns_by_what_they_came_to_and_takes_none_for_an_operation",),
    "a replica's backlog (the plan names no figure)": (
        "test_a_replica_holds_every_acknowledged_write::test_a_copy_that_was_away_catches_up_with_what_it_missed_and_no_more",
        "test_a_standby_that_reads_nothing_holds_little_of_the_hub::test_answers_nobody_reads_do_not_pile_up_in_the_hub"),
    "hub and proxy under active traffic (the plan names no figure)": (
        f"{HERE}::test_the_hub_carries_eight_messages_a_second_to_eight_listeners", f"{HERE}::test_the_proxy_carries_eight_messages_a_second"),
    "a detached dashboard costs nothing": (f"{HERE}::test_a_dashboard_that_nobody_is_attached_to_costs_next_to_nothing",),
}

NOT_MEASURED = {
    "eight agents for eight hours":
        "no test may run for hours; benchmarks/growth.py does, and did three times (docs/performance.md). As it was each of eight listeners passed 60 MB "
        "after about an hour; as it is now eight listeners stayed under it for eight hours, at most 52.9 MiB of 57.2. "
        "The dashboard met its bounds, memory by little (43.5 MiB of 45)",
    "24 h soak": "a day; it needs a machine left alone and belongs before a release, not in a suite",
}

#: Measured, and NOT what the plan asks, or not shown to be.
NOT_MET = {
    "daemon RSS, at most 60 MB, the review loop on":
        "not met after a "
        "handoff on a Python whose OpenSSL cannot be asked, uv's own builds among them: such a listener loads a library of 7 MiB to check who answers. The "
        "tests here look at a listener a minute old, just after a handoff, and at two hours of beats of one that nobody writes to: they do not guard what "
        "comes with messages over hours (docs/performance.md)",
    "a detached dashboard costs nothing":
        "0.06% of a core on a machine at rest, where it was 0.50: once a minute it still reads and paints, for who reads the pane without attaching. "
        "Only tmux tells that nobody is there: in another terminal it goes on, and so it does in a window behind another where tmux's "
        "`focus-events` is off, as it is by itself",
}

#: Built with another figure than the plan's, on purpose, by the code's own words: budget → (module, name, planned, built).
#: None now. The queue of operations was the one, 256 where the plan has 1,000, until the outbox held a thousand.
DIFFERS: dict[str, tuple[str, str, int, int]] = {}


def test_every_budget_of_the_plan_is_held_by_a_test_that_exists_or_named_as_unmeasured():
    """A list nobody checks says «covered» of a test that was renamed or deleted. Each entry
    names a real test function, or carries the reason nothing measures it."""
    import importlib
    tests, missing = Path(__file__).parent, []
    for budget, where in BUDGETS.items():
        for entry in where or ():
            file, name = entry.split("::")
            tree = ast.parse((tests / f"{file}.py").read_text())
            if name not in {n.name for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}:
                missing.append((budget, entry))
    assert not missing, missing
    assert {b for b, where in BUDGETS.items() if where is None} == set(NOT_MEASURED)
    mine = {f"{HERE}::{n}" for n in globals() if n.startswith("test_")}
    listed = {e for where in BUDGETS.values() for e in where or () if e.startswith(HERE)}
    of_no_budget = {sys._getframe().f_code.co_name, "test_a_bound_knows_the_speed_of_the_machine_and_gives_no_more_than_twice_itself",
                    "test_a_talk_is_heard_once_it_is_written_down_and_what_is_not_is_named"}
    assert mine - listed == {f"{HERE}::{one}" for one in of_no_budget}, "a budget test the list does not name"
    for budget, (module, name, planned, built) in DIFFERS.items():
        assert budget in BUDGETS and planned != built
        assert getattr(importlib.import_module(module), name) == built, f"{budget}: update DIFFERS"
    assert set(NOT_MET) <= {b for b, where in BUDGETS.items() if where}, "not met, and by what measurement?"
    print("\nMEASURED AND NOT MET:\n" + "\n".join(f"- {b}: {why}" for b, why in NOT_MET.items()))
    print("\nNOT MEASURED:\n" + "\n".join(f"- {b}: {why}" for b, why in NOT_MEASURED.items()))
