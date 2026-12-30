from __future__ import annotations

from this_version import OUR_HEADERS

import curses
import logging
import os
import socket
import threading
import time

import pytest

# THE HOME OF WHOEVER RUNS THE SUITE IS NOT THE SUITE'S. Before `collab` is imported, which has paths under it from
# that moment. On 2026-12-27 one test ran an update's refresh for real, and the skills of the owner's agents were made
# anew, twelve in `~/.claude/skills` and twelve in `~/.codex/skills`, as links into the worktree of that run; every full suite
# had done it. Found next, by running each of the 582 files under a home of its own and looking at what was left there:
# a `~/.lesshst`, and all that a real `claude` writes when it starts. Redirected here once, and not test by test: the ones
# that forget are found by nobody. In the environment, so whatever a test starts has it too.
if not os.environ.get("TESTS_HOME"):
    import atexit
    import shutil
    import tempfile
    os.environ["TESTS_HOME"] = tempfile.mkdtemp(prefix="collab-suite-home-")
    atexit.register(shutil.rmtree, os.environ["TESTS_HOME"], ignore_errors=True)
os.environ["HOME"] = os.environ["TESTS_HOME"]
for _elsewhere in ("CLAUDE_CONFIG_DIR", "CODEX_HOME", "COLLAB_AGENT_HOME", "ANTIGRAVITY_APP_DATA_DIR",
                   "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CACHE_HOME"):
    os.environ.pop(_elsewhere, None)          # each names a folder of theirs, whatever HOME says

# A SOCKET'S PATH HAS ROOM FOR 107 CHARACTERS (103 on macOS), and the tests that start a tmux name its socket after themselves, their
# process and a number: up to 33. In a folder that was named after a run and its seven-digit process that made 109, tmux said «File name too long»,
# and the nine tests of one file that start one failed, twice in two long runs and in no run that was made to see it again: their folders had
# shorter names (2026-12-28). So whoever hands the suite too long a folder for tmux has it put into a short one, once and for all files.
if len(f"{os.environ.get('TMUX_TMPDIR') or '/tmp'}/tmux-{os.getuid()}/") + 40 > 103:
    import atexit
    import shutil
    import tempfile
    os.environ["TMUX_TMPDIR"] = tempfile.mkdtemp(prefix="collab-t-", dir="/tmp")
    atexit.register(shutil.rmtree, os.environ["TMUX_TMPDIR"], ignore_errors=True)

from collab import config, process_reads, themes
from collab.client import tui
from collab.config import SessionProfile
from collab.server.app import create_app
from collab.server.auth import new_secret
from collab.server.store import Store


# NO TEST HUB REUSES THE MACHINE'S OWN NGROK TUNNEL. A hub a test spawns probes ngrok's
# local API and reuses a tunnel already pointed at its port; on a machine with
# a real agent, one left on a now-free port made a refused tunnel read as up.
# Set at import, so every process a test starts inherits it; the tests of the
# probe itself choose their ports explicitly.
os.environ["COLLAB_NGROK_API_PORTS"] = ""

# NO COMMAND OF A TEST LOOKS FOR A NEWER COLLAB. `collab host` and `collab join` ask GitHub as they start (`update.check`), and so did every test that
# runs one, from each runner and from the owner's own machine, until the guard on other machines saw it (2026-12-30). By the product's own switch; a test that is ABOUT
# that look takes it away again, or gives a program «0», and brings somebody in GitHub's place.
os.environ["COLLAB_NO_UPDATE_CHECK"] = "1"

# WHOEVER IMPORTS THIS FILE IS KEPT OUT OF THE OWNER'S CONFIG, FIXTURE OR NO FIXTURE.
# The guard below (`_never_the_machines_own_config`) is an autouse fixture, and
# a probe file outside this folder that borrowed the suite's fixtures with
# `from conftest import *` did not get it: a star import skips every name that
# begins with «_». Its tests then ran against `~/.config/collab/`, and on
# 2026-12-22 one wrote `stations/s_test/remote-launch.json` there, on a machine
# with live sessions. So the floor is laid at import, where no spelling of the
# import can miss it: a config and a state folder of this process's own, in
# the environment, inherited by every process it starts. The fixture still
# gives each test its own on top of this; a value already set is left alone.
import atexit as _atexit  # noqa: E402
import importlib.util as _importlib_util  # noqa: E402
import shutil as _shutil  # noqa: E402
import subprocess as _subprocess  # noqa: E402
import tempfile as _tempfile  # noqa: E402

if not os.environ.get("COLLAB_CONFIG"):
    _FLOOR = _tempfile.mkdtemp(prefix="collab-suite-floor-")
    _atexit.register(_shutil.rmtree, _FLOOR, ignore_errors=True)
    os.environ["COLLAB_CONFIG"] = os.path.join(_FLOOR, "collab", "config.json")
    os.environ.setdefault("COLLAB_AGENT_CONFIG", os.path.join(_FLOOR, "collab", "agent-settings.json"))
    os.environ.setdefault("COLLAB_STATE_DIR", os.path.join(_FLOOR, "state"))
    os.environ.setdefault("COLLAB_NO_WORKER", "1")

# WHAT RUNS INSIDE EVERY TEST GOES BY ITS OWN NAMES. The guards below stand in each start of a process, and a test may have put
# something else in the place of whatever they call: two tests of the certificate tool put a `shutil.which` of one argument
# there, and both failed in the guard, always, on the way to 2.5.1. So what is used at that moment is taken here, before any
# test: the functions themselves, and THE environment that a child inherits, whatever `os.environ` names by then.
_ENVIRON, _SEP, _stat, _access, _open = os.environ, os.pathsep, os.stat, os.access, open


def _led_to(name, path):
    """What `name` is on this PATH, or None: `shutil.which` without going through anything that has a name elsewhere."""
    for folder in path.split(_SEP):
        there = f"{folder.rstrip('/') or '/'}/{name}" if folder else name
        try:
            if _stat(there).st_mode & 0o170000 == 0o100000 and _access(there, 1):       # a file, that may be run
                return there
        except (OSError, ValueError):
            pass
    return None


# NO TEST OPENS A TUNNEL OF THIS MACHINE'S. A hub that nobody tells otherwise publishes itself, and a test that starts a real one
# with the environment it was given ran the machine's own ngrok, with its owner's account: on 2026-12-25 `ngrok http 42344` was seen
# under a test of a hub that is stopped (test_a_hub_stopped_on_purpose_stays_stopped.py), for hubs with invites in them. The
# variable above only keeps a hub off a tunnel that is there already. So a stand-in that opens nothing and exits 1 is FIRST ON PATH
# for everything here. A test that brings a fake ngrok puts it before this one and gets its own; `COLLAB_NO_TUNNEL=1` for all would
# have ended what those test, without a word.
_NGROK_FLOOR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ngrok_floor")
#: This machine's own, or None. Looked up before the stand-in is in front of it, and past that of a run that started this one.
THE_MACHINES_NGROK = _led_to("ngrok", os.pathsep.join(
    p for p in os.environ.get("PATH", os.defpath).split(os.pathsep) if os.path.basename(p) != "ngrok_floor"))
os.environ["PATH"] = os.pathsep.join([_NGROK_FLOOR, os.environ.get("PATH", os.defpath)])

# NO TEST STARTS A MODEL. The worker's tests bring a stand-in for `claude` by a fixture, and a file that borrowed their
# helper without it ran the machine's own, twice each time, signed in as whoever ran the suite: a paid turn, and a
# test that passed. So stand-ins that start nothing are first on PATH here too, and a test that reaches one FAILS,
# whatever it made of the answer (`_no_model_was_started`): a refusal alone was swallowed as «the worker's turn failed».
_MODEL_FLOOR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "model_cli_floor")

# A BARE `collab` IS THE TREE'S. Left to the runner's PATH it was whatever they have installed: fourteen tests of
# `test_a_sender_may_ask_which_targets_it_may_name` needed one there and had 2.4.4, and said nothing of the tree they stood
# in. NOT ONE THAT REFUSES, as for the models: collab itself asks its PATH for the installed one, and takes a wake's command
# only if it is that (`remote_delivery.destination`), so there has to be one. Written at each run, with this Python and this
# tree in it, so that it is the same whatever environment a test gives it.
_TREE_BIN = os.path.join(os.environ["TESTS_HOME"], "tree-bin")
_TREE_SRC = os.path.dirname(os.path.dirname(os.path.abspath(config.__file__)))       # what is being tested, by where it was imported from
if not os.path.isdir(_TREE_BIN):
    import sys
    os.makedirs(_TREE_BIN)
    for _name, _module in (("collab", "collab.cli"), ("collab-statusline", "collab.statusline.entry")):
        with open(os.path.join(_TREE_BIN, _name), "w", encoding="utf-8") as _script:
            _script.write(f"#!{sys.executable}\nimport sys\nsys.path.insert(0, {_TREE_SRC!r})\nfrom {_module} import main\nsys.exit(main())\n")
        os.chmod(os.path.join(_TREE_BIN, _name), 0o755)
_FLOOR_DIRS = [folder for folder in (_MODEL_FLOOR, _TREE_BIN) if os.path.isdir(folder)]
_MODEL_CLIS = tuple(sorted(name for folder in _FLOOR_DIRS for name in os.listdir(folder)))
_PAST_THE_FLOOR = os.pathsep.join(p for p in os.environ["PATH"].split(os.pathsep) if os.path.basename(p) not in ("model_cli_floor", "tree-bin"))
#: This machine's own, by name; past the stand-ins of a run that started this one.
THE_MACHINES_MODELS = {name: found for name in _MODEL_CLIS if (found := _led_to(name, _PAST_THE_FLOOR))}
_THEIR_FOLDERS = frozenset(os.path.dirname(real) for real in THE_MACHINES_MODELS.values())
os.environ["PATH"] = os.pathsep.join([*_FLOOR_DIRS, _PAST_THE_FLOOR])
if not os.environ.get("TESTS_MODEL_CLI_ASKED"):
    os.environ["TESTS_MODEL_CLI_ASKED"] = os.path.join(os.environ["TESTS_HOME"], "a-model-was-started")
_MODELS_ASKED = os.environ["TESTS_MODEL_CLI_ASKED"]


def _models_asked():
    try:
        with _open(_MODELS_ASKED, encoding="utf-8", errors="replace") as said:
            return said.read().splitlines()
    except FileNotFoundError:
        return []


@pytest.fixture(autouse=True)
def _no_model_was_started():
    before = len(_models_asked())
    yield
    if asked := _models_asked()[before:]:
        pytest.fail("a test started this machine's own model CLI, but for the stand-in: " + "; ".join(asked), pytrace=False)


# A PROCESS THAT DIES OF A SIGNAL SAYS WHERE, in a file that outlives its test: `crash_floor/sitecustomize.py`.
# The variable's name does not begin with «COLLAB_»: tests, and our own code, leave those out of what they start.
os.environ.setdefault("PYTHONFAULTHANDLER", "1")
_CRASHES_ARE_OURS = not os.environ.get("TESTS_LEAVE_CRASHES_IN")   # and not of a run that started this one
if _CRASHES_ARE_OURS:
    os.environ["TESTS_LEAVE_CRASHES_IN"] = _tempfile.mkdtemp(prefix="collab-crashes-")
_CRASHES = os.environ["TESTS_LEAVE_CRASHES_IN"]
_CRASH_FLOOR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "crash_floor")
os.environ["PYTHONPATH"] = os.pathsep.join([_CRASH_FLOOR, *filter(None, [os.environ.get("PYTHONPATH")])])

# NO TEST ASKS ANOTHER MACHINE: `crash_floor/no_other_machine.py`, which every Python that a test starts reads too.
if not os.environ.get("TESTS_OTHER_MACHINES_ASKED"):
    os.environ["TESTS_OTHER_MACHINES_ASKED"] = os.path.join(os.environ["TESTS_HOME"], "another-machine-was-asked")
_OTHERS_ASKED = os.environ["TESTS_OTHER_MACHINES_ASKED"]
_watcher = _importlib_util.spec_from_file_location("no_other_machine", os.path.join(_CRASH_FLOOR, "no_other_machine.py"))
(_no_other_machine := _importlib_util.module_from_spec(_watcher)).__spec__.loader.exec_module(_no_other_machine)
_no_other_machine.watch()


#: Which notes a test was failed for, by their number in that file; and how many another run had written there before.
_OTHERS_TOLD, _OTHERS_BEFORE = set(), []


def _others_asked():
    try:
        with _open(_OTHERS_ASKED, encoding="utf-8", errors="replace") as said:
            return said.read().splitlines()
    except FileNotFoundError:
        return []


@pytest.fixture(autouse=True)
def _no_other_machine_was_asked():
    before = len(_others_asked())
    yield
    asked = _others_asked()[before:]
    _OTHERS_TOLD.update(range(before, before + len(asked)))
    if asked:
        pytest.fail("a test asked another machine than this one, and was refused: " + "; ".join(dict.fromkeys(asked)), pytrace=False)


def _with_the_model_floor(path):
    """The floor just before the first folder that has one of the machine's own: a test's stand-ins stay in front of it."""
    folders = path.split(_SEP)
    at = next((n for n, folder in enumerate(folders) if folder.rstrip("/") in _THEIR_FOLDERS), 0)
    return _SEP.join([*folders[:at], *_FLOOR_DIRS, *folders[at:]])


# AND ONE THAT IS GIVEN A PYTHONPATH OF ITS OWN, as some seventy places here do: the floor is put before it as it is
# started. Not at each of those places: the next one would be written without it, and a death there seen by nobody.
# Only where there is a PYTHONPATH: whoever gives none starts no collab of ours, or starts it bare on purpose.
_start = _subprocess.Popen.__init__


def _start_on_the_floor(self, args, bufsize=-1, executable=None, stdin=None, stdout=None, stderr=None, preexec_fn=None,
                        close_fds=True, shell=False, cwd=None, env=None, *rest, **more):
    if env is not None and env.get("PATH") and THE_MACHINES_NGROK and _led_to("ngrok", env["PATH"]) == THE_MACHINES_NGROK:
        env = {**env, "PATH": _NGROK_FLOOR + _SEP + env["PATH"]}      # a PATH written out by hand that leads to it all the same
    # AND THE MODELS' FLOOR, whether the PATH was written into `env` or into this process's own by a test. What such a
    # process starts in its turn – a station's agent, a private tmux server and its panes, a login shell – inherits it: the
    # real ones are in folders of the runner's home, and no profile of theirs is read under the suite's.
    given = _ENVIRON if env is None else env
    if given.get("PATH") and any(_led_to(n, given["PATH"]) == real for n, real in THE_MACHINES_MODELS.items()):
        env = {**given, "PATH": _with_the_model_floor(given["PATH"]), "TESTS_MODEL_CLI_ASKED": given.get("TESTS_MODEL_CLI_ASKED") or _MODELS_ASKED}
    if env is None and _ENVIRON.get("PYTHONPATH") and _CRASH_FLOOR not in _ENVIRON["PYTHONPATH"].split(_SEP):
        env = dict(_ENVIRON)                                            # a test has put a PYTHONPATH of its own into this process's
    if env is not None and env.get("PYTHONPATH") and _CRASH_FLOOR not in env["PYTHONPATH"].split(_SEP):
        env = {**env, "PYTHONPATH": _CRASH_FLOOR + _SEP + env["PYTHONPATH"], "PYTHONFAULTHANDLER": "1",
               "TESTS_LEAVE_CRASHES_IN": _CRASHES}
    if env is not None and env.get("PYTHONPATH") and not env.get("TESTS_OTHER_MACHINES_ASKED"):
        env = {**env, "TESTS_OTHER_MACHINES_ASKED": _OTHERS_ASKED}      # one that has the floor, written out by hand, and not the file
    if env is not None and env.get("PYTHONPATH") and "COLLAB_NO_UPDATE_CHECK" not in env:
        env = {**env, "COLLAB_NO_UPDATE_CHECK": "1"}
    _start(self, args, bufsize, executable, stdin, stdout, stderr, preexec_fn, close_fds, shell, cwd, env, *rest, **more)


_subprocess.Popen.__init__ = _start_on_the_floor


def _as_from_a_socket(answers):
    """AN ANSWER OF `httpx.MockTransport` IS READ ALREADY where it was made from `json=` or `content=`, and cannot be read a piece at a time.
    None is that comes from a socket, and collab reads its host's under a bound (`client/bounded_answer.py`).
    IT COMES IN ONE PIECE, and no bound is held with it: `test_no_answer_of_the_hubs_is_read_without_a_bound` has a host of its own."""
    import httpx

    def unread(answer):
        if not answer.is_stream_consumed or "content-encoding" in answer.headers:
            return answer
        return httpx.Response(answer.status_code, headers=answer.headers, stream=httpx.ByteStream(answer.content), extensions=answer.extensions)
    return unread(answers)


def _mocks_answer_as_sockets_do():
    import httpx
    now, later = httpx.MockTransport.handle_request, httpx.MockTransport.handle_async_request

    async def handle_async_request(self, request):
        return _as_from_a_socket(await later(self, request))
    httpx.MockTransport.handle_request = lambda self, request: _as_from_a_socket(now(self, request))
    httpx.MockTransport.handle_async_request = handle_async_request


_mocks_answer_as_sockets_do()


@pytest.hookimpl(wrapper=True)
def pytest_make_collect_report(collector):
    """Says which file is being read, for a note that has no test to name."""
    if not isinstance(collector, pytest.Module):
        return (yield)
    os.environ[_no_other_machine.READ] = collector.nodeid
    try:
        return (yield)
    finally:
        os.environ.pop(_no_other_machine.READ, None)


def _asked_by_no_test():
    """What was asked outside a test's own time: as a file is read, or by a fixture of a whole module."""
    return [line for n, line in enumerate(_others_asked()) if n >= _OTHERS_BEFORE[0] and n not in _OTHERS_TOLD]


def pytest_sessionfinish(session):
    if _asked_by_no_test() and session.exitstatus in (0, 5):
        session.exitstatus = 1


def pytest_terminal_summary(terminalreporter):
    """Said at the end of the run, whatever the tests made of it; the folder is kept only then."""
    if asked := _asked_by_no_test():
        terminalreporter.section("ANOTHER MACHINE WAS ASKED outside a test's own time, and refused: this run has failed")
        for note in dict.fromkeys(asked):       # each begins as an error does: by that GitHub's summary of a shard picks it up (`.github/workflows/tests.yml`)
            terminalreporter.write_line(f"ERROR another machine was asked outside a test's own time: {note}")
    died = []
    for name in sorted(os.listdir(_CRASHES)) if os.path.isdir(_CRASHES) else ():
        with open(os.path.join(_CRASHES, name), encoding="utf-8", errors="replace") as kept:
            if "Fatal Python error" in (text := kept.read()):
                died.append((name, text))
    for name, text in died:
        terminalreporter.section(f"A PYTHON DIED OF A SIGNAL: {os.path.join(_CRASHES, name)}")
        terminalreporter.write(text[:6000] + "\n")
    if not died and _CRASHES_ARE_OURS:
        _shutil.rmtree(_CRASHES, ignore_errors=True)


# «.invalid» IS NEVER LOOKED UP. A test that wants a hub which is not there names one so, and the name went to the
# machine's own name server: with that one slow for a minute, a dashboard's poll was still waiting when its test ended,
# and eighteen tests of two files failed that pass everywhere else (2026-12-22). The ending is kept for names that do
# not exist (RFC 6761), so the answer is known. In this process only: one that a test starts asks as it always did.
_look_up = socket.getaddrinfo


def _no_such_host(host, *args, **kwargs):
    name = host.decode("ascii", "replace") if isinstance(host, bytes) else str(host or "")
    if name.rstrip(".").lower().endswith(".invalid"):
        raise socket.gaierror(socket.EAI_NONAME, "Name or service not known")
    return _look_up(host, *args, **kwargs)


socket.getaddrinfo = _no_such_host

# One full run per machine at a time; the hooks live in suite_lock.
import cut_off  # noqa: E402
from suite_lock import pytest_collection_finish, pytest_unconfigure  # noqa: E402,F401


# A THREAD A TEST STARTED MUST BE GONE WHEN IT ENDS. Collab's own threads
# (a log writer, a pump, a proxy) left behind by one test kept running into the
# next ones: they held files and memory a later test measured, and woke on
# state that test owned. Checked after every fixture has been torn down, by
# thread object, not name, so a thread of the same name from earlier is not
# mistaken for this test's.
# NOT SEEN: threads that are not collab's own by name or target, such as a
# `ThreadPoolExecutor-*` worker or an `asyncio_*` loop thread.
LEFT_THREAD_DEADLINE = 2.0   # one deadline for the whole test, not one per thread


def pytest_configure(config):
    _OTHERS_BEFORE[:] = [len(_others_asked())]
    cut_off.watch()                             # a run that is ended from outside takes its fixtures down
    config.addinivalue_line(
        "markers", "leaves_collab_thread(reason): this test leaves a collab "
        "thread running on purpose; the leftover-thread check skips it")


def _collab_threads_since(before):
    """The collab threads alive now that were not alive before."""
    left = []
    for thread in threading.enumerate():
        if thread in before or not thread.is_alive():
            continue
        target = getattr(thread, "_target", None)
        module = getattr(target, "__module__", "") or ""
        if thread.name.startswith("collab") or module.startswith("collab"):
            left.append(thread)
    return left


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_runtest_setup(item):
    cut_off.watch()
    item.stash[_THREADS_BEFORE] = set(threading.enumerate())
    return (yield)


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_runtest_teardown(item, nextitem):
    result = yield
    if died := _tasks_that_died_unheard():
        pytest.fail("left a task whose error nobody took: " + "; ".join(died), pytrace=False)
    before = item.stash.get(_THREADS_BEFORE, None)
    marker = item.get_closest_marker("leaves_collab_thread")
    if marker is not None:
        reason = marker.args[0] if marker.args else marker.kwargs.get("reason", "")
        if not (isinstance(reason, str) and reason.strip()):
            pytest.fail("leaves_collab_thread needs a reason", pytrace=False)
        return result
    if before is None:
        return result
    left = _collab_threads_since(before)
    if left:
        # THE PROCESS-WIDE WRITERS start on the first line anybody logs, so
        # whichever test logs first would own them. Closed here; the next
        # line starts them again.
        from collab import diagnostics, logcap
        logcap.WRITER.close()
        diagnostics.close()
        deadline = time.monotonic() + LEFT_THREAD_DEADLINE
        for thread in left:
            thread.join(max(0.0, deadline - time.monotonic()))
        left = _collab_threads_since(before)
    if left:
        names = ", ".join(sorted(thread.name for thread in left))
        pytest.fail(f"collab thread(s) still running after the test: {names}",
                    pytrace=False)
    return result


_THREADS_BEFORE = pytest.StashKey[set]()


# NOR A TASK THAT DIED AND NOBODY WAS TOLD. Python says so only as it clears the task away, which may be a thousand tests
# later: a daemon made with `__new__` and without an inbox had its catch-up die in one test, and a test of the A2A calls, which
# asks that nothing with a traceback is in the log, was red for it, on one Python, in one order of the files. Asked at the end of each
# test, so that it names itself. No collection of rubbish is needed: asyncio knows every task that is there still, those that have
# ended too, and what was cleared away in the meantime was said.
_UNHEARD: list[str] = []


class _Unheard(logging.Handler):
    def emit(self, record):
        # A TASK'S ALONE. On Python 3.10 asyncio leaves such a future of its own behind every program that ends without having read what it was given.
        if (said := record.getMessage()).startswith("Task exception was never retrieved"):
            _UNHEARD.append(f"{said.splitlines()[-1][:300]}")


logging.getLogger("asyncio").addHandler(_Unheard())


def _tasks_that_died_unheard():
    """Each once: asked for here, its error counts as taken."""
    import asyncio
    known = getattr(asyncio.tasks, "_scheduled_tasks", None)             # 3.12 and later; before, one set for all
    for task in list(getattr(asyncio.tasks, "_all_tasks", ()) if known is None else known):
        if task.done() and not task.cancelled() and getattr(task, "_log_traceback", False):
            _UNHEARD.append(repr(task)[:300])
            task.exception()
    found = _UNHEARD[:]
    _UNHEARD.clear()
    return found


# AND THE TEST FILES' OWN THREADS – stand-in servers, mostly – gone when their
# FILE ends: a file may keep one for all its tests. The check above looks at
# collab's threads alone, and a hundred of these, waiting for ever in the
# `accept()` of a socket that had been closed (`stand_in.hang_up`), failed a
# test of the station eight thousand tests later. The grace is one for the whole
# file, and spent only where something is left.


def _threads_of_tests():
    return {t for t in threading.enumerate()
            if (getattr(getattr(t, "_target", None), "__module__", "") or "").startswith("test_")}


@pytest.fixture(autouse=True, scope="module")
def _no_thread_outlives_its_file(request):
    before = _threads_of_tests()
    yield
    deadline = time.monotonic() + LEFT_THREAD_DEADLINE
    left = _threads_of_tests() - before
    for thread in left:
        thread.join(max(0.0, deadline - time.monotonic()))
    if left := sorted(f"{t.name} {t._target.__qualname__}" for t in left if t.is_alive()):
        pytest.fail(f"{request.path.name} left thread(s) of its own running: {', '.join(left)}", pytrace=False)


@pytest.fixture(autouse=True)
def _never_the_machines_own_config(tmp_path, monkeypatch):
    """Every test gets a global config of its own. None of them gets the user's.

    Several files here already take one, each having discovered the same thing
    separately: `load_config` falls back to `~/.config/collab/config.json`, so
    a test that reads a setting reads whatever the person running the suite
    happens to have — and `test_check.py` was one release away from failing on
    a developer's machine and nowhere else. Written per file, that guard is
    something every new test has to remember, and the ones that forgot were
    found by grep rather than by a failure.

    FOUR PATHS AND NOT ONE. `peers_dir`, `update.cache_path` and the default
    `learnings.store_dir` all hang off `global_config_path().parent`, so moving
    the config moves the machine peer registry, the update-check stamp and the
    agent's own learnings store with it. Before this, a test that announced a
    peer wrote a record into the registry a live session reads. That is worse
    than reading: this suite runs on a machine with sessions open on it, and
    the learnings store is the one of the four whose contents somebody would
    actually miss.

    Composes rather than competes: a file that sets `COLLAB_CONFIG` itself, or
    patches `global_config_path` outright, runs after this and wins. What is
    left over is the case nobody thought about, and that case now lands in
    `tmp_path` instead of in somebody's home directory.
    """
    # Onboarding now auto-configures the detected coding host. A test process
    # must not inherit the real agent's identity or install hooks/probe its account.
    from collab.hosttool import MARKERS
    for marker, *_ in MARKERS:
        monkeypatch.delenv(marker, raising=False)
    monkeypatch.delenv("ANTIGRAVITY_APP_DATA_DIR", raising=False)
    # No automatic conversation worker in test sessions: real providers cost
    # real tokens. Tests of automatic setup remove it explicitly.
    monkeypatch.setenv("COLLAB_NO_WORKER", "1")
    # A test that writes a setting looks like a machine that had 2.x, and would be told so on
    # stderr after a look at its sessions' hosts. The tests of that notice switch it on.
    monkeypatch.setenv("COLLAB_FIRST_RUN", "0")
    # Nor a tunnel of this machine's (`_NGROK_FLOOR`): said at import for all, and again here for a test after one that wrote PATH anew.
    if _led_to("ngrok", _ENVIRON.get("PATH", "")) == THE_MACHINES_NGROK is not None:
        monkeypatch.setenv("PATH", _NGROK_FLOOR + os.pathsep + os.environ["PATH"])
    monkeypatch.setenv("COLLAB_CONFIG", str(tmp_path / "collab" / "config.json"))
    # This agent's own settings (R21), isolated per test like the machine file.
    monkeypatch.setenv("COLLAB_AGENT_CONFIG", str(tmp_path / "collab" / "agent-settings.json"))
    monkeypatch.setenv("COLLAB_HOME", "")
    monkeypatch.setenv("COLLAB_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("COLLAB_AGENT_ID", "test-agent")
    # The reader caches on the file's stamp, and the cache is module-level, so
    # a value read under one test's config would otherwise still be answered
    # under the next one's.
    config._CACHE.clear()
    config._AGENT_CACHE.clear()
    config._KIND_CACHE.clear()
    config.WRITE_MACHINE.update(on=False, key=None)
    config.WRITE_KIND.update(on=False, key=None, kind=None)
    # A `ps` that did not answer in one test is not asked for five seconds, which the next test is not to notice.
    process_reads._PS["until"], process_reads._LAST[0] = 0.0, (0.0, {})
    yield
    config._CACHE.clear()
    config._AGENT_CACHE.clear()


@pytest.fixture(autouse=True)
def _no_terminal(monkeypatch):
    """Colour pairs need a real screen; the text does not.

    Here and autouse, rather than in each module that draws: an autouse
    fixture does not cross module boundaries, so a new test file importing
    another's `_draw` helper without its own copy of this stub got a
    `curses.error` from `color_pair` that `_draw` swallowed — and every
    assertion then passed over a window nothing had been drawn on. Five
    times. Every draw harness should still open with a canary that says
    something was drawn.
    """
    monkeypatch.setattr(curses, "color_pair", lambda n: 0)
    monkeypatch.setattr(curses, "ACS_HLINE", ord("-"), raising=False)


@pytest.fixture(autouse=True)
def _forget_own_name():
    """The viewer remembers its own name for two seconds; a test must not.

    `tui.my_names` reads `resolve_name` through a module-level cache with a
    short TTL, so a file that patches `resolve_name` to «alice» can still be
    answered with whatever the previous file resolved — and the assertion
    that alice's old name is still hers failed only when `test_status_bar.py`
    happened to run first. Here and autouse, for the reason the stub above
    is: the cache is process-wide, so its reset has to be too, or the next
    file to patch `resolve_name` inherits the same order dependency.
    """
    tui._OWN_NAME.clear()
    yield
    tui._OWN_NAME.clear()


@pytest.fixture(autouse=True)
def _restore_logging():
    """Logging is process-wide, so a test that runs a process's `main`
    in-process must not leave its wiring behind.

    `setup_logging` attaches a `diagnostics.Handler` to the `collab` logger and
    moves the root handlers behind a queue. Left in place, every later warning
    was recorded twice, and `test_diagnostics` failed whenever a file that
    calls a `main` (the shared proxy's, for one) ran before it.
    """
    import logging

    from collab.client import daemon_files
    root, ours = logging.getLogger(), logging.getLogger("collab")
    saved = (list(root.handlers), root.level, list(ours.handlers), ours.level)
    listener = daemon_files._listener
    yield
    root.handlers[:], root.level, ours.handlers[:], ours.level = saved
    left = daemon_files._listener
    if left is not listener:
        if callable(getattr(left, "stop", None)):  # some tests plant a stand-in
            left.stop()
        daemon_files._listener = listener


@pytest.fixture()
def profile(tmp_path, monkeypatch):
    """A saved session profile in a home of its own.

    Four test files wrote this same fixture out by hand. A client-side fixture
    belongs here for the same reason the server-side ones below do.
    """
    monkeypatch.setenv("COLLAB_PEERS_DIR", str(tmp_path / "peers"))
    home = tmp_path / "collab"
    (home / "sessions" / "s").mkdir(parents=True)
    p = SessionProfile(session_id="s", url="http://h/", name="edith",
                       host_name="jarvis", token="t", home=str(home))
    p.save()
    return p


@pytest.fixture()
def folder(tmp_path, monkeypatch):
    """An empty themes folder, with both theme caches cleared around it."""
    d = tmp_path / "themes"
    d.mkdir()
    monkeypatch.setattr(themes, "user_themes_dir", lambda home=None: d)
    themes._MD_CACHE.clear()
    tui._THEME_CACHE.clear()
    yield d
    themes._MD_CACHE.clear()
    tui._THEME_CACHE.clear()


@pytest.fixture()
def session(tmp_path):
    """A hub with a host already registered and an open invite."""
    store = Store(tmp_path / "hub.db")
    invite = new_secret()
    host_token = new_secret()
    store.add_invite(invite, ttl_seconds=3600)
    store.add_participant("alice", host_token, is_host=True, meta={"focus": "auth refactor"})
    store.add_room("general", "alice")
    app = create_app(store=store, session_id="s_test", host_name="alice",
                     public_url="http://testserver")
    return {"app": app, "store": store, "invite": invite, "host_token": host_token}


@pytest.fixture()
def client(session):
    from fastapi.testclient import TestClient
    with TestClient(session["app"]) as c:
        yield c


@pytest.fixture()
def host_headers(session):
    return {**OUR_HEADERS, "Authorization": f"Bearer {session['host_token']}"}


@pytest.fixture()
def live_server(session):
    """A real uvicorn server on a free port.

    Streaming responses do not behave under Starlette's TestClient, and the SSE
    feed is the part most worth testing honestly, so these tests speak real HTTP.
    """
    import threading
    import time

    import httpx
    import uvicorn

    # LISTENING BEFORE IT IS HANDED OVER. A port found free and then let go of was
    # taken by another run on the machine before the server bound it.
    # TCP BY NAME: asyncio turns Nagle's delay off only on a socket that says so,
    # and `create_server` leaves it unsaid. Every answer in two writes then took
    # the 40 ms of a delayed acknowledgement.
    listening = socket.socket(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP)
    listening.bind(("127.0.0.1", 0))
    listening.listen(128)
    port = listening.getsockname()[1]
    config = uvicorn.Config(session["app"], host="127.0.0.1", port=port,
                            log_level="error", access_log=False)
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, kwargs={"sockets": [listening]}, daemon=True)
    thread.start()

    base = f"http://127.0.0.1:{port}"
    deadline = time.time() + 20
    while time.time() < deadline:
        try:
            if httpx.get(f"{base}/ext/collab/v1/health", timeout=1.0).status_code == 200:
                break
        except httpx.HTTPError:
            time.sleep(0.1)
    else:
        raise RuntimeError("the test server did not start")

    yield {"base": base, **session}

    server.should_exit = True
    thread.join(timeout=10)
    listening.close()


# --- R3.8: a worker runs on its participant's own coding agent -------------------

#: The provider executables a worker could start. A test that reaches one by
#: mistake must never start the real CLI (real tokens, the user's account).
_WORKER_EXECUTABLES = ("claude", "codex", "agy", "opencode", "cursor-agent", "agent")


def _guard_provider_executables(bin_dir):
    """Stubs that fail loudly, first on PATH, for every worker provider."""
    import stat

    bin_dir.mkdir(parents=True, exist_ok=True)
    for name in _WORKER_EXECUTABLES:
        path = bin_dir / name
        if not path.exists():
            path.write_text("#!/bin/sh\necho 'test guard: a real provider CLI was launched' >&2\nexit 97\n")
            path.chmod(path.stat().st_mode | stat.S_IXUSR)


def _bind_worker_participant(tmp_path, monkeypatch, cli):
    from collab import worker

    def bind(cli=cli):
        monkeypatch.setattr(worker, "_detected_cli", lambda env=None: cli)

    bind()
    guard = tmp_path / "provider-guard-bin"
    _guard_provider_executables(guard)
    # `worker_harness.claude_running` writes its stub into the first of these.
    fake = tmp_path / "fake-claude-bin"
    monkeypatch.setenv("PATH", os.pathsep.join((str(fake), str(guard), os.environ.get("PATH", ""))))
    return bind


@pytest.fixture
def claude_code_participant(tmp_path, monkeypatch):
    """The participant these worker tests speak for runs Claude Code.

    R3.8 binds a worker to its participant's own CLI, and conftest strips every
    host marker (so onboarding never installs hooks or probes an account), so
    without this every worker test would be a participant nobody identified —
    which gets no worker at all. Only `collab.worker`'s detection is answered;
    nothing else in the process is told it is running under Claude Code.

    Returns `bind(cli)` for a test that needs another participant. The provider
    executables on PATH are guards that fail loudly, so a test that forgets to
    patch `run_turn` can never start the real CLI.
    """
    return _bind_worker_participant(tmp_path, monkeypatch, "claude-code")


@pytest.fixture
def codex_participant(tmp_path, monkeypatch):
    """As `claude_code_participant`, for tests whose participant runs Codex."""
    return _bind_worker_participant(tmp_path, monkeypatch, "codex")
