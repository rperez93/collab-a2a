"""«Is a daemon running» and «may I kill this» are not the same question.

`stop_orphans` runs from `collab host` and `collab join` with no flag and no
prompt, escalates to SIGKILL, and reports what it did afterwards. It reaped
whatever `is_running` believed — and `is_running` believes a pid file with no
start time, because it must: such a file was written by a collab from before
the lock existed, and calling it an impostor would make an upgrade look like a
crash and start a second daemon on top of a working one.

That is the right answer to «should I start one» and no answer at all to «may I
signal it». Nor does it age out: a directory that starts a daemon again gains a
lock and is safe from that moment, but the directories this reaps are the ones
where a daemon will never start again — that is what makes them orphans, and
their bare pid files stay bare for ever.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time

import pytest

from collab.client import daemon as d
from collab.client import exclusive
from collab.config import SessionProfile

HAVE_PROC = os.path.isdir("/proc/self")


def _signals(monkeypatch):
    """Record the real signals, letting the liveness probes through."""
    sent: list[tuple[int, int]] = []
    real = os.kill
    monkeypatch.setattr(
        os, "kill",
        lambda pid, sig: sent.append((pid, sig)) if sig else real(pid, sig))
    return sent


def test_a_bare_pid_file_is_not_permission_to_signal(profile, monkeypatch):
    """The shape every pre-lock collab wrote, naming a live stranger."""
    (profile.dir / "daemon.pid").write_text(f"{os.getpid()}\n")

    assert d.is_running(profile) == os.getpid(), \
        "and it must still be believed for the purpose of not starting a second"
    assert d.provably_ours(profile) is None

    sent = _signals(monkeypatch)
    assert d.stop_orphans(profile.home, keep="other") == []
    assert sent == [], "an unidentified process was signalled"


def test_a_start_time_that_matches_is_permission(profile, monkeypatch):
    """An honest record identifies its process, so this one may be stopped."""
    (profile.dir / "daemon.pid").write_text(exclusive.stamp())

    assert d.provably_ours(profile) == os.getpid()

    sent = _signals(monkeypatch)
    d.stop_orphans(profile.home, keep="other")
    assert (os.getpid(), 15) in sent


def test_a_held_lock_is_no_permission_for_a_pid_that_began_at_another_time(profile):
    """A listener takes the lock and then writes its pid. Until then the file names the one before, and its number may be
    somebody else's by now: a join ended that process (2026-12-22)."""
    stranger = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    held = subprocess.Popen([sys.executable, "-c", "import fcntl, sys, time; f = open(sys.argv[1], 'a'); fcntl.flock(f, fcntl.LOCK_EX);"
                             "print(1, flush=True); time.sleep(60)", str(profile.dir / exclusive.LOCK_FILE)], stdout=subprocess.PIPE)
    try:
        held.stdout.readline()
        assert exclusive.taken(profile.dir) is True
        (profile.dir / "daemon.pid").write_text(f"{stranger.pid}\n1\n")
        assert d.provably_ours(profile) is None
        (profile.dir / "daemon.pid").write_text(f"{stranger.pid}\n{exclusive.started_at(stranger.pid)}\n")
        assert d.provably_ours(profile) == stranger.pid
    finally:
        for one in (held, stranger):
            one.kill()
            one.wait()


def test_a_held_lock_is_permission_only_where_no_start_time_can_be_read(profile, monkeypatch):
    """A bare number beside a held lock: whoever holds it writes when it began, so this is somebody's from before (R30-4)."""
    lock = exclusive.DaemonLock(profile.dir)
    assert lock.acquire()
    try:
        (profile.dir / "daemon.pid").write_text(f"{os.getpid()}\n")
        assert d.provably_ours(profile) is None
        monkeypatch.setattr(exclusive, "started_at", lambda pid: "")
        assert d.provably_ours(profile) == os.getpid()
    finally:
        lock.release()


def test_the_same_number_and_start_time_in_another_boot_are_somebody_else(profile):
    """Ticks count from the boot, and so do pids: after a restart both can come round again (R30-4)."""
    path, here = profile.dir / "daemon.pid", exclusive.stamp_for()
    path.write_text(here.text())
    assert d.provably_ours(profile) == os.getpid()
    path.write_text(exclusive.Stamp(here.pid, here.started, "00000000-0000-0000-0000-000000000000").text())
    assert d.provably_ours(profile) is None
    path.write_text(exclusive.Stamp(here.pid, here.started, "").text())
    assert d.provably_ours(profile) == os.getpid(), "an older collab wrote no boot, and the start time agrees"


def test_a_start_time_that_does_not_match_is_not(profile):
    """The reuse case: alive, and not the process the record was about."""
    (profile.dir / "daemon.pid").write_text(f"{os.getpid()}\n1\n")

    assert d.provably_ours(profile) is None


def _stands_in_for_a_daemon(session_id, home):
    """A process presenting what `spawn_daemon` presents: the module and the
    session id in its argv, COLLAB_HOME pinned in its environment."""
    child = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(30)",
         "collab.daemon_main", session_id],
        env={**os.environ, "COLLAB_HOME": str(home)})
    # UNTIL IT PRESENTS THEM. `Popen` returns once the child has been started,
    # which is not the same moment its command line and environment can be
    # read back from /proc: while an image is being replaced both read as
    # empty. Asked in that window, `provably_ours` answers None — correctly,
    # it withholds permission whenever it cannot read — and this test failed
    # one run in six on a loaded machine, and once in a full run. What is
    # under test is a SETTLED orphan, so wait for one; five seconds is the
    # bound, not the expectation.
    import time
    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        if ("collab.daemon_main" in exclusive.argv(child.pid)
                and exclusive.environ(child.pid).get("COLLAB_HOME") == str(home)):
            break
        time.sleep(0.01)
    return child


@pytest.mark.skipif(not HAVE_PROC, reason="needs /proc/<pid>/cmdline")
def test_a_process_that_names_itself_our_daemon_may_still_be_reaped(profile):
    """So a genuine pre-lock orphan is not merely spared — it is still cleared.

    All three of the things `spawn_daemon` sets have to be there, which is what
    the stand-in presents. A stranger that inherited the number has none.
    """
    child = _stands_in_for_a_daemon(profile.session_id, profile.home)
    try:
        (profile.dir / "daemon.pid").write_text(f"{child.pid}\n")

        assert d.provably_ours(profile) == child.pid
        assert d.stop_orphans(profile.home, keep="other") == ["s"]
        assert not d._alive(child.pid)
    finally:
        child.kill()
        child.wait()


@pytest.mark.skipif(not HAVE_PROC, reason="needs /proc/<pid>/environ")
def test_another_checkouts_daemon_for_the_same_session_is_not_ours(
        tmp_path, monkeypatch):
    """Two homes may legitimately share a session id, and two do here today.

    A host and a guest in different working copies is the arrangement `peers`
    exists to support. On the argv alone the sibling's LIVE daemon matched by
    construction, every time — not by unlucky reuse — so `stop_orphans` in one
    checkout reaped the listener in the other. The scan never leaves this home;
    the check it trusted did not know which home it was looking at.

    Sharpest form of it: without this arm that daemon is unidentifiable and
    nothing is signalled. The arm was the only thing granting permission, so
    it made collab's own daemons the preferred casualty of a test meant to
    spare everyone else's.
    """
    monkeypatch.setenv("COLLAB_PEERS_DIR", str(tmp_path / "peers"))
    theirs = tmp_path / "their-checkout" / ".collab"
    ours = tmp_path / "our-checkout" / ".collab"
    (ours / "sessions" / "s_shared").mkdir(parents=True)
    mine = SessionProfile(session_id="s_shared", url="http://h/", name="us",
                          host_name="them", token="t", home=str(ours))
    mine.save()

    child = _stands_in_for_a_daemon("s_shared", theirs)
    try:
        (mine.dir / "daemon.pid").write_text(f"{child.pid}\n")

        assert d.provably_ours(mine) is None
        assert d.stop_orphans(mine.home, keep="other") == []
        assert d._alive(child.pid), "another checkout's listener was killed"
    finally:
        child.kill()
        child.wait()


@pytest.mark.skipif(not HAVE_PROC, reason="needs /proc/<pid>/cmdline")
def test_naming_another_sessions_daemon_is_not_permission(profile):
    """Both halves are read, not just the module: one repo's `join` must not
    reap another repo's listener because both are collab daemons."""
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)",
                              "collab.daemon_main", "s_somebody_else"])
    try:
        (profile.dir / "daemon.pid").write_text(f"{child.pid}\n")

        assert d.provably_ours(profile) is None
    finally:
        child.kill()
        child.wait()


def test_stopping_by_name_still_works_on_a_pre_lock_daemon(profile, tmp_path):
    """The recovery this leaves the user must actually be there.

    `stop_orphans` declines to reap what it cannot identify, so `collab daemon
    stop` — a person naming a session — has to keep working on exactly those,
    which is why `stop` asks `is_running` and not `provably_ours`.
    """
    ready = tmp_path / "ready"
    child = subprocess.Popen(
        [sys.executable, "-c",
         "import sys, time; open(sys.argv[1], 'w').close(); time.sleep(30)",
         str(ready)])
    try:
        deadline = time.time() + 10
        while not ready.exists() and time.time() < deadline:
            time.sleep(0.01)
        (profile.dir / "daemon.pid").write_text(f"{child.pid}\n")

        assert d.stop(profile) is True
        assert not d._alive(child.pid)
    finally:
        child.kill()
        child.wait()


@pytest.mark.parametrize("what, locked, stopped", [
    ("bare", True, False), ("another start", True, False), ("another boot", True, False), ("its own stamp", True, True),
    ("bare", False, True)])
def test_a_person_who_asks_for_a_stop_ends_no_process_that_the_file_shows_to_be_another(profile, monkeypatch, capsys, what, locked, stopped):
    """`collab daemon stop` went by the held lock alone, and ended whatever had the number in the file. A bare number with
    no lock is still a listener from before the lock, and a person who asks is obeyed."""
    from collab import cli
    here = exclusive.stamp_for()
    (profile.dir / "daemon.pid").write_text({
        "bare": f"{os.getpid()}\n", "another start": f"{os.getpid()}\n1\n{here.boot}\n", "its own stamp": here.text(),
        "another boot": exclusive.Stamp(here.pid, here.started, "00000000-0000-0000-0000-000000000000").text()}[what])
    lock = exclusive.DaemonLock(profile.dir) if locked else None
    if lock:
        assert lock.acquire()
    sent = _signals(monkeypatch)
    monkeypatch.setattr(d.time, "sleep", lambda s: None)
    monkeypatch.setattr(cli.SessionProfile, "current", classmethod(lambda c: profile))
    try:
        code = cli.main(["daemon", "stop"])
        said = capsys.readouterr()
        assert ((os.getpid(), 15) in sent) is stopped and bool(sent) is stopped
        assert (code == 0) is stopped and ("nothing was stopped" in said.out + said.err) is not stopped
    finally:
        if lock:
            lock.release()
