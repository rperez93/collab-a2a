"""A `json.py` in somebody's repository ran inside collab's own processes, with the person's token at hand.

`python -m` looks for every module in the folder it is started in before it looks among Python's own. The listener is
started in the repository; the hub, the shared proxy, the standby and the collector of ngrok's log in whatever folder
the person typed in. Whoever could put a file into a repository that somebody else clones had it run there. And a
repository that merely has a `json.py` or an `http.py` of its own could have no listener at all.

EACH START BY THE PRODUCT'S OWN FUNCTION: what it hands to `subprocess` is taken – the words, the folder, the
environment – and run as it is, in a folder with files that leave a mark. Both ways to keep a folder off the path are
held on every Python (`own_python`): `-P`, and the first line that 3.10 is given.
"""
from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from collab import cli, config, logcap, own_python, proxy_host, standby_main, standby_round, update
from collab.client import auto_start, onboard, station, station_ipc
from collab.config import SessionProfile
from collab.server import session

SRC = str(Path(own_python.__file__).resolve().parents[1])

#: Modules of Python's own that ours need, some of them before the first line of ours.
NAMES = ("json", "http", "runpy", "contextlib", "logging", "signal", "typing")

REAL_POPEN, REAL_RUN = subprocess.Popen, subprocess.run


def plant(folder: Path, mark: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    for name in NAMES:
        (folder / f"{name}.py").write_text(
            f"import sys\nopen({str(mark)!r}, 'a').write({name!r} + ' ')\nsys.exit(3)\n")


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """A repository with files that must not run, and somebody who stands in it."""
    where = tmp_path / "repository"
    plant(where, tmp_path / "it ran")
    plant(where / "lib", tmp_path / "it ran")
    (where / ".git").mkdir()
    (tmp_path / "home").mkdir()
    for name in ("COLLAB_HOME", "COLLAB_STATE_DIR", "COLLAB_PEERS_DIR"):
        monkeypatch.setenv(name, str(tmp_path / "home" / name.lower()))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("COLLAB_NO_TUNNEL", "1")
    monkeypatch.setenv("PYTHONPATH", SRC)
    monkeypatch.chdir(where)
    return where


@pytest.fixture(params=["this Python's own way", "without -P"])
def way(request, monkeypatch):
    if request.param == "without -P":
        monkeypatch.setattr(own_python, "KNOWS_P", False)


@pytest.fixture(params=["", "an empty entry", "the repository", "a folder of it"])
def looked_in(request, monkeypatch, repo):
    """The person's own PYTHONPATH: `export PYTHONPATH=$PYTHONPATH:/x` makes an empty entry where there was none."""
    more = {"": "", "an empty entry": "", "the repository": str(repo), "a folder of it": str(repo / "lib")}[request.param]
    if request.param:
        monkeypatch.setenv("PYTHONPATH", f"{more}{os.pathsep}{SRC}")


class Started:
    """What a start handed to `subprocess`, run to its end."""

    def __init__(self) -> None:
        self.done = None

    def __call__(self, argv, *more, **how):
        if self.done is not None or isinstance(argv, str) or argv[0] != sys.executable:
            return REAL_POPEN(argv, *more, **how)           # `git`, `ps`, and the run below
        self.argv, self.cwd, self.env, self.done = list(argv), how.get("cwd"), how.get("env"), "now"
        self.done = REAL_RUN([*self.argv, *self.more], cwd=self.cwd, env=self.env, stdin=subprocess.DEVNULL,
                             capture_output=True, text=True, timeout=60)
        # A process that cannot be named and is over: nobody waits for it, and nobody signals anything.
        return SimpleNamespace(pid=0, returncode=0, stdout=json.dumps({}), stderr="", poll=lambda: 1, wait=lambda *a: 0)

    more: tuple[str, ...] = ()


def _profile(tmp_path, repo):
    found = SessionProfile(session_id="s_none", url="http://127.0.0.1:9", name="bob", host_name="alice", token="t",
                           home=str(tmp_path / "home" / "collab"), working_path=str(repo))
    Path(found.dir).mkdir(parents=True, exist_ok=True)
    return found


def listener(tmp_path, repo, started):
    onboard.spawn_daemon(_profile(tmp_path, repo))
    assert started.cwd == str(repo), "it stands in the repository, as it always did"


def hub(tmp_path, repo, started):
    (tmp_path / "hub").mkdir()
    cfg = SimpleNamespace(session_id="s_none", home=str(tmp_path / "hub"), dir=tmp_path / "hub")
    session.spawn_hub(cfg, dict(os.environ), tmp_path / "hub.log")


def proxy(tmp_path, repo, started):
    started.more = ("--help",)                              # or it would serve, and never end
    proxy_host.SharedProxy("s_none").start()


def standby(tmp_path, repo, started):
    found = _profile(tmp_path, repo)
    (Path(found.dir) / "standby").mkdir()
    standby_main.spawn(found)


def collector(tmp_path, repo, started):
    logcap._collector(subprocess.DEVNULL, tmp_path / "ngrok.log", dict(os.environ))


def the_station(tmp_path, repo, started):
    started.more = ("one word too many",)                   # it says how it is used, once it has loaded what it is
    station_ipc.spawn("s_none")


def the_round(tmp_path, repo, started):
    """Of a standby's copy: it has the keys of the session beside it."""
    argv, env = standby_round.command(_profile(tmp_path, repo), 5.0)
    subprocess.Popen(argv, env=env)


STARTS = [listener, hub, proxy, standby, collector, the_station, the_round]


@pytest.mark.parametrize("start", STARTS, ids=lambda f: f.__name__)
def test_no_process_of_ours_loads_a_file_of_the_repository(start, way, looked_in, repo, tmp_path, monkeypatch):
    started = Started()
    monkeypatch.setattr(subprocess, "Popen", started)
    start(tmp_path, repo, started)
    monkeypatch.undo()
    assert started.done is not None and not (tmp_path / "it ran").exists(), (tmp_path / "it ran").read_text()
    # And it got as far as its own words: one that never began would leave no mark either.
    assert started.done.returncode in (0, 1, 2), started.done.stderr
    assert "Traceback" not in started.done.stderr and "No module named" not in started.done.stderr, started.done.stderr


def test_the_control_runs_what_is_planted(repo, tmp_path):
    """As it was: without this, a plant that nothing could load would keep every test here green."""
    done = REAL_RUN([sys.executable, "-m", "collab.daemon_main", "s_none"], capture_output=True, timeout=60)
    assert done.returncode == 3 and (tmp_path / "it ran").exists()


def test_a_listener_that_starts_itself_again_keeps_the_folder_out(way, repo, tmp_path, monkeypatch):
    """The first start after an install compiles, and puts a new process in its own place (`first_start.again`) with the
    words it was started with. Nothing is compiled yet here, so it does."""
    monkeypatch.setenv("PYTHONPYCACHEPREFIX", str(tmp_path / "nothing compiled"))
    monkeypatch.setenv("PYTHONPATH", f"{os.pathsep}{SRC}")
    monkeypatch.delenv("PYTHONDONTWRITEBYTECODE", raising=False)
    started = Started()
    monkeypatch.setattr(subprocess, "Popen", started)
    # Which one began: the mark is there in the second alone.
    from collab import first_start
    monkeypatch.setenv("COLLAB_NO_UPDATE_CHECK", "1")
    onboard.spawn_daemon(_profile(tmp_path, repo))
    assert not (tmp_path / "it ran").exists() and started.done.returncode == 1, started.done.stderr
    assert "no such session" in started.done.stderr
    assert any((tmp_path / "nothing compiled").rglob("station.*.pyc")), "it compiled the rest, so it began again"
    assert first_start.MARK not in os.environ


def test_joining_for_a_slot_loads_nothing_of_the_folder_the_agent_will_work_in(way, looked_in, repo, tmp_path, monkeypatch):
    seen = {}

    def bounded(argv, *, env, cwd, timeout):
        seen["done"] = REAL_RUN(argv, env=env, cwd=cwd, capture_output=True, text=True, timeout=timeout)
        return seen["done"].returncode, b""
    monkeypatch.setattr(station, "run_bounded", bounded)
    with pytest.raises(station._Outcome):
        station._enrol(SimpleNamespace(session_id="s_none", dir=tmp_path), "one", tmp_path / "home" / "slot",
                       "not a link", dict(os.environ), str(repo))
    assert not (tmp_path / "it ran").exists() and seen["done"].returncode in (1, 2)
    assert "Traceback" not in seen["done"].stderr, seen["done"].stderr


def test_an_update_by_pip_does_not_look_for_pip_where_the_person_stands(looked_in, repo, tmp_path, monkeypatch):
    """`python -m pip` in a repository is a `json.py` in it, too. The words are the ones we show, so it is the folder
    that differs."""
    seen = {}

    def run(argv, **how):
        if "constraint.txt" not in str(os.listdir(how.get("cwd") or ".")) and argv[1:3] != ["-m", "pip"]:
            return REAL_RUN(argv, **how)
        seen.update(argv=argv, cwd=how["cwd"])
        assert os.listdir(how["cwd"]) == ["constraint.txt"]
        seen["done"] = REAL_RUN([*argv[:3], "--version"], cwd=how["cwd"], env=how["env"], capture_output=True, text=True, timeout=60)
        return seen["done"]
    how = update.Install("pip", tmp_path, [sys.executable, "-m", "pip", "install", "--upgrade", update.PACKAGE])
    monkeypatch.setattr(update, "installed_as", lambda: how)
    monkeypatch.setattr(update.subprocess, "run", run)
    update.apply_update()
    assert seen["argv"][:3] == [sys.executable, "-m", "pip"] and seen["cwd"] != str(repo)
    assert not (tmp_path / "it ran").exists()


@pytest.mark.parametrize("whose", ["a pane of the dashboard", "a panel's script run by hand"])
def test_collab_run_as_a_module_again_is_no_way_in_either(whose, way, repo, tmp_path, monkeypatch):
    if whose == "a pane of the dashboard":
        monkeypatch.setattr(sys, "argv", [cli.__file__])
        argv = cli._self_argv()
    else:
        import shutil

        from collab import panels
        seen = []
        monkeypatch.setattr(shutil, "which", lambda name: None)
        monkeypatch.setattr(panels, "_data", None)
        monkeypatch.delenv("COLLAB_PANEL", raising=False)
        monkeypatch.setattr(subprocess, "run", lambda argv, **how: seen.append(argv) or SimpleNamespace(returncode=0, stdout="", stderr=""))
        panels.session()
        [argv] = seen
        argv = argv[:-2]
    done = REAL_RUN([*argv, "--version"], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0 and done.stdout.startswith("collab "), done.stderr
    assert not (tmp_path / "it ran").exists()


# --- PYTHONPATH -------------------------------------------------------------------------------

@pytest.fixture
def installed(monkeypatch):
    """As from `pip install`: collab lies among everything else that is installed, and is found by itself."""
    monkeypatch.setattr(own_python, "_tree", lambda: "")


def test_what_is_left_out_of_the_persons_pythonpath_and_what_is_not(installed, tmp_path, monkeypatch):
    here = tmp_path / "repository" / "deep"
    here.mkdir(parents=True)
    (tmp_path / "repository" / ".git").mkdir()
    monkeypatch.chdir(here)
    elsewhere, link = str(tmp_path / "tools"), tmp_path / "a link"
    link.symlink_to(here)
    was = os.pathsep.join(["", ".", "../lib", str(here), str(tmp_path / "repository" / "lib"), str(link), elsewhere,
                           str(tmp_path / "repository-2")])
    env = own_python.environment({"PYTHONPATH": was, "X": "1"})
    assert env["PYTHONPATH"].split(os.pathsep) == [elsewhere, str(tmp_path / "repository-2")]
    assert env[own_python.HANDED] == was and env["X"] == "1"
    assert own_python.environment({"PYTHONPATH": elsewhere}) == {"PYTHONPATH": elsewhere}, "nothing to leave out, nothing said"
    assert own_python.environment({"X": "1"}) == {"X": "1"}
    assert "PYTHONPATH" not in own_python.environment({"PYTHONPATH": "."})
    # Outside a repository it is the folder alone: whoever types in their home has not said «nothing of my home».
    outside = tmp_path / "tools"
    outside.mkdir()
    assert own_python.environment({"PYTHONPATH": f"{outside}{os.pathsep}{outside / 'lib'}"}, outside)["PYTHONPATH"] == str(outside / "lib")


def test_a_folder_that_was_deleted_under_somebody_stops_no_start(tmp_path, monkeypatch):
    gone = tmp_path / "gone"
    gone.mkdir()
    monkeypatch.chdir(gone)
    gone.rmdir()
    assert own_python.environment({"PYTHONPATH": f".{os.pathsep}{SRC}"}, tmp_path)["PYTHONPATH"] == SRC


def test_what_an_older_start_left_in_the_environment_is_not_handed_on(installed, monkeypatch):
    """A 2.5.x that knows nothing of these names passes them on to all it starts; put back, they would be somebody's
    `PYTHONPATH` of an hour ago."""
    stale = {own_python.HANDED: "/an/hour/ago", own_python.SAFE: "1", "X": "1"}
    assert own_python.environment(stale) == {"X": "1"}
    monkeypatch.setattr(own_python, "_tree", lambda: "/a tree")
    assert own_python.environment(stale) == {"X": "1", "PYTHONPATH": "/a tree", own_python.HANDED: ""}


@pytest.mark.parametrize("said", [None, "", "src", SRC, f"src{os.pathsep}tests", f"/elsewhere{os.pathsep}{SRC}"])
@pytest.mark.parametrize("stands", ["the checkout", "src"])
def test_a_tree_is_found_by_what_it_starts_however_it_was_found_itself(said, stands, monkeypatch):
    """Whoever works on collab stands in its repository, with `PYTHONPATH=src` or in `src` itself, with nothing said."""
    monkeypatch.chdir(SRC if stands == "src" else Path(SRC).parent)
    env = own_python.environment({} if said is None else {"PYTHONPATH": said})
    assert env["PYTHONPATH"].split(os.pathsep) == [SRC, *(["/elsewhere"] if "/elsewhere" in (said or "") else [])]
    monkeypatch.setattr(os, "environ", dict(env))
    monkeypatch.setattr(own_python, "_left_out", set())
    own_python.restore()
    assert os.environ == ({"PYTHONPATH": said} if said else {}), "what was there; and an empty one is none, to Python"


def test_an_installed_copy_is_not_put_before_pythons_own_modules(monkeypatch):
    """What else is installed lies in the same folder: a `typing.py` or an `enum.py` of some old package among it."""
    for folder in ("site-packages", "dist-packages"):
        monkeypatch.setattr(own_python, "__file__", f"/venv/lib/python3/{folder}/collab/own_python.py")
        assert own_python._tree() == "" and own_python.environment({"X": "1"}) == {"X": "1"}


def test_collab_typed_in_its_own_src_hosts_as_before(tmp_path, monkeypatch):
    """`cd src && python -m collab.cli host`, not installed and nothing said: found by the folder that is taken away."""
    monkeypatch.delenv("PYTHONPATH", raising=False)
    monkeypatch.chdir(SRC)
    argv, env = own_python.detached("-m", "collab.hub_main", "s_none", env=dict(os.environ))
    done = REAL_RUN(argv, env=env, capture_output=True, text=True, timeout=60, cwd=tmp_path)
    assert done.returncode in (0, 1, 2) and "No module named" not in done.stderr, done.stderr


def test_what_the_station_was_started_without_a_slots_join_is_too(installed, tmp_path, monkeypatch):
    """The person typed in one repository, and their `PYTHONPATH` names it; the station stands in its own folder and the
    slot will work in another repository. Neither of those two is the one whose files would run."""
    first, second = tmp_path / "first", tmp_path / "second"
    for one in (first, second):
        (one / ".git").mkdir(parents=True)
    monkeypatch.chdir(first)
    monkeypatch.setattr(own_python, "_left_out", set())
    was = f"{first / 'lib'}{os.pathsep}/elsewhere"
    monkeypatch.setattr(os, "environ", own_python.environment({"PYTHONPATH": was}, tmp_path))
    own_python.restore()                                    # in the station
    monkeypatch.chdir(tmp_path)
    assert os.environ["PYTHONPATH"] == was
    assert own_python.environment(folder=second)["PYTHONPATH"] == "/elsewhere"


@pytest.mark.parametrize("start", ["the listener", "a slot's join", "the station"])
def test_the_folder_a_process_is_given_counts_where_the_person_stands_elsewhere(start, repo, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(own_python, "_left_out", set())
    given, seen = repo, []
    if start == "the station":
        given = Path(station_ipc.station_dir("s_none"))
    monkeypatch.setenv("PYTHONPATH", f"{given}{os.pathsep}{SRC}")
    if start == "a slot's join":
        monkeypatch.setattr(station, "run_bounded", lambda argv, *, env, cwd, timeout: seen.append(env) or (1, b""))
        with pytest.raises(station._Outcome):
            station._enrol(SimpleNamespace(session_id="s_none", dir=tmp_path), "one", tmp_path / "home" / "slot", "x", dict(os.environ), str(given))
    else:
        def popen(argv, **how):
            if argv[0] != sys.executable:
                return REAL_POPEN(argv, **how)
            seen.append(how["env"])
            return SimpleNamespace(pid=0)
        monkeypatch.setattr(subprocess, "Popen", popen)
        onboard.spawn_daemon(_profile(tmp_path, repo)) if start == "the listener" else station_ipc.spawn("s_none")
    assert [env["PYTHONPATH"] for env in seen] == [SRC]


def test_the_check_after_an_update_loads_nothing_of_the_repository(repo, tmp_path, monkeypatch):
    (repo / "collab.py").write_text((repo / "json.py").read_text())         # all that this one looks for
    monkeypatch.setenv("PYTHONPATH", f"{repo}{os.pathsep}{SRC}")
    assert update._version_now() == update.__version__
    assert not (tmp_path / "it ran").exists()


def test_the_installer_typed_by_its_path_runs_nothing_of_the_folder_one_stands_in(repo, tmp_path):
    """`~/collab/install.sh`, typed in somebody's repository. A copy of the script beside a package of nothing, with an
    index of nothing: it makes its venv, and gets no further than pip."""
    ours = tmp_path / "collab"
    ours.mkdir()
    shutil.copy2(Path(SRC).parent / "install.sh", ours)
    (ours / "pyproject.toml").write_text('[project]\nname = "nothing"\nversion = "0"\n')
    commands = tmp_path / "commands"
    commands.mkdir()
    for name in ("python3.13", "python3.12", "python3.11", "python3.10", "python3", "python"):
        (commands / name).symlink_to(getattr(sys, "_base_executable", sys.executable))
    done = REAL_RUN([str(ours / "install.sh")], cwd=repo, capture_output=True, text=True, timeout=120, env={
        "HOME": str(tmp_path / "home"), "PATH": f"{commands}:/usr/bin:/bin", "PIP_NO_INDEX": "1", "PIP_NO_CACHE_DIR": "1", "NO_COLOR": "1"})
    assert "[ok]   python 3." in done.stdout and (ours / ".venv" / "bin" / "python").exists(), done.stdout + done.stderr
    assert not (tmp_path / "it ran").exists(), (tmp_path / "it ran").read_text()


@pytest.mark.skipif(not Path("/proc/self/stat").exists(), reason="what an agent began is seen by /proc")
def test_a_listener_that_an_agent_holds_is_not_the_agents_own_work(way, tmp_path, monkeypatch):
    """Taken for a job of the agent's, it kept the agent's one place for up to four hours. The words are a listener's;
    the module is one of nothing."""
    (tmp_path / "collab_stands_still.py").write_text("import time\ntime.sleep(60)\n")
    monkeypatch.setattr(auto_start, "JOB_AFTER", 0.0)
    env = {**os.environ, "PYTHONPATH": str(tmp_path)}

    def works(module):
        words = own_python.argv("-m", module)
        agent = REAL_POPEN([sys.executable, "-c", "import subprocess, sys; print('on', flush=True); subprocess.run(sys.argv[1:])", *words],
                           env=env, stdout=subprocess.PIPE, text=True, start_new_session=True)
        try:
            agent.stdout.readline()
            until = time.monotonic() + 10
            while not (kids := Path(f"/proc/{agent.pid}/task/{agent.pid}/children").read_text().split()) and time.monotonic() < until:
                time.sleep(0.02)
            until = time.monotonic() + 10
            while module.encode() not in Path(f"/proc/{kids[0]}/cmdline").read_bytes() and time.monotonic() < until:
                time.sleep(0.02)
            return auto_start._jobs({"window": {"pid": agent.pid}})
        finally:
            os.killpg(agent.pid, signal.SIGKILL)            # ours, in a group of its own
            agent.wait()
            agent.stdout.close()
    assert works("collab_stands_still") is False
    (tmp_path / "a_test_run.py").write_text("import time\ntime.sleep(60)\n")
    assert works("a_test_run") is True, "the control: a run of the agent's own"


def test_what_a_process_of_ours_starts_for_the_person_has_their_own_pythonpath(repo, monkeypatch):
    """The listener runs their usage command and wakes their agent. What it did without for itself is not theirs to miss."""
    was = f"{os.pathsep}{SRC}{os.pathsep}{repo}"
    env = own_python.environment({**os.environ, "PYTHONPATH": was})
    said = REAL_RUN(own_python.argv("-c", "import os; from collab import own_python; own_python.restore();"
                                    "print(os.environ['PYTHONPATH'], own_python.HANDED in os.environ, sep='|')")
                    if own_python.KNOWS_P else
                    [sys.executable, "-c", "import sys; sys.path.pop(0); import os; from collab import own_python; own_python.restore();"
                     "print(os.environ['PYTHONPATH'], own_python.HANDED in os.environ, sep='|')"],
                    env=env, capture_output=True, text=True, timeout=30)
    assert said.stdout.strip() == f"{was}|False", said.stderr


@pytest.mark.parametrize("theirs", ["", "1"])
def test_what_keeps_the_folder_out_is_not_inherited_by_the_persons_agents(theirs, repo, monkeypatch):
    """With `PYTHONSAFEPATH` in its environment an agent's `python3 tools/report.py` finds no module beside it. Whoever
    has set it themselves keeps it."""
    monkeypatch.setattr(own_python, "KNOWS_P", True)
    monkeypatch.setattr(own_python, "_tree", lambda: "")
    _, env = own_python.detached("-m", "x", env={"PYTHONPATH": SRC} | ({"PYTHONSAFEPATH": theirs} if theirs else {}))
    assert env["PYTHONSAFEPATH"] == "1"
    monkeypatch.setattr(os, "environ", dict(env))
    own_python.restore()
    assert os.environ == {"PYTHONPATH": SRC} | ({"PYTHONSAFEPATH": theirs} if theirs else {})


@pytest.mark.parametrize("name", ["daemon_main", "hub_main", "proxy_main", "standby_main", "station_main", "logpipe", "cli"])
def test_each_of_them_puts_it_back(name):
    """Where it runs as a program, and nowhere else: a test that calls `main` has an environment of its own."""
    text = (Path(SRC) / "collab" / f"{name}.py").read_text()
    assert "own_python.restore()" in text[text.index('if __name__ == "__main__":'):]


# --- who knows our processes by their words ---------------------------------------------------

def test_a_process_of_ours_is_known_by_its_words_on_every_python(way):
    from collab import owner
    words = own_python.argv("-m", "collab.daemon_main", "s_1")
    assert own_python.module(words) == "collab.daemon_main" and owner._is_a_daemon(["/usr/bin/python3", *words[1:]])
    assert own_python.module(" ".join(["python3", *words[1:]]).split()) == "collab.daemon_main", "as `ps` has them, split at blanks"
    assert words[-3:] == ["-m", "collab.daemon_main", "s_1"], "what `ps … | grep` is told to look for"
    by_itself, _ = own_python.detached("-m", "collab.daemon_main", "s_1", env={})
    assert owner._is_a_daemon(["/usr/bin/python3", *by_itself[1:]]) and by_itself[-3:] == words[-3:]
    if own_python.KNOWS_P:
        assert by_itself[1:] == ["-m", "collab.daemon_main", "s_1"], "the only words that 2.5.0, installed beside it, knows"
    assert own_python.module([sys.executable, "-m", "collab.daemon_main", "s_1"]) == "collab.daemon_main", "as 2.5.0 started it"
    assert own_python.module([sys.executable, "-c", "print()", "collab.daemon_main"]) == ""
    assert not owner._is_a_daemon(["/usr/bin/python3", "-m", "pytest", "collab.daemon_main"])


def test_the_line_that_leads_back_to_2x_is_safe_in_a_repository():
    how = update.Install("pip", Path(sys.prefix), [])
    said = update.way_back(how)
    assert said.startswith("cd / && ") and " -P " not in said, "the one form that every Python and every shell takes"


def test_every_start_of_our_python_goes_through_one_place():
    """The next one that is written with `sys.executable, "-m"` stands in somebody's folder again."""
    import ast
    allowed = {("update.py", "pip"), ("update.py", "-c"),    # in an empty folder, both
               ("own_files.py", "-c")}                       # and this in Python's own
    others = []
    for path in sorted((Path(SRC) / "collab").rglob("*.py")):
        if path.name == "own_python.py":
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, (ast.List, ast.Tuple)) and len(node.elts) > 1 and ast.unparse(node.elts[0]) == "sys.executable":
                second = ast.unparse(node.elts[1]).strip("'")
                what = ast.unparse(node.elts[2]).strip("'") if second == "-m" else second
                if (path.name, what) not in allowed:
                    others.append(f"{path.name}:{node.lineno} {what}")
    assert sorted(o.split(":")[0] for o in others) == ["first_start.py", "reasoner.py", "script_panels.py"], others


# --- the whole of it --------------------------------------------------------------------------

def test_a_repository_with_a_json_py_of_its_own_has_a_session(tmp_path, repo):
    """The other half: a project may well have a `json.py` or an `http.py`. There no hub and no listener came up."""
    settings = Path(os.environ["COLLAB_CONFIG"])
    settings.parent.mkdir(parents=True, exist_ok=True)
    settings.write_text(json.dumps({"worker_auto_start": False}))
    env = {k: v for k, v in os.environ.items() if k not in config.AGENT_SESSION_KEYS}
    env.update(COLLAB_HOME="", COLLAB_NO_UPDATE_CHECK="1", NO_COLOR="1")

    def run(who, *words, check=True):
        done = REAL_RUN(own_python.argv("-m", "collab.cli", *words), cwd=repo, env={**env, "COLLAB_AGENT_ID": who},
                        capture_output=True, text=True, timeout=65)
        assert not check or done.returncode == 0, done.stdout + done.stderr
        return done.stdout
    try:
        run("host", "host", "--name", "host", "--no-tunnel", "--keep")
        named = {json.loads(p.read_text())["session_id"] for p in tmp_path.rglob("profile.json")}
        run("bob", "join", "--local", *named, "--name", "bob", "--keep")
        run("host", "send", "--to", "bob", "heard in a folder with a json.py")
        heard = "".join(run("bob", "recv", "--wait", "2") for _ in range(5))
        assert "heard in a folder with a json.py" in heard
        assert not (tmp_path / "it ran").exists(), (tmp_path / "it ran").read_text()
    finally:
        for who in ("bob", "host"):
            run(who, "daemon", "stop", check=False)
            run(who, "kill", "--disarm", check=False)
