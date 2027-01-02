"""A test run that `timeout` cuts off, or whose terminal closes, takes with it what its fixtures started.

By execution: a pytest of its own opens a real World (a tmux server, a hub, a station, listeners and a stand-in agent), and is
ended from outside while a test of it still runs. What cannot be covered is said in `cut_off.py`: SIGKILL.
"""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

import cut_off

HERE = Path(__file__).resolve().parent
pytestmark = pytest.mark.skipif(not Path("/proc/self/environ").exists(), reason="reads /proc")

INNER = '''
import os, time
from pathlib import Path
from test_an_agent_that_starts_collab_appears_once import _world
import pytest

@pytest.fixture(scope="module")
def world(tmp_path_factory):
    w = _world(tmp_path_factory, "cut", [{"slot": "builder", "agent": "codex"}])
    try:
        w.type("main:0", "collab")
        w.wait(lambda: "nothing has started" in w.screen(), "the preview", 60)
        w.tmux("send-keys", "-t", "main:0", "Enter")
        w.wait(lambda: (m := w.marked().get("builder")) and m.get("stamp"), "the builder", 150)
        yield w
    finally:
        w.teardown()

def test_it_is_cut_off_in_here(world):
    Path(os.environ["SAID"]).write_text(f"{world.name}\\n{world.root}\\n{len(world.processes())}\\n")
    time.sleep(300)
'''


def _of(folder: str) -> dict[int, str]:
    """Living processes that work in `folder` or have it in their environment. Only read."""
    found = {}
    for entry in os.listdir("/proc"):
        if not entry.isdigit() or int(entry) == os.getpid():
            continue
        try:
            if Path(f"/proc/{entry}/stat").read_text().rsplit(")", 1)[1].split()[0] in "ZX":
                continue
            where, env = os.readlink(f"/proc/{entry}/cwd"), Path(f"/proc/{entry}/environ").read_bytes()
            if where.startswith(folder) or folder.encode() in env:
                found[int(entry)] = Path(f"/proc/{entry}/cmdline").read_bytes().replace(b"\0", b" ").decode(errors="replace")[:160]
        except OSError:
            continue
    return found


@pytest.mark.skipif(not shutil.which("tmux") or not shutil.which("git") or not shutil.which("timeout"), reason="needs tmux, git and timeout")
@pytest.mark.parametrize("ending", [signal.SIGTERM, signal.SIGHUP], ids=["timeout", "its terminal closes"])
def test_a_world_goes_with_the_run_that_is_cut_off(tmp_path, ending):
    suite, said = tmp_path / "suite", tmp_path / "said"
    suite.mkdir()
    for entry in HERE.iterdir():
        if entry.name != "__pycache__":
            (suite / entry.name).symlink_to(entry)
    (suite / "test_inner_world.py").write_text(INNER)
    base = tmp_path / "base"
    env = {**os.environ, "SAID": str(said), "PYTHONPATH": str(HERE.parent / "src"), "COLLAB_TEST_LOCK": "off"}
    # `timeout` ITSELF, told to end now by the signal that it would send at its time: a World takes from ten seconds to a
    # minute to open, and a figure that is right for one machine cuts the other off before there is anything to leave.
    run = subprocess.Popen(["timeout", "280", sys.executable, "-m", "pytest", str(suite / "test_inner_world.py"), "-q", "-p", "no:cacheprovider",
                            "-W", "ignore", f"--rootdir={suite}", f"--basetemp={base}"], cwd=suite, env=env, stdout=subprocess.PIPE,
                           stderr=subprocess.STDOUT, text=True, start_new_session=True)
    left, name = {}, ""
    try:
        until = time.monotonic() + 270
        while not (said.exists() and said.read_text().count("\n") == 3):
            assert run.poll() is None and time.monotonic() < until, run.communicate(timeout=10)[0][-3000:]
            time.sleep(0.2)
        name, root, count = said.read_text().split("\n")[:3]
        assert int(count) >= 4 and len(_of(root)) >= 4, "a tmux server, a hub, a station and a listener at the least: else this shows nothing"
        run.send_signal(ending)                 # `timeout` passes on what it is sent, to the run and to its group
        out, _ = run.communicate(timeout=120)
        until = time.monotonic() + 15
        while (left := _of(str(base))) and time.monotonic() < until:
            time.sleep(0.2)
        assert left == {}, "left running:\n" + "\n".join(f"{pid}: {cmd}" for pid, cmd in left.items())
        assert subprocess.run(["tmux", "-L", name, "list-sessions"], capture_output=True).returncode != 0
        assert f"KeyboardInterrupt: {ending.name}" in out, out[-3000:]
    finally:
        if run.poll() is None:
            os.killpg(run.pid, signal.SIGKILL)
            run.communicate()
        if name:
            subprocess.run(["tmux", "-L", name, "kill-server"], capture_output=True)
        for pid in _of(str(base)):              # each has this test's own folder in its environment
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass


ONE = """
import os, signal, sys, time
sys.path.insert(0, {here!r})
import cut_off
cut_off.watch()
"""


def _python(code, *, before=None):
    return subprocess.Popen([sys.executable, "-c", ONE.format(here=str(HERE)) + code], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, preexec_fn=before)


def test_the_cleaning_is_not_interrupted_by_the_same_signal_again():
    """`timeout` signals the process and then its group. A signal that a child of the run gets is not the run's."""
    run = _python('''
try:
    print("up", flush=True)         # INSIDE: the signal comes as soon as this is read, and met the child still in this line
    time.sleep(60)
except KeyboardInterrupt as why:
    os.kill(os.getpid(), signal.SIGTERM); os.kill(os.getpid(), signal.SIGHUP)
    time.sleep(0.5)
    print("cleaned after", why, flush=True)
''')
    assert run.stdout.readline() == "up\n"
    run.send_signal(signal.SIGTERM)
    out, err = run.communicate(timeout=20)
    assert out == "cleaned after SIGTERM\n" and run.returncode == 0, err


def test_a_child_of_the_run_ends_by_the_signal_as_it_always_did():
    """A program that a test starts has the default back when it begins, and a fork puts it back itself: tests end their
    children by SIGTERM and look at how they went."""
    run = _python('''
import subprocess
child = subprocess.Popen([sys.executable, "-c", "import signal, time; print(signal.getsignal(signal.SIGTERM).name, flush=True); time.sleep(60)"], stdout=subprocess.PIPE, text=True)
print(child.stdout.readline().strip()); child.terminate(); print(child.wait(20))
pid = os.fork()
if not pid:
    try:
        time.sleep(60)
    finally:
        os._exit(3)
time.sleep(0.5); os.kill(pid, 0); os.kill(pid, signal.SIGTERM); print(os.WTERMSIG(os.waitpid(pid, 0)[1]))
''')
    out, err = run.communicate(timeout=60)
    assert out.split() == ["SIG_DFL", str(-signal.SIGTERM), str(int(signal.SIGTERM))], (out, err)


def test_what_is_ignored_or_taken_stays_so_and_the_default_is_watched_again():
    """`nohup` ignores SIGHUP on purpose; and an asyncio loop that listened for SIGTERM leaves the default behind."""
    run = _python('''
print(signal.getsignal(signal.SIGHUP) is signal.SIG_IGN)
mine = lambda *_: None
signal.signal(signal.SIGTERM, mine); cut_off.watch(); print(signal.getsignal(signal.SIGTERM) is mine)
signal.signal(signal.SIGTERM, signal.SIG_DFL); cut_off.watch(); print(signal.getsignal(signal.SIGTERM) is cut_off._ended)
''', before=lambda: signal.signal(signal.SIGHUP, signal.SIG_IGN))
    out, err = run.communicate(timeout=20)
    assert out.split() == ["True"] * 3, (out, err)


def test_this_run_is_watched():
    assert signal.getsignal(signal.SIGTERM) is cut_off._ended
