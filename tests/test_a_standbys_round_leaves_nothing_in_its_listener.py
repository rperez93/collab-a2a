"""A round of a standby's copy is made in a process that ends with it (`collab.standby_round`), and with its listener however that ends.

Made in the listener it left the library a copy is sealed with, and the heaps of its threads: 49.4 MiB before, 61.2 within five minutes, of 57.2 allowed.
"""
from __future__ import annotations

import compileall
import json
import os
import resource
import signal
import socket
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
    program.write_text(f"#!/bin/sh\nwhile [ \"$1\" != collab.standby_round ]; do shift; done; shift\nexec {sys.executable} -c '{textwrap.dedent(code)}' \"$@\"\n")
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
    more = {k for k in env if k not in standby_round.KEPT and not k.startswith(("PYTHONFAULT", "TESTS_")) and k != "COLLAB_NO_UPDATE_CHECK"}
    assert more <= {"COLLAB_HOME", "PWD", "OLDPWD", "SHLVL", "_", "LC_CTYPE"}


# --- one that does not do what it should ------------------------------------------------------------------

@pytest.mark.parametrize("code, seconds, why, most, ended", [
    ("import os, signal; os.kill(os.getpid(), signal.SIGTERM)", 60, "round_failed", 5, -15),
    ("print(chr(123))", 60, "round_failed", 5, 0),
    ("print([1])", 60, "round_failed", 5, 0),
    ("import os\nwhile True: os.write(1, b\"x\" * 65536)", 60, "round_failed", 5, -9),
    ("import time; time.sleep(60)", 0, "too_slow", 4, -9),
    ("import os, time; os.close(1); time.sleep(60)", 60, "round_failed", 5, -9),
    ("import os\nwhile True: os.write(2, b\"x\" * 65536)", 60, "round_failed", 5, -9),
    ("print(chr(91) * 8000)", 60, "round_failed", 5, 0),
], ids=["it dies", "half an answer", "no answer of ours", "it floods", "it says nothing", "it closes its mouth and stays", "it floods with errors", "only brackets"])
def test_a_round_that_goes_wrong_is_a_failed_round_and_costs_the_listener_nothing(bob, monkeypatch, tmp_path, code, seconds, why, most, ended):
    """The flood is read for eight kilobytes and ended, one of errors for 256. What each cost the caller is printed."""
    monkeypatch.setattr(standby_round, "GRACE", 1.0)
    _instead(monkeypatch, tmp_path, code)
    began, spent = time.monotonic(), resource.getrusage(resource.RUSAGE_SELF)
    with pytest.raises(ReplicaError) as failed:
        standby_round.apart(bob, seconds=seconds)
    now = resource.getrusage(resource.RUSAGE_SELF)
    print(f"\n{time.monotonic() - began:.2f} s, {now.ru_utime + now.ru_stime - spent.ru_utime - spent.ru_stime:.3f} s of processor time")
    assert f"(exit {ended})" in failed.value.detail, "it did not fail by the fault it was given"
    assert failed.value.code == why and time.monotonic() - began < most
    assert now.ru_utime + now.ru_stime - spent.ru_utime - spent.ru_stime < 0.5
    assert len(failed.value.detail) < 600, "what it wrote was kept"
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


def test_why_a_round_could_not_start_is_kept(bob, monkeypatch, tmp_path, caplog):
    """In 2.5.0 the listener made it and its log had the reason. In the first form of this it said «round_failed» and no more."""
    import asyncio
    import logging

    from collab.client.daemon import Daemon
    _instead(monkeypatch, tmp_path, "import sys\nfor n in range(5000): print(n, file=sys.stderr)\nimport collab_is_not_here")
    with pytest.raises(ReplicaError) as failed:
        standby_round.apart(bob)
    assert "(exit 1)" in failed.value.detail and failed.value.detail.endswith("No module named 'collab_is_not_here'")
    monkeypatch.setattr(standby, "keep_up_apart", lambda profile: standby_round.apart(bob))
    daemon = Daemon.__new__(Daemon)
    daemon.profile = bob
    with caplog.at_level(logging.WARNING):
        asyncio.run(daemon._keep_up_standby())
        asyncio.run(daemon._keep_up_standby())
    said, = [r.getMessage() for r in caplog.records if "copy of the session" in r.getMessage()]
    assert "(round_failed)" in said and "collab_is_not_here" in said and len(said) < 700


def test_what_a_round_needs_to_start_and_to_reach_its_host_reaches_it(bob, monkeypatch, tmp_path):
    """A standby behind a proxy, with a certificate or settings of its own, or on a Python that finds its parts by a variable, would have stopped copying."""
    needs = ("HTTPS_PROXY", "https_proxy", "NO_PROXY", "ALL_PROXY", "SSL_CERT_FILE", "SSL_CERT_DIR", "COLLAB_CONFIG", "COLLAB_STATE_DIR", "COLLAB_PEERS_DIR",
             "LD_LIBRARY_PATH", "PYTHONUSERBASE", "OPENSSL_CONF", "TMPDIR")
    seen = tmp_path / "seen"
    _instead(monkeypatch, tmp_path, f"""
        import json, os, sys
        open("{seen}", "w").write(json.dumps([sys.argv, dict(os.environ), os.getcwd()]))
        print(json.dumps(dict(seq=1, ready=True)))""")
    with monkeypatch.context() as given:
        for name in needs:
            given.setenv(name, f"/the/{name}")
        standby_round.apart(bob, seconds=7)
    argv, env, folder = json.loads(seen.read_text())
    assert {name: env.get(name) for name in needs} == {name: f"/the/{name}" for name in needs}
    assert argv[1:3] == ["s_test", "7"] and folder == os.getcwd()


def test_the_round_is_made_in_the_time_it_was_given(monkeypatch, capsys):
    from types import SimpleNamespace

    from collab.config import SessionProfile
    asked = []
    monkeypatch.setattr(standby_round, "_tie_to", lambda parent: asked.append(parent))
    monkeypatch.setattr(SessionProfile, "load", classmethod(lambda cls, session: SimpleNamespace(id=session)))
    monkeypatch.setattr(standby, "one_round", lambda profile, seconds: asked.append((profile.id, seconds)) or SimpleNamespace(state=SimpleNamespace(seq=4, ready=True)))
    monkeypatch.setattr(sys, "argv", ["standby_round", "s_9", "7.5", "123"])
    assert standby_round.main() == 0
    assert asked == [123, ("s_9", 7.5)] and json.loads(capsys.readouterr().out) == {"seq": 4, "ready": True}


@pytest.mark.parametrize("what", ["COLLAB_HOME", "PYTHONPATH"])
def test_a_home_that_is_written_from_where_the_listener_runs_is_found(world, bob, what):  # noqa: F811
    """`COLLAB_HOME=.collab-bob` is as good as any to a listener. The round looked for it from the copy's own folder, found no session there, and the copy stood
    still for good (the first form of this)."""
    said = world.say("cal", "one more")
    run = Path(bob.home).parent
    env = {**os.environ, "COLLAB_HOME": bob.home, what: os.path.relpath({"COLLAB_HOME": bob.home, "PYTHONPATH": SRC}[what], run)}
    if what == "COLLAB_HOME":                                # and the profile has it as it was written when it joined
        profile = Path(bob.dir) / "profile.json"
        profile.write_text(json.dumps({**json.loads(profile.read_text()), "home": env["COLLAB_HOME"]}))
    done = subprocess.run([sys.executable, "-c", "from collab.client import standby; from collab.config import SessionProfile; "
                                                 "standby.keep_up_apart(SessionProfile.load('s_test'))"],
                          env=env, cwd=run, capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    # A copy may be too young for `keep_up`; then the round itself, by the same way.
    if standby.Replica(world.here, "s_test").state().seq < said:
        done = subprocess.run([sys.executable, "-c", "from collab import standby_round; from collab.config import SessionProfile; "
                                                     "standby_round.apart(SessionProfile.load('s_test'))"],
                              env=env, cwd=run, capture_output=True, text=True, timeout=60)
        assert done.returncode == 0, done.stderr
    assert standby.Replica(world.here, "s_test").state().seq >= said


# --- the listener's end ---------------------------------------------------------------------------------------

@linux
@pytest.mark.parametrize("how", ["killed", "killed, where the system does not tell", "stopped"])
def test_a_round_ends_with_its_listener_however_that_ends(bob, tmp_path, how):
    """A listener that was killed can end nothing itself, and a round may last ten minutes. The second case is macOS: only the look at who the parent is."""
    pid = tmp_path / "pid"
    deaf = "import ctypes; ctypes.CDLL = None; " if "system" in how else ""
    program = tmp_path / "python"
    program.write_text(f"#!/bin/sh\nwhile [ \"$1\" != collab.standby_round ]; do shift; done; shift\nexec {sys.executable} -c '{deaf}import os, sys, time; from collab import standby_round as r; "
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


@linux
def test_the_round_itself_is_tied_to_its_listener(world, bob):  # noqa: F811
    """The round as it is, and not a program in its place: that it CALLS what ties it was held by nothing, and without the call it outlived a killed listener. It is
    at work here, at a host that takes the connection and says nothing."""
    with socket.socket() as silent:
        silent.bind(("127.0.0.1", 0))
        silent.listen(8)
        silent.settimeout(20)
        profile = Path(bob.dir) / "profile.json"
        profile.write_text(json.dumps({**json.loads(profile.read_text()), "url": f"http://127.0.0.1:{silent.getsockname()[1]}"}))
        listener = subprocess.Popen([sys.executable, "-c", textwrap.dedent("""
            import threading, time
            from collab import standby_round
            from collab.config import SessionProfile
            p = SessionProfile.load("s_test")
            threading.Thread(target=lambda: standby_round.apart(p), daemon=True).start()
            while not standby_round._running:
                time.sleep(0.01)
            print(next(iter(standby_round._running)).pid, flush=True)
            time.sleep(60)""")], env={**os.environ, "COLLAB_HOME": bob.home}, stdout=subprocess.PIPE, text=True)
        try:
            round_ = int(listener.stdout.readline())
            held, _ = silent.accept()
            assert _alive(round_)
        finally:
            listener.kill()
            listener.wait()
            listener.stdout.close()
        with held:
            _until(lambda: not _alive(round_), 5)


# --- the whole of it --------------------------------------------------------------------------------------------

@pytest.fixture
def asked_often(monkeypatch):
    """Named before the host is made: it hands out twelve copies a minute, and sixty rounds would take five."""
    from collab.server import replica_routes
    monkeypatch.setattr(replica_routes, "SNAPSHOTS_PER_MINUTE", 1000)


@linux
def test_round_after_round_leaves_nothing_behind(asked_often, world, bob):  # noqa: F811
    """In a process that makes its rounds as the listener does, one after the other, and nothing else; 15 s of it. No listener, whose rounds are a minute apart: HOW MUCH MORE it
    holds is asked here, and what a real one holds in all is asked by the test after this one. TWO THINGS, since the first alone does not see the fault that was here:

    WHAT EACH ROUND LEAVES, after ten to be warm. Over 90 more it was 1.1 MiB on Python 3.13, 0.8 on 3.10 and 0.1 on 3.12, and 0.1 to 1.0 from the 200th to the 400th. 40 KiB for each is
    allowed, 2 MiB for the fifty here: a listener that kept one block of a round would pass that.
    WHAT THE FIRST ONES LEAVE, which stays. Of rounds that are made in the caller that is all there is to see: 13.8, 14.0 and 13.4 MiB by the fortieth, and then no more with
    each than here, where it is 2.9, 3.8 and 3.2."""
    compileall.compile_dir(Path(collab.__file__).parent, quiet=2)
    done = subprocess.run([sys.executable, "-c", textwrap.dedent("""
        import asyncio, functools, sys
        from collab import standby_round
        from collab.client import standby
        from collab.client.daemon import _on_its_own_thread
        from collab.config import SessionProfile
        p = SessionProfile.load("s_test")

        async def rounds(many):
            for _ in range(many):
                await _on_its_own_thread(functools.partial(standby.keep_up, p, now=lambda: 4e9, made=ROUND))
            return next(int(line.split()[1]) / 1024 for line in open("/proc/self/status") if line.startswith("VmRSS:"))

        async def all_of_them():
            print(await rounds(0), await rounds(10), await rounds(50))
        ROUND = standby_round.apart
        asyncio.run(all_of_them())""")],
                          env={**os.environ, "COLLAB_HOME": bob.home}, capture_output=True, text=True, timeout=240)
    assert done.returncode == 0, done.stderr[-3000:]
    before, warm, after = map(float, done.stdout.split())
    print(f"\n{before:.1f} MiB before the first round, {warm:.1f} after ten, {after:.1f} after fifty more")
    assert after - warm < 50 * 40 / 1024 and after - before < 8

@linux
def test_the_listener_of_a_standby_holds_the_60_mb_and_keeps_its_copy_up(world, tmp_path):  # noqa: F811
    """A real listener that becomes the standby while it runs. Its copy is brought up to date by it, and it has neither the library nor more than it may hold.

    BESIDE ANOTHER MEMBER'S, which is no standby and hears the same: a listener is not warm for some minutes and gains 2 MiB by itself, most of it 100 to 150 s after its start, just
    when this looks for the second time. By one difference this was red on GitHub, 3.4 MiB of 3 on Python 3.12 and 3.13, and passed here with 1.8 to 2.3 (2026-12-28).
    So what is held is how much MORE it gains than that one. The fault that it guards against, a round that is made in the listener, took it from 49.4 MiB to 58.6 within a minute."""
    compileall.compile_dir(Path(collab.__file__).parent, quiet=2)

    def listens(who):
        own = tmp_path / f"own-{who.name}"
        own.mkdir()
        (own / "config.json").write_text(json.dumps({"worker_auto_start": False, "proxy": "off"}))
        env = {"PATH": "/usr/bin:/bin", "HOME": str(own), "LANG": "C.UTF-8", "PYTHONPATH": SRC, "COLLAB_HOME": who.home, "COLLAB_CONFIG": str(own / "config.json"),
               "COLLAB_STATE_DIR": str(own / "state"), "COLLAB_PEERS_DIR": str(own / "peers"), "COLLAB_NO_WORKER": "1", "COLLAB_NO_TUNNEL": "1"}
        with (own / "log").open("w") as log:
            return subprocess.Popen([sys.executable, "-m", "collab.daemon_main", "s_test"], env=env, cwd=own, stdout=log, stderr=log,
                                    stdin=subprocess.DEVNULL, start_new_session=True)
    listener, other = listens(world.bob), listens(world.cal)

    def whole(of) -> float:
        return next(int(line.split()[1]) / 1024 for line in Path(f"/proc/{of.pid}/status").read_text().splitlines() if line.startswith("VmRSS:"))

    def copied() -> int:
        return standby.Replica(world.here, "s_test").state().seq
    try:
        _until(lambda: {world.ids["bob"], world.ids["cal"]} <= set(world.app.state.hub.connected()), 60)
        time.sleep(5)
        before, others = whole(listener), whole(other)
        world.standby(serve=False)                           # its first round is the command's
        for n in range(2):
            said = world.say("cal", f"line {n}")
            _until(lambda: copied() >= said, 150)            # and these are the listener's, a minute apart
        time.sleep(1)
        after, others_after, maps = whole(listener), whole(other), Path(f"/proc/{listener.pid}/maps").read_text()
        print(f"\n{before:.1f} MiB before it was the standby, {after:.1f} after two rounds of its own; one that is none meanwhile: {others:.1f} and {others_after:.1f}")
        assert listener.poll() is None and other.poll() is None and "cryptography" not in maps
        assert after <= 60_000_000 / 1024 / 1024 and (after - before) - (others_after - others) < 5
    finally:
        for one in (listener, other):
            one.terminate()
        for one in (listener, other):
            one.wait(20)
