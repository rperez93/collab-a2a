"""The first listener after an install, or after a pull, compiled what it imports and kept what that took for as long as it ran.

63.8 MiB at two minutes and 65.8 at ten, where the same listener started again had 47.0, of the 57.2 it may have. Now it compiles
and starts itself again (`collab.first_start`). BY EXECUTION: a listener as `spawn_daemon` starts it, from a copy of the package
that nobody has compiled, on a hub on loopback, and its memory read from outside.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

import collab
from collab import first_start
from collab.config import SessionProfile

linux = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="read from /proc")


@pytest.fixture
def package(tmp_path):
    """The package's source, with nothing compiled in it."""
    shutil.copytree(Path(collab.__file__).parent, tmp_path / "src" / "collab", ignore=shutil.ignore_patterns("__pycache__"))
    return tmp_path / "src"


def _env(package, home, **more):
    env = {"PATH": "/usr/bin:/bin", "HOME": str(home), "PYTHONPATH": str(package), "COLLAB_CONFIG": str(home / "c.json"), "LANG": "C.UTF-8",
           "COLLAB_STATE_DIR": str(home / "s"), "COLLAB_PEERS_DIR": str(home / "p"), "COLLAB_HOME": str(home / "collab"), "COLLAB_NO_WORKER": "1"}
    return {**env, **more}


class Listener:
    """One started and ended by its own handle. What it says of itself is read from its files."""

    def __init__(self, live, package, home, name, **more):
        home.mkdir()
        person = live["store"].add_participant(name, f"{name}-token", meta={"orchestration": 1})
        self.profile = SessionProfile(session_id="s_test", url=live["base"], name=name, host_name="alice", token=f"{name}-token",
                                      home=str(home / "collab"), participant_id=person.id)
        self.profile.save(make_current=False)
        self.began, self.log = time.monotonic(), home / "said"
        self.process = subprocess.Popen([sys.executable, "-m", "collab.daemon_main", "s_test"], env=_env(package, home, **more), cwd=home,
                                        stdin=subprocess.DEVNULL, stdout=self.log.open("w"), stderr=subprocess.STDOUT, start_new_session=True)

    def lives(self):
        """Seconds until its feed was open."""
        while True:
            state = Path(self.profile.dir) / "status.json"
            if state.exists() and '"state": "live"' in state.read_text():
                return time.monotonic() - self.began
            assert self.process.poll() is None and time.monotonic() - self.began < 60, self.log.read_text()[-2000:]
            time.sleep(0.05)

    def own(self):
        """MiB of its own, once it has done each thing of its first beats."""
        self.lives()
        time.sleep(max(0.0, 12 - (time.monotonic() - self.began)))
        line = next(x for x in Path(f"/proc/{self.process.pid}/status").read_text().splitlines() if x.startswith("RssAnon"))
        return int(line.split()[1]) / 1024

    def end(self):
        """And whether anybody was left in its group."""
        self.process.terminate()
        self.process.wait(20)
        try:
            os.killpg(self.process.pid, 0)
        except ProcessLookupError:
            return "nobody"
        return "somebody"


@linux
def test_it_stands_where_one_stands_that_had_nothing_to_compile(live_server, package, tmp_path):
    """THREE LISTENERS, a dozen seconds after their start. `MARK` in its environment is what a listener has that was started
    again already: it goes on whatever it finds, as every listener did before."""
    as_it_was = Listener(live_server, package, tmp_path / "before", "bob", **{first_start.MARK: "1", "PYTHONDONTWRITEBYTECODE": "1"})
    try:
        before = as_it_was.own()
    finally:
        assert as_it_was.end() == "nobody"
    assert not list(package.rglob("*.pyc")), "the fixture did its part"
    first = Listener(live_server, package, tmp_path / "first", "cal")
    try:
        took, now = first.lives(), first.own()
        # THE SAME PROCESS: what was started is what holds the session, and what `stop` and `kill` look for.
        assert int((Path(first.profile.dir) / "daemon.pid").read_text().split()[0]) == first.process.pid
    finally:
        assert first.end() == "nobody"
    assert len(list(package.rglob("*.pyc"))) > 200
    second = Listener(live_server, package, tmp_path / "second", "dan")
    try:
        quick, compiled = second.lives(), second.own()
    finally:
        assert second.end() == "nobody"
    print(f"own MiB: compiling {before:.2f}, first start {now:.2f}, second {compiled:.2f}; live after {took:.2f} s and {quick:.2f} s")
    assert now < compiled + 1.0
    assert before > compiled + 8.0, "compiling costs nothing any more: there is nothing left to do here"


@linux
def test_nothing_is_left_to_compile_once_it_is_at_work(live_server, package, tmp_path):
    """NOT EVEN OTHER PACKAGES' FILES, in an install that compiled none: `LATER` names what a listener imports only as it works.
    Four such files alone left 5.9 MiB. PYTHON'S OWN ARE NOT ASKED FOR: which it imports late differs by its version, and the ten
    small ones seen here were compiled by whoever installed it. Our own package is compiled last of all, so whatever is newer came after the restart."""
    cache = tmp_path / "cache"
    listener = Listener(live_server, package, tmp_path / "one", "bob", PYTHONPYCACHEPREFIX=str(cache))
    try:
        listener.own()
        made = {p: p.stat().st_mtime for p in cache.rglob("*.pyc")}
        ours = max(at for p, at in made.items() if str(package).lstrip("/") in str(p))
        late = [str(p.relative_to(cache))[-60:] for p, at in made.items() if at > ours and "-packages" in str(p)]
        assert len(made) > 500 and late == [], "\n".join(late)
    finally:
        assert listener.end() == "nobody"


@pytest.mark.parametrize("why", ["not wanted", "no folder can be made"])
def test_where_nothing_can_be_kept_it_starts_all_the_same_and_says_so(live_server, package, tmp_path, why):
    (tmp_path / "a-file").write_text("")
    more = {"PYTHONDONTWRITEBYTECODE": "1"} if why == "not wanted" else {"PYTHONPYCACHEPREFIX": str(tmp_path / "a-file" / "x")}
    listener = Listener(live_server, package, tmp_path / "one", "bob", **more)
    try:
        listener.lives()
        log = (Path(listener.profile.dir) / "daemon.log").read_text()
        assert log.count("had to be compiled and could not be kept") == 1 and "up to 17 MiB more" in log
    finally:
        assert listener.end() == "nobody"
    assert not list(package.rglob("*.pyc"))


#: A program that ends where a listener would begin. Each time it gets there it says who it is.
PROGRAM = """
import os, subprocess, sys
from collab import first_start
import collab.config
first_start.again()
child = subprocess.run([sys.executable, "-c", "import os; print(os.environ.get('COLLAB_LISTENER_STARTED_AGAIN'))"], capture_output=True, text=True)
print(os.getpid(), sys.argv[1:], os.environ.get(first_start.MARK), child.stdout.strip(), first_start.cost[:20])
"""


def _program(package, tmp_path, **more):
    program = tmp_path / "program.py"
    program.write_text(PROGRAM)
    done = subprocess.Popen([sys.executable, str(program), "an argument", "--and=another"], env=_env(package, tmp_path, **more), stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True)
    try:
        out, err = done.communicate(timeout=30)
    finally:
        if done.poll() is None:                             # one that starts itself again for ever
            done.kill()
            done.wait()
    assert done.returncode == 0, err
    return done.pid, out.splitlines()


def test_it_comes_back_once_as_itself_and_nobody_it_starts_hears_of_it(package, tmp_path):
    for _ in range(2):                                      # that compiles, and that finds everything compiled
        pid, said = _program(package, tmp_path)
        assert said == [f"{pid} ['an argument', '--and=another'] None None "]


def test_files_dated_in_the_future_do_not_have_it_start_for_ever(package, tmp_path):
    """After a clock was set back, every compiled file is newer than any program: each start took itself for the first."""
    _program(package, tmp_path)
    ahead = time.time() + 3600
    for compiled in package.rglob("*.pyc"):
        os.utime(compiled, (ahead, ahead))
    pid, said = _program(package, tmp_path)
    assert said == [f"{pid} ['an argument', '--and=another'] None None "]


def test_with_everything_compiled_it_is_not_started_again(package, tmp_path, monkeypatch):
    """Nor does the look cost anything to speak of: 0.9 ms for a listener's 303 files."""
    monkeypatch.setattr(os, "execv", lambda *a: pytest.fail("started again"))
    monkeypatch.setattr(first_start, "BEGAN", time.time() + 60)
    monkeypatch.setattr(first_start, "cost", "")
    monkeypatch.setattr(first_start, "_compiled", lambda: (0, 0))
    first_start.again()
    monkeypatch.undo()
    began = time.perf_counter()
    first_start._compiled()
    assert time.perf_counter() - began < 0.1


@pytest.mark.parametrize("fails", ["execv", "compileall"])
def test_whatever_fails_on_the_way_it_goes_on(monkeypatch, fails):
    import compileall

    def broken(*a, **kw):
        raise OSError("no")
    monkeypatch.setattr(first_start, "_compiled", lambda: (1, 0))
    monkeypatch.setattr(compileall, "compile_dir", broken if fails == "compileall" else lambda *a, **kw: True)
    monkeypatch.setattr(os, "execv", broken if fails == "execv" else lambda *a: pytest.fail("started again"))
    first_start.again()
    assert first_start.MARK not in os.environ


def test_whoever_calls_the_listeners_main_is_not_replaced_by_it(monkeypatch):
    """A program's own line, under `__main__`, is the one place: from `main` it put a listener in the place of a test run."""
    from collab import daemon_main
    monkeypatch.setattr(os, "execv", lambda *a: pytest.fail("started again"))
    monkeypatch.setattr(first_start, "_compiled", lambda: (1, 0))
    monkeypatch.setattr(daemon_main, "give_large_blocks_back", lambda: True)     # it would stay so in this process
    monkeypatch.setattr(daemon_main, "setup_logging", lambda: None)
    monkeypatch.setattr(sys, "argv", ["daemon_main"])
    assert daemon_main.main() == 2
