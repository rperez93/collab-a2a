"""The first listener after an install, or after a pull, compiled what it imports and kept what that took for as long as it ran.

63.8 MiB at two minutes and 65.8 at ten, where the same listener started again had 47.0, of the 57.2 it may have. Now it compiles
and starts itself again (`collab.first_start`). BY EXECUTION: a listener as `spawn_daemon` starts it, from a copy of the package
that nobody has compiled, on a hub on loopback, and its memory read from outside.
"""
from __future__ import annotations

import marshal
import os
import shutil
import signal
import subprocess
import sys
import time
import types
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

    def __init__(self, live, package, home, name, *, before=(), flags=(), **more):
        home.mkdir()
        person = live["store"].add_participant(name, f"{name}-token", meta={"orchestration": 1})
        self.profile = SessionProfile(session_id="s_test", url=live["base"], name=name, host_name="alice", token=f"{name}-token",
                                      home=str(home / "collab"), participant_id=person.id)
        self.profile.save(make_current=False)
        self.began, self.log = time.monotonic(), home / "said"
        self.process = subprocess.Popen([*before, sys.executable, *flags, "-m", "collab.daemon_main", "s_test"], env=_env(package, home, **more), cwd=home,
                                        stdin=subprocess.DEVNULL, stdout=self.log.open("w"), stderr=subprocess.STDOUT, start_new_session=True)

    def lives(self):
        """Seconds until its feed was open."""
        while True:
            state = Path(self.profile.dir) / "status.json"
            if state.exists() and '"state": "live"' in state.read_text():
                return time.monotonic() - self.began
            assert self.process.poll() is None and time.monotonic() - self.began < 60, self.log.read_text()[-2000:]
            time.sleep(0.05)

    def holds(self):
        """(whole, own) in MiB, once it has done each thing of its first beats."""
        self.lives()
        time.sleep(max(0.0, 12 - (time.monotonic() - self.began)))
        said = dict(line.split(":", 1) for line in Path(f"/proc/{self.process.pid}/status").read_text().splitlines())
        return tuple(int(said[k].split()[0]) / 1024 for k in ("VmRSS", "RssAnon"))

    def says(self):
        return (Path(self.profile.dir) / "daemon.log").read_text()

    def was_started_again(self):
        """By the environment that its present program was started with."""
        return f"{first_start.MARK}=" in Path(f"/proc/{self.process.pid}/environ").read_text()

    def end(self):
        """And whether anybody was left in its group."""
        self.process.terminate()
        self.process.wait(20)
        try:
            os.killpg(self.process.pid, 0)
        except ProcessLookupError:
            return "nobody"
        return "somebody"


def _all_whole(folder):
    """Each compiled file there can be read to its end. How many."""
    found = list(folder.rglob("*.pyc"))
    for one in found:
        assert isinstance(marshal.loads(one.read_bytes()[16:]), types.CodeType), one
    return len(found)


#: MiB by which a first start may stand above one that had nothing to compile. Seen: 0.4 at the most, in 24 runs.
NOTHING = 1.0
#: MiB that compiling has to cost, or this has no question any more. MEASURED on 29 December 2026, whole, three runs on each Python, between a listener that compiled and one
#: that did not: 0.9 to 1.1 on 3.10.14, 2.2 to 2.4 on 3.11.18 (2.1 by another hand), 5.3 to 5.4 on 3.12.3, 4.6 to 4.7 on 3.13.18. It was 7 to 11 the day before, when each
#: thread still had a heap of its own (`daemon_main.give_large_blocks_back`), and 9 to 15 before a guest's listener stopped loading the hub's store.
COMPILING = 3.0 if sys.version_info >= (3, 12) else 1.5
#: NOT ASKED OF 3.10: with one heap what compiling leaves there is used again, and the rest lies inside the 1.0 that is allowed. That a first start stands where a second does
#: is asked of every Python. To be asked of 3.10 again if a first start there stands higher than this once more: the figures are printed.
COSTS = sys.version_info >= (3, 11)


@linux
def test_it_stands_where_one_stands_that_had_nothing_to_compile(live_server, package, tmp_path):
    """THREE LISTENERS, a dozen seconds after their start. `MARK` in its environment is what a listener has that was started
    again already: it goes on whatever it finds, as every listener did before."""
    as_it_was = Listener(live_server, package, tmp_path / "before", "bob", **{first_start.MARK: "1", "PYTHONDONTWRITEBYTECODE": "1"})
    try:
        slow, before = as_it_was.lives(), as_it_was.holds()
    finally:
        assert as_it_was.end() == "nobody"
    assert not list(package.rglob("*.pyc")), "the fixture did its part"
    first = Listener(live_server, package, tmp_path / "first", "cal")
    try:
        took, now = first.lives(), first.holds()
        # THE SAME PROCESS: what was started is what holds the session, and what `stop` and `kill` look for.
        assert int((Path(first.profile.dir) / "daemon.pid").read_text().split()[0]) == first.process.pid and first.was_started_again()
        assert "compil" not in first.says()
    finally:
        assert first.end() == "nobody"
    assert _all_whole(package) > 200
    second = Listener(live_server, package, tmp_path / "second", "dan")
    try:
        quick, compiled = second.lives(), second.holds()
        assert not second.was_started_again(), "there was nothing to compile"
    finally:
        assert second.end() == "nobody"
    print("whole and own MiB: compiling {:.2f} {:.2f}, first start {:.2f} {:.2f}, second {:.2f} {:.2f};".format(*before, *now, *compiled),
          f"live after {slow:.2f}, {took:.2f} and {quick:.2f} s")
    for of in (0, 1):
        assert now[of] < compiled[of] + NOTHING
        assert not COSTS or before[of] > compiled[of] + COMPILING, "compiling costs nothing any more: there is nothing left to do here"


@linux
def test_nothing_is_left_to_compile_once_it_is_at_work(live_server, package, tmp_path):
    """NOT EVEN OTHER PACKAGES' FILES, in an install that compiled none: `LATER` names what a listener imports only as it works.
    Four such files alone left 5.9 MiB. PYTHON'S OWN ARE NOT ASKED FOR: which it imports late differs by its version, and the ten
    small ones seen here were compiled by whoever installed it. Our own package is compiled last of all, so whatever is newer came
    after the restart. AND KEPT WHERE THE PERSON SAID, and nowhere else."""
    cache = tmp_path / "cache"
    listener = Listener(live_server, package, tmp_path / "one", "bob", PYTHONPYCACHEPREFIX=str(cache))
    try:
        listener.holds()
        made = {p: p.stat().st_mtime for p in cache.rglob("*.pyc")}
        ours = max(at for p, at in made.items() if str(package).lstrip("/") in str(p))
        late = [str(p.relative_to(cache))[-60:] for p, at in made.items() if at > ours and "-packages" in str(p)]
        assert len(made) > 500 and late == [], "\n".join(late)
        assert not list(package.rglob("*.pyc")) and "compil" not in listener.says()
    finally:
        assert listener.end() == "nobody"


@linux
def test_two_that_begin_at_once_both_come_to_be_on_whole_files(live_server, package, tmp_path):
    both = [Listener(live_server, package, tmp_path / name, name) for name in ("bob", "cal")]
    try:
        print("live after", *(f"{one.lives():.2f} s" for one in both), "whole and own MiB", *("{:.2f} {:.2f}".format(*one.holds()) for one in both))
        assert _all_whole(package) > 200
    finally:
        assert [one.end() for one in both] == ["nobody"] * 2


@linux
def test_killed_as_it_compiles_it_leaves_nobody_and_the_next_one_starts(live_server, package, tmp_path):
    listener = Listener(live_server, package, tmp_path / "one", "bob")
    while not list(package.rglob("*.pyc")):
        assert time.monotonic() - listener.began < 30
        time.sleep(0.005)
    os.kill(listener.process.pid, signal.SIGKILL)
    listener.process.wait(10)
    with pytest.raises(ProcessLookupError):
        os.killpg(listener.process.pid, 0)
    some = _all_whole(package)
    then = Listener(live_server, package, tmp_path / "then", "cal")
    try:
        then.lives()
        assert some < _all_whole(package) and then.was_started_again()
    finally:
        assert then.end() == "nobody"


# -- where it cannot, or must not -----------------------------------------------------------------------

#: How long each of these may take to be live, on a busy machine too: whoever started it waits 20 s.
IN_TIME = 15.0


@linux
@pytest.mark.parametrize("why", ["told not to", "told not to, by a flag", "no folder can be made", "a tree one may only read", "a disk that is full"])
def test_where_nothing_can_be_kept_it_starts_all_the_same_and_says_so_once(live_server, package, tmp_path, why):
    """TOLD NOT TO WRITE, it writes nothing: no file is made by a Python that its person has told not to."""
    (tmp_path / "a-file").write_text("")
    cache, how = tmp_path / "cache", {}
    folders = [package, *(p for p in package.rglob("*") if p.is_dir())]
    if why == "told not to":
        how = {"PYTHONDONTWRITEBYTECODE": "1"}
    elif why == "told not to, by a flag":
        how = {"flags": ("-B",)}
    elif why == "no folder can be made":
        how = {"PYTHONPYCACHEPREFIX": str(tmp_path / "a-file" / "x")}
    elif why == "a disk that is full":
        cache.mkdir()
        small = ["unshare", "-rm", "sh", "-c", 'mount -t tmpfs -o size=200k none "$0" && exec "$@"', str(cache)]
        if subprocess.run([*small, "true"], capture_output=True).returncode:
            pytest.skip("no small disk can be made here without being root")
        how = {"before": small, "PYTHONPYCACHEPREFIX": str(cache)}
    elif os.geteuid() == 0:
        pytest.skip("root may write everywhere")
    if why == "a tree one may only read":
        [one.chmod(0o555) for one in folders]
    try:
        listener = Listener(live_server, package, tmp_path / "one", "bob", **how)
        try:
            assert listener.lives() < IN_TIME
            assert listener.says().count("had to be compiled and could not be kept") == 1 and "up to 17 MiB more" in listener.says()
        finally:
            assert listener.end() == "nobody"
    finally:
        [one.chmod(0o755) for one in folders]
    assert not list(package.rglob("*.pyc"))


@linux
@pytest.mark.parametrize("why", ["told not to", "a tree one may only read"])
def test_after_a_pull_where_nothing_can_be_kept_it_says_so_too(live_server, package, tmp_path, why):
    """EACH COMPILED FILE IS THERE, and one is of an older source. Only missing ones were counted, and it said nothing."""
    subprocess.run([sys.executable, "-m", "compileall", "-q", str(package)], check=True, env=_env(package, tmp_path))
    pulled = package / "collab" / "client" / "daemon.py"
    pulled.write_text(pulled.read_text() + "\n# pulled\n")
    folders = [package, *(p for p in package.rglob("*") if p.is_dir())]
    if why != "told not to":
        if os.geteuid() == 0:
            pytest.skip("root may write everywhere")
        [one.chmod(0o555) for one in folders]
    try:
        listener = Listener(live_server, package, tmp_path / "one", "bob", **({"PYTHONDONTWRITEBYTECODE": "1"} if why == "told not to" else {}))
        try:
            assert listener.lives() < IN_TIME
            assert listener.says().count("1 file had to be compiled and could not be kept") == 1 and not listener.was_started_again()
        finally:
            assert listener.end() == "nobody"
    finally:
        [one.chmod(0o755) for one in folders]


@linux
def test_a_file_that_does_not_compile_is_passed_over(live_server, package, tmp_path):
    (package / "collab" / "aa_broken.py").write_text("def (:\n")
    listener = Listener(live_server, package, tmp_path / "one", "bob")
    try:
        assert listener.lives() < IN_TIME and listener.was_started_again()
        assert "aa_broken" not in listener.log.read_text() and _all_whole(package) > 200
    finally:
        assert listener.end() == "nobody"


@linux
def test_a_compiling_that_hangs_is_given_up(live_server, package, tmp_path):
    """A disk that does not answer, stood in for by a `compileall` that sleeps. The limit is cut from eight seconds to two."""
    source = package / "collab" / "first_start.py"
    text = source.read_text()
    assert text.count("LIMIT = 8.0") == 1
    source.write_text(text.replace("LIMIT = 8.0", "LIMIT = 2.0"))
    (package / "compileall.py").write_text("import time\ndef compile_dir(*a, **kw):\n    time.sleep(600)\n")
    listener = Listener(live_server, package, tmp_path / "one", "bob")
    try:
        assert 2.0 < listener.lives() < IN_TIME
        assert listener.says().count("given up after 2 s") == 1
    finally:
        assert listener.end() == "nobody"


@linux
def test_a_disk_that_does_not_answer_is_given_up_under_the_real_compileall(live_server, package, tmp_path):
    """THE READING OF EVERY FILE that is compiled ahead takes half a minute. `compileall` stays as it is, for it was `compileall` that
    took the limit's own word for a file that failed, and read the next one: with the one above, which sleeps outside of all that,
    the limit had seemed to hold."""
    source = package / "collab" / "first_start.py"
    source.write_text(source.read_text().replace("LIMIT = 8.0", "LIMIT = 2.0"))
    with (package / "collab" / "__init__.py").open("a") as ours:
        ours.write("""
import importlib.machinery as _m, time as _t
_read = _m.SourceFileLoader.get_data
def _slow(self, path):
    if self.name == "<py_compile>":                          # the name that `py_compile` reads under, and nobody who imports
        _t.sleep(30)
    return _read(self, path)
_m.SourceFileLoader.get_data = _slow
""")
    listener = Listener(live_server, package, tmp_path / "one", "bob")
    try:
        assert 2.0 < listener.lives() < IN_TIME
        assert listener.says().count("given up after 2 s") == 1 and not listener.was_started_again()
        assert _all_whole(package) > 0, "what it had imported is kept"
    finally:
        assert listener.end() == "nobody"


@linux
def test_a_disk_that_stays_silent_does_not_keep_it_from_starting(live_server, package, tmp_path):
    """FOR WHOEVER READS, from the moment that the compiling ahead begins until this program is past its start. The two above are
    silent for the compiling alone. Started again after giving up, a listener had to read everything from that disk, and never began: what
    it needed had been in its memory."""
    source = package / "collab" / "first_start.py"
    source.write_text(source.read_text().replace("LIMIT = 8.0", "LIMIT = 2.0"))
    silent = tmp_path / "silent"
    with (package / "collab" / "__init__.py").open("a") as ours:
        ours.write(f"""
import importlib.machinery as _m, os as _o, time as _t
_read = _m.SourceFileLoader.get_data
def _slow(self, path):
    if self.name == "<py_compile>":
        open({str(silent)!r}, "w").close()
    while _o.path.exists({str(silent)!r}) and path.startswith({str(package)!r}):
        _t.sleep(0.02)
    return _read(self, path)
_m.SourceFileLoader.get_data = _slow
""")
    listener = Listener(live_server, package, tmp_path / "one", "bob")
    try:
        # PAST ITS START, with the disk silent still: that is where its log is made. What it imports only at work every listener waits
        # for, on such a disk, and always did: so the disk answers again before it is asked to be live.
        log = Path(listener.profile.dir) / "daemon.log"
        while not (log.exists() and "given up after 2 s" in log.read_text()):
            assert time.monotonic() - listener.began < IN_TIME, "it waits for the disk"
            time.sleep(0.05)
        assert silent.exists()
        silent.unlink()
        assert listener.lives() < IN_TIME and not listener.was_started_again()
        assert listener.says().count("given up after 2 s") == 1
    finally:
        assert listener.end() == "nobody"


def test_the_limit_holds_among_many_files_that_are_each_quick(package, tmp_path):
    """Nothing hangs here: a hundred files and more, each a few milliseconds. A limit of 0.2 s took 0.75, all of them."""
    done = subprocess.run([sys.executable, "-c", """
import signal, time
from collab import first_start
first_start.LIMIT = 0.1
began = time.monotonic()
print(first_start._the_rest(), time.monotonic() - began, signal.getitimer(signal.ITIMER_REAL), signal.getsignal(signal.SIGALRM) == signal.SIG_DFL)
"""], env=_env(package, tmp_path), capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    finished, took, *after = done.stdout.split(maxsplit=2)
    assert finished == "False" and 0.1 <= float(took) < 0.4 and after == ["(0.0, 0.0) True\n"], done.stdout
    assert _all_whole(package) < 200


@pytest.fixture
def alarms(monkeypatch):
    """`compile(does)`: what stands for the compiling; and whoever had the signal before has it again after."""
    import compileall
    mine = signal.signal(signal.SIGALRM, signal.SIG_IGN)
    monkeypatch.setattr(first_start, "LATER", ())
    yield lambda does: monkeypatch.setattr(compileall, "compile_dir", lambda *a, **kw: does())
    left, after = signal.getitimer(signal.ITIMER_REAL), signal.signal(signal.SIGALRM, mine)
    assert left == (0.0, 0.0) and after == signal.SIG_IGN


def test_a_limit_that_comes_after_the_last_file_ends_nothing(alarms, monkeypatch):
    """In the moment between the last file and the timer's end. It left `_the_rest` as an exception; one that is no `Exception` would
    have ended the listener."""
    alarms(lambda: None)
    real, sent = signal.setitimer, []

    def as_it_is_ended(which, seconds, *more):
        if not seconds:
            os.kill(os.getpid(), signal.SIGALRM)
            sent.append(1)
        return real(which, seconds, *more)
    monkeypatch.setattr(signal, "setitimer", as_it_is_ended)
    assert first_start._the_rest() is True and sent == [1]


def test_a_limit_that_somebody_swallows_comes_again(alarms, monkeypatch):
    """As one is that is raised inside a finalizer: Python prints it and goes on."""
    swallowed = []

    def compiling():
        try:
            time.sleep(20)
        except BaseException as exc:                         # noqa: BLE001
            swallowed.append(type(exc))
        time.sleep(20)
    alarms(compiling)
    monkeypatch.setattr(first_start, "LIMIT", 0.1)
    began = time.monotonic()
    assert first_start._the_rest() is False and time.monotonic() - began < 5 and len(swallowed) == 1


def test_whatever_the_limit_lets_out_the_listener_starts(monkeypatch):
    """By the code none gets out of `_the_rest`. It would be no `Exception`, and end the listener, so it is caught here too."""
    def out():
        raise first_start._GivenUp
    monkeypatch.setattr(first_start, "_compiled", lambda: (1, 0))
    monkeypatch.setattr(first_start, "_the_rest", out)
    monkeypatch.setattr(os, "execv", lambda *a: pytest.fail("started again"))
    first_start.again()
    assert first_start.MARK not in os.environ


def test_a_module_that_came_without_its_source_was_compiled_by_nobody(tmp_path, monkeypatch):
    """Its compiled file is all there is. Every start said that one file had to be compiled and could not be kept, or began again."""
    import importlib.util
    import py_compile
    (tmp_path / "bare.py").write_text("x = 1\n")
    compiled = py_compile.compile(str(tmp_path / "bare.py"), cfile=str(tmp_path / "bare.pyc"))
    spec = importlib.util.spec_from_file_location("bare", compiled)
    assert spec.cached == spec.origin == compiled, "this no longer asks what it is here to ask"
    before = first_start._compiled()
    monkeypatch.setitem(sys.modules, "bare", importlib.util.module_from_spec(spec))
    assert first_start._compiled() == before
    os.utime(compiled, (1, 1))
    assert first_start._compiled() == before


#: A program that ends where a listener would begin. Each time it gets there it says who it is.
PROGRAM = """
import os, subprocess, sys
from collab import first_start
import collab.config
first_start.again()
child = subprocess.run([sys.executable, "-c", "import os; print(os.environ.get('COLLAB_LISTENER_STARTED_AGAIN'))"], capture_output=True, text=True)
print(os.getpid(), sys.argv[1:], os.environ.get(first_start.MARK), child.stdout.strip(), first_start.cost[:20], "compileall" in sys.modules)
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
        assert said == [f"{pid} ['an argument', '--and=another'] None None  False"]


def test_files_dated_in_the_future_do_not_have_it_start_for_ever(package, tmp_path):
    """After a clock was set back, every compiled file is newer than any program: each start took itself for the first."""
    _program(package, tmp_path)
    ahead = time.time() + 3600
    for compiled in package.rglob("*.pyc"):
        os.utime(compiled, (ahead, ahead))
    pid, said = _program(package, tmp_path)
    assert said == [f"{pid} ['an argument', '--and=another'] None None  False"]


def test_told_not_to_write_it_does_not_even_where_somebody_else_has(package, tmp_path):
    """One file compiled meanwhile, by the hub beside it: that had it compile and write all the others."""
    _program(package, tmp_path)
    for compiled in package.rglob("*.pyc"):
        if compiled.name.startswith("config."):
            os.utime(compiled, (time.time() + 3600,) * 2)
        else:
            compiled.unlink()
    pid, [said] = _program(package, tmp_path, PYTHONDONTWRITEBYTECODE="1")
    assert len(list(package.rglob("*.pyc"))) == 1 and said.startswith(f"{pid} ") and "files had to be" in said


def test_with_everything_compiled_it_is_not_started_again(package, tmp_path, monkeypatch):
    """Nor does the look cost anything to speak of: 2.8 ms for a listener's 304 files."""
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
