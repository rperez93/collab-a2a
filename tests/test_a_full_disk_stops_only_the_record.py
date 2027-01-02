"""G7.6 / scenario 17: a full disk or a saturated queue stops the RECORD, nothing else.

The diagnostic record is called from the daemon's feed loop and the hub's
request path. A disk that refuses every write, or a writer that cannot keep
up, must cost those callers nothing they can notice: collaboration goes on,
every call returns at once and never raises, memory stays bounded — and the
gap is visible afterwards, in `status()` while it lasts and in the files once
the disk has room (`lost` and `dropped` notes, read back by `collab logs
report` as coverage).

Figures in the docstrings were measured on this machine (WSL2, Python 3.13)
with benchmarks/diagnostics_overhead.py; the bounds asserted are several times
looser, so a loaded machine does not fail them for the wrong reason.
"""
from __future__ import annotations

from this_version import OUR_JOIN

import os
import resource
import threading
import time
from pathlib import Path

import httpx
import pytest

from collab import config as cfg
from collab import diagnostics as diag
from collab import log_report


@pytest.fixture
def record(tmp_path, monkeypatch):
    monkeypatch.setenv("COLLAB_CONFIG", str(tmp_path / "global-config.json"))
    cfg._CACHE.clear()
    cfg.set_diagnostics(True)
    root = tmp_path / "state"
    diag.begin(root, "hub")
    with diag._ready:
        diag._lost = diag._lost_total = diag._queue_dropped_total = 0
        diag._last_error = ""
    yield root
    diag.flush()
    diag.close()
    diag._root, diag._proc = None, ""
    cfg._CACHE.clear()


def _cpu() -> float:
    who = getattr(resource, "RUSAGE_THREAD", resource.RUSAGE_SELF)
    used = resource.getrusage(who)
    return used.ru_utime + used.ru_stime


def _join(base, invite, name):
    r = httpx.post(f"{base}/ext/collab/v1/join", json={
        **OUR_JOIN, "invite": invite, "name": name})
    assert r.status_code == 200, r.text
    return r.json()


@pytest.mark.skipif(not os.path.exists("/dev/full"), reason="needs /dev/full")
def test_collaboration_continues_while_the_record_cannot_be_written(record, live_server):
    """Two participants exchange forty messages while every diagnostic write
    fails with ENOSPC and the record is being called between them, as the
    daemon calls it. Every message arrives; the caller never raised; the loss
    is in status() now, and in the file — and in `logs report`'s coverage —
    once the disk has room."""
    from collab.client.hub_client import HubClient
    from collab.protocol import KIND_CHAT, Envelope
    day = diag.path_for(record)
    day.parent.mkdir(parents=True, exist_ok=True)
    day.symlink_to("/dev/full")
    base, invite = live_server["base"], live_server["invite"]
    alice, bob = _join(base, invite, "writer-a"), _join(base, invite, "reader-b")
    with HubClient(base, alice["token"]) as a:
        for n in range(40):
            a.send(Envelope(kind=KIND_CHAT, text=f"m{n}", sender="writer-a", to="reader-b", to_id=bob["id"]))
            diag.log("wake_attempt", n=n)
            diag.flush()
    with HubClient(base, bob["token"]) as b:
        texts = [e.text for e in b.history(limit=200)]
    assert [f"m{n}" for n in range(40)] == [t for t in texts if t.startswith("m")]
    during = diag.status()
    assert during["lost"] >= 40 and during["last_error"] == "OSError"
    day.unlink()                                             # the disk has room again
    diag.log("reconnected")
    diag.flush()
    report = log_report.report([record])
    assert report.data["coverage"]["lost"] >= 40, report.data["coverage"]
    assert "lost writes" in report.text


def test_a_saturated_queue_drops_the_oldest_counts_them_and_never_blocks_the_caller(record):
    """The writer stalled (a disk that pauses): 20,000 records. The queue holds
    BUFFER_MAX and drops the oldest, counted; the caller's slowest call was
    9 ms measured (GIL contention, not waiting), 2.1 s of CPU for the lot —
    mostly the live config read v1 `log` makes per record. Released, the
    file says how many went missing."""
    held = threading.Event()
    real = diag._write
    diag._write = lambda batch, dropped=0: (held.wait(30), real(batch, dropped))
    try:
        before_rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        slowest, before = 0.0, _cpu()
        for n in range(20_000):
            began = time.perf_counter()
            diag.log("wake_attempt", n=n)
            slowest = max(slowest, time.perf_counter() - began)
        spent = _cpu() - before
        grew = (resource.getrusage(resource.RUSAGE_SELF).ru_maxrss - before_rss) / 1024
        assert len(diag._pending) <= diag.BUFFER_MAX
        assert slowest < 0.25, f"one call took {slowest * 1000:.0f} ms: it waited on the writer"
        assert spent < 15, f"20,000 records cost the caller {spent:.1f}s of CPU"
        assert grew < 20, f"the queue grew the process by {grew:.0f} MiB"
        dropped = diag.status()["queue_dropped"]
        assert dropped >= 20_000 - diag.BUFFER_MAX - 1
    finally:
        held.set()
        diag._write = real
    diag.flush()
    notes = [r for r in diag.records(record) if r.get("event") == "dropped"]
    assert sum(r["records"] for r in notes) >= dropped - 1
    assert log_report.report([record]).data["coverage"]["queue_dropped"] >= dropped - 1


def test_the_daemons_status_carries_what_the_record_lost(record, tmp_path, monkeypatch):
    """Visible WHILE it happens: the daemon's status.json carries
    `diagnostics.status()` beside the dashboard figures."""
    from collab.client import daemon as d
    from collab.client.inbox import Inbox
    from collab.config import SessionProfile
    profile = SessionProfile(session_id="s_g76", url="http://127.0.0.1:1", name="me",
                             host_name="h", token="t", home=str(tmp_path / "home"))
    profile.save(make_current=False)
    daemon = d.Daemon.__new__(d.Daemon)
    daemon.profile = profile
    inbox = Inbox(profile.dir)
    monkeypatch.setattr(d.Daemon, "inbox", property(lambda self: inbox))
    with diag._ready:
        diag._lost_total, diag._last_error = 7, "OSError"
    try:
        figures = daemon._dashboard_figures()
    finally:
        inbox.close()
    assert figures["diagnostics"]["lost"] == 7 and figures["diagnostics"]["last_error"] == "OSError"
    assert figures["diagnostics"]["recording"] is True
