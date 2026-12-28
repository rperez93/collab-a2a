"""A listener's number and the pointer to the session were emptied first and filled then. Whoever read between the two, 1 look of 24 where both were written without a
pause, was told «no listener» of one that ran, and «no session» of the one they stood in. GitHub met it once, in a test that read the number (2026-12-28)."""

from __future__ import annotations

import asyncio
import contextlib
import os
import threading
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


@contextlib.contextmanager
def _again_and_again(write):
    over, times = threading.Event(), []

    def run():
        while not over.is_set():
            write()
            times.append(1)
    writer = threading.Thread(target=run)
    writer.start()
    try:
        yield times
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
        with _again_and_again(one._write_its_number) as times:
            texts = [one.paths.pid.read_text() for _ in range(LOOKS)]
            found = {daemon.is_running(profile) for _ in range(LOOKS // 10)}
        assert set(texts) == {exclusive.stamp()} and found == {os.getpid()} and len(times) > 20
    finally:
        lock.release()


def test_the_session_one_stands_in_is_there_at_every_look(profile):
    with _again_and_again(profile.save) as times:
        found = {one and one.session_id for one in (SessionProfile.current() for _ in range(LOOKS // 4))}
    assert found == {"s_1"} and len(times) > 20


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

    async def looks():
        for _ in range(LOOKS // 4):
            await one._say_it_is_working(types.SimpleNamespace(events=list))
            one._watch_for_a_boundary()
    with _again_and_again(lambda: activity.write_local(profile, mine)) as times:
        asyncio.run(looks())
    assert said == [] and one._boundary_at == 0.0 and len(times) > 20


def test_an_agent_that_reads_by_itself_is_taken_for_one_at_every_look(profile):
    """Read while it was empty, its last poll was none: `collab check` said that nobody listens, and its listener woke it for what it was reading, a turn too many."""
    one = daemon.Daemon.__new__(daemon.Daemon)
    one.profile, one.paths, one._notice_delivered_at = profile, daemon.DaemonPaths(profile.dir), 0.0
    one.bridge = types.SimpleNamespace(clients=0)
    one.waker = types.SimpleNamespace(turn_ended=0.0, last_message_attempt=0.0, last_delivery=0.0, root=one.paths.root)
    assert not one._somebody_reads()
    daemon.polled(profile)
    with _again_and_again(lambda: daemon.polled(profile)) as times:
        found = {one._somebody_reads() for _ in range(LOOKS // 4)}
    assert found == {True} and len(times) > 20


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
