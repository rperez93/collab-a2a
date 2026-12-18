"""T_60789ecd1e22: `collab host --resume` against a session whose hub is still
running started a second hub beside it, and hub.json named only one of them."""

from __future__ import annotations

import contextlib
import io
import os
import subprocess
import sys
from contextlib import redirect_stderr, redirect_stdout

import pytest

from collab import cli, config
from collab.client.exclusive import stamp_for
from collab.server import session as session_mod
from collab.server.session import HubConfig, create_session


def _setup(tmp_path, monkeypatch):
    monkeypatch.setenv("COLLAB_CONFIG", str(tmp_path / "config.json"))
    monkeypatch.setenv("COLLAB_PEERS_DIR", str(tmp_path / "peers"))
    monkeypatch.setenv("COLLAB_HOME", str(tmp_path / ".collab"))
    monkeypatch.setenv("COLLAB_NO_TUNNEL", "1")
    monkeypatch.delenv("COLLAB_NAME", raising=False)
    config._CACHE.clear()
    (tmp_path / ".git").mkdir()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(config, "repo_root", lambda cwd=None: tmp_path)


def test_a_hub_that_never_comes_up_says_its_last_words(tmp_path, monkeypatch):
    """«See the log» is no answer when the log's directory is gone before anybody looks.

    A full test run failed on «the hub did not come up», once, under load, and
    the temporary directory holding hub.log had been rotated away by the time
    the result was read: port taken, import failed or merely slow could not be
    told apart. The command now prints the log's last lines itself, scrubbed.
    """
    _setup(tmp_path, monkeypatch)
    cfg = create_session("alice", 9000)
    monkeypatch.setattr(session_mod, "spawn_hub", lambda *a, **k: 0)     # a hub that never answers
    (cfg.dir / "hub.log").write_text(
        "starting\nERROR: [Errno 98] address already in use \x1b[2J\n", encoding="utf-8")
    import time as real_time
    ticks = iter(range(0, 10_000, 20))
    monkeypatch.setattr(cli, "time", type("T", (), {
        "time": staticmethod(lambda: real_time.time() + next(ticks)),
        "__getattr__": lambda self, name: getattr(real_time, name)})())
    out = io.StringIO()
    with redirect_stdout(out), redirect_stderr(out):
        cli.main(["host", "--resume", cfg.session_id, "--no-daemon", "--no-update-check", "--no-tunnel"])
    said = out.getvalue()
    assert "the hub did not come up" in said
    assert "address already in use" in said, said
    assert "\x1b" not in said, "a log line is printed scrubbed, never raw"


def test_a_hub_that_exits_at_once_is_not_waited_on_for_forty_five_seconds(tmp_path, monkeypatch):
    """The port is chosen here and bound in the hub, a moment later; another hub can take it in the gap.

    The hub then exits within a second, and the wait asked only «does it
    answer»: a one-second failure cost the whole 45 and said only «did not
    come up». The clock is NOT skipped in this test – the point is that the
    command returns promptly on its own.
    """
    import time as real_time
    _setup(tmp_path, monkeypatch)
    cfg = create_session("alice", 9000)
    (cfg.dir / "hub.log").write_text("ERROR: [Errno 98] address already in use\n", encoding="utf-8")

    def dies_at_once(config, env, log):
        gone = subprocess.Popen([sys.executable, "-c", "pass"])
        stamp = stamp_for(gone.pid)
        gone.wait()
        fresh = HubConfig.load(config.session_id, config.home)
        fresh.pid, fresh.pid_stamp = gone.pid, (stamp.encode() if stamp else "")
        fresh.save()
        return gone.pid
    monkeypatch.setattr(session_mod, "spawn_hub", dies_at_once)
    out = io.StringIO()
    began = real_time.monotonic()
    with redirect_stdout(out), redirect_stderr(out):
        cli.main(["host", "--resume", cfg.session_id, "--no-daemon", "--no-update-check", "--no-tunnel"])
    took = real_time.monotonic() - began
    said = out.getvalue()
    assert "the hub exited before it came up" in said and "address already in use" in said, said
    assert took < 15, f"waited {took:.1f} s on a hub that had already exited"


def test_a_hub_still_exiting_after_kill_does_not_block_the_resume(tmp_path, monkeypatch):
    """`collab kill`, then `collab host --resume` at once: the old hub is still
    exiting. The resume waits a bounded moment for it instead of refusing."""
    _setup(tmp_path, monkeypatch)
    cfg = create_session("alice", 9000)
    exiting = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(1)"])
    try:
        cfg.pid, cfg.pid_stamp = exiting.pid, stamp_for(exiting.pid).encode()
        cfg.save()
        spawned = []
        monkeypatch.setattr(session_mod, "spawn_hub", lambda *a, **k: spawned.append(a) or 0)
        # The stand-in never comes up, so host gives up waiting. Its 45 s
        # wall-clock deadline is skipped forward; the settle wait above it
        # uses the monotonic clock and stays real.
        import time as real_time
        ticks = iter(range(0, 10_000, 20))
        monkeypatch.setattr(cli, "time", type("T", (), {
            "time": staticmethod(lambda: real_time.time() + next(ticks)),
            "__getattr__": lambda self, name: getattr(real_time, name)})())
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(out):
            cli.main(["host", "--resume", cfg.session_id, "--no-daemon",
                      "--no-update-check", "--no-tunnel"])
        said = out.getvalue()
        assert "already has a running hub" not in said
        assert len(spawned) == 1, "the resume went ahead once the old hub had gone"
        # And a hub that never comes up is named, not a NameError (regression
        # from #202, which dropped the variable this message reads).
        # The stand-in records no new pid, so the record still names the old
        # hub, which has exited: said as «exited before it came up».
        assert ("the hub exited before it came up" in said or "the hub did not come up" in said), said
        assert "hub.log" in said, said
    finally:
        exiting.kill()
        exiting.wait()


def test_resuming_a_session_whose_hub_is_alive_is_refused(tmp_path, monkeypatch):
    monkeypatch.setenv("COLLAB_CONFIG", str(tmp_path / "config.json"))
    monkeypatch.setenv("COLLAB_PEERS_DIR", str(tmp_path / "peers"))
    monkeypatch.setenv("COLLAB_HOME", str(tmp_path / ".collab"))
    monkeypatch.setenv("COLLAB_NO_TUNNEL", "1")
    monkeypatch.delenv("COLLAB_NAME", raising=False)
    config._CACHE.clear()
    (tmp_path / ".git").mkdir()
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(config, "repo_root", lambda cwd=None: tmp_path)
    cfg = create_session("alice", 9000)
    running = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        cfg.pid, cfg.pid_stamp = running.pid, stamp_for(running.pid).encode()
        cfg.save()
        spawned = []
        monkeypatch.setattr(session_mod, "spawn_hub", lambda *a, **k: spawned.append(a) or 0)
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(out):
            code = cli.main(["host", "--resume", cfg.session_id, "--no-daemon",
                             "--no-update-check", "--no-tunnel"])
        assert code == 1, out.getvalue()
        assert spawned == [], "no second hub is started"
        assert "already has a running hub" in out.getvalue()
        assert HubConfig.load(cfg.session_id, cfg.home).pid == running.pid
    finally:
        running.kill()
        running.wait()


_RESUME_IN_A_CHILD = r'''
import io, json, os, sys, time
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from collab import cli, config
from collab.server import session as session_mod
root, sid, go, record = sys.argv[1], sys.argv[2], float(sys.argv[3]), sys.argv[4]
config.repo_root = lambda cwd=None: Path(root)
real_spawn = session_mod.spawn_hub
def spawn(cfg, env, log, *a, **k):
    # The REAL spawn_hub, recording a live pid and stamp in hub.json exactly
    # as it does for a hub, with a sleeper standing in for the hub process: a
    # second resume arriving after this sees a running hub and must refuse.
    pid = real_spawn(cfg, env, log, [sys.executable, "-c", "import time; time.sleep(20)"])
    with open(record, "a") as fh:
        fh.write(json.dumps({"by": os.getpid(), "pid": pid, "port": cfg.port,
                             "invite": cfg.invite}) + "\n")
    return pid
session_mod.spawn_hub = spawn
real = time
ticks = iter(range(0, 10_000, 20))
cli.time = type("T", (), {"time": staticmethod(lambda: real.time() + next(ticks)),
                          "__getattr__": lambda self, n: getattr(real, n)})()
while real.time() < go:
    pass
out = io.StringIO()
with redirect_stdout(out), redirect_stderr(out):
    code = cli.main(["host", "--resume", sid, "--no-daemon", "--no-update-check",
                     "--no-tunnel"])
print(code)
'''


def _race(tmp_path, monkeypatch, pairs: int) -> list[dict]:
    """Run `pairs` pairs of simultaneous resumes, each pair on its own session.
    Returns, per pair, the spawns it recorded and the invite state on disk."""
    import json
    import signal
    import time as real_time

    import collab
    from pathlib import Path
    from collab.server.store import Store

    _setup(tmp_path, monkeypatch)
    src = str(Path(collab.__file__).resolve().parent.parent)
    results = []
    for n in range(pairs):
        cfg = create_session("alice", 9000)
        record = tmp_path / f"spawned-{n}.jsonl"
        go = real_time.time() + 1.5
        children = [subprocess.Popen(
            [sys.executable, "-c", _RESUME_IN_A_CHILD, str(tmp_path), cfg.session_id,
             str(go), str(record)], cwd=tmp_path, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True, env={**os.environ, "PYTHONPATH": src})
            for _ in range(2)]
        for child in children:
            _, err = child.communicate(timeout=120)
            assert child.returncode == 0, err
        spawned = ([json.loads(line) for line in record.read_text().splitlines()]
                   if record.exists() else [])
        # The sleepers standing in for hubs were started by this test's own
        # children: end exactly those, by the pids they recorded.
        for one in spawned:
            with contextlib.suppress(OSError):
                os.kill(one["pid"], signal.SIGTERM)
        on_disk = HubConfig.load(cfg.session_id, cfg.home)
        store = Store(cfg.db_path)
        try:
            state = store.invite_state(on_disk.invite)
        finally:
            store.close()
        results.append({"spawned": spawned, "invite_state": state})
    return results


def test_two_simultaneous_resumes_always_leave_a_working_invite(tmp_path, monkeypatch):
    """What M5.6 guarantees, whatever else the race does: at most two spawns,
    and the invite hub.json names is one the database accepts."""
    for pair in _race(tmp_path, monkeypatch, pairs=3):
        assert 1 <= len(pair["spawned"]) <= 2
        assert pair["invite_state"] == "live"


def test_two_simultaneous_resumes_spawn_one_hub(tmp_path, monkeypatch):
    """Two `collab host --resume` of one stopped session, started together, spawn ONE hub.

    This was a known fault, measured before it was fixed: both resumes passed
    the «already has a running hub» check and both spawned — 16 of 20 pairs,
    with the real `spawn_hub` recording a live pid and stamp. The hub's own
    lock made one exit, so what a person saw was a hub that started and died.
    `cli.cmd_host` now holds `session.resume_lock` across «check, resume,
    spawn»; the second command waits, finds the hub the first one spawned, and
    uses it.

    Five pairs. At the measured rate the chance that an unfixed resume passes
    all five by luck is 0.2⁵, about 3 in 10,000 — so a regression fails here
    for the reason this names, not by chance.
    """
    for pair in _race(tmp_path, monkeypatch, pairs=5):
        assert len(pair["spawned"]) == 1, pair["spawned"]
