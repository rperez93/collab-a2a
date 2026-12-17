"""T_60789ecd1e22: `collab host --resume` against a session whose hub is still
running started a second hub beside it, and hub.json named only one of them."""

from __future__ import annotations

import io
import os
import subprocess
import sys
from contextlib import redirect_stderr, redirect_stdout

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
        assert "the hub did not come up" in said and "hub.log" in said, said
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
def spawn(cfg, *a, **k):
    with open(record, "a") as fh:
        fh.write(json.dumps({"pid": os.getpid(), "port": cfg.port,
                             "invite": cfg.invite}) + "\n")
    return 0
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


def test_two_resumes_started_together_both_spawn_a_hub_on_different_ports(
        tmp_path, monkeypatch):
    """KNOWN FAULT, PINNED AS FOUND (lead's open item from M5.6). Two `collab
    host --resume` of one stopped host, started together, each pass the
    «already has a running hub» check — neither hub is up yet — and each
    spawns one, on the port it picked for itself. `hub.lock` makes one of the
    two hubs exit, but which one hub.json's port names is a race. The invite
    no longer diverges (M5.6): both resumes agree on one live invite.

    This test states what happens today so a fix has something to turn
    around: when resume itself becomes single-flight, the spawn count below
    becomes 1 and this assertion has to be inverted, not deleted.
    """
    import json
    import time as real_time

    import collab
    from pathlib import Path
    from collab.server.store import Store

    _setup(tmp_path, monkeypatch)
    cfg = create_session("alice", 9000)
    record = tmp_path / "spawned.jsonl"
    src = str(Path(collab.__file__).resolve().parent.parent)
    go = real_time.time() + 1.5
    children = [subprocess.Popen(
        [sys.executable, "-c", _RESUME_IN_A_CHILD, str(tmp_path), cfg.session_id,
         str(go), str(record)], cwd=tmp_path, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, text=True, env={**os.environ, "PYTHONPATH": src})
        for _ in range(2)]
    for child in children:
        out, err = child.communicate(timeout=120)
        assert child.returncode == 0, err
    spawned = [json.loads(line) for line in record.read_text().splitlines()]
    assert len(spawned) == 2, "the race was not reached; both should have spawned"
    assert spawned[0]["port"] != spawned[1]["port"], "each picked its own free port"
    assert spawned[0]["invite"] == spawned[1]["invite"], "M5.6: one invite, not two"
    on_disk = HubConfig.load(cfg.session_id, cfg.home)
    assert on_disk.port in {s["port"] for s in spawned}
    store = Store(cfg.db_path)
    try:
        assert store.invite_state(on_disk.invite) == "live"
    finally:
        store.close()
