"""A listener's number and the pointer to the session were emptied first and filled then. Whoever read between the two, 1 look of 24 where both were written without a
pause, was told «no listener» of one that ran, and «no session» of the one they stood in. GitHub met it once, in a test that read the number (2026-12-28)."""

from __future__ import annotations

import asyncio
import contextlib
import os
import threading
import time
import types

import pytest

from collab import activity, private_dirs
from collab.client import daemon, exclusive
from collab.config import SessionProfile

LOOKS = 10_000


@pytest.fixture()
def profile(tmp_path, monkeypatch):
    monkeypatch.setenv("COLLAB_HOME", str(tmp_path / ".collab"))
    one = SessionProfile(session_id="s_1", url="http://127.0.0.1:1", name="ann", host_name="ann", token="t", home=str(tmp_path / ".collab"))
    one.save()
    return one


class _Beside:
    """Somebody who writes without a pause, on a thread of their own."""
    MORE_THAN, SECONDS = 20, 120.0

    def __init__(self):
        self.times, self.wrong = 0, None

    def looks(self, least):
        """So many looks, AND FOR AS LONG AS IT TAKES until more than twenty writes were made beside them. A fixed number of looks was over on a slow runner when
        there had been 18 (GitHub, 2026-12-30): red for want of time, and as green it said no more than that there had been time."""
        before, began, n = self.times, time.monotonic(), 0
        while n < least or self.times - before <= self.MORE_THAN:
            assert self.wrong is None, f"the writer broke: {self.wrong!r}"
            assert time.monotonic() - began < self.SECONDS, f"only {self.times - before} writes beside {n} looks in {self.SECONDS:g} s"
            n += 1
            yield n


@contextlib.contextmanager
def _again_and_again(write):
    over, beside = threading.Event(), _Beside()

    def run():
        try:
            while not over.is_set():
                write()
                beside.times += 1
        except Exception as exc:                            # noqa: BLE001 – said by the looks, which waited for it in vain
            beside.wrong = exc
    writer = threading.Thread(target=run)
    writer.start()
    try:
        yield beside
    finally:
        over.set()
        writer.join()


def test_a_listener_that_writes_its_number_is_found_at_every_look(profile):
    """It holds the lock all the while, as one that goes on as itself after an update."""
    one = daemon.Daemon.__new__(daemon.Daemon)
    one.profile, one.paths = profile, daemon.DaemonPaths(profile.dir)
    lock = exclusive.DaemonLock(profile.dir)
    assert lock.acquire()
    try:
        one._write_its_number()
        with _again_and_again(one._write_its_number) as beside:
            texts = {one.paths.pid.read_text() for _ in beside.looks(LOOKS)}
            found = {daemon.is_running(profile) for _ in beside.looks(LOOKS // 10)}
        assert texts == {exclusive.stamp()} and found == {os.getpid()}
    finally:
        lock.release()


def test_the_session_one_stands_in_is_there_at_every_look(profile):
    with _again_and_again(profile.save) as beside:
        found = {one and one.session_id for one in (SessionProfile.current() for _ in beside.looks(LOOKS // 4))}
    assert found == {"s_1"}


def test_what_an_agent_says_of_its_work_is_not_replaced_by_its_listener(profile):
    """Read while it was empty, it was an agent that had said nothing: a wake that began then told everybody «woken by collab», without the files and the
    task; and the next look took the agent for one that had just started something, the moment at which its context may be compacted."""
    mine = activity.sanitise({"state": "working", "what": "the parser", "files": ["a.py"], "task": "T_1"})
    activity.write_local(profile, mine)
    one = daemon.Daemon.__new__(daemon.Daemon)
    one.profile, one._wake_activity, one._was_working, one._boundary_at = profile, None, True, 0.0
    said = []

    async def published(words):
        said.append(words)
    one._publish_activity = published

    async def looks(beside):
        for _ in beside.looks(LOOKS // 4):
            await one._say_it_is_working(types.SimpleNamespace(events=list))
            one._watch_for_a_boundary()
    with _again_and_again(lambda: activity.write_local(profile, mine)) as beside:
        asyncio.run(looks(beside))
    assert said == [] and one._boundary_at == 0.0


def test_an_agent_that_reads_by_itself_is_taken_for_one_at_every_look(profile):
    """Read while it was empty, its last poll was none: `collab check` said that nobody listens, and its listener woke it for what it was reading, a turn too many."""
    one = daemon.Daemon.__new__(daemon.Daemon)
    one.profile, one.paths, one._notice_delivered_at = profile, daemon.DaemonPaths(profile.dir), 0.0
    one.bridge = types.SimpleNamespace(clients=0)
    one.waker = types.SimpleNamespace(turn_ended=0.0, last_message_attempt=0.0, last_delivery=0.0, root=one.paths.root)
    assert not one._somebody_reads()
    daemon.polled(profile)
    with _again_and_again(lambda: daemon.polled(profile)) as beside:
        found = {one._somebody_reads() for _ in beside.looks(LOOKS // 4)}
    assert found == {True}


def test_what_could_not_be_written_leaves_the_old_text_and_nothing_beside_it(tmp_path, monkeypatch):
    """On a full disk the file was empty from then on."""
    path = tmp_path / "current"
    private_dirs.private_text_whole(path, "s_1\n")
    assert path.stat().st_mode & 0o777 == 0o600

    def full(*a, **k):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(private_dirs, "private_text", full)
    with pytest.raises(OSError):
        private_dirs.private_text_whole(path, "s_2\n")
    assert path.read_text() == "s_1\n" and [p.name for p in tmp_path.iterdir()] == ["current"]
