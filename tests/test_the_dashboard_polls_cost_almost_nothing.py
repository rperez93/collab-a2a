"""The dashboard's background polls cost almost nothing, measured for the WHOLE process.

Every ten seconds the viewer asks the station for its status and the hub for
private intake, and reads the goals held on this machine, each on a thread of
its own (`dashboard.poll_station`, `dashboard.poll_intakes`,
`dashboard.poll_goals` – the last finds no store here and reads nothing).

The goals poll guards itself against a slow read. A grown store was one: at
200,000 rows `goal_delivery.figures` took 0.12 s of CPU, 1.2 % of a core every
10 s by itself, until it was pruned and indexed (9 ms there now, 0.8 ms at the
10,000 rows kept; test_finished_goal_deliveries_are_pruned). A read slower than
0.25 s, for whatever reason, doubles that poll's interval, up to 160 s – see
`test_a_slow_delivery_store_slows_its_own_poll_and_keeps_four_of_each`. The idle test in test_the_dashboard_survives_a_
hostile_session measures the DRAWING thread only, so it cannot see them. This
one measures `getrusage(RUSAGE_SELF)` – every thread of the process – over the
same frames with the polls running and with them off, against a real hub on
loopback (the suite's `live_server`, in this process too, so its serving the
polls is counted as well) and a station that answers at once.

Measured here (WSL2, 2026-12-19, two runs): with the polls, 0.067–0.075 s of
CPU over 20 s – 0.34–0.37 % of a core, the hub's own serving included –
against 0.052–0.056 s without them. The bound is the plan's 1 % of a core
(4.13) for the viewer, with the hub and the polls inside it; the same frames
with both polls asked every frame instead of every ten seconds measured
0.683 s – 3.42 % of a core – and fail it.

THE LEAST OF UP TO THREE MEASUREMENTS COUNTS. The same work costs more
processor time on a full machine: in the whole suite under Python 3.11.18, at a
load of 13 to 25, the frames read 0.202 s with the polls and 0.191 s without
them (2026-12-28), 1.01 % of a core for polls that had added 0.011 s. A full
machine only ever adds to what is read, so the least reading is the nearest to
what the work costs, and a real fault is over the limit in every one. The limit
itself stays. And what the polls ADD has a limit of its own, half of it, which
says whether it is they that cost.
"""
from __future__ import annotations

from this_version import OUR_JOIN

import os
import resource
import time

import httpx
import pytest

from collab.client import dashboard as D
from collab.client import tui as T
from collab.client import station_ipc

P_ = "/ext/collab/v1"
SECONDS = 20.0
WHOLE, ADDED = 0.01, 0.005          # of a core: the plan's bound for the whole process, and for what the polls add


class Model:
    def __init__(self, base, person):
        from collab.config import SessionProfile
        self.profile = SessionProfile(session_id="s_test", url=base, name="ann", host_name="alice",
                                      token=person["token"], home="/nonexistent")
        self.profile.participant_id = person["id"]
        self.snapshot, self.events, self.status, self.own_stats = {"participants": []}, [], {}, {}

    def title(self):
        return "t"

    def state(self):
        return "live"

    def more_above(self):
        return False

    def load_older(self, count=200):
        return 0


class Station:
    def status(self):
        return {"state": "live", "listener_left": [], "slots": []}


def _cpu() -> float:
    usage = resource.getrusage(resource.RUSAGE_SELF)
    return usage.ru_utime + usage.ru_stime


def _run(viewer, polls: bool) -> tuple[float, int]:
    """Frames at the viewer's 4 Hz for SECONDS; (process CPU seconds, polls started)."""
    started = {"n": 0}
    real_station, real_intakes = D.poll_station, D.poll_intakes
    if polls:
        D.STATION_EVERY = D.INTAKE_EVERY = 10.0
        viewer.dash.station_at = viewer.dash.intakes_at = float("-inf")
        viewer.dash.intakes_gone = False
    else:
        viewer.dash.station_at = viewer.dash.intakes_at = time.monotonic() + 3600
    before, until = _cpu(), time.monotonic() + SECONDS
    while time.monotonic() < until:
        busy = viewer.dash.intakes_busy or viewer.dash.station_busy
        D.frame(viewer, 120, 40)
        if not busy and (viewer.dash.intakes_busy or viewer.dash.station_busy):
            started["n"] += 1
        time.sleep(0.25)
    deadline = time.monotonic() + 10
    while (viewer.dash.intakes_busy or viewer.dash.station_busy) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert (real_station, real_intakes) == (D.poll_station, D.poll_intakes)
    return _cpu() - before, started["n"]


def test_the_ten_second_polls_cost_under_one_percent_of_a_core_for_the_whole_process(
        live_server, monkeypatch, tmp_path):
    """Catches a poll that runs every frame, a thread that spins, or a hub read that costs
    the viewer's process more than its whole idle budget."""
    monkeypatch.setenv("COLLAB_CONFIG", str(tmp_path / "config.json"))
    monkeypatch.setattr(station_ipc.StationClient, "connect", classmethod(lambda cls, s: Station()))
    monkeypatch.setattr(station_ipc, "station_dir", lambda session, create=False: tmp_path)
    r = httpx.post(f"{live_server['base']}{P_}/join", json={
        **OUR_JOIN, "invite": live_server["invite"], "name": "ann",
        "hello": {"orchestration": 1, "machine_id": "m_00000000000000aa"}})
    viewer = T.Tui(Model(live_server["base"], r.json()), view="dashboard")
    D.frame(viewer, 120, 40)                            # the first frame builds; the rest must not
    quiet, _ = _run(viewer, polls=False)
    read = []
    while len(read) < 3 and (not read or min(read) / SECONDS > WHOLE):
        polled, polls = _run(viewer, polls=True)
        assert polls >= 2, f"the polls did not run ({polls} started in {SECONDS:.0f} s)"
        read.append(polled)
    least = min(read)
    said = (f"process CPU over {SECONDS:.0f} s with polls: {', '.join(f'{one:.3f}' for one in read)} s, the least "
            f"{least / SECONDS:.2%} of a core; {quiet:.3f} s without; load {os.getloadavg()[0]:.1f}")
    assert least / SECONDS <= WHOLE, said
    assert (least - quiet) / SECONDS <= ADDED, said
    print(f"\n{said}")
