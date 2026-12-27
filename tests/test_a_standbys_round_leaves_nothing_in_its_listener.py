"""A round of a standby's copy is made in a process that ends with it (`collab.standby_round`), and with its listener however that ends.

Made in the listener it left the library a copy is sealed with, and the heaps of its threads: 49.4 MiB before, 61.2 within five minutes, of 57.2 allowed.
"""
from __future__ import annotations

import compileall
import json
import os
import resource
import signal
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

import collab
from collab import standby_round
from collab.client import standby
from collab.server.replica import ReplicaError
from test_a_planned_handoff_loses_nothing import _until, no_real_prompt, world  # noqa: F401 – two are fixtures

SRC = str(Path(collab.__file__).resolve().parents[1])
linux = pytest.mark.skipif(not Path("/proc/self/status").exists(), reason="read from /proc")


@pytest.fixture
def bob(world, monkeypatch):  # noqa: F811
    world.standby(serve=False)
    monkeypatch.setenv("PYTHONPATH", SRC)
    return world.bob


def _instead(monkeypatch, tmp_path, code: str) -> None:
    """`code` in the place of the round's own module; `sys.argv[-1]` is the parent's number, as there."""
    program = tmp_path / "python"
    program.write_text(f"#!/bin/sh\nshift 2\nexec {sys.executable} -c '{textwrap.dedent(code)}' \"$@\"\n")
    program.chmod(0o755)
    monkeypatch.setattr(standby_round.sys, "executable", str(program))


def _alive(pid: int) -> bool:
    try:
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] not in "ZX"
    except OSError:
        return False


# --- what it does --------------------------------------------------------------------------------------

def test_the_round_is_the_same_and_its_caller_loads_nothing_for_it(world, bob):  # noqa: F811
    before = standby.Replica(world.here, "s_test").state()
    assert world.say("cal", "one more")
    done = subprocess.run([sys.executable, "-c", textwrap.dedent("""
        import json, sys
        from collab.config import SessionProfile
        from collab import standby_round
        said = standby_round.apart(SessionProfile.load("s_test"))
        print(json.dumps([said, [m for m in sys.modules if m.startswith("cryptography")]]))""")],
                          env={**os.environ, "COLLAB_HOME": bob.home}, capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    said, loaded = json.loads(done.stdout)
    after = standby.Replica(world.here, "s_test").state()
    assert said == {"seq": after.seq, "ready": True} and after.seq > before.seq and loaded == []


def test_a_refusal_comes_back_under_its_own_code_and_words(world, bob):  # noqa: F811
    with standby.Replica(world.here, "s_test").alone():     # another round has the copy
        with pytest.raises(ReplicaError) as refused:
            standby_round.apart(bob)
    assert (refused.value.code, refused.value.detail) == ("round_running", "another round is bringing this copy up to date")


def test_it_is_given_no_secret_and_nothing_it_has_no_use_for(bob, monkeypatch, tmp_path):
    for name in ("ANTHROPIC_API_KEY", "GITHUB_TOKEN", "COLLAB_TOKEN"):
        monkeypatch.setenv(name, "canary")
    seen = tmp_path / "seen"
    _instead(monkeypatch, tmp_path, f"""
        import json, os, sys
        open("{seen}", "w").write(json.dumps([sys.argv, dict(os.environ)]))
        print(json.dumps(dict(seq=1, ready=True)))""")
    assert standby_round.apart(bob) == {"seq": 1, "ready": True}
    argv, env = json.loads(seen.read_text())
    assert "canary" not in str((argv, env)) and bob.token not in str((argv, env))
    assert argv[1:] == ["s_test", "600", str(os.getpid())] and env["COLLAB_HOME"] == bob.home
    # What the suite itself puts into every program it starts aside (`conftest`).
    more = {k for k in env if k not in standby_round.KEPT and not k.startswith(("PYTHONFAULT", "TESTS_"))}
    assert more <= {"COLLAB_HOME", "PWD", "OLDPWD", "SHLVL", "_", "LC_CTYPE"}


# --- one that does not do what it should ------------------------------------------------------------------

@pytest.mark.parametrize("code, seconds, why, most, ended", [
    ("import os, signal; os.kill(os.getpid(), signal.SIGTERM)", 60, "round_failed", 5, -15),
    ("print(chr(123))", 60, "round_failed", 5, 0),
    ("print([1])", 60, "round_failed", 5, 0),
    ("import os\nwhile True: os.write(1, b\"x\" * 65536)", 60, "round_failed", 5, -9),
    ("import time; time.sleep(60)", 0, "too_slow", 4, -9),
    ("import os, time; os.close(1); time.sleep(60)", 60, "round_failed", 9, -9),
], ids=["it dies", "half an answer", "no answer of ours", "it floods", "it says nothing", "it closes its mouth and stays"])
def test_a_round_that_goes_wrong_is_a_failed_round_and_costs_the_listener_nothing(bob, monkeypatch, tmp_path, code, seconds, why, most, ended):
    """The flood is read for eight kilobytes and ended. What each cost the caller is printed."""
    monkeypatch.setattr(standby_round, "GRACE", 1.0)
    _instead(monkeypatch, tmp_path, code)
    began, spent = time.monotonic(), resource.getrusage(resource.RUSAGE_SELF)
    with pytest.raises(ReplicaError) as failed:
        standby_round.apart(bob, seconds=seconds)
    now = resource.getrusage(resource.RUSAGE_SELF)
    print(f"\n{time.monotonic() - began:.2f} s, {now.ru_utime + now.ru_stime - spent.ru_utime - spent.ru_stime:.3f} s of processor time, "
          f"{now.ru_maxrss - spent.ru_maxrss} KiB more at most")
    assert f"(exit {ended})" in failed.value.detail, "it did not fail by the fault it was given"
    assert failed.value.code == why and time.monotonic() - began < most
    assert now.ru_utime + now.ru_stime - spent.ru_utime - spent.ru_stime < 0.5 and now.ru_maxrss - spent.ru_maxrss < 8 * 1024
    assert not standby_round._running


@linux
def test_what_a_round_left_in_its_group_goes_with_it(bob, monkeypatch, tmp_path):
    left = tmp_path / "left"
    _instead(monkeypatch, tmp_path, f"""
        import json, subprocess
        one = subprocess.Popen(["sleep", "60"], stdout=subprocess.DEVNULL)
        open("{left}", "w").write(str(one.pid))
        print(json.dumps(dict(seq=1, ready=True)))""")
    standby_round.apart(bob)
    _until(lambda: not _alive(int(left.read_text())), 5)


# --- the listener's end ---------------------------------------------------------------------------------------

@linux
@pytest.mark.parametrize("how", ["killed", "killed, where the system does not tell", "stopped"])
def test_a_round_ends_with_its_listener_however_that_ends(bob, tmp_path, how):
    """A listener that was killed can end nothing itself, and a round may last ten minutes. The second case is macOS: only the look at who the parent is."""
    pid = tmp_path / "pid"
    deaf = "import ctypes; ctypes.CDLL = None; " if "system" in how else ""
    program = tmp_path / "python"
    program.write_text(f"#!/bin/sh\nshift 2\nexec {sys.executable} -c '{deaf}import os, sys, time; from collab import standby_round as r; "
                       f"r._tie_to(int(sys.argv[-1])); open(\"{pid}\", \"w\").write(str(os.getpid())); time.sleep(60)' \"$@\"\n")
    program.chmod(0o755)
    listener = subprocess.Popen([sys.executable, "-c", textwrap.dedent(f"""
        import sys, threading, time
        from collab.config import SessionProfile
        from collab import standby_round
        p = SessionProfile.load("s_test")
        standby_round.sys.executable = {str(program)!r}
        threading.Thread(target=lambda: standby_round.apart(p), daemon=True).start()
        sys.stdin.readline()""")], env={**os.environ, "COLLAB_HOME": bob.home}, stdin=subprocess.PIPE, stderr=subprocess.DEVNULL)
    try:
        round_ = int(_until(lambda: pid.exists() and pid.read_text(), 20))
        assert _alive(round_)
        if how == "stopped":
            listener.stdin.write(b"\n")
            listener.stdin.flush()
        else:
            listener.send_signal(signal.SIGKILL)
        _until(lambda: not _alive(round_), 5)
    finally:
        listener.kill()
        listener.wait()


# --- the whole of it --------------------------------------------------------------------------------------------

@linux
def test_the_listener_of_a_standby_holds_the_60_mb_and_keeps_its_copy_up(world, tmp_path):  # noqa: F811
    """A real listener that becomes the standby while it runs. Its copy is brought up to date by it, and it has neither the library nor more than it may hold.
    Measured: 46.4 MiB before and 48.7 after two rounds. With the rounds made in it, in another run: 49.4 before and 58.6 a minute later."""
    compileall.compile_dir(Path(collab.__file__).parent, quiet=2)
    bob, own = world.bob, tmp_path / "own"
    own.mkdir()
    (own / "config.json").write_text(json.dumps({"worker_auto_start": False, "proxy": "off"}))
    env = {"PATH": "/usr/bin:/bin", "HOME": str(own), "LANG": "C.UTF-8", "PYTHONPATH": SRC, "COLLAB_HOME": bob.home, "COLLAB_CONFIG": str(own / "config.json"),
           "COLLAB_STATE_DIR": str(own / "state"), "COLLAB_PEERS_DIR": str(own / "peers"), "COLLAB_NO_WORKER": "1", "COLLAB_NO_TUNNEL": "1"}
    with (own / "log").open("w") as log:
        listener = subprocess.Popen([sys.executable, "-m", "collab.daemon_main", "s_test"], env=env, cwd=own, stdout=log, stderr=log,
                                    stdin=subprocess.DEVNULL, start_new_session=True)

    def whole() -> float:
        return next(int(line.split()[1]) / 1024 for line in Path(f"/proc/{listener.pid}/status").read_text().splitlines() if line.startswith("VmRSS:"))

    def copied() -> int:
        return standby.Replica(world.here, "s_test").state().seq
    try:
        _until(lambda: world.ids["bob"] in world.app.state.hub.connected(), 60)
        time.sleep(5)
        before = whole()
        world.standby(serve=False)                           # its first round is the command's
        for n in range(2):
            said = world.say("cal", f"line {n}")
            _until(lambda: copied() >= said, 150)            # and these are the listener's, a minute apart
        time.sleep(1)
        after, maps = whole(), Path(f"/proc/{listener.pid}/maps").read_text()
        print(f"\n{before:.1f} MiB before it was the standby, {after:.1f} after two rounds of its own")
        assert listener.poll() is None and "cryptography" not in maps
        assert after <= 60_000_000 / 1024 / 1024 and after - before < 3
    finally:
        listener.terminate()
        listener.wait(20)
