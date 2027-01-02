"""The suite's guards for whoever runs it: their home folder, their signed-in coding agents and the collab they have installed
(`conftest.py`).

Each was broken in silence for weeks by tests that passed. So this runs a pytest of its own, with a home that has
something in it and «real» agents on its path, over a file of tests that do what those tests did.
"""

from __future__ import annotations

import os
import pwd
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parent

NAUGHTY = '''
import os, shutil, subprocess, sys
from pathlib import Path

def test_it_writes_into_the_home():
    from collab import skills
    (Path.home() / ".claude").mkdir(exist_ok=True)
    subprocess.run([sys.executable, "-m", "collab.cli", "skills", "install", "--agent", "claude-code", "--force"], check=True, timeout=60)
    assert (Path.home() / ".claude" / "skills" / "collab-join").exists()
    subprocess.run(["sh", "-c", "echo x > ~/by-a-shell"], check=True)

def test_it_starts_a_model_and_swallows_the_answer():
    subprocess.run(["claude", "--print", "hello"], capture_output=True)

def test_it_starts_one_by_a_path_written_by_hand():
    subprocess.run(["codex", "exec", "hello"], capture_output=True, env={"PATH": os.environ["THEIRS"] + ":/usr/bin:/bin"})

def test_it_starts_one_by_a_path_of_the_process(monkeypatch):
    monkeypatch.setenv("PATH", os.environ["THEIRS"] + ":/usr/bin:/bin")
    subprocess.run(["codex", "exec", "by the process"], capture_output=True)

def test_it_starts_one_through_a_login_shell_and_a_tmux_of_its_own(tmp_path):
    subprocess.run(["sh", "-lc", "claude by-a-login-shell"], capture_output=True, env={**os.environ, "PATH": os.environ["THEIRS"] + ":/usr/bin:/bin"})
    if shutil.which("tmux"):
        import time
        tmux = ["tmux", "-S", str(tmp_path / "s"), "-f", "/dev/null"]
        subprocess.run([*tmux, "new-session", "-d", "claude in-a-pane; echo over > " + str(tmp_path / "over")], check=True,
                       env={"PATH": os.environ["THEIRS"] + ":/usr/bin:/bin", "HOME": os.environ["HOME"]})
        until = time.monotonic() + 20
        while not (tmp_path / "over").exists() and time.monotonic() < until:
            time.sleep(0.05)

def test_a_bare_collab_is_the_trees(monkeypatch):
    import collab
    by_hand = os.environ["THEIRS"] + ":/usr/bin:/bin"
    for env in (None, {"PATH": by_hand, "HOME": os.environ["HOME"]}):
        done = subprocess.run(["collab", "--version"], capture_output=True, text=True, env=env)
        assert done.stdout.split() == ["collab", collab.__version__], done
    said = subprocess.run(["sh", "-c", "collab-statusline --help; command -v collab"], capture_output=True, text=True)
    assert said.stdout.splitlines()[-1].startswith(os.environ["TESTS_HOME"])

def test_it_brings_its_own_and_that_one_answers(tmp_path):
    own = tmp_path / "claude"
    own.write_text("#!/bin/sh\\necho mine\\n")
    own.chmod(0o755)
    for path in (f"{tmp_path}:{os.environ['PATH']}", f"{tmp_path}:{os.environ['THEIRS']}:/usr/bin:/bin"):
        done = subprocess.run(["claude"], capture_output=True, text=True, env={**os.environ, "PATH": path})
        assert done.stdout == "mine\\n"
'''


def test_here_too_the_home_is_not_the_runners():
    assert Path.home() == Path(os.environ["TESTS_HOME"]) != Path(pwd.getpwuid(os.getuid()).pw_dir)


def test_a_tmux_of_a_test_starts_however_long_the_name_of_the_runs_folder_is(tmp_path):
    """One file's nine tests that start a tmux failed in two runs whose folder had a longer name than the others (`conftest.py`)."""
    if not shutil.which("tmux"):
        pytest.skip("needs tmux")
    long = tmp_path / ("a-folder-named-after-its-run-" + "x" * 60)
    long.mkdir()
    done = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", str(HERE / "test_a_wake_is_rearmed_only_on_an_agent.py"),
                           "-k", "could_not_be_read or own_process"], env={**os.environ, "TMUX_TMPDIR": str(long)}, capture_output=True, text=True, timeout=120)
    assert done.returncode == 0 and "2 passed" in done.stdout, done.stdout[-2000:]
    assert not list(long.iterdir())


def test_a_test_that_would_write_there_writes_elsewhere_and_one_that_starts_a_model_fails(tmp_path):
    home, theirs = tmp_path / "home", tmp_path / "theirs"
    kept = home / ".claude" / "skills" / "collab-join"
    kept.mkdir(parents=True)
    (kept / "SKILL.md").write_text("theirs")
    theirs.mkdir()
    for name in ("claude", "codex", "collab", "collab-statusline"):
        (theirs / name).write_text(f"#!/bin/sh\necho started >> {tmp_path}/spent\n")
        (theirs / name).chmod(0o755)
    # BESIDE THE REAL conftest, in a folder of its own: a file among the tests would be collected by the run that wrote it.
    suite = tmp_path / "suite"
    suite.mkdir()
    for entry in HERE.iterdir():
        if entry.is_dir() or not entry.name.startswith("test_"):
            (suite / entry.name).symlink_to(entry)
    (suite / "test_naughty.py").write_text(NAUGHTY)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("TESTS_", "COLLAB_"))}
    past = [p for p in env["PATH"].split(os.pathsep) if not p.endswith(("_floor", "tree-bin"))]
    env |= {"HOME": str(home), "CLAUDE_CONFIG_DIR": str(home / ".claude"), "THEIRS": str(theirs), "PATH": os.pathsep.join([str(theirs), *past]),
            "PYTHONPATH": str(HERE.parent / "src"), "COLLAB_TEST_LOCK": "off", "TESTS_MODEL_CLI_ASKED": str(tmp_path / "asked")}
    before = sorted((str(p), p.stat().st_mtime_ns) for p in home.rglob("*"))
    done = subprocess.run([sys.executable, "-m", "pytest", str(suite / "test_naughty.py"), "-q", "-p", "no:cacheprovider", "-W", "ignore",
                           f"--rootdir={suite}", f"--basetemp={tmp_path / 'inner'}"], cwd=suite, env=env, capture_output=True, text=True, timeout=180)
    said = done.stdout
    assert sorted((str(p), p.stat().st_mtime_ns) for p in home.rglob("*")) == before, "the runner's home was touched"
    assert not (tmp_path / "spent").exists(), "the runner's own agent was started"
    assert "ERROR test_naughty.py::test_it_starts_a_model_and_swallows_the_answer" in said, said
    assert "ERROR test_naughty.py::test_it_starts_one_by_a_path_written_by_hand" in said and "codex exec hello" in said
    assert "codex exec by the process" in said and "claude by-a-login-shell" in said
    assert "claude in-a-pane" in said or not shutil.which("tmux")
    assert "7 passed, 4 errors" in said, said[-3000:]


def test_a_test_may_replace_what_the_guards_would_have_called(monkeypatch, tmp_path):
    """They stand in every start of a process. A `shutil.which` of one argument, put there by a test of something else, was
    called by them with two."""
    def never(*a, **k):
        raise AssertionError("the guard went through a name that a test had replaced")
    import builtins
    import shutil as real
    (tmp_path / "x").mkdir()
    with monkeypatch.context() as m:
        m.setattr(real, "which", lambda _: None)
        for module, name in ((os.path, "isfile"), (os.path, "exists"), (os.path, "isdir"), (os, "access"), (os, "stat"), (builtins, "open")):
            m.setattr(module, name, never)
        m.setattr(os, "environ", {"PATH": "/nowhere"})
        for env in (None, {"PATH": "/usr/bin:/bin"}):
            run = subprocess.Popen(["/bin/sh", "-c", "exit 7"], env=env)
            code = run.wait(20)
            assert code == 7
