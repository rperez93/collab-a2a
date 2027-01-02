"""A hub whose loop stands still answers nobody, by any way in, and its log said nothing of it. In a soak on 2026-12-27 it had to be worked out from what others wrote."""
from __future__ import annotations

import logging
import os
import re
import signal
import time

import pytest

from collab.server import stood_still
from test_a_saved_token_is_not_sent_to_another_sessions_hub_on_the_old_port import Person, _up


@pytest.fixture
def hub(monkeypatch, caplog):
    """`goes(seconds, …)` lets the hub's loop come round after so long, and `said()` is what the log has of it."""
    class Clock:
        now, computed, pages = 1000.0, 0.0, 0

        def monotonic(self):
            return self.now
    clock = Clock()
    monkeypatch.setattr(stood_still, "time", clock)
    monkeypatch.setattr(stood_still, "_done", lambda: (clock.computed, clock.pages))
    watch = stood_still.Watch()
    watch.tick()

    def goes(seconds, computed=0.0, pages=0):
        clock.now += seconds
        clock.computed += computed
        clock.pages += pages
        watch.tick()

    def idles(seconds):
        for _ in range(round(seconds * 10)):
            goes(0.1, computed=0.01)
    clock.goes, clock.idles, clock.said = goes, idles, lambda: [record.getMessage() for record in caplog.records]
    caplog.set_level(logging.WARNING)
    return clock


def test_it_says_for_how_long_and_whether_it_worked_or_waited(hub):
    hub.idles(5)
    hub.goes(3.4, computed=0.2, pages=1204)
    assert hub.said() == ["this hub stood still for 3.3 s and answered nobody meanwhile. In that time it computed for 0.2 s, and 1204 pages of its memory had to come from disk "
                          "(the first time since it started)"]


def test_a_little_late_is_not_said(hub):
    for _ in range(100):
        hub.goes(1.0)
    assert hub.said() == []


def test_there_is_one_line_a_minute_with_the_worst_and_the_number(hub):
    """A hub that is short of memory would write its log full, on the disk that it waits for."""
    hub.goes(2.1)
    for pause, pages in ((1.6, 5), (4.1, 70), (1.2, 0)):
        hub.idles(10)
        hub.goes(pause, pages=pages)
    assert len(hub.said()) == 1
    hub.idles(60)
    first, second = hub.said()
    assert second == ("this hub stood still 3 times, for 4.0 s at the longest, until 34 s ago, and answered nobody meanwhile. In the longest it computed for 0.0 s, and 70 pages of "
                      "its memory had to come from disk (the last line on this is 60 s old)")
    hub.idles(120)
    assert len(hub.said()) == 2, "and nothing where nothing was"
    hub.goes(1.7)
    assert "for 1.6 s and answered" in hub.said()[2] and "(the last line on this is 158 s old)" in hub.said()[2]


def test_a_system_that_does_not_say_what_a_process_did_has_the_line_all_the_same(hub, monkeypatch):
    monkeypatch.setattr(stood_still, "_done", lambda: None)
    watch = stood_still.Watch()
    watch.tick()
    hub.now += 2.1
    watch.tick()
    assert hub.said() == ["this hub stood still for 2.0 s and answered nobody meanwhile (the first time since it started)"]


def test_work_is_told_from_waiting(caplog):
    """By the system's own figures."""
    pytest.importorskip("resource")

    def works():
        until = time.process_time() + 1.3
        while time.process_time() < until:
            pass
    computed = []
    for holds in (works, lambda: time.sleep(1.3)):
        watch = stood_still.Watch()
        watch.tick()
        holds()
        watch.tick()
        computed.append(float(re.search(r"computed for (\d+\.\d) s", caplog.records[-1].getMessage())[1]))
    assert len(caplog.records) == 2 and computed[0] >= 1.2 and computed[1] <= 0.2


@pytest.mark.skipif(not hasattr(signal, "SIGSTOP"), reason="this system cannot hold a process")
def test_the_hub_itself_says_it(tmp_path):
    """The hub as it is started, held by the system for two seconds: uvicorn's tick is where it looks, and that is uvicorn's to change."""
    ann = Person(tmp_path, "ann")
    try:
        done = ann("host", "--no-daemon", "--no-update-check", "--no-tunnel", "--keep", "--name", "ann")
        assert done.returncode == 0, done.stdout + done.stderr
        record = ann.record("hub.json")
        _up(f"http://127.0.0.1:{record['port']}", record["session_id"])
        log = next(ann.home.rglob("hub.log"))
        time.sleep(0.5)
        assert "stood still" not in log.read_text()
        os.kill(record["pid"], signal.SIGSTOP)
        try:
            time.sleep(2)
        finally:
            os.kill(record["pid"], signal.SIGCONT)
        until = time.monotonic() + 10
        while "stood still" not in log.read_text() and time.monotonic() < until:
            time.sleep(0.05)
        said, = re.findall(r"WARNING .*this hub stood still for (\d\.\d) s and answered nobody", log.read_text())
        assert 1.7 <= float(said) <= 4
    finally:
        ann("kill")
